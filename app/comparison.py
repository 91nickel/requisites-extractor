"""Signed comparison data that lets the form resolve document/registry conflicts."""

from base64 import b64decode, urlsafe_b64encode
from hmac import compare_digest, digest
import json
from uuid import uuid4

from .config import TOKEN
from .registry import compare_fields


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
