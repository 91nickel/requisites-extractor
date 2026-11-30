"""Model extraction, the optional derivation pass, and acceptance of its suggestions."""

import json
import re
from time import monotonic

from .audit import CURRENT_REQUEST
from .cloud import COMPLETIONS_PATH, CloudError, InvalidCloudResponse
from .documents import extract_text
from .fields import (CHARTER_FEMALE, CHARTER_MALE, FIELD_DESCRIPTIONS, charter_clause,
                     document_director, universal_extraction_schema, validate)
from .prompts import derivation_prompt, extraction_prompt, extraction_retry_prompt

DERIVATION_SECONDS = 6
GENITIVE_TITLES = {
    "генеральный директор": "генерального директора",
    "исполнительный директор": "исполнительного директора",
    "коммерческий директор": "коммерческого директора",
    "финансовый директор": "финансового директора",
    "директор": "директора",
    "управляющий": "управляющего",
    "управляющая": "управляющей",
}
CHARTER_CLAUSES = {CHARTER_MALE, CHARTER_FEMALE}
DERIVATION_LABELS = {
    "address": ("юридический адрес", "адрес ип"),
    "inn": ("инн",),
    "phone": ("телефон",),
    "email": ("электронная почта", "e-mail", "email"),
    "bank_name": ("банк", "наименование банка"),
    "bic": ("бик",),
    "corr_account": ("корреспондентский счет", "корреспондентский счёт", "корсчёт"),
    "account": ("расчетный счет", "расчётный счёт"),
    "tax_clause": ("налоговый режим", "условие о ндс"),
    "signer": ("подписант",),
    "full_name": ("полное наименование ооо",),
    "partner_name": ("сокращенное наименование ооо", "сокращённое наименование ооо"),
    "representative_genitive": ("представитель в родительном падеже",),
    "authority_clause": ("основание полномочий",),
    "kpp": ("кпп",),
    "ogrn": ("огрн",),
    "entrepreneur_name": ("фио ип",),
    "representation_clause": ("оговорка о представительстве ип",),
    "ogrnip": ("огрнип",),
}


def unique_fields(items):
    """Reject a model response that repeats a key."""
    result = dict(items)
    if len(result) != len(items):
        raise InvalidCloudResponse
    return result


def derivation_keys(fields):
    """Fields the second pass may fill, excluding values the service composes itself."""
    return sorted(key for key, value in fields.items()
                  if not value and key not in {"contract_date", "representative_genitive"})


def representative_source(fields, parsed_fields, registry_fields, conflicts, evidence):
    """Return a signer, its genitive title, and whether the charter may be suggested."""
    if "signer" in conflicts or evidence.get("representative_genitive") or evidence.get("signer"):
        return "", "", False
    signer = parsed_fields.get("signer", "").strip()
    director = document_director(parsed_fields) or registry_fields.get("signer", "")
    if signer:
        for title, genitive in GENITIVE_TITLES.items():
            prefix = title + " "
            if signer.casefold().startswith(prefix):
                return signer[len(prefix):].lstrip(" ,—–-"), genitive, False
        positions = evidence.get("signer_position", set())
        if len(positions) == 1:
            return signer, GENITIVE_TITLES.get(next(iter(positions)).casefold(), ""), False
        if director and signer.casefold().split() == director.casefold().split():
            return director, GENITIVE_TITLES["генеральный директор"], False
    elif director and not (fields["representative_genitive"] or fields["authority_clause"]
                           or evidence.get("authority_clause")):
        if not fields["signer"] or fields["signer"].casefold().split() == director.casefold().split():
            return director, GENITIVE_TITLES["генеральный директор"], True
    return "", "", False


def same_name_in_genitive(name, inflected):
    """Conservatively allow inflections of each known component, in the original order."""

    def stems(word, endings):
        return {word[:-len(ending)] for ending in endings
                if word.endswith(ending) and len(word) > len(ending) + 1}

    def matches(original, candidate):
        original, candidate = (word.casefold().replace("ё", "е") for word in (original, candidate))
        if original == candidate:
            return True
        originals = stems(original, ("а", "я", "й", "ь", "ый", "ий", "ой"))
        candidates = stems(candidate, ("а", "я", "ы", "и", "ого", "его", "ой", "ей"))
        return bool((originals | {original}) & candidates)

    original_words, candidate_words = name.split(), inflected.split()
    if len(original_words) != len(candidate_words):
        return False
    for original, candidate in zip(original_words, candidate_words):
        if not re.fullmatch(r"[А-Яа-яЁё][А-Яа-яЁё'’-]*", candidate):
            return False
        if not matches(original, candidate):
            return False
    return True


def inflected_form(original, candidate):
    """A genitive proposal must differ from the nominative source and keep its words in order."""
    original, candidate = original.strip(), candidate.strip()
    return bool(original and candidate
                and original.casefold().replace("ё", "е") != candidate.casefold().replace("ё", "е")
                and same_name_in_genitive(original, candidate))


def derivation_evidence(parsed_fields, conflicts):
    """Collect explicit labelled values the model may propose for the second pass."""
    evidence = {}
    labels = {label: key for key, options in DERIVATION_LABELS.items() for label in options}
    labels["должность подписанта"] = "signer_position"
    for key, value in parsed_fields.items():
        if key in conflicts:
            continue
        for segment in re.split(r"[;\r\n]", value):
            label, separator, explicit = segment.partition(":")
            target = labels.get(label.strip().casefold())
            if target and separator and explicit.strip():
                evidence.setdefault(target, set()).add(explicit.strip())
    return evidence


def accepted_derivation(kind, fields, parsed_fields, registry_fields, conflicts, values):
    """Keep only second-pass suggestions that are supported by the source data."""
    if not isinstance(values, dict):
        return {}
    keys = derivation_keys(fields)
    candidates = {key: values[key].strip() for key in keys
                  if isinstance(values.get(key), str) and values[key].strip()}
    if {"full_name", "entrepreneur_name", "inn"} & conflicts.keys():
        return {}
    evidence = derivation_evidence(parsed_fields, conflicts)
    accepted = {key: value for key, value in candidates.items()
                if evidence.get(key) == {value}}

    def accept_inflected(original, key):
        proposed = candidates.get(key, "")
        if inflected_form(original, proposed):
            accepted[key] = proposed

    if kind == "ooo":
        full_name = fields["full_name"]
        formal_name = re.fullmatch(r'Общество с ограниченной ответственностью\s+([«"].+[»"])',
                                   full_name, flags=re.IGNORECASE)
        if (formal_name and not evidence.get("partner_name")
                and candidates.get("partner_name") == "ООО " + formal_name[1]):
            accepted["partner_name"] = candidates["partner_name"]
        signer, genitive_title, may_suggest_charter = representative_source(
            fields, parsed_fields, registry_fields, conflicts, evidence,
        )
        if may_suggest_charter and candidates.get("signer") == signer:
            accepted["signer"] = signer
        signer = fields["signer"] or accepted.get("signer") or signer
        accept_inflected(signer, "signer_genitive")
        position = fields.get("signer_position", "").strip()
        if not position and genitive_title:
            position = next((title for title, form in GENITIVE_TITLES.items()
                             if form == genitive_title), "")
            if position:
                position = position[:1].upper() + position[1:]
                suggested = candidates.get("signer_position", "")
                if suggested.casefold() == position.casefold():
                    accepted["signer_position"] = suggested
        accept_inflected(position, "signer_position_genitive")
        if (signer and genitive_title == GENITIVE_TITLES["генеральный директор"]
                and not evidence.get("authority_clause")):
            proposed = candidates.get("authority_clause", "")
            if may_suggest_charter or not proposed or proposed in CHARTER_CLAUSES:
                accepted["authority_clause"] = charter_clause(signer)
    else:
        accept_inflected(fields.get("signer", ""), "signer_genitive")
        if candidates.get("address") == registry_fields.get("address"):
            # Registry localities alone are unsuitable as an address in the IP contract.
            address = candidates.get("address", "")
            if re.search(r"\b(?:ул\.|улица|пер\.|переулок|проспект|шоссе)\s+.+\b(?:д\.|дом)\s*\d", address):
                accepted["address"] = address
    if "signer" in conflicts:
        for key in ("signer", "signer_genitive", "signer_position", "signer_position_genitive",
                    "representative_genitive", "authority_clause", "representation_clause"):
            accepted.pop(key, None)
    _, _, errors = validate(kind, {**fields, **accepted})
    # Removing an invalid representative also removes the dependent charter suggestion.
    if "representative_genitive" in errors and evidence.get("authority_clause") != {accepted.get("authority_clause")}:
        accepted.pop("authority_clause", None)
    return {key: value for key, value in accepted.items() if key not in errors}


class AliceAdapter:
    """Extract contract fields and optional derived values with Alice AI LLM Flash."""

    def __init__(self, cloud):
        self.cloud = cloud

    def extract(self, source, deadline, before_model=None):
        def recognize(blob, file_type, ocr_deadline):
            if monotonic() >= ocr_deadline:
                raise CloudError("Истекло время распознавания реквизитов.", 504)
            if before_model is not None:
                before_model()
            return self.cloud.recognize(blob, file_type, ocr_deadline)

        text = extract_text(source, recognize, deadline)
        audit = CURRENT_REQUEST.get()
        if audit is not None:
            audit.write("extracted_text", text=text)
        schema = universal_extraction_schema()
        instructions = extraction_prompt()
        for attempt in range(2):
            prompt = instructions
            if attempt:
                prompt += f" {extraction_retry_prompt()}"
            try:
                fields = self.complete("contract_fields", schema, prompt, text, deadline, 14, 4096, before_model)
                if fields.keys() != schema["properties"].keys() or any(
                    not isinstance(value, str) for value in fields.values()
                ):
                    raise InvalidCloudResponse
                return fields
            except InvalidCloudResponse:
                continue
        raise CloudError("Модель вернула некорректные реквизиты. Заполните форму вручную или попробуйте другой файл.")

    def derive(self, kind, parsed_fields, registry_fields, keys, deadline, before_model=None):
        schema = {
            "type": "object",
            "properties": {key: {"type": "string", "description": FIELD_DESCRIPTIONS[key]} for key in keys},
            "required": keys,
            "additionalProperties": False,
        }
        if kind == "ooo" and "authority_clause" in keys:
            schema["properties"]["authority_clause"]["description"] = (
                "Фактическое основание, прямо указанное в данных, или предположение об уставе для директора"
            )
        prompt = derivation_prompt(kind)
        text = json.dumps({"parsed_fields": parsed_fields, "registry_fields": registry_fields},
                          sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        text = text.encode("utf-8", errors="backslashreplace").decode("utf-8")
        output = self.complete("contract_derivation", schema, prompt, text, deadline, DERIVATION_SECONDS,
                               4096, before_model)
        if not any(key in output and isinstance(output[key], str) for key in keys):
            raise InvalidCloudResponse
        return output

    def complete(self, name, schema, prompt, text, deadline, timeout, max_tokens, before_model):
        if monotonic() >= deadline:
            raise CloudError("Истекло время распознавания реквизитов.", 504)
        if before_model is not None:
            before_model()
        try:
            response = self.cloud.post(COMPLETIONS_PATH, {
                "model": self.cloud.model,
                "messages": [{"role": "system", "content": prompt},
                             {"role": "user", "content": text}],
                "response_format": {"type": "json_schema", "json_schema": {
                    "name": name, "strict": True, "schema": schema,
                }},
                "max_tokens": max_tokens,
                "temperature": 0,
            }, deadline, timeout)
            choice = response["choices"][0]
            if not self.cloud.is_expected_model(response["model"]) or choice["finish_reason"] != "stop":
                raise InvalidCloudResponse
            fields = json.loads(choice["message"]["content"], object_pairs_hook=unique_fields)
            if not isinstance(fields, dict):
                raise InvalidCloudResponse
            return fields
        except (ValueError, RecursionError, KeyError, IndexError, TypeError):
            raise InvalidCloudResponse from None
