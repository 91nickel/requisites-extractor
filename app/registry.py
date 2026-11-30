from datetime import datetime, timezone
import json
import os
import re
import subprocess
from time import monotonic

from .audit import CURRENT_REQUEST
from .fields import document_director, valid_entrepreneur_inn, valid_organization_inn, validate
from .cache import CacheWaitExpired, cache_key

ENDPOINT = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party"
MAX_RESPONSE = 512 * 1024
# Bump when changing which parts of the DaData response are eligible for reuse.
REGISTRY_CACHE_VERSION = 2
QUOTE_VARIANTS = str.maketrans('«»“”„', '"""""')


def object_or_empty(value):
    return value if isinstance(value, dict) else {}


def equivalent(value):
    return " ".join(value.translate(QUOTE_VARIANTS).split()).casefold()

def compare_fields(parsed_fields, registry_fields):
    conflicts = {}
    for key, value in registry_fields.items():
        parsed = parsed_fields.get(key, "").strip()
        if key == "signer" and not parsed:
            parsed = document_director(parsed_fields)
        if parsed and equivalent(parsed) != equivalent(value):
            conflicts[key] = {"document": parsed, "registry": value}
    return conflicts


def person_name(fio):
    fio = object_or_empty(fio)
    parts = [fio.get("surname"), fio.get("name"), fio.get("patronymic") or ""]
    if (not all(isinstance(part, str) for part in parts)
            or not all(part.strip() for part in parts[:2])):
        return ""
    return " ".join(part.strip() for part in parts if part.strip())


def director_details(party):
    """Return the accepted general director's name and position, or empty strings."""
    managers = party.get("managers")
    if managers is None:
        # The basic tariff exposes a single management summary, but no complete manager list.
        # Only use an explicitly named general director; the form requires human review.
        management = object_or_empty(party.get("management"))
        name, post = management.get("name"), management.get("post")
        if (not isinstance(name, str) or not isinstance(post, str)
                or equivalent(post) != "генеральный директор"
                or not re.fullmatch(r"[А-Яа-яЁё][А-Яа-яЁё'’-]*(?:\s+[А-Яа-яЁё][А-Яа-яЁё'’-]*){1,3}", name.strip())):
            return "", ""
        return " ".join(name.split()), "Генеральный директор"
    if not isinstance(managers, list) or len(managers) != 1:
        return "", ""
    manager = object_or_empty(managers[0])
    post = manager.get("post")
    if (manager.get("type") != "EMPLOYEE" or manager.get("invalidity")
            or not isinstance(post, str) or equivalent(post) != "генеральный директор"):
        return "", ""
    name = person_name(manager.get("fio"))
    management = object_or_empty(party.get("management"))
    summary = management.get("name")
    if summary and (not isinstance(summary, str) or equivalent(summary) != equivalent(name)):
        return "", ""
    return name, "Генеральный директор"


def audit_event(event, **data):
    audit = CURRENT_REQUEST.get()
    if audit is not None:
        audit.write(event, endpoint=ENDPOINT, **data)


class DaDataRegistry:
    def __init__(self, api_key="", cache=None):
        self.api_key = api_key
        self.cache = cache

    @classmethod
    def from_env(cls):
        return cls(os.getenv("DADATA_API_KEY", ""))

    @staticmethod
    def query_body(kind, inn):
        body = {"query": inn, "type": "LEGAL" if kind == "ooo" else "INDIVIDUAL", "count": 2}
        if kind == "ooo":
            body["branch_type"] = "MAIN"
        return body

    def query(self, body, deadline):
        audit_event("registry_request", body=body)
        remaining = min(3, deadline - monotonic())
        if remaining < 0.01:
            return "deadline_exceeded", None, None

        # Keep the token out of argv and the process environment, as with Yandex.
        config = (
            f'header = "Authorization: Token {self.api_key}"\n'
            'header = "Content-Type: application/json"\n'
            'header = "Accept: application/json"\n'
            f'data-binary = {json.dumps(json.dumps(body))}\n'
        ).encode("ascii")
        try:
            result = subprocess.run(
                ["curl", "--disable", "--config", "-", "--silent", "--noproxy", "*",
                 "--proto", "=https", "--max-time", f"{remaining:.3f}",
                 "--max-filesize", str(MAX_RESPONSE), "--write-out", "\n%{http_code}", ENDPOINT],
                input=config, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=remaining, env={"PATH": "/usr/bin:/bin"},
            )
        except subprocess.TimeoutExpired:
            return "transport_timeout", None, None
        except OSError:
            return "transport_error", None, None

        if result.returncode == 28:
            return "transport_timeout", None, None
        if result.returncode == 63:
            return "response_too_large", None, None
        raw, _, status = result.stdout.rpartition(b"\n")
        http_status = int(status) if re.fullmatch(rb"[1-5][0-9]{2}", status) else "transport_error"
        if len(raw) > MAX_RESPONSE:
            return "response_too_large", None, None
        raw_body = raw.decode("utf-8", errors="replace")
        if result.returncode or http_status != 200:
            return http_status, None, raw_body
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            return "invalid_response", None, raw_body
        suggestions = object_or_empty(data).get("suggestions")
        if not isinstance(suggestions, list) or any(
            not isinstance(object_or_empty(suggestion).get("data"), dict)
            for suggestion in suggestions
        ):
            return "invalid_response", None, raw_body
        return http_status, suggestions, raw_body

    def enrich(self, kind, fields, deadline):
        registry = {"status": "skipped", "source": "DaData", "fetched_at": None}
        inn = fields.get("inn", "").strip()
        valid_inn = valid_organization_inn if kind == "ooo" else valid_entrepreneur_inn
        if not valid_inn(inn) or inn.startswith("00"):
            return {}, registry
        if not self.api_key:
            registry["status"] = "not_configured"
            return {}, registry
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", self.api_key):
            registry["status"] = "unavailable"
            return {}, registry
        body = self.query_body(kind, inn)

        def load():
            return self.lookup(kind, inn, body, deadline)

        if self.cache is None:
            candidates, status, fetched_at, _ = load()
        else:
            key = cache_key(REGISTRY_CACHE_VERSION, ENDPOINT, kind, body)
            try:
                candidates, status, fetched_at, _ = self.cache.get_or_create(
                    key, deadline, load, lambda result: (
                        isinstance(result, (tuple, list)) and len(result) == 4 and result[3] is True
                        and isinstance(result[0], dict) and result[1] in ("found", "not_found", "ambiguous")
                        and isinstance(result[2], str)
                    )
                )
            except CacheWaitExpired:
                audit_event("registry_response", status="cache_wait_timeout", result="unavailable")
                return {}, {**registry, "status": "unavailable"}
            except OSError:
                audit_event("registry_response", status="cache_storage_error", result="unavailable")
                return {}, {**registry, "status": "unavailable"}
        return candidates, {**registry, "status": status, "fetched_at": fetched_at}

    def lookup(self, kind, inn, body, deadline):
        http_status, suggestions, raw_body = self.query(body, deadline)
        candidates, fetched_at, cacheable = {}, None, False
        if suggestions is None:
            status = "unavailable"
        else:
            status, candidates = self.map_fields(kind, suggestions, inn)
            fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            # A recognized empty response is a valid negative lookup. A malformed
            # identity or state is unsuitable for reuse even if mapped to not_found.
            cacheable = all(
                suggestion["data"].get("inn") == inn
                and suggestion["data"].get("type") == body["type"]
                and object_or_empty(suggestion["data"].get("state")).get("status")
                in ("ACTIVE", "LIQUIDATING", "LIQUIDATED", "BANKRUPT", "REORGANIZING")
                for suggestion in suggestions
            )
        audit_event("registry_response", status=http_status, result=status,
                    fetched_at=fetched_at, suggestion_count=len(suggestions or []),
                    body=candidates, raw_body=raw_body)
        return candidates, status, fetched_at, cacheable

    @staticmethod
    def map_fields(kind, suggestions, inn):
        if not suggestions:
            return "not_found", {}
        if len(suggestions) != 1:
            return "ambiguous", {}

        party = suggestions[0]["data"]
        party_type = "LEGAL" if kind == "ooo" else "INDIVIDUAL"
        if (party.get("inn") != inn or party.get("type") != party_type
                or object_or_empty(party.get("state")).get("status") != "ACTIVE"):
            return "not_found", {}
        opf = object_or_empty(party.get("opf")).get("short")
        if party.get("invalid") or (kind == "ooo" and (
                party.get("branch_type") != "MAIN" or (opf and opf != "ООО"))):
            return "ambiguous", {}

        address = object_or_empty(party.get("address"))
        candidates = {"inn": inn, "address": address.get("unrestricted_value") or address.get("value")}
        if kind == "ooo":
            name = object_or_empty(party.get("name"))
            signer, signer_position = director_details(party)
            candidates.update(full_name=name.get("full_with_opf"), partner_name=name.get("short_with_opf"),
                              signer=signer, signer_position=signer_position,
                              kpp=party.get("kpp"), ogrn=party.get("ogrn"), okpo=party.get("okpo"))
        else:
            candidates.update(entrepreneur_name=person_name(party.get("fio")), ogrnip=party.get("ogrn"))
        candidates = {key: value for key, value in candidates.items() if isinstance(value, str)}
        checked, _, errors = validate(kind, candidates)
        return "found", {key: checked[key] for key in candidates if checked[key] and key not in errors}
