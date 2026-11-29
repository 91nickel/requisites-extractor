from base64 import b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from contextlib import contextmanager
from hashlib import sha256
from hmac import compare_digest, digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import sqlite3
import sys
from threading import BoundedSemaphore, Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from audit import (AuditUnavailable, CURRENT_REQUEST, DailyQuota, RequestAudit, STATE,
                   document_body, integer_setting, open_journal)
from cloud import CloudError, InvalidCloudResponse, YandexCloud
from documents import FileWithText, MAX_FILE, MAX_TEXT, MIME, render, validate_source
from fields import (AliceAdapter, COMMON, DERIVATION_SECONDS, DERIVATION_VERSION,
                    EXTRACTION_VERSION, SPECIFIC, accepted_derivation, derivation_evidence, derivation_keys, extraction_keys, validate)
from registry import DaDataRegistry, compare_fields
from result_cache import CacheWaitExpired, cache_key, open_cache

MAX_REQUEST = 4 * ((MAX_FILE + 2) // 3) + 6 * MAX_TEXT + 16384
MAX_RENDER_REQUEST = 256 * 1024
TOKEN = os.environ.get("CONTRACT_SERVICE_TOKEN", "")
SLOTS = BoundedSemaphore(8)
UNAVAILABLE = {"error": "Сервис договоров временно недоступен. Повторите попытку позже."}


def comparison_signature(body):
    return digest(TOKEN.encode(), b"contract-comparison-v1\0" + body, "sha256").hex()


def sign_comparison(kind, parsed_fields, registry_fields):
    state = {"kind": kind, "parsed_fields": parsed_fields, "registry_fields": registry_fields,
             "nonce": uuid4().hex}
    body = urlsafe_b64encode(json.dumps(state, ensure_ascii=False, separators=(",", ":"))
                             .encode("utf-8", errors="backslashreplace"))
    return body.decode("ascii") + "." + comparison_signature(body)


def verify_comparison(kind, token):
    invalid = "Данные сверки недействительны. Извлеките реквизиты повторно."
    if not isinstance(token, str) or not token.isascii():
        raise ValueError(invalid)
    body, _, signature = token.partition(".")
    if not compare_digest(signature, comparison_signature(body.encode("ascii"))):
        raise ValueError(invalid)
    state = json.loads(b64decode(body, altchars=b"-_", validate=True))
    if state["kind"] != kind:
        raise ValueError(invalid)
    return compare_fields(state["parsed_fields"], state["registry_fields"])


def model_cache_key(kind, model, source, submitted):
    if "base64" not in submitted:
        return cache_key(EXTRACTION_VERSION, kind, model, "text", source)
    file = source.file if isinstance(source, FileWithText) else source
    extra = source.text if isinstance(source, FileWithText) else None
    # TXT validates into normalized text. Include its original bytes as for other uploads.
    ext, blob = file if isinstance(file, tuple) else (".txt", b64decode(submitted["base64"], validate=True))
    return cache_key(EXTRACTION_VERSION, kind, model, "file", ext, sha256(blob).hexdigest(), extra)


def complete_model_payload(kind, fields):
    return (isinstance(fields, dict) and fields.keys() == extraction_keys(kind)
            and all(isinstance(value, str) for value in fields.values()))


def actor(headers):
    ids = headers.get_all("X-Contract-User-ID", [])
    names = headers.get_all("X-Contract-User-Name", [])
    if not ids and not names:
        return None
    if (len(ids) != 1 or not re.fullmatch(r"[1-9][0-9]{0,14}", ids[0])
            or len(names) != 1 or len(names[0]) > 1024):
        raise ValueError("Неверные данные пользователя.")
    try:
        name = b64decode(names[0], validate=True).decode()
    except (Base64Error, UnicodeError, ValueError):
        raise ValueError("Неверные данные пользователя.") from None
    if not name or any(ord(char) < 32 for char in name):
        raise ValueError("Неверные данные пользователя.")
    return {"source": "bitrix", "id": int(ids[0]), "name": name}


def audited_payload(kind, name, value):
    if not isinstance(value, dict):
        return {"kind": kind, name: None}
    if name == "source":
        allowed = {"text", "name", "mime", "base64"}
    else:
        allowed = COMMON | SPECIFIC[kind]
    return {"kind": kind, name: {key: entry for key, entry in value.items()
                                 if key in allowed and isinstance(entry, str)}}


class ModelCycle:
    def __init__(self):
        self.lock = Lock()
        self.admitted = False
        self.users = 0

    def admit(self, quota, check):
        with self.lock:
            if not self.admitted:
                check(quota.take())
                self.admitted = True


class Handler(BaseHTTPRequestHandler):
    adapter = None
    registry = DaDataRegistry()
    journal = None
    quota = None
    model_cache = None
    request_id = None
    document_has_secret = False
    model_cycles = {}
    model_cycles_lock = Lock()

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *_):
        pass  # Payloads, query strings and request headers may contain sensitive data.

    def reply(self, status, data, mime="application/json; charset=utf-8"):
        if mime.startswith("application/json"):
            data = json.dumps(data, ensure_ascii=True).encode("ascii")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if self.request_id:
            self.send_header("X-Request-ID", self.request_id)
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        auth = self.headers.get_all("Authorization", [])
        if not TOKEN or len(auth) != 1 or not compare_digest(auth[0].encode(), ("Bearer " + TOKEN).encode()):
            self.reply(403, {"error": "Доступ закрыт."})
            return
        self.request_id = uuid4().hex
        audit = RequestAudit(self.journal, self.request_id) if self.journal is not None else None
        context = CURRENT_REQUEST.set(audit)
        mime = "application/json; charset=utf-8"
        try:
            try:
                user = actor(self.headers)
            except ValueError as exc:
                if audit:
                    audit.write("request_started", action=self.action, actor=None)
                status, data = 400, {"error": str(exc)}
            else:
                if audit:
                    audit.write("request_started", action=self.action, actor=user)
                status, data, mime = self.process(audit, mime)
            if audit:
                body = data
                if mime == MIME[".docx"]:
                    body = {"file_omitted": "configured_secret"} if self.document_has_secret else document_body(data)
                elif "comparison_token" in data:
                    body = {key: value for key, value in data.items() if key != "comparison_token"}
                audit.write("result", status=status, mime=mime, body=body)
        except AuditUnavailable:
            print("Contract audit write failed.", file=sys.stderr)
            status, data, mime = 503, UNAVAILABLE, "application/json; charset=utf-8"
        finally:
            CURRENT_REQUEST.reset(context)
        try:
            if mime.startswith("application/json"):
                self.reply(status, data)
            else:
                self.reply(status, data, mime)
        except OSError:
            if audit:
                try:
                    audit.write("response_write_failed", status=status)
                except AuditUnavailable:
                    print("Contract audit write failed.", file=sys.stderr)

    @property
    def action(self):
        return self.path if self.path in ("/extract", "/render") else "unknown"

    @staticmethod
    def check_quota(available):
        if not available:
            raise CloudError("Суточный лимит запросов на извлечение исчерпан. "
                             "Повторите после полуночи по Москве.", 429)

    @contextmanager
    def model_cycle(self, cache_key):
        if self.quota is None:
            yield None
            return
        if self.model_cache is None or not self.model_cache.ttl or not self.model_cache.max_bytes:
            cycle = ModelCycle()
            yield lambda: cycle.admit(self.quota, self.check_quota)
            return
        # A follower sharing extraction can be the leader for the optional second pass.
        # Share the admission while requests for the same cache input overlap.
        key = (self.model_cache, self.quota, cache_key)
        with self.model_cycles_lock:
            cycle = self.model_cycles.setdefault(key, ModelCycle())
            cycle.users += 1
        try:
            yield lambda: cycle.admit(self.quota, self.check_quota)
        finally:
            with self.model_cycles_lock:
                cycle.users -= 1
                if not cycle.users:
                    del self.model_cycles[key]

    def model_fields(self, kind, source, key, deadline, before_model):
        def load():
            if before_model is None:
                return self.adapter.extract(kind, source, deadline)
            self.check_quota(self.quota.available())
            return self.adapter.extract(kind, source, deadline, before_model=before_model)

        if self.model_cache is None:
            return load()
        return self.model_cache.get_or_create(key, deadline, load,
                                              lambda value: complete_model_payload(kind, value))

    def derived_fields(self, kind, fields, parsed_fields, registry_fields, conflicts, deadline, before_model):
        keys = derivation_keys(fields)
        if not keys:
            return {}, {"status": "skipped"}

        deadline = min(deadline, monotonic() + DERIVATION_SECONDS)

        def accepted(values):
            return accepted_derivation(kind, fields, parsed_fields, registry_fields, conflicts, values)

        def load():
            values = self.adapter.derive(kind, parsed_fields, registry_fields, keys, deadline,
                                         before_model=before_model)
            if not isinstance(values, dict):
                raise InvalidCloudResponse
            derived = accepted(values)
            if not derived and (values.keys() != set(keys)
                                or any(not isinstance(value, str) or value.strip() for value in values.values())):
                raise InvalidCloudResponse
            return derived

        try:
            if monotonic() >= deadline:
                raise CacheWaitExpired
            if self.model_cache is None:
                derived = load()
            else:
                key = cache_key("derivation", DERIVATION_VERSION, kind, self.adapter.cloud.model,
                                parsed_fields, registry_fields, fields, conflicts, keys)
                derived = self.model_cache.get_or_create(key, deadline, load,
                                                        lambda values: isinstance(values, dict) and accepted(values) == values)
        except CloudError as exc:
            status = {429: "quota_exhausted", 504: "timeout"}.get(exc.status, "unavailable")
        except CacheWaitExpired:
            status = "timeout"
        except (InvalidCloudResponse, OSError, sqlite3.Error):
            status = "unavailable"
        else:
            if not derived:
                return {}, {"status": "no_suggestions"}
            return derived, {"status": "applied", "warning":
                             "Проверьте предложенные реквизиты и полномочия подписанта."}

        return {}, {"status": status, "warning":
                    "Дополнительные поля не удалось предложить. Проверьте и заполните их вручную."}

    def extract(self, kind, submitted, deadline):
        source = validate_source(submitted)
        key = model_cache_key(kind, self.adapter.cloud.model, source, submitted) if self.model_cache else None
        with self.model_cycle(key) as before_model:
            parsed_fields = self.model_fields(kind, source, key, deadline, before_model)
            contract_fields = {key: value for key, value in parsed_fields.items() if key != "director"}
            fields, _, _ = validate(kind, contract_fields)
            registry_fields, registry = self.registry.enrich(kind, fields, deadline)
            registry["conflicts"] = compare_fields(parsed_fields, registry_fields)
            registry["filled"] = {
                key: value for key, value in registry_fields.items()
                if not fields.get(key) and (kind, key) != ("ip", "address")
            }
            if kind == "ooo" and "signer" in registry["filled"]:
                evidence = derivation_evidence(parsed_fields, registry["conflicts"])
                fragments = ("signer", "representative_genitive", "authority_clause")
                if "signer" in registry["conflicts"] or any(fields[key] or key in evidence for key in fragments):
                    # Source wording may name a different person. Leave the registry director for review.
                    registry["filled"].pop("signer")
            fields.update(registry["filled"])
            derived, derivation = self.derived_fields(kind, fields, parsed_fields, registry_fields,
                                                      registry["conflicts"], deadline, before_model)
        fields, missing, errors = validate(kind, {**fields, **derived})
        return dict(mode="yandex", fields=fields, missing=missing, errors=errors,
                    parsed_fields=parsed_fields, registry_fields=registry_fields,
                    derived_fields=derived, derivation=derivation,
                    comparison_token=sign_comparison(kind, parsed_fields, registry_fields), registry=registry)

    def process(self, audit, mime):
        if self.path not in ("/extract", "/render"):
            return 404, {"error": "Действие не найдено."}, mime
        if self.headers.get("Content-Type", "").lower() != "application/json":
            return 415, {"error": "Ожидаются данные JSON."}, mime
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get_all("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,9}", lengths[0]):
            return 400, {"error": "Неверный размер запроса."}, mime
        length = int(lengths[0])
        if not 0 < length <= (MAX_REQUEST if self.path == "/extract" else MAX_RENDER_REQUEST):
            return 413, {"error": "Превышен размер запроса."}, mime
        try:
            data = bytearray()
            deadline = monotonic() + 10
            while len(data) < length:
                if monotonic() >= deadline:
                    raise TimeoutError
                piece = self.rfile.read1(min(length - len(data), 65536))
                if not piece:
                    raise ValueError("Запрос прочитан частично.")
                data.extend(piece)
            payload = json.loads(data)
            name = "source" if self.path == "/extract" else "fields"
            shapes = [{"kind", name}]
            if name == "fields":
                shapes.append({"kind", name, "comparison_token", "resolved_fields"})
            if (not isinstance(payload, dict) or set(payload) not in shapes
                    or not isinstance(payload["kind"], str) or payload["kind"] not in SPECIFIC):
                raise ValueError("Неверный формат запроса.")
            kind = payload["kind"]
            if audit:
                request_body = audited_payload(kind, name, payload[name])
                resolved = payload.get("resolved_fields")
                if isinstance(resolved, list):
                    request_body["resolved_fields"] = sorted(
                        {key for key in resolved if isinstance(key, str) and key in COMMON | SPECIFIC[kind]})
                audit.request_body(request_body)
            if name == "source":
                return 200, self.extract(kind, payload["source"], monotonic() + 48), mime
            else:
                fields, missing, errors = validate(kind, payload["fields"])
                if "comparison_token" in payload:
                    conflicts = verify_comparison(kind, payload["comparison_token"])
                    resolved = payload["resolved_fields"]
                    if (not isinstance(resolved, list)
                            or any(not isinstance(key, str) or key not in conflicts for key in resolved)
                            or len(resolved) != len(set(resolved))):
                        raise ValueError("Неверный список подтверждённых расхождений.")
                    unresolved = {
                        key: "Выберите значение для договора или введите его вручную."
                        for key in conflicts if key not in resolved or not fields[key]
                    }
                    if unresolved:
                        return 422, dict(error="Подтвердите все расхождения перед скачиванием договора.",
                                         missing=missing, errors={**errors, **unresolved}), mime
                if missing or errors:
                    return 422, dict(missing=missing, errors=errors), mime
                if audit:
                    self.document_has_secret = any(audit.journal.contains_secret(value.encode())
                                                   for value in fields.values())
                return 200, render(kind, fields), MIME[".docx"]
        except CloudError as exc:
            return exc.status, {"error": str(exc)}, mime
        except TimeoutError:
            return 408, {"error": "Истекло время чтения запроса."}, mime
        except (json.JSONDecodeError, UnicodeError, RecursionError):
            return 400, {"error": "Некорректный JSON."}, mime
        except ValueError as exc:
            return 422, {"error": str(exc)}, mime
        except AuditUnavailable:
            raise
        except CacheWaitExpired:
            return 504, {"error": "Истекло время ожидания распознавания реквизитов."}, mime
        except (OSError, sqlite3.Error):
            print("Contract state storage failed.", file=sys.stderr)
            return 503, UNAVAILABLE, mime
        except Exception:
            return 500, {"error": "Ошибка формирования договора."}, mime

class Server(ThreadingHTTPServer):
    def process_request(self, request, address):
        if not SLOTS.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except Exception:
            SLOTS.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            SLOTS.release()

def maintain_state(stores, stop):
    while not stop.wait(3600):
        for store in stores:
            try:
                store.clean()
            except (OSError, CacheWaitExpired):
                print("Contract state cleanup failed.", file=sys.stderr)


if __name__ == "__main__":
    if not re.fullmatch(r"[0-9a-f]{64}", TOKEN) or len(set(TOKEN)) < 12:
        raise SystemExit("Set CONTRACT_SERVICE_TOKEN to 32 randomly generated bytes in hex.")
    os.umask(0o077)
    try:
        Handler.adapter = AliceAdapter(YandexCloud.from_env())
        Handler.registry = DaDataRegistry.from_env()
        Handler.journal = open_journal()
        Handler.model_cache = open_cache("model")
        Handler.registry.cache = open_cache("dadata")
        stores = (Handler.journal, Handler.model_cache, Handler.registry.cache)
        for store in stores:
            store.clean()
        limit = integer_setting("DAILY_REQUEST_LIMIT", 0, 0, 9999999999)
        Handler.quota = DailyQuota(STATE / "quota.sqlite3", limit)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except (OSError, sqlite3.Error, CacheWaitExpired):
        raise SystemExit("Contract state storage is unavailable.") from None
    stop = Event()
    Thread(target=maintain_state, args=(stores, stop), daemon=True).start()
    try:
        with Server(("0.0.0.0", 8080), Handler) as server:
            server.serve_forever()
    finally:
        stop.set()
