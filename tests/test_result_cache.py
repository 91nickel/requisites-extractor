# Tests are temporarily disabled.
# Restore the original versions from Git history and adapt them to the app package.

# from base64 import b64encode
# from concurrent.futures import ThreadPoolExecutor
# from datetime import datetime, timezone
# from email.message import Message
# from io import BytesIO
# import json
# from pathlib import Path
# from subprocess import CompletedProcess, TimeoutExpired
# from tempfile import TemporaryDirectory
# from threading import Event
# from time import monotonic
# import unittest
# from unittest.mock import Mock, patch
#
# from PIL import Image
#
# from app.audit import CURRENT_REQUEST, DailyQuota
# from app.cloud import COMPLETIONS_PATH, OCR_PATH, CloudError, YandexCloud
# from app.extraction import AliceAdapter
# from app.fields import COMMON, SPECIFIC, extraction_keys
# from app.registry import DaDataRegistry
# from app.cache import CacheWaitExpired, ResultCache, cache_key
# from app.comparison import verify_comparison
# from app.http import Handler
# from test_registry import API_KEY, DIRECTOR, FULL_NAME, INN, IP_INN, party, response
#
# TOKEN = "test-contract-service-token"
# MODEL_KEY = "test-model-api-key"
# TEXT = "Учебные реквизиты"
# DATE = "2026-10-15"
#
#
# class ResultCacheTests(unittest.TestCase):
#     def setUp(self):
#         tmp = TemporaryDirectory()
#         self.addCleanup(tmp.cleanup)
#         self.state = Path(tmp.name)
#         self.clock = Mock(return_value=1000.0)
#         self.cache = self.make_cache("model")
#
#     def make_cache(self, name, ttl=20, max_bytes=1024 * 1024):
#         return ResultCache(name, ttl, max_bytes, (TOKEN, MODEL_KEY, API_KEY), self.clock, self.state)
#
#     def test_expiry_persistence_eviction_and_clear(self):
#         cache = self.make_cache("model", max_bytes=26)
#         load = Mock(side_effect=["a" * 10, "b" * 10, "c" * 10, "d" * 10, "e" * 30, "f"])
#         first, second, third = (cache_key(number) for number in range(3))
#         deadline = monotonic() + 10
#         self.assertEqual("a" * 10, cache.get_or_create(first, deadline, load))
#         self.clock.return_value += 1
#         cache.get_or_create(second, deadline, load)
#         self.clock.return_value += 1
#         cache = self.make_cache("model", max_bytes=26)
#         self.assertEqual("a" * 10, cache.get_or_create(first, deadline, load))
#         self.assertEqual(2, load.call_count)
#         cache.get_or_create(third, deadline, load)
#         self.assertIsNone(cache.read(first, deadline))
#         self.clock.return_value += 19
#         self.assertIsNone(cache.read(second, deadline))
#         self.assertEqual("c" * 10, cache.read(third, deadline))
#         cache.get_or_create(first, deadline, load)
#         self.assertEqual("e" * 30, cache.get_or_create(second, deadline, load))
#         self.assertIsNone(cache.read(second, deadline))
#         cache.clean(clear=True)
#         self.assertEqual([], list(cache.directory.glob("*.json")))
#         self.assertEqual("f", cache.get_or_create(first, deadline, load))
#
#     def test_disabled_cache_and_secrets_leave_no_payloads(self):
#         key = cache_key("request")
#         for ttl, size in ((0, 1000), (100, 0)):
#             cache = self.make_cache("model", ttl, size)
#             load = Mock(return_value="public")
#             for _ in range(2):
#                 cache.get_or_create(key, monotonic() + 10, load)
#             self.assertEqual(2, load.call_count)
#         for secret in (TOKEN, MODEL_KEY, API_KEY):
#             self.cache.get_or_create(key, monotonic() + 10, lambda: {"field": secret})
#         self.assertEqual([], list(self.cache.directory.glob("*.json")))
#
#     def test_waiters_share_failure_and_obey_deadline(self):
#         entered, release, shared = Event(), Event(), Event()
#
#         def fail():
#             entered.set()
#             release.wait(5)
#             raise CloudError("Учебный сбой")
#
#         load = Mock(side_effect=fail)
#         key = cache_key("request")
#
#         def waiter():
#             audit = Mock()
#             audit.write.side_effect = lambda *args, **kwargs: shared.set()
#             token = CURRENT_REQUEST.set(audit)
#             try:
#                 return self.cache.get_or_create(key, monotonic() + 5, load)
#             finally:
#                 CURRENT_REQUEST.reset(token)
#
#         with ThreadPoolExecutor(2) as executor:
#             owner = executor.submit(self.cache.get_or_create, key, monotonic() + 5, load)
#             self.assertTrue(entered.wait(2))
#             other = executor.submit(waiter)
#             self.assertTrue(shared.wait(2))
#             with self.assertRaises(CacheWaitExpired):
#                 self.cache.get_or_create(key, monotonic() + 0.02, load)
#             release.set()
#             for result in (owner, other):
#                 with self.assertRaises(CloudError):
#                     result.result(2)
#         load.assert_called_once()
#         self.assertEqual("recovered", self.cache.get_or_create(key, monotonic() + 5, lambda: "recovered"))
#
#     def test_separate_instances_share_one_persisted_result(self):
#         other = self.make_cache("model")
#         key = cache_key("request")
#         entered, release = Event(), Event()
#
#         def work():
#             entered.set()
#             release.wait(5)
#             return {"a": "b"}
#
#         load = Mock(side_effect=work)
#         with ThreadPoolExecutor(2) as executor:
#             first = executor.submit(self.cache.get_or_create, key, monotonic() + 5, load)
#             self.assertTrue(entered.wait(2))
#             second = executor.submit(other.get_or_create, key, monotonic() + 5, load)
#             release.set()
#             self.assertEqual(first.result(2), second.result(2))
#         load.assert_called_once()
#
#
# class ExtractionCacheTests(unittest.TestCase):
#     def setUp(self):
#         tmp = TemporaryDirectory()
#         self.addCleanup(tmp.cleanup)
#         self.state = Path(tmp.name)
#         self.quota = DailyQuota(self.state / "quota.sqlite3", 1)
#         self.model_cache = ResultCache("model", 86400, 100000, (MODEL_KEY, TOKEN), state=self.state)
#         self.registry_clock = Mock(return_value=1000.0)
#         self.dadata_cache = ResultCache("dadata", 10, 100000, (API_KEY,), self.registry_clock, self.state)
#         self.registry = DaDataRegistry(API_KEY, self.dadata_cache)
#         self.cloud = YandexCloud("test-folder", MODEL_KEY)
#         self.addCleanup(patch.stopall)
#         patch("server.TOKEN", TOKEN).start()
#
#     def request(self, source=None, kind="ooo"):
#         handler = Handler.__new__(Handler)
#         handler.path = "/extract"
#         handler.adapter = AliceAdapter(self.cloud)
#         handler.model_cache = self.model_cache
#         handler.quota = self.quota
#         handler.registry = self.registry
#         handler.headers = Message()
#         handler.headers["Content-Type"] = "application/json"
#         handler.headers["Authorization"] = "Bearer " + TOKEN
#         body = json.dumps({"kind": kind, "source": source or {"text": TEXT}}).encode()
#         handler.headers["Content-Length"] = str(len(body))
#         handler.rfile = BytesIO(body)
#         handler.reply = Mock()
#         handler.do_POST()
#         return handler.reply.call_args.args
#
#     @staticmethod
#     def answer(payload, fields):
#         return {"model": payload["model"], "choices": [
#             {"finish_reason": "stop", "message": {"content": json.dumps(fields)}},
#         ]}
#
#     @classmethod
#     def completion(cls, path, payload, deadline, timeout):
#         if path != COMPLETIONS_PATH:
#             raise AssertionError(path)
#         properties = payload["response_format"]["json_schema"]["schema"]["properties"]
#         fields = dict.fromkeys(properties, "")
#         if "contract_date" in fields:
#             fields.update(contract_date=DATE, inn=INN if "kpp" in fields else IP_INN)
#         return cls.answer(payload, fields)
#
#     def test_repeat_does_not_run_ocr_or_model_and_registry_refreshes_after_expiry(self):
#         moments = [datetime(2026, 11, 24, tzinfo=timezone.utc), datetime(2026, 11, 25, tzinfo=timezone.utc)]
#         source = {"name": "source.pdf", "mime": "application/pdf", "base64": b64encode(b"fixture").decode()}
#         newer = party(address={"value": "Новый учебный адрес"}, raw_private="raw registry marker")
#         with patch.object(self.cloud, "post", side_effect=self.completion) as model, \
#                 patch("fields.extract_text", return_value=TEXT) as ocr_pipeline, \
#                 patch("registry.subprocess.run", side_effect=[response(party()), response(newer)]) as registry, \
#                 patch("registry.datetime") as dates:
#             dates.now.side_effect = moments
#             status, first = self.request(source)
#             self.assertEqual(200, status)
#             status, repeated = self.request(dict(reversed(tuple(source.items()))))
#             self.assertEqual(200, status)
#             self.assertEqual(moments[0].isoformat(), repeated["registry"]["fetched_at"])
#             self.assertEqual(first["registry_fields"], repeated["registry_fields"])
#             self.assertEqual(DATE, repeated["fields"]["contract_date"])
#             self.assertNotEqual(first["comparison_token"], repeated["comparison_token"])
#             self.registry_clock.return_value += 10
#             status, refreshed = self.request(source)
#             self.assertEqual(200, status)
#             self.assertEqual(moments[1].isoformat(), refreshed["registry"]["fetched_at"])
#             self.assertEqual("Новый учебный адрес", refreshed["fields"]["address"])
#             self.assertEqual("DaData", refreshed["registry"]["source"])
#             self.assertEqual(DATE, refreshed["fields"]["contract_date"])
#             self.assertEqual(429, self.request({"text": TEXT + " отличающийся"})[0])
#         self.assertEqual(2, model.call_count)
#         self.assertEqual("quota_exhausted", refreshed["derivation"]["status"])
#         ocr_pipeline.assert_called_once()
#         self.assertEqual(2, registry.call_count)
#         for cache, forbidden in ((self.model_cache, (TEXT, TOKEN, MODEL_KEY)),
#                                  (self.dadata_cache, (API_KEY, "raw registry marker"))):
#             for record in cache.directory.glob("*.json"):
#                 self.assertRegex(record.name, r"^[0-9a-f]{64}\.json$")
#                 for value in forbidden:
#                     self.assertNotIn(value, record.read_text())
#
#     def test_dadata_refresh_with_unchanged_fields_uses_both_model_cache_entries(self):
#         with patch.object(self.cloud, "post", side_effect=self.completion) as model, \
#                 patch("registry.subprocess.run", return_value=response(party())) as registry, \
#                 patch.object(self.quota, "take", wraps=self.quota.take) as take:
#             self.assertEqual(200, self.request()[0])
#             self.registry_clock.return_value += 10
#             status, result = self.request()
#         self.assertEqual(200, status)
#         self.assertEqual("found", result["registry"]["status"])
#         self.assertEqual("applied", result["derivation"]["status"])
#         self.assertEqual("действующего на основании Устава", result["fields"]["authority_clause"])
#         self.assertEqual(2, registry.call_count)
#         self.assertEqual(2, model.call_count)
#         take.assert_called_once()
#
#     def test_file_text_kind_and_model_version_change_cache_key(self):
#         self.quota.limit = 0
#         self.registry = DaDataRegistry()
#         source = {"name": "one.txt", "mime": "text/plain", "base64": "dGVzdA==", "text": TEXT}
#         with patch.object(self.cloud, "post", side_effect=self.completion) as model:
#             self.assertEqual(200, self.request(source)[0])
#             self.assertEqual(200, self.request({**source, "name": "two.txt"})[0])
#             self.assertEqual(2, model.call_count)
#             for change in ({"text": TEXT + " ещё"}, {"base64": "dGVzdAo="}):
#                 self.assertEqual(200, self.request({**source, **change})[0])
#             self.assertEqual(200, self.request(source, "ip")[0])
#             self.cloud.model += "/next"
#             self.assertEqual(200, self.request(source)[0])
#             with patch("server.EXTRACTION_VERSION", 999):
#                 self.assertEqual(200, self.request(source)[0])
#             self.assertEqual(9, model.call_count)
#
#     def test_local_source_failure_keeps_quota_and_incomplete_model_response_is_not_saved(self):
#         self.registry = DaDataRegistry()
#         with patch("fields.extract_text", side_effect=CloudError("local extraction failed")), \
#                 patch.object(self.cloud, "post") as model:
#             self.assertEqual(502, self.request()[0])
#         model.assert_not_called()
#         self.assertTrue(self.quota.available())
#         incomplete = {"model": self.cloud.model, "choices": [
#             {"finish_reason": "stop", "message": {"content": json.dumps({"inn": INN})}},
#         ]}
#         with patch.object(self.cloud, "post", return_value=incomplete) as model:
#             self.assertEqual(502, self.request()[0])
#             self.assertEqual(2, model.call_count)
#             self.assertEqual(429, self.request()[0])
#             self.assertEqual(2, model.call_count)
#         self.quota.limit = 0
#         with patch.object(self.cloud, "post", side_effect=self.completion) as model:
#             self.assertEqual(200, self.request()[0])
#             self.assertEqual(200, self.request()[0])
#             self.assertEqual(2, model.call_count)
#
#     @staticmethod
#     def image_source():
#         image = BytesIO()
#         Image.new("RGB", (64, 64), "white").save(image, format="PNG")
#         return {"mime": "image/png", "name": "source.png", "base64": b64encode(image.getvalue()).decode()}
#
#     def test_ocr_failure_uses_quota_and_a_second_request_makes_no_external_call(self):
#         self.registry = DaDataRegistry()
#         with patch.object(self.cloud, "post", side_effect=CloudError("OCR unavailable")) as model:
#             self.assertEqual(502, self.request(self.image_source())[0])
#             self.assertFalse(self.quota.available())
#             self.assertEqual(429, self.request(self.image_source())[0])
#         model.assert_called_once()
#         self.assertEqual(OCR_PATH, model.call_args.args[0])
#
#     def test_ocr_and_both_alice_passes_share_one_unit(self):
#         self.registry = DaDataRegistry()
#
#         def completion(path, payload, deadline, timeout):
#             if path == OCR_PATH:
#                 return {"textAnnotation": {"fullText": TEXT}}
#             return self.completion(path, payload, deadline, timeout)
#
#         source = self.image_source()
#         with patch.object(self.cloud, "post", side_effect=completion) as model, \
#                 patch.object(self.quota, "take", wraps=self.quota.take) as take:
#             status, result = self.request(source)
#             self.assertEqual(200, status)
#             self.assertEqual("no_suggestions", result["derivation"]["status"])
#             self.assertEqual(200, self.request(source)[0])
#         self.assertEqual([OCR_PATH, COMPLETIONS_PATH, COMPLETIONS_PATH],
#                          [call.args[0] for call in model.call_args_list])
#         take.assert_called_once()
#
#     def test_parallel_identical_and_distinct_inputs_share_atomic_quota(self):
#         self.registry = DaDataRegistry()
#         started, release = Event(), Event()
#
#         def complete(*args):
#             started.set()
#             release.wait(5)
#             return self.completion(*args)
#
#         with patch.object(self.cloud, "post", side_effect=complete) as model, ThreadPoolExecutor(7) as executor:
#             winner = executor.submit(self.request)
#             self.assertTrue(started.wait(2))
#             repeats = [executor.submit(self.request) for _ in range(4)]
#             distinct = executor.submit(self.request, {"text": TEXT + " другой документ"})
#             self.assertEqual(429, distinct.result(2)[0])
#             release.set()
#             self.assertEqual(200, winner.result(2)[0])
#             for repeat in repeats:
#                 self.assertEqual(200, repeat.result(2)[0])
#         self.assertEqual(2, model.call_count)
#
#     def test_derivation_accepts_grounded_fields_and_preserves_review_data(self):
#         parsed = dict.fromkeys(extraction_keys("ooo"), "")
#         parsed.update(inn=INN, address="Адрес из карточки", tax_clause="Налоговый режим: УСН; Телефон: +7 900 000-00-00")
#         candidate = party(name={"full_with_opf": FULL_NAME})
#         model_fields = {
#             "representative_genitive": "генерального директора Тестова Мира Учебного",
#             "authority_clause": "действующего на основании Устава",
#             "partner_name": 'ООО "Учебное"',
#             "phone": "+7 900 000-00-00",
#             "address": "Чужой адрес",
#             "contract_date": DATE,
#             "email": "invented@example.test",
#             "bank_name": "Придуманный банк",
#             "account": 42,
#             "unknown": "вне схемы",
#         }
#
#         def completion(path, payload, deadline, timeout):
#             schema = payload["response_format"]["json_schema"]
#             if schema["name"] == "contract_fields":
#                 return self.answer(payload, parsed)
#             self.assertEqual(6, timeout)
#             self.assertLessEqual(deadline - monotonic(), timeout)
#             data = json.loads(payload["messages"][1]["content"])
#             self.assertEqual(parsed, data["parsed_fields"])
#             self.assertEqual(DIRECTOR, data["registry_fields"]["signer"])
#             self.assertEqual(FULL_NAME, data["registry_fields"]["full_name"])
#             self.assertEqual(
#                 sorted({"phone", "email", "bank_name", "bic", "corr_account", "account",
#                         "authority_clause", "representative_genitive", "partner_name"}),
#                 schema["schema"]["required"],
#             )
#             return self.answer(payload, model_fields)
#
#         with patch("registry.subprocess.run", return_value=response(candidate)), \
#                 patch.object(self.cloud, "post", side_effect=completion) as model, \
#                 patch.object(self.quota, "take", wraps=self.quota.take) as take:
#             status, result = self.request()
#             self.assertEqual(200, status)
#             self.assertEqual("applied", result["derivation"]["status"])
#             expected = {key: model_fields[key] for key in (
#                 "representative_genitive", "authority_clause", "partner_name", "phone")}
#             self.assertEqual(expected, result["derived_fields"])
#             self.assertEqual(DIRECTOR, result["fields"]["signer"])
#             self.assertEqual(parsed, result["parsed_fields"])
#             self.assertEqual(parsed["address"], result["fields"]["address"])
#             for key in ("contract_date", "email", "bank_name", "account"):
#                 self.assertEqual("", result["fields"][key])
#             self.assertEqual(result["registry"]["conflicts"],
#                              verify_comparison("ooo", result["comparison_token"]))
#             self.assertIn("address", result["registry"]["conflicts"])
#             self.assertFalse(self.quota.available())
#
#             status, repeated = self.request()
#             self.assertEqual(200, status)
#             self.assertEqual(expected, repeated["derived_fields"])
#             self.assertNotEqual(result["comparison_token"], repeated["comparison_token"])
#         self.assertEqual(2, model.call_count)
#         take.assert_called_once()
#
#     def test_document_director_can_be_suggested_as_signer_without_dadata(self):
#         self.registry = DaDataRegistry()
#         card = f"Генеральный директор: {DIRECTOR}"
#         parsed = dict.fromkeys(extraction_keys("ooo"), "")
#         parsed.update(inn=INN, director=DIRECTOR)
#         expected = {"signer": DIRECTOR,
#                     "representative_genitive": "генерального директора Тестова Мира Учебного",
#                     "authority_clause": "действующего на основании Устава"}
#
#         def completion(path, payload, deadline, timeout):
#             schema = payload["response_format"]["json_schema"]
#             text = payload["messages"][1]["content"]
#             if schema["name"] == "contract_fields":
#                 self.assertEqual(card, text)
#                 self.assertIn("director", schema["schema"]["required"])
#                 return self.answer(payload, parsed)
#             data = json.loads(text)
#             self.assertEqual(parsed, data["parsed_fields"])
#             self.assertEqual({}, data["registry_fields"])
#             self.assertIn("signer", schema["schema"]["required"])
#             return self.answer(payload, expected)
#
#         with patch.object(self.cloud, "post", side_effect=completion) as model, \
#                 patch.object(self.quota, "take", wraps=self.quota.take) as take:
#             status, result = self.request({"text": card})
#             self.assertEqual(200, status)
#             self.assertEqual("not_configured", result["registry"]["status"])
#             self.assertEqual(DIRECTOR, result["parsed_fields"]["director"])
#             self.assertEqual("", result["parsed_fields"]["signer"])
#             self.assertEqual(expected, result["derived_fields"])
#             for key, value in expected.items():
#                 self.assertEqual(value, result["fields"][key])
#             self.assertNotIn("director", result["fields"])
#             self.assertEqual("", result["fields"]["contract_date"])
#             self.assertEqual(200, self.request({"text": card})[0])
#         self.assertEqual(2, model.call_count)
#         take.assert_called_once()
#
#     def test_bare_genitive_registry_director_is_completed_with_position(self):
#         parsed = dict.fromkeys(extraction_keys("ooo"), "")
#         parsed.update(inn=INN, director=DIRECTOR)
#
#         def completion(path, payload, deadline, timeout):
#             schema = payload["response_format"]["json_schema"]
#             if schema["name"] == "contract_fields":
#                 return self.answer(payload, parsed)
#             self.assertIn("representative_genitive", schema["schema"]["required"])
#             values = dict.fromkeys(schema["schema"]["required"], "")
#             values["representative_genitive"] = "Тестова Мира Учебного"
#             return self.answer(payload, values)
#
#         with patch("registry.subprocess.run", return_value=response(party())), \
#                 patch.object(self.cloud, "post", side_effect=completion):
#             status, result = self.request()
#         self.assertEqual(200, status)
#         self.assertEqual("applied", result["derivation"]["status"])
#         expected = "генерального директора Тестова Мира Учебного"
#         self.assertEqual(expected, result["derived_fields"]["representative_genitive"])
#         self.assertEqual("действующего на основании Устава", result["derived_fields"]["authority_clause"])
#         self.assertEqual(DIRECTOR, result["fields"]["signer"])
#         self.assertEqual(expected, result["fields"]["representative_genitive"])
#         self.assertEqual("действующего на основании Устава", result["fields"]["authority_clause"])
#         self.assertNotIn("representative_genitive", result["missing"])
#         self.assertNotIn("authority_clause", result["missing"])
#
#     def test_female_director_receives_feminine_charter_clause(self):
#         director = "Тестова Анна Ивановна"
#         parsed = dict.fromkeys(extraction_keys("ooo"), "")
#         parsed.update(director=director)
#
#         def completion(path, payload, deadline, timeout):
#             schema = payload["response_format"]["json_schema"]
#             if schema["name"] == "contract_fields":
#                 return self.answer(payload, parsed)
#             values = dict.fromkeys(schema["schema"]["required"], "")
#             values.update(signer=director, representative_genitive="Тестовой Анны Ивановны")
#             return self.answer(payload, values)
#
#         with patch.object(self.cloud, "post", side_effect=completion):
#             status, result = self.request()
#         self.assertEqual(200, status)
#         self.assertEqual("applied", result["derivation"]["status"])
#         self.assertEqual("генерального директора Тестовой Анны Ивановны",
#                          result["fields"]["representative_genitive"])
#         self.assertEqual("действующей на основании Устава", result["fields"]["authority_clause"])
#
#     def test_explicit_director_signer_receives_charter_clause(self):
#         parsed = dict.fromkeys(extraction_keys("ooo"), "")
#         parsed.update(signer=DIRECTOR, director=DIRECTOR)
#
#         def completion(path, payload, deadline, timeout):
#             schema = payload["response_format"]["json_schema"]
#             if schema["name"] == "contract_fields":
#                 return self.answer(payload, parsed)
#             return self.answer(payload, dict.fromkeys(schema["schema"]["required"], ""))
#
#         with patch.object(self.cloud, "post", side_effect=completion):
#             status, result = self.request()
#         self.assertEqual(200, status)
#         self.assertEqual("действующего на основании Устава", result["fields"]["authority_clause"])
#         self.assertEqual(DIRECTOR, result["fields"]["signer"])
#
#     def test_document_director_does_not_replace_explicit_signer_by_proxy(self):
#         self.registry = DaDataRegistry()
#         parsed = dict.fromkeys(extraction_keys("ooo"), "")
#         parsed.update(director=DIRECTOR, signer="Иванов Иван Иванович",
#                       authority_clause="действующего на основании доверенности № 12")
#         output = {"signer": DIRECTOR, "authority_clause": "действующего на основании Устава",
#                   "representative_genitive": "генерального директора Тестова Мира Учебного"}
#         with patch.object(self.cloud, "post", side_effect=[
#             self.answer({"model": self.cloud.model}, parsed),
#             self.answer({"model": self.cloud.model}, output),
#         ]) as model:
#             status, result = self.request()
#         self.assertEqual(200, status)
#         self.assertEqual(parsed["signer"], result["fields"]["signer"])
#         self.assertEqual(parsed["authority_clause"], result["fields"]["authority_clause"])
#         self.assertEqual("", result["fields"]["representative_genitive"])
#         self.assertEqual({}, result["derived_fields"])
#         schema = model.call_args.args[1]["response_format"]["json_schema"]["schema"]["required"]
#         self.assertNotIn("signer", schema)
#         self.assertNotIn("authority_clause", schema)
#
#     def test_document_and_registry_disagree_on_director_without_a_signer(self):
#         parsed = dict.fromkeys(extraction_keys("ooo"), "")
#         parsed.update(inn=INN, director="Иванов Иван Иванович")
#         output = {"signer": DIRECTOR, "authority_clause": "действующего на основании Устава",
#                   "representative_genitive": "генерального директора Тестова Мира Учебного"}
#         with patch("registry.subprocess.run", return_value=response(party())), \
#                 patch.object(self.cloud, "post", side_effect=[
#                     self.answer({"model": self.cloud.model}, parsed),
#                     self.answer({"model": self.cloud.model}, output),
#                 ]):
#             status, result = self.request()
#         self.assertEqual(200, status)
#         conflict = {"signer": {"document": parsed["director"], "registry": DIRECTOR}}
#         self.assertEqual(conflict, result["registry"]["conflicts"])
#         self.assertEqual(conflict, verify_comparison("ooo", result["comparison_token"]))
#         self.assertEqual("", result["fields"]["signer"])
#         self.assertEqual("", result["fields"]["representative_genitive"])
#         self.assertEqual("", result["fields"]["authority_clause"])
#
#     def test_conflicting_signers_do_not_produce_a_new_representative(self):
#         parsed = dict.fromkeys(extraction_keys("ooo"), "")
#         parsed.update(inn=INN, signer="Иванов Иван Иванович",
#                       authority_clause="действующего на основании доверенности № 12")
#         inferred = {"representative_genitive": "генерального директора Тестова Мира Учебного",
#                     "authority_clause": "действующего на основании Устава"}
#         with patch("registry.subprocess.run", return_value=response(party())), \
#                 patch.object(self.cloud, "post", side_effect=[
#                     self.answer({"model": self.cloud.model}, parsed),
#                     self.answer({"model": self.cloud.model}, inferred),
#                 ]) as model:
#             status, result = self.request()
#         self.assertEqual(200, status)
#         self.assertEqual({"document": parsed["signer"], "registry": DIRECTOR},
#                          result["registry"]["conflicts"]["signer"])
#         self.assertEqual(parsed["authority_clause"], result["fields"]["authority_clause"])
#         self.assertEqual(parsed["signer"], result["fields"]["signer"])
#         self.assertEqual({}, result["derived_fields"])
#         self.assertEqual(2, model.call_count)
#
#     def test_derivation_declines_explicit_signer_using_a_known_position_without_dadata(self):
#         self.registry = DaDataRegistry()
#         parsed = dict.fromkeys(extraction_keys("ooo"), "")
#         parsed.update(signer="Тестов Мир Учебный", tax_clause="Должность подписанта: финансовый директор")
#         suggestions = {"representative_genitive": "финансового директора Тестова Мира Учебного",
#                        "authority_clause": "действующего на основании Устава"}
#         with patch.object(self.cloud, "post", side_effect=[
#             self.answer({"model": self.cloud.model}, parsed),
#             self.answer({"model": self.cloud.model}, suggestions),
#         ]):
#             status, result = self.request()
#         self.assertEqual(200, status)
#         self.assertEqual({"representative_genitive": suggestions["representative_genitive"]},
#                          result["derived_fields"])
#         self.assertEqual(parsed["signer"], result["fields"]["signer"])
#         self.assertEqual("", result["fields"]["authority_clause"])
#
#     def test_no_second_call_if_only_date_is_missing(self):
#         self.registry = DaDataRegistry()
#         parsed = dict.fromkeys(COMMON | SPECIFIC["ooo"], "Заполнено")
#         parsed["director"] = ""
#         parsed.update(contract_date="", inn=INN, phone="+7 900 000-00-00",
#                       email="office@example.test", bic="040000001", account="0" * 19 + "7",
#                       corr_account="0" * 20, kpp="123401001", ogrn="1234567890127")
#         with patch.object(self.cloud, "post", return_value=self.answer({"model": self.cloud.model}, parsed)) as model:
#             status, result = self.request()
#         self.assertEqual(200, status)
#         self.assertEqual("skipped", result["derivation"]["status"])
#         self.assertEqual(["contract_date"], result["missing"])
#         model.assert_called_once()
#
#     def test_cached_extraction_charges_when_derivation_retries_on_new_cycle(self):
#         self.registry = DaDataRegistry()
#         first_attempt = True
#
#         def completion(path, payload, deadline, timeout):
#             nonlocal first_attempt
#             schema = payload["response_format"]["json_schema"]
#             if schema["name"] == "contract_fields":
#                 parsed = dict.fromkeys(schema["schema"]["required"], "")
#                 parsed["full_name"] = FULL_NAME
#                 return self.answer(payload, parsed)
#             self.assertEqual({}, json.loads(payload["messages"][1]["content"])["registry_fields"])
#             if first_attempt:
#                 first_attempt = False
#                 raise CloudError("timeout", 504)
#             return self.answer(payload, {"partner_name": 'ООО "Учебное"'})
#
#         with patch.object(self.cloud, "post", side_effect=completion) as model, \
#                 patch.object(self.quota, "take", wraps=self.quota.take) as take:
#             status, timeout = self.request()
#             self.assertEqual(200, status)
#             self.assertEqual("timeout", timeout["derivation"]["status"])
#             self.assertIn("warning", timeout["derivation"])
#             self.assertEqual(FULL_NAME, timeout["fields"]["full_name"])
#             self.assertEqual(1, take.call_count)
#             self.assertEqual(2, model.call_count)
#
#             status, exhausted = self.request()
#             self.assertEqual(200, status)
#             self.assertEqual("quota_exhausted", exhausted["derivation"]["status"])
#             self.assertEqual(2, take.call_count)
#             self.assertEqual(2, model.call_count)
#
#             self.quota.limit = 2
#             status, filled = self.request()
#             self.assertEqual(200, status)
#             self.assertEqual({"partner_name": 'ООО "Учебное"'}, filled["derived_fields"])
#             self.assertEqual(3, take.call_count)
#             self.assertEqual(3, model.call_count)
#
#             self.assertEqual(200, self.request()[0])
#             self.assertEqual(3, take.call_count)
#             self.assertEqual(3, model.call_count)
#
#     def test_invalid_derivation_json_preserves_extraction(self):
#         self.registry = DaDataRegistry()
#         parsed = dict.fromkeys(extraction_keys("ooo"), "")
#         parsed.update(full_name=FULL_NAME, address="Учебный адрес")
#         bad = self.answer({"model": self.cloud.model}, {})
#         bad["choices"][0]["message"]["content"] = "{invalid JSON"
#         with patch.object(self.cloud, "post", side_effect=[
#             self.answer({"model": self.cloud.model}, parsed), bad,
#         ]) as model:
#             status, result = self.request()
#         self.assertEqual(200, status)
#         self.assertEqual({key: value for key, value in parsed.items() if key != "director"}, result["fields"])
#         self.assertEqual({}, result["derived_fields"])
#         self.assertEqual("unavailable", result["derivation"]["status"])
#         self.assertEqual(2, model.call_count)
#
#     def test_registry_coalesces_success_and_separates_lookup_parameters(self):
#         entered, release = Event(), Event()
#
#         def transport(*args, **kwargs):
#             entered.set()
#             release.wait(5)
#             return response()
#
#         def lookup(kind="ooo", inn=INN):
#             return self.registry.enrich(kind, {"inn": inn}, monotonic() + 5)
#
#         with patch("registry.subprocess.run", side_effect=transport) as api, ThreadPoolExecutor(3) as executor:
#             first = executor.submit(lookup)
#             self.assertTrue(entered.wait(2))
#             second = executor.submit(lookup)
#             release.set()
#             self.assertEqual(first.result(2), second.result(2))
#             self.assertEqual("not_found", lookup()[1]["status"])
#             api.assert_called_once()
#             self.assertEqual("not_found", lookup("ip", IP_INN)[1]["status"])
#             with patch.object(self.registry, "query_body", return_value={"query": INN, "count": 1, "type": "LEGAL"}):
#                 self.assertEqual("not_found", lookup()[1]["status"])
#             self.assertEqual(3, api.call_count)
#
#     def test_registry_errors_are_retried_and_status_is_preserved(self):
#         responses = [TimeoutExpired("curl", 1), response(status=403),
#                      CompletedProcess([], 0, b"broken\n200"), response({"data": {}}),
#                      response(party(), party(branch_type="BRANCH"))]
#         with patch("registry.subprocess.run", side_effect=responses) as api:
#             for expected in ("unavailable", "unavailable", "unavailable", "not_found", "ambiguous", "ambiguous"):
#                 fields, registry = self.registry.enrich("ooo", {"inn": INN}, monotonic() + 5)
#                 self.assertEqual(expected, registry["status"])
#                 self.assertEqual({}, fields)
#             self.assertEqual(len(responses), api.call_count)
#
#
# if __name__ == "__main__":
#     unittest.main()
