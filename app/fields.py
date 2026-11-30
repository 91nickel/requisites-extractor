"""Contract field sets, validation, normalization, and the JSON schema for extraction."""

from datetime import date
import re

COMMON = {"contract_date", "address", "inn", "phone", "email", "bank_name", "bic",
          "corr_account", "account", "tax_clause", "signer", "signer_genitive",
          "contractor_gender"}
SPECIFIC = {
    "ooo": {"full_name", "partner_name", "representative_genitive", "authority_clause",
            "kpp", "ogrn", "okpo", "signer_position", "signer_position_genitive",
            "attorney_number"},
    "ip": {"entrepreneur_name", "representation_clause", "ogrnip"},
}
OPTIONAL = {"phone", "partner_name", "tax_clause", "representation_clause",
            "contractor_gender", "representative_genitive", "okpo", "attorney_number"}
COMPOSED_FIELDS = {"representative_genitive"}
EXTRACTION_ONLY = {"contractor_type"}

# Bump when changing source extraction, the prompt, the schema or completion settings.
EXTRACTION_VERSION = 8
# Bump when changing the derivation prompt, its schema or the suggestion checks.
DERIVATION_VERSION = 7

CHARTER_MALE = "действующего на основании Устава"
CHARTER_FEMALE = "действующей на основании Устава"


def charter_clause(name):
    """Pick the charter wording from the signer's patronymic or surname."""
    words = name.casefold().replace("ё", "е").split()
    patronymic = words[-1] if len(words) >= 3 else ""
    if patronymic.endswith("вич"):
        return CHARTER_MALE
    if patronymic.endswith(("вна", "ична")):
        return CHARTER_FEMALE
    surname = words[0] if words else ""
    if surname.endswith(("ова", "ева", "ина", "ына", "ая", "яя", "ская", "цкая")):
        return CHARTER_FEMALE
    return CHARTER_MALE


def extraction_keys(kind):
    keys = (COMMON | SPECIFIC[kind] | EXTRACTION_ONLY) - COMPOSED_FIELDS
    return keys | {"director"} if kind == "ooo" else keys


def universal_extraction_keys():
    return ((COMMON | SPECIFIC["ooo"] | SPECIFIC["ip"] | EXTRACTION_ONLY | {"director"})
            - COMPOSED_FIELDS)


def document_director(fields):
    value = fields.get("director", "").strip()
    if re.fullmatch(r"[А-Яа-яЁё][А-Яа-яЁё'’-]*(?:[ ]+[А-Яа-яЁё][А-Яа-яЁё'’-]*){1,3}", value):
        return " ".join(value.split())
    return ""


def inn_check(value, weights, index):
    return sum(int(n) * w for n, w in zip(value, weights)) % 11 % 10 == int(value[index])


def valid_organization_inn(value):
    return bool(re.fullmatch(r"[0-9]{10}", value)
                and inn_check(value, (2, 4, 10, 3, 5, 9, 4, 6, 8), 9))


def valid_entrepreneur_inn(value):
    return bool(re.fullmatch(r"[0-9]{12}", value)
                and inn_check(value, (7, 2, 4, 10, 3, 5, 9, 4, 6, 8), 10)
                and inn_check(value, (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8), 11))


def bank_check(prefix, number):
    return sum(int(n) * (7, 1, 3)[i % 3] for i, n in enumerate(prefix + number)) % 10 == 0


def validate(kind, data):
    """Return cleaned values, missing required keys, and format errors."""
    if kind not in SPECIFIC or not isinstance(data, dict):
        raise ValueError("Неизвестный вид договора или неверный формат полей.")
    allowed = COMMON | SPECIFIC[kind]
    if data.keys() - allowed or any(not isinstance(v, str) for v in data.values()):
        raise ValueError("Неверный формат полей.")
    values = {key: data.get(key, "").strip() for key in allowed}
    required = allowed - OPTIONAL
    missing = sorted(key for key in required if not values[key])
    errors = {}
    for key, value in values.items():
        if len(value) > 500 or re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]|\{\{|\}\}", value):
            errors[key] = "Допустима одна строка до 500 символов."

    def check(key, pattern, rule=lambda _: True):
        val = values.get(key)
        if val and (not re.fullmatch(pattern, val) or not rule(val)):
            errors[key] = "Проверьте формат и контрольные цифры."

    if kind == "ooo":
        check("inn", r"[0-9]{10}", valid_organization_inn)
        check("ogrn", r"[15][0-9]{12}", lambda s: int(s[:-1]) % 11 % 10 == int(s[-1]))
        check("kpp", r"[0-9]{4}[0-9A-Z]{2}[0-9]{3}")
        check("okpo", r"[0-9]{8}")
    else:
        check("inn", r"[0-9]{12}", valid_entrepreneur_inn)
        check("ogrnip", r"3[0-9]{14}", lambda s: int(s[:-1]) % 13 % 10 == int(s[-1]))
    check("bic", r"04[0-9]{7}", lambda s: s[2:] != "0000000")
    bic = values["bic"]
    check("account", r"[0-9]{20}", lambda s: "bic" in errors or not bic or bank_check(bic[-3:], s))
    check("corr_account", r"[0-9]{20}", lambda s: "bic" in errors or not bic or bank_check("0" + bic[4:6], s))
    check("email", r"[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+")
    check("phone", r"[+0-9() .-]{5,35}", lambda s: 7 <= sum(x in "0123456789" for x in s) <= 15)
    if values["contract_date"]:
        try:
            val = date.fromisoformat(values["contract_date"])
            if val.isoformat() != values["contract_date"] or not 1900 <= val.year <= 2100:
                raise ValueError
        except ValueError:
            errors["contract_date"] = "Укажите действительную дату."
    return values, missing, errors


FIELD_DESCRIPTIONS = {
    "contract_date": "Явно указанная дата договора в формате YYYY-MM-DD, без дат регистрации или карточки",
    "address": "Юридический адрес ООО или адрес индивидуального предпринимателя",
    "inn": "ИНН: 10 цифр для ООО, 12 цифр для ИП, только цифры",
    "phone": "Телефон контрагента",
    "email": "Электронная почта контрагента",
    "bank_name": "Наименование банка, обслуживающего расчётный счёт контрагента",
    "bic": "БИК банка, 9 цифр",
    "corr_account": "Корреспондентский счёт банка, 20 цифр",
    "account": "Расчётный счёт контрагента, 20 цифр",
    "tax_clause": "Явно указанное условие о налоговом режиме или НДС",
    "signer": "ФИО подписанта в именительном падеже; для ООО при отсутствии подписанта — генеральный директор",
    "signer_genitive": "ФИО подписанта в родительном падеже, например «Смирнова Петра Ивановича»",
    "contractor_gender": "Пол подписанта: «мужской» или «женский»; пустая строка, если не определяется",
    "contractor_type": "Тип контрагента: «ООО» или «ИП»; пустая строка, если не определяется",
    "director": "ФИО генерального директора ООО в именительном падеже без должности",
    "full_name": "Полное наименование ООО",
    "partner_name": "Сокращённое наименование ООО",
    "signer_position": "Должность подписанта в именительном падеже без ФИО, например «Генеральный директор»",
    "signer_position_genitive": "Должность подписанта в родительном падеже без ФИО, например «Генерального директора»",
    "representative_genitive": "Должность и ФИО подписанта в родительном падеже вместе; "
                               "сервис собирает поле из signer_position_genitive и signer_genitive",
    "authority_clause": "Основание полномочий в формулировке «действующего на основании Устава», "
                        "«действующей на основании Устава» или «действующего/действующей на основании "
                        "доверенности № …»",
    "attorney_number": "Номер доверенности, если основание полномочий — доверенность; иначе пустая строка",
    "kpp": "КПП ООО: 9 символов — 4 цифры, 2 цифры или заглавные латинские буквы, 3 цифры",
    "ogrn": "ОГРН ООО, 13 цифр",
    "okpo": "ОКПО ООО, 8 цифр",
    "entrepreneur_name": "ФИО индивидуального предпринимателя без префикса «ИП»",
    "representation_clause": "Явно указанная формулировка о представителе ИП",
    "ogrnip": "ОГРНИП, 15 цифр",
}


def schema_for_keys(keys):
    keys = sorted(keys)
    return {
        "type": "object",
        "properties": {key: {"type": "string", "description": FIELD_DESCRIPTIONS[key]} for key in keys},
        "required": keys,
        "additionalProperties": False,
    }


def extraction_schema(kind):
    return schema_for_keys(extraction_keys(kind))


def universal_extraction_schema():
    return schema_for_keys(universal_extraction_keys())


def normalized_gender(value):
    text = value.strip().casefold()
    if text in ("m", "м", "муж", "мужской", "male"):
        return "мужской"
    if text in ("f", "ж", "жен", "женский", "female"):
        return "женский"
    return value.strip()


def authority_phrase(value, number, gender, signer):
    """Turn a bare basis into the full clause the contract expects."""
    text = value.strip()
    if not text:
        return ""
    lowered = text.casefold().replace("ё", "е")
    gender = normalized_gender(gender).casefold()
    male = gender == "мужской"
    if gender not in {"мужской", "женский"}:
        male = charter_clause(signer) == CHARTER_MALE
    if "устав" in lowered:
        return CHARTER_MALE if male else CHARTER_FEMALE
    if "доверен" in lowered:
        match = re.search(r"№\s*([^\s,;]+)", text)
        number = match.group(1) if match else number.strip()
        if not number:
            return ""
        return f"{'действующего' if male else 'действующей'} на основании доверенности № {number}"
    return text


def detect_kind(fields):
    """Choose the contract kind from the model's type, INN, or name."""
    value = fields.get("contractor_type", "").strip().casefold()
    if value in ("1", "ооо", "ooo", "общество с ограниченной ответственностью"):
        return "ooo"
    if value in ("2", "ип", "ip", "индивидуальный предприниматель"):
        return "ip"
    inn = fields.get("inn", "").strip()
    if re.fullmatch(r"[0-9]{10}", inn):
        return "ooo"
    if re.fullmatch(r"[0-9]{12}", inn):
        return "ip"
    name = " ".join(fields.get(key, "") for key in
                    ("full_name", "partner_name", "entrepreneur_name")).casefold()
    if "ооо" in name or "общество с ограниченной ответственностью" in name:
        return "ooo"
    if "ип" in name or "индивидуальный предприниматель" in name:
        return "ip"
    return ""


def normalize_contract_fields(kind, fields):
    """Normalize gender and compose the fields derived from the extracted ones."""
    fields["contractor_gender"] = normalized_gender(fields.get("contractor_gender", ""))
    if kind == "ooo":
        if not fields.get("representative_genitive", "").strip():
            position = fields.get("signer_position_genitive", "").strip()
            name = fields.get("signer_genitive", "").strip()
            if position or name:
                fields["representative_genitive"] = " ".join(part for part in (position, name) if part)
        if fields.get("authority_clause"):
            fields["authority_clause"] = authority_phrase(
                fields["authority_clause"], fields.get("attorney_number", ""),
                fields.get("contractor_gender", ""), fields.get("signer", ""))
    return fields
