# Development

The independent Docker service exposes `POST /extract` and `POST /render`. The form and PHP
client live in the separate Terra repository under `service/contract/`. `/extract` accepts
`{source}`, asks the model for `contractor_type`, and returns the detected `kind`; `/render` still
requires that `kind`. When changing the API, check both callers and preserve the JSON schema and the
editable review step in Terra.

Only [server.py](../server.py) sits at the project root. It starts the package and every other
Python module lives under `app/`.

| File | Responsibility |
| --- | --- |
| [server.py](../server.py) | Executable entry point; delegates startup to `app.main`. |
| [app/main.py](../app/main.py) | Read settings, open state stores, wire the service, run the server. |
| [app/http.py](../app/http.py) | HTTP transport, authentication, request limits, routing, and error mapping. Authenticate before reading request bodies. |
| [app/service.py](../app/service.py) | Extraction, rendering, and sandbox workflows; model quota and cache coordination. |
| [app/extraction.py](../app/extraction.py) | Alice AI LLM Flash adapter, extraction retry, and acceptance of second-pass suggestions. |
| [app/fields.py](../app/fields.py) | Field sets, validation, normalization, JSON schemas, and contractor type detection. Preserve field validation. |
| [app/prompts.py](../app/prompts.py) | Load prompt text from [app/prompts/](../app/prompts/) and compose the second-pass prompt. |
| [app/documents.py](../app/documents.py) | Validate uploaded documents, extract source text, and render DOCX from [app/templates/](../app/templates/). |
| [app/cloud.py](../app/cloud.py) | Send Yandex Vision OCR and Alice AI LLM Flash requests. |
| [app/registry.py](../app/registry.py) | Look up ООО and ИП fields in DaData after extraction, within the same deadline. |
| [app/audit.py](../app/audit.py) | Persist the daily quota and request journal. |
| [app/cache.py](../app/cache.py) | Bound and persist the independent model and DaData caches. |
| [app/comparison.py](../app/comparison.py) | Sign and verify the document/registry comparison token. |
| [app/auth.py](../app/auth.py) | Read the authenticated Terra user from request headers. |
| [app/config.py](../app/config.py) | Package paths and process-wide settings such as the service token. |
| [app/static/](../app/static/) | The local sandbox page served by `app/http.py`. |

`app/fields.py` requests `contractor_type`; the model returns it and the service selects the ООО or
ИП contract. `representative_genitive` is composed from `signer_position_genitive` and
`signer_genitive`, so the model is not asked for it. The signer fields are contract fields and are
shown in the Terra review form.

## Prompts

Prompt text lives in [app/prompts/](../app/prompts/). `extract_contract.md` is the universal
first-pass prompt; the model determines the contractor type. `derive_contract_fields.md` is the
second-pass prompt, where `{party}` is replaced with `ООО` or `ИП` and `derive_contract_fields_ooo.md`
is appended for ООО. The second pass may inflect the known signer and position into
`signer_genitive` and `signer_position_genitive`; `app/extraction.py` accepts such values only when
every word matches the source name in order, so a nominative echo or a different person is rejected.
`extract_contract_retry.md` is appended when the first extraction response has the wrong format. Keep
the prompt text in the files; do not duplicate it in Python. Bump `EXTRACTION_VERSION` or
`DERIVATION_VERSION` in `app/fields.py` when a prompt change must invalidate cached results.

The cache and audit modules keep their maintenance commands. Run them from the container with their
module path:

```sh
docker compose exec contract python -B -m app.cache model prune
docker compose exec -T contract python -B -m app.audit prune
```

Development is local by default. Follow [the README's setup instructions](../README.md#локальный-запуск)
from WSL, then run
`python -B -m unittest discover -s tests -v` from the project directory. Mock cloud calls in tests and use only
synthetic documents. Never commit `.env`, service tokens, API keys, or real documents. Use
[.env.example](../.env.example) to document configuration.

Inspect the current Git branch and worktree before editing. Commit only when the user asks.
Push only with authorization.
