from base64 import b64decode
from binascii import Error as Base64Error
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import sqlite3
import sys
from threading import BoundedSemaphore, Event, Thread
from time import monotonic
from uuid import uuid4

from audit import (AuditUnavailable, CURRENT_REQUEST, DailyQuota, RequestAudit, STATE,
                   document_body, integer_setting, open_journal)
from cloud import CloudError, YandexCloud
from documents import MAX_FILE, MIME, render, validate_source
from fields import AliceAdapter, COMMON, SPECIFIC, validate

MAX_REQUEST = 4 * ((MAX_FILE + 2) // 3) + 16384
TOKEN = os.environ.get("CONTRACT_SERVICE_TOKEN", "")
SLOTS = BoundedSemaphore(8)
UNAVAILABLE = {"error": "Сервис договоров временно недоступен. Повторите попытку позже."}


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


class Handler(BaseHTTPRequestHandler):
    adapter = None
    journal = None
    quota = None
    request_id = None
    document_has_secret = False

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

    def process(self, audit, mime):
        if self.path not in ("/extract", "/render"):
            return 404, {"error": "Действие не найдено."}, mime
        if self.headers.get("Content-Type", "").lower() != "application/json":
            return 415, {"error": "Ожидаются данные JSON."}, mime
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get_all("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,9}", lengths[0]):
            return 400, {"error": "Неверный размер запроса."}, mime
        length = int(lengths[0])
        if not 0 < length <= (MAX_REQUEST if self.path == "/extract" else 65536):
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
            if (not isinstance(payload, dict) or set(payload) != {"kind", name}
                    or not isinstance(payload["kind"], str) or payload["kind"] not in SPECIFIC):
                raise ValueError("Неверный формат запроса.")
            kind = payload["kind"]
            if audit:
                audit.request_body(audited_payload(kind, name, payload[name]))
            if name == "source":
                extraction_deadline = monotonic() + 48
                source = validate_source(payload["source"])
                if self.quota is not None and not self.quota.take():
                    return 429, {"error": "Суточный лимит запросов на извлечение исчерпан. "
                                          "Повторите после полуночи по Москве."}, mime
                fields, missing, errors = validate(kind, self.adapter.extract(kind, source, extraction_deadline))
                return 200, dict(mode="yandex", fields=fields, missing=missing, errors=errors), mime
            else:
                fields, missing, errors = validate(kind, payload["fields"])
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
        except sqlite3.Error:
            print("Contract quota storage failed.", file=sys.stderr)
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

def maintain_journal(journal, stop):
    while not stop.wait(3600):
        try:
            journal.clean()
        except OSError:
            print("Contract audit cleanup failed.", file=sys.stderr)


if __name__ == "__main__":
    if not re.fullmatch(r"[0-9a-f]{64}", TOKEN) or len(set(TOKEN)) < 12:
        raise SystemExit("Set CONTRACT_SERVICE_TOKEN to 32 randomly generated bytes in hex.")
    os.umask(0o077)
    try:
        Handler.adapter = AliceAdapter(YandexCloud.from_env())
        Handler.journal = open_journal()
        Handler.journal.clean()
        limit = integer_setting("DAILY_REQUEST_LIMIT", 0, 0, 9999999999)
        Handler.quota = DailyQuota(STATE / "quota.sqlite3", limit)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except (OSError, sqlite3.Error):
        raise SystemExit("Contract state storage is unavailable.") from None
    stop = Event()
    Thread(target=maintain_journal, args=(Handler.journal, stop), daemon=True).start()
    try:
        with Server(("0.0.0.0", 8080), Handler) as server:
            server.serve_forever()
    finally:
        stop.set()
