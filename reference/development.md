# Development

The independent Docker service exposes `POST /extract` and `POST /render`. The form and PHP
client live in the separate Terra repository under `service/contract/`. When changing the API,
check both callers and preserve the JSON schema and the editable review step in Terra.

| File | Responsibility |
| --- | --- |
| [server.py](../server.py) | HTTP routing, authentication, and request limits. Authenticate before reading request bodies. |
| [documents.py](../documents.py) | Validate uploaded documents, extract source text, and render DOCX. Preserve both [templates](../templates/). |
| [fields.py](../fields.py) | Validate contract fields and adapt Alice AI LLM Flash extraction responses. Preserve field validation. |
| [cloud.py](../cloud.py) | Send Yandex Vision OCR and Alice AI LLM Flash requests. |
| [registry.py](../registry.py) | Look up ООО and ИП fields in DaData after extraction, within the same deadline. |
| [audit.py](../audit.py) | Persist the daily quota and request journal. |
| [result_cache.py](../result_cache.py) | Bound and persist the independent model and DaData caches. |

Development is local by default. Follow [the README's setup instructions](../README.md#локальный-запуск)
from WSL, then run
`python -B -m unittest -v` from the project directory. Mock cloud calls in tests and use only
synthetic documents. Never commit `.env`, service tokens, API keys, or real documents. Use
[.env.example](../.env.example) to document configuration.

Inspect the current Git branch and worktree before editing. Commit only when the user asks.
Push only with authorization.
