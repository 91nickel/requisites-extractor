# Remaining work

Status of the universal extraction and project refactor. Items are ordered by priority. Items 2 and 3
of the previous plan are complete; the remaining work keeps the original numbering.

## 1. Re-enable the tests

The four test modules are commented out in [tests/](../tests/) and live outside the project root.
Their imports point at `app.*`, but they still assume the old wiring (`server.Handler.adapter`,
`server.Handler.registry`, `server.TOKEN`, `server.SANDBOX_PAGE`). Adapt them to the new package:

- replace handler attribute patches with a `ContractService` instance on `app.http.Handler`;
- use `app.comparison` for `verify_comparison`;
- keep the universal `/extract` contract (no required `kind` in the request, `contractor_type` in
  the model response) and the version bumps `EXTRACTION_VERSION = 8`, `DERIVATION_VERSION = 7`;
- update `patch("registry.subprocess.run")` and similar module paths to `app.registry`;
- run `python -B -m unittest discover -s tests -v`.

Do this last in the current pass, as requested. Do not commit real documents from `test/`.

## 2. Check the Terra form in a browser

`terra-led.ru/service/contract/index.php` passes `php -l`, but the UI has not been run. Check the
detected type, the hidden `kind`, the 27 review fields, conflict resolution, and the DOCX download.

## 3. Final template review

Review both DOCX files after the Word edits:

- `app/templates/ooo.docx`: preamble uses `signer_position_genitive` + `signer_genitive`, ОКПО line,
  signature with position and name;
- `app/templates/ip.docx`: signature uses `signer`, no position/authority, correct tax wording;
- no leftover placeholders and no `~$` Word lock files.

## 4. Cleanup and commit

- Decide whether to keep `app/prompts/new_prompt.txt` (the original draft is excluded from the
  Docker image but is currently untracked).
- Update `reference/agent-observations.md` if prior attempts need recording (Codex only).
- Prepare a commit without `.env`, `test/`, or lock files.

## 5. Production rollout

Apply changes through Git and only at the user's explicit request. Follow
[Production](production.md): shared token, loopback-only port, journal retention, and removal of the
legacy nginx `/api/service/contract/` route by an administrator.

## Open decisions

- Whether to restore manual field entry. It was removed because the type is now detected; it would
  need an explicit type choice.
- Whether the ИП contract needs gender-aware wording or a genitive name beyond the signature line.
- Whether `contractor_gender` should stay a review field or be derived-only. In the real-model check
  the model left it empty for two of three cards even when the gender was determinable; consider a
  deterministic fallback from the patronymic or a clearer prompt rule.

## Recently completed

- **DaData mapping (previous item 2).** `app/registry.py` now maps `okpo` and `signer_position` for
  ООО. The position is set only for an accepted general director and normalized to «Генеральный
  директор». `app/service.py` does not attribute that position to another signer, such as an
  attorney. `REGISTRY_CACHE_VERSION` is now 2, and `tests/test_registry.py` expectations are updated
  (tests still disabled).
- **Real-model prompt check (previous item 3).** Three synthetic cards (ООО under the charter, ООО
  by attorney, ИП) went through `/extract` against the real Yandex model. The model returned
  `ООО`/`ИП`, correct ОКПО/ОГРН/ОГРНИП and bank formats, genitive signer and position forms, a full
  authority clause with `attorney_number`, and `tax_clause` only where explicitly stated. The second
  pass timed out or returned no accepted suggestions for two cards, but the first pass already
  contained the required fields.
- Universal extraction: the model decides ООО/ИП, `/extract` returns `kind`, `/render` still takes it.
- Human-readable `contractor_type` and `contractor_gender` values with legacy normalization.
- Second-pass prompt adapted to `signer_genitive` / `signer_position_genitive`; the service composes
  `representative_genitive`.
- Package refactor: only [server.py](../server.py) remains at the root; modules, prompts, templates,
  and the sandbox page live under [app/](../app/).
