"""Model prompts loaded from the prompts directory at startup."""

from .config import PROMPT_DIR


def load_prompt(name):
    return (PROMPT_DIR / name).read_text(encoding="utf-8").strip()


EXTRACT_PROMPT = load_prompt("extract_contract.md")
EXTRACT_RETRY_PROMPT = load_prompt("extract_contract_retry.md")
DERIVE_PROMPT = load_prompt("derive_contract_fields.md")
DERIVE_OOO_PROMPT = load_prompt("derive_contract_fields_ooo.md")


def extraction_prompt():
    return EXTRACT_PROMPT


def extraction_retry_prompt():
    return EXTRACT_RETRY_PROMPT


def derivation_prompt(kind):
    prompt = DERIVE_PROMPT.replace("{party}", "ООО" if kind == "ooo" else "ИП")
    return f"{prompt} {DERIVE_OOO_PROMPT}" if kind == "ooo" else prompt
