"""Domain workflows: extraction, contract rendering, and the local sandbox."""

from contextlib import contextmanager
from dataclasses import dataclass
from base64 import b64decode
from hashlib import sha256
import sqlite3
from threading import Lock
from time import monotonic

from .cache import CacheWaitExpired, cache_key
from .cloud import COMPLETIONS_PATH, CloudError, InvalidCloudResponse
from .comparison import sign_comparison, verify_comparison
from .documents import FileWithText, MAX_TEXT, MIME, extract_text, render, validate_source
from .extraction import (DERIVATION_SECONDS, accepted_derivation, derivation_evidence,
                         derivation_keys)
from .fields import (COMMON, DERIVATION_VERSION, EXTRACTION_VERSION, SPECIFIC, detect_kind,
                     normalize_contract_fields, universal_extraction_keys,
                     universal_extraction_schema, validate)
from .registry import compare_fields, equivalent


@dataclass
class Response:
    """A transport-independent result the HTTP layer can serialize."""

    status: int
    data: object
    mime: str = "application/json; charset=utf-8"
    document_has_secret: bool = False


def model_cache_key(model, source, submitted):
    if "base64" not in submitted:
        return cache_key(EXTRACTION_VERSION, "universal", model, "text", source)
    file = source.file if isinstance(source, FileWithText) else source
    extra = source.text if isinstance(source, FileWithText) else None
    # TXT validates into normalized text. Include its original bytes as for other uploads.
    ext, blob = file if isinstance(file, tuple) else (".txt", b64decode(submitted["base64"], validate=True))
    return cache_key(EXTRACTION_VERSION, "universal", model, "file", ext, sha256(blob).hexdigest(), extra)


def complete_model_payload(fields):
    return (isinstance(fields, dict) and fields.keys() == universal_extraction_keys()
            and all(isinstance(value, str) for value in fields.values()))


def audited_payload(kind, name, value):
    if not isinstance(value, dict):
        return {"kind": kind, name: None}
    allowed = {"text", "name", "mime", "base64"} if name == "source" else COMMON | SPECIFIC[kind]
    return {"kind": kind, name: {key: entry for key, entry in value.items()
                                 if key in allowed and isinstance(entry, str)}}


class ModelCycle:
    """Share one daily-quota admission between overlapping identical extractions."""

    def __init__(self):
        self.lock = Lock()
        self.admitted = False
        self.users = 0

    def admit(self, quota, check):
        with self.lock:
            if not self.admitted:
                check(quota.take())
                self.admitted = True


class ContractService:
    def __init__(self, adapter, registry, quota=None, model_cache=None):
        self.adapter = adapter
        self.registry = registry
        self.quota = quota
        self.model_cache = model_cache
        self._cycles = {}
        self._cycles_lock = Lock()

    @staticmethod
    def _check_quota(available):
        if not available:
            raise CloudError("Суточный лимит запросов на извлечение исчерпан. "
                             "Повторите после полуночи по Москве.", 429)

    @contextmanager
    def _model_cycle(self, key):
        if self.quota is None:
            yield None
            return
        if self.model_cache is None or not self.model_cache.ttl or not self.model_cache.max_bytes:
            yield lambda: ModelCycle().admit(self.quota, self._check_quota)
            return
        # A follower sharing extraction can be the leader for the optional second pass.
        # Share the admission while requests for the same cache input overlap.
        key = (self.model_cache, self.quota, key)
        with self._cycles_lock:
            cycle = self._cycles.setdefault(key, ModelCycle())
            cycle.users += 1
        try:
            yield lambda: cycle.admit(self.quota, self._check_quota)
        finally:
            with self._cycles_lock:
                cycle.users -= 1
                if not cycle.users:
                    del self._cycles[key]

    def _model_fields(self, source, key, deadline, before_model):
        def load():
            if before_model is None:
                return self.adapter.extract(source, deadline)
            self._check_quota(self.quota.available())
            return self.adapter.extract(source, deadline, before_model=before_model)

        if self.model_cache is None:
            return load()
        return self.model_cache.get_or_create(key, deadline, load, complete_model_payload)

    def _derived_fields(self, kind, fields, parsed_fields, registry_fields, conflicts,
                        deadline, before_model):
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

    def extract(self, submitted, deadline, audit=None):
        source = validate_source(submitted)
        if audit:
            audit.request_body(audited_payload(None, "source", submitted))
        key = model_cache_key(self.adapter.cloud.model, source, submitted) if self.model_cache else None
        with self._model_cycle(key) as before_model:
            parsed_fields = self._model_fields(source, key, deadline, before_model)
            kind = detect_kind(parsed_fields)
            if not kind:
                raise ValueError("Не удалось определить тип контрагента. Проверьте карточку или заполните форму вручную.")
            contract_fields = {key: value for key, value in parsed_fields.items()
                               if key in COMMON | SPECIFIC[kind]}
            normalize_contract_fields(kind, contract_fields)
            fields, _, _ = validate(kind, contract_fields)
            registry_fields, registry = self.registry.enrich(kind, fields, deadline)
            registry["conflicts"] = compare_fields(parsed_fields, registry_fields)
            registry["filled"] = {
                key: value for key, value in registry_fields.items()
                if not fields.get(key) and (kind, key) != ("ip", "address")
            }
            if kind == "ooo" and registry_fields.get("signer"):
                evidence = derivation_evidence(parsed_fields, registry["conflicts"])
                fragments = ("signer", "representative_genitive", "authority_clause")
                signer_allowed = not any(fields[key] or key in evidence for key in fragments)
                if "signer" in registry["filled"] and (
                        "signer" in registry["conflicts"] or not signer_allowed):
                    # Source wording may name a different person. Leave the registry director for review.
                    registry["filled"].pop("signer")
                # Never attribute the director's title to another signer, such as an attorney.
                effective_signer = fields.get("signer", "") or registry["filled"].get("signer", "")
                if ("signer" in registry["conflicts"] or not effective_signer
                        or not equivalent(effective_signer, registry_fields["signer"])):
                    registry["filled"].pop("signer_position", None)
            fields.update(registry["filled"])
            derived, derivation = self._derived_fields(kind, fields, parsed_fields, registry_fields,
                                                       registry["conflicts"], deadline, before_model)
        fields, missing, errors = validate(kind, normalize_contract_fields(kind, {**fields, **derived}))
        return Response(200, dict(kind=kind, mode="yandex", fields=fields, missing=missing, errors=errors,
                                  parsed_fields=parsed_fields, registry_fields=registry_fields,
                                  derived_fields=derived, derivation=derivation,
                                  comparison_token=sign_comparison(kind, parsed_fields, registry_fields),
                                  registry=registry))

    def render(self, payload, audit=None):
        if (set(payload) not in ({"kind", "fields"},
                                 {"kind", "fields", "comparison_token", "resolved_fields"})
                or not isinstance(payload["kind"], str) or payload["kind"] not in SPECIFIC):
            raise ValueError("Неверный формат запроса.")
        kind = payload["kind"]
        if audit:
            request_body = audited_payload(kind, "fields", payload["fields"])
            resolved = payload.get("resolved_fields")
            if isinstance(resolved, list):
                request_body["resolved_fields"] = sorted(
                    {key for key in resolved if isinstance(key, str) and key in COMMON | SPECIFIC[kind]})
            audit.request_body(request_body)
        fields, missing, errors = validate(kind, normalize_contract_fields(kind, dict(payload["fields"])))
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
                return Response(422, dict(error="Подтвердите все расхождения перед скачиванием договора.",
                                          missing=missing, errors={**errors, **unresolved}))
        if missing or errors:
            return Response(422, dict(missing=missing, errors=errors))
        has_secret = bool(audit and any(audit.journal.contains_secret(value.encode())
                                        for value in fields.values()))
        return Response(200, render(kind, fields), MIME[".docx"], has_secret)

    def sandbox_extract(self, payload):
        if not isinstance(payload, dict) or set(payload) != {"source"}:
            raise ValueError("Неверный формат запроса.")
        source = validate_source(payload["source"])

        def recognize(blob, file_type, ocr_deadline):
            if monotonic() >= ocr_deadline:
                raise CloudError("Истекло время распознавания реквизитов.", 504)
            return self.adapter.cloud.recognize(blob, file_type, ocr_deadline)

        return Response(200, {"text": extract_text(source, recognize, monotonic() + 48)})

    def sandbox(self, payload, audit=None):
        if not isinstance(payload, dict) or set(payload) - {"prompt", "source", "document_text",
                                                            "use_schema", "max_tokens"}:
            raise ValueError("Неверный формат запроса.")
        if ("source" in payload) == ("document_text" in payload):
            raise ValueError("Передайте файл или извлечённый текст документа.")
        prompt = payload.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > MAX_TEXT:
            raise ValueError("Укажите промпт до 32 КБ.")
        use_schema = payload.get("use_schema", True)
        if not isinstance(use_schema, bool):
            raise ValueError("Неверное значение use_schema.")
        max_tokens = payload.get("max_tokens", 4096)
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= 8192:
            raise ValueError("Укажите max_tokens от 1 до 8192.")
        if "document_text" in payload:
            text = payload["document_text"]
            if not isinstance(text, str) or not text.strip() or len(text.encode()) > 2 * MAX_TEXT:
                raise ValueError("Сначала извлеките текст документа.")
            source_payload = {"text": text}
        else:
            source = validate_source(payload.get("source"))
            if audit:
                audit.write("request_body", prompt=prompt,
                            source=audited_payload(None, "source", payload["source"]))

            def recognize(blob, file_type, ocr_deadline):
                if monotonic() >= ocr_deadline:
                    raise CloudError("Истекло время распознавания реквизитов.", 504)
                return self.adapter.cloud.recognize(blob, file_type, ocr_deadline)

            text = extract_text(source, recognize, monotonic() + 48)
            source_payload = payload["source"]
        if audit:
            if "document_text" in payload:
                audit.write("request_body", prompt=prompt, source=source_payload)
            audit.write("extracted_text", text=text)
        request = {
            "model": self.adapter.cloud.model,
            "messages": [{"role": "system", "content": prompt},
                         {"role": "user", "content": text}],
            "max_tokens": max_tokens,
            "temperature": 0,
        }
        if use_schema:
            request["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "contract_fields", "strict": True, "schema": universal_extraction_schema()}}
        started = monotonic()
        try:
            response = self.adapter.cloud.post(COMPLETIONS_PATH, request, monotonic() + 60, 60)
        except InvalidCloudResponse:
            raise CloudError("Модель вернула некорректный ответ.", 502) from None
        return Response(200, {"model": self.adapter.cloud.model, "text": text,
                              "elapsed_ms": round((monotonic() - started) * 1000),
                              "response": response})
