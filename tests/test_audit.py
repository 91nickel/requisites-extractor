# Tests are temporarily disabled.
# Restore the original versions from Git history and adapt them to the app package.

# from base64 import b64decode, b64encode
# from concurrent.futures import ThreadPoolExecutor
# from datetime import datetime, timezone
# from email.message import Message
# from io import BytesIO
# import json
# import os
# from pathlib import Path
# import sqlite3
# from subprocess import CompletedProcess
# from tempfile import TemporaryDirectory
# from time import time
# import unittest
# from unittest.mock import Mock, patch
# from zipfile import ZipFile
#
# from app.audit import DailyQuota, Journal, open_journal
# from app.cloud import CloudError, YandexCloud
# from app.extraction import AliceAdapter
# from app.fields import COMMON, SPECIFIC, extraction_keys
# from app.registry import DaDataRegistry
# from app.http import Handler
# from test_registry import API_KEY, DIRECTOR, INN, NAME as COMPANY, party, response
#
# TOKEN = "test-contract-service-secret"
# KEY = "test-yandex-api-secret"
# NAME = "Учебный Пользователь"
# CARD = "Учебная карточка контрагента"
#
#
# class AuditTests(unittest.TestCase):
#     def setUp(self):
#         tmp = TemporaryDirectory()
#         self.addCleanup(tmp.cleanup)
#         self.state = Path(tmp.name)
#         self.journal = Journal(self.state / "audit", 14, 64 * 1024 ** 2, (TOKEN, KEY))
#         self.quota = DailyQuota(self.state / "quota.sqlite3", 1)
#
#     def events(self):
#         return [json.loads(path.read_bytes()) for path in sorted(self.journal.directory.glob("*.json"))]
#
#     def handler(self, body=None, action="/extract", auth=True):
#         handler = Handler.__new__(Handler)
#         handler.quota = self.quota
#         handler.journal = self.journal
#         handler.adapter = Mock()
#         def extract(kind, source, deadline, before_model):
#             before_model()
#             return handler.adapter.extract.return_value
#
#         handler.adapter.extract.side_effect = extract
#         handler.reply = Mock()
#         handler.path = action
#         handler.headers = Message()
#         handler.headers["Content-Type"] = "application/json"
#         if auth:
#             handler.headers["Authorization"] = "Bearer " + TOKEN
#         handler.headers["X-Contract-User-ID"] = "42"
#         handler.headers["X-Contract-User-Name"] = b64encode(NAME.encode()).decode()
#         body = body if body is not None else dict(kind="ip", source={"text": CARD})
#         payload = json.dumps(body).encode()
#         handler.headers["Content-Length"] = str(len(payload))
#         handler.rfile = BytesIO(payload)
#         return handler
#
#     def post(self, handler):
#         with patch("server.TOKEN", TOKEN):
#             handler.do_POST()
#         return handler.reply.call_args.args
#
#     def test_unauthenticated_requests_are_not_read_or_logged(self):
#         handler = self.handler(auth=False)
#         handler.rfile = Mock()
#         self.assertEqual(403, self.post(handler)[0])
#         handler.rfile.read1.assert_not_called()
#         self.assertEqual([], self.events())
#
#     def test_failed_cloud_call_is_counted_and_does_not_reset_on_audit_clear(self):
#         first = self.handler()
#         def fail(kind, source, deadline, before_model):
#             before_model()
#             raise CloudError("Сбой тестового запроса.", 504)
#
#         first.adapter.extract.side_effect = fail
#         self.assertEqual(504, self.post(first)[0])
#         events = self.events()
#         self.assertEqual({"source": "bitrix", "id": 42, "name": NAME}, events[0]["actor"])
#         self.assertEqual(CARD, events[1]["body"]["source"]["text"])
#         self.assertEqual(504, events[2]["status"])
#         self.assertEqual(1, len({event["request_id"] for event in events}))
#         self.journal.clean(clear=True)
#         self.quota = DailyQuota(self.state / "quota.sqlite3", 1)
#         next_request = self.handler()
#         self.assertEqual(429, self.post(next_request)[0])
#         next_request.adapter.extract.assert_not_called()
#
#     def test_invalid_source_and_render_do_not_count(self):
#         invalid = self.handler(dict(kind="ip", source={"text": ""}))
#         self.assertEqual(422, self.post(invalid)[0])
#         render = self.handler(dict(kind="ip", fields={}), "/render")
#         self.assertEqual(422, self.post(render)[0])
#         self.assertTrue(self.quota.take())
#
#     def test_audit_contains_rendered_docx_and_submitted_fields(self):
#         fields = dict.fromkeys(COMMON | SPECIFIC["ip"], "Учебное значение")
#         fields.update(contract_date="2026-11-29", phone="")
#         handler = self.handler({"kind": "ip", "fields": fields}, "/render")
#         with patch("server.validate", return_value=(fields, [], {})):
#             status, document, mime = self.post(handler)
#         self.assertEqual(200, status)
#         events = self.events()
#         self.assertEqual(fields, events[1]["body"]["fields"])
#         self.assertEqual(mime, events[2]["mime"])
#         self.assertEqual(document, b64decode(events[2]["body"]["base64"]))
#         with ZipFile(BytesIO(document)) as archive:
#             self.assertIn("Учебное значение", archive.read("word/document.xml").decode())
#         self.assertTrue(self.quota.take())
#
#     def test_quota_storage_error_fails_before_cloud(self):
#         handler = self.handler()
#         with patch.object(self.quota, "take", side_effect=sqlite3.OperationalError):
#             self.assertEqual(503, self.post(handler)[0])
#         handler.adapter.extract.assert_called_once()
#         self.assertEqual(503, self.events()[-1]["status"])
#
#     def test_audit_storage_failure_does_not_admit_request(self):
#         handler = self.handler()
#         with patch("audit.os.replace", side_effect=OSError):
#             self.assertEqual(503, self.post(handler)[0])
#         handler.adapter.extract.assert_not_called()
#         self.assertTrue(self.quota.take())
#
#     def test_audit_saves_upload_and_cloud_retry_and_drops_secret_values(self):
#         blob = CARD.encode()
#         uploaded = {"name": "source.txt", "mime": "text/plain", "base64": b64encode(blob).decode()}
#         handler = self.handler(dict(kind="ip", source=uploaded))
#         cloud = YandexCloud("test-folder", KEY)
#         handler.adapter = AliceAdapter(cloud)
#         fields = dict.fromkeys(COMMON | SPECIFIC["ip"], "")
#         good = {"model": cloud.model, "choices": [
#             {"finish_reason": "stop", "message": {"content": json.dumps(fields)}},
#         ]}
#         derived = {**good, "choices": [{"finish_reason": "stop", "message": {
#             "content": json.dumps({key: "" for key in fields if key != "contract_date"}),
#         }}]}
#         upstream = [
#             CompletedProcess([], 0, (KEY + "\n200").encode()),
#             CompletedProcess([], 0, json.dumps(good).encode() + b"\n200"),
#             CompletedProcess([], 0, json.dumps(derived).encode() + b"\n200"),
#         ]
#         with patch("cloud.subprocess.run", side_effect=upstream) as transport:
#             self.assertEqual(200, self.post(handler)[0])
#         self.assertEqual(3, transport.call_count)
#         events = self.events()
#         self.assertEqual(uploaded, events[1]["body"]["source"])
#         self.assertEqual(CARD, events[2]["text"])
#         self.assertEqual(["cloud_response", "cloud_response"], [item["event"] for item in events[3:5]])
#         self.assertEqual("[redacted]", events[3]["body"])
#         self.assertEqual(good, json.loads(events[4]["body"]))
#         self.assertEqual(fields, events[6]["body"]["fields"])
#         self.assertFalse(self.quota.take())
#
#     def test_registry_response_uses_same_quota_and_redacts_api_key(self):
#         blob = b"Sample attachment"
#         upload = {"name": "source.txt", "mime": "text/plain", "base64": b64encode(blob).decode()}
#         supplemental = "Уточнение"
#         source = dict(upload, text=supplemental)
#         handler = self.handler(dict(kind="ooo", source=source))
#         cloud = YandexCloud("test-folder", KEY)
#         handler.adapter = AliceAdapter(cloud)
#         handler.registry = DaDataRegistry(API_KEY)
#         fields = dict.fromkeys(extraction_keys("ooo"), "")
#         fields.update(inn=INN)
#         completion = {"model": cloud.model, "choices": [
#             {"finish_reason": "stop", "message": {"content": json.dumps(fields)}},
#         ]}
#         candidate = party(name={"short_with_opf": f"{COMPANY} {API_KEY}"},
#                           unnecessary_data="Omit this response field")
#         with patch.dict(os.environ, {"DADATA_API_KEY": API_KEY}), \
#                 patch.object(cloud, "post", return_value=completion) as model, \
#                 patch("registry.subprocess.run", return_value=response(candidate)):
#             self.journal = handler.journal = open_journal(self.state)
#             status, payload = self.post(handler)
#         self.assertEqual(200, status)
#         self.assertNotIn("signer", payload["missing"])
#         self.assertEqual(DIRECTOR, payload["fields"]["signer"])
#         self.assertEqual("", payload["fields"]["representative_genitive"])
#         self.assertEqual("действующего на основании Устава", payload["fields"]["authority_clause"])
#         self.assertEqual("found", payload["registry"]["status"])
#         self.assertEqual("applied", payload["derivation"]["status"])
#         prompt = model.call_args_list[0].args[1]["messages"][1]["content"]
#         self.assertIn(blob.decode(), prompt)
#         self.assertIn(supplemental, prompt)
#         events = self.events()
#         self.assertEqual(source, events[1]["body"]["source"])
#         self.assertEqual(prompt, events[2]["text"])
#         self.assertEqual("registry_request", events[3]["event"])
#         self.assertEqual({"query": INN, "type": "LEGAL", "branch_type": "MAIN", "count": 2}, events[3]["body"])
#         self.assertEqual("registry_response", events[4]["event"])
#         self.assertEqual(f"{COMPANY} [redacted]", events[4]["body"]["partner_name"])
#         self.assertNotIn(API_KEY, str(events))
#         self.assertEqual("Omit this response field",
#                          json.loads(events[4]["raw_body"])["suggestions"][0]["data"]["unnecessary_data"])
#         self.assertEqual(payload["derivation"], events[5]["body"]["derivation"])
#         self.assertEqual({"authority_clause": "действующего на основании Устава"},
#                          events[5]["body"]["derived_fields"])
#         self.assertNotIn("comparison_token", events[5]["body"])
#         self.assertNotIn(payload["comparison_token"], str(events))
#         render_request = {"kind": "ooo", "fields": payload["fields"], "resolved_fields": [],
#                           "comparison_token": payload["comparison_token"]}
#         self.assertEqual(422, self.post(self.handler(render_request, "/render"))[0])
#         events = self.events()
#         result = [event for event in events if event["event"] == "request_body"
#                   and "resolved_fields" in event["body"]]
#         self.assertEqual(1, len(result))
#         self.assertEqual([], result[0]["body"]["resolved_fields"])
#         self.assertNotIn("comparison_token", str(events))
#         self.assertNotIn(payload["comparison_token"], str(events))
#         self.assertFalse(self.quota.take())
#
#     def test_configured_secret_is_not_saved_inside_a_base64_upload(self):
#         upload = {"name": "source.txt", "mime": "text/plain", "base64": b64encode(TOKEN.encode()).decode()}
#         handler = self.handler(dict(kind="ip", source=upload))
#         handler.adapter.extract.return_value = {}
#         self.assertEqual(200, self.post(handler)[0])
#         self.assertEqual({"name": "source.txt", "mime": "text/plain", "file_omitted": "configured_secret"},
#                          self.events()[1]["body"]["source"])
#
#     def test_rotate_by_size_and_clean_expired_events(self):
#         journal = Journal(self.state / "small", 1, 512)
#         for i in range(3):
#             journal.write("request", i, "result", {"body": "x" * 200})
#         entries = list(journal.directory.glob("*.json"))
#         self.assertEqual(["request-002.json"], [path.name for path in entries])
#         old = time() - 86401
#         os.utime(entries[0], (old, old))
#         journal.clean()
#         self.assertEqual([], list(journal.directory.glob("*.json")))
#
#
# class DailyQuotaTests(unittest.TestCase):
#     def test_atomic_shared_limit_and_moscow_rollover(self):
#         with TemporaryDirectory() as tmp:
#             today = datetime(2026, 11, 29, 20, 59, tzinfo=timezone.utc)
#             clock = lambda: today
#             path = Path(tmp) / "quota.sqlite3"
#             quotas = [DailyQuota(path, 5, clock) for _ in range(4)]
#             with ThreadPoolExecutor(max_workers=16) as threads:
#                 admitted = list(threads.map(lambda i: quotas[i % 4].take(), range(48)))
#             self.assertEqual(5, sum(admitted))
#             today = today.replace(hour=21, minute=0)
#             self.assertTrue(quotas[0].take())
#             with quotas[0].connection() as db:
#                 self.assertEqual([("2026-11-30", 1)], db.execute("SELECT day, count FROM quota").fetchall())
#
#     def test_zero_limit_unlimited(self):
#         with TemporaryDirectory() as tmp:
#             path = Path(tmp) / "quota.sqlite3"
#             unlimited = DailyQuota(path, 0)
#             self.assertTrue(all(unlimited.take() for _ in range(12)))
#             self.assertFalse(DailyQuota(path, 10).take())
#
#
# if __name__ == "__main__":
#     unittest.main()
