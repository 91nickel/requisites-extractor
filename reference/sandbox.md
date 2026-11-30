# Sandbox

The sandbox is a local-only page for trying extraction prompts through the running service. The
browser talks to the service, the service extracts the document text and sends the prompt to Alice
AI LLM Flash, and the raw model response comes back to the page.

It is disabled unless `SANDBOX_MODE=1` and must never be enabled in production.

## Run locally

Use the local Compose files plus [compose.sandbox.yaml](../compose.sandbox.yaml). The override
publishes the service on `127.0.0.1:8765`, enables the sandbox routes, and mounts
[app/static/index.html](../app/static/index.html) read-only.

```sh
docker compose -f compose.yaml -f compose.local.yaml -f compose.sandbox.yaml up -d --build
docker compose -f compose.yaml -f compose.local.yaml -f compose.sandbox.yaml ps
```

Open <http://127.0.0.1:8765/sandbox>. No token is needed: the sandbox routes are accepted only
when the request `Host` is `127.0.0.1`, `localhost`, or `[::1]`.

## Behavior

- `GET /sandbox` serves the page. `POST /sandbox` is accepted only through a loopback host name and
  does not require the service token. Requests that reach the service by its Compose name keep the
  normal token rule.
- The host check is a local guard, not authentication. Do not publish port 8765 beyond loopback or
  enable `SANDBOX_MODE` on a shared host.
- The uploaded file is validated and converted to text by `app/documents.py`, including OCR for images
  and PDF pages without a text layer.
- `POST /sandbox/extract` only converts the source to text. The page's **Показать запрос** button
  uses it to show the exact model request before sending: the system prompt, the document text, the
  schema, and the limits.
- **Отправить в модель** posts the extracted text to `POST /sandbox`, so the model receives exactly
  the previewed document text. Editing the prompt, schema, or token limit updates the preview
  without a new extraction; changing the file or source text requires extracting again.
- The default prompt is `app/prompts/extract_contract.md`. The universal `contract_fields` schema is
  sent unless it is disabled in the page; it contains both ООО and ИП fields, and the model returns
  `contractor_type`.
- No field validation, DaData lookup, second pass, cache, quota, comparison token, or DOCX
  rendering is involved. Audit events are still written to the state volume.
- The model request uses `max_tokens` and `temperature: 0`; adjust the token limit in the page.

Use synthetic documents only. The page is a development tool and the audit journal can contain the
uploaded source and the model response.
