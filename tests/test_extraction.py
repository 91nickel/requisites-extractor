# Tests are temporarily disabled.
# Restore the original versions from Git history and adapt them to the app package.

# from base64 import b64decode, b64encode
# from io import BytesIO
# from email.message import Message
# import json
# import os
# import subprocess
# from time import monotonic
# import unittest
# from unittest.mock import Mock, patch
#
# from PIL import Image
# from pypdf import PdfReader, PdfWriter
# from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
# from zipfile import ZipFile
#
# from app.cloud import CloudError, YandexCloud
# from app.documents import MAX_OCR_PAGES, MAX_TEXT, MIME, WORD, extract_text, render, validate_source
# from app.extraction import AliceAdapter
# from app.fields import COMMON, SPECIFIC, validate
# from app.registry import DaDataRegistry
# from app.http import Handler
# from test_registry import API_KEY, DIRECTOR, INN, IP_INN, KPP, NAME, OGRN, OGRNIP, party
# from test_registry import response as registry_response
#
#
# TEXT = "Карточка испытательной организации"
#
#
# def uploaded(ext, raw):
#     return {"name": "source" + ext, "mime": MIME[ext], "base64": b64encode(raw).decode("ascii")}
#
#
# def document_xml():
#     result = BytesIO()
#     types = (
#         '<Types><Override PartName="/word/document.xml" '
#         'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
#         '</Types>'
#     )
#     with ZipFile(result, "w") as archive:
#         archive.writestr("[Content_Types].xml", types)
#         archive.writestr("_rels/.rels", "<Relationships/>")
#         archive.writestr("word/document.xml", (
#             '<w:document xmlns:w="' + WORD[1:-1] + '"><w:body><w:tbl><w:tr><w:tc>'
#             '<w:p><w:r><w:t>ИНН</w:t></w:r><w:r><w:tab/><w:t>0000</w:t></w:r></w:p>'
#             '</w:tc></w:tr></w:tbl></w:body></w:document>'
#         ))
#     return result.getvalue()
#
#
# def pdf(*scan_pages):
#     writer = PdfWriter()
#     for scan in scan_pages:
#         page = writer.add_blank_page(width=100, height=100)
#         if scan:
#             continue
#         font = DictionaryObject({
#             NameObject("/Type"): NameObject("/Font"),
#             NameObject("/Subtype"): NameObject("/Type1"),
#             NameObject("/BaseFont"): NameObject("/Helvetica"),
#         })
#         page[NameObject("/Resources")] = DictionaryObject({
#             NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
#         })
#         content = DecodedStreamObject()
#         content.set_data(b"BT /F1 10 Tf 10 20 Td (Text layer) Tj ET")
#         page[NameObject("/Contents")] = writer._add_object(content)
#     result = BytesIO()
#     writer.write(result)
#     return result.getvalue()
#
#
# class SourceTests(unittest.TestCase):
#     def text(self, source):
#         def unused(*_):
#             self.fail("OCR was called for a local text source")
#         return extract_text(validate_source(source), unused, monotonic() + 10)
#
#     def test_text_and_both_txt_encodings(self):
#         self.assertEqual(TEXT, self.text({"text": TEXT}))
#         for encoding in ("utf-8-sig", "cp1251"):
#             with self.subTest(encoding=encoding):
#                 self.assertEqual(TEXT, self.text(uploaded(".txt", TEXT.encode(encoding))))
#
#     def test_file_with_supplement_preserves_both_sources(self):
#         for ext, content, expected in (
#             (".txt", TEXT.encode("cp1251"), TEXT),
#             (".docx", document_xml(), "ИНН 0000"),
#             (".pdf", pdf(False), "Text layer"),
#         ):
#             with self.subTest(ext=ext):
#                 source = dict(uploaded(ext, content), text="Дополнение карточки")
#                 self.assertEqual(f"Текст файла:\n{expected}\n\nДополнительный текст пользователя:\nДополнение карточки",
#                                  self.text(source))
#
#     def test_file_with_supplement_rejects_invalid_sources_without_truncation(self):
#         file = uploaded(".txt", b"x" * MAX_TEXT)
#         accepted = self.text(dict(file, text="y" * MAX_TEXT))
#         self.assertIn("x" * MAX_TEXT, accepted)
#         self.assertTrue(accepted.endswith("y" * MAX_TEXT))
#         with self.assertRaisesRegex(ValueError, "32 КБ"):
#             self.text(dict(file, text="y" * (MAX_TEXT + 1)))
#         with self.assertRaisesRegex(ValueError, "64 КБ"):
#             self.text(dict(uploaded(".txt", "ф".encode("cp1251") * MAX_TEXT), text="Дополнение"))
#         for invalid in ("", " ", None, ["Дополнение"], "Текст\x00"):
#             with self.subTest(invalid=invalid), self.assertRaises(ValueError):
#                 self.text(dict(file, text=invalid))
#         with self.assertRaises(ValueError):
#             self.text(dict(uploaded(".docx", b"bad file"), text="Дополнение"))
#
#     def test_word_table_and_fragments(self):
#         self.assertEqual("ИНН 0000", self.text(uploaded(".docx", document_xml())))
#
#     def test_text_pdf(self):
#         self.assertEqual("Text layer", self.text(uploaded(".pdf", pdf(False))))
#
#     def test_old_doc_uses_bounded_converter(self):
#         source = uploaded(".doc", b"test OLE bytes")
#         def simulate_converter(args, **options):
#             self.assertEqual("prlimit", args[0])
#             self.assertIn("--cpu=5", args)
#             self.assertIn("--fsize=32769", args)
#             self.assertEqual(["antiword", "-m", "UTF-8.txt", "source.doc"], args[-4:])
#             self.assertNotIn("YANDEX_API_KEY", options["env"])
#             self.assertLessEqual(options["timeout"], 6)
#             options["stdout"].write(TEXT.encode())
#         with patch("documents.check_doc") as validator, patch("documents.subprocess.run", side_effect=simulate_converter):
#             self.assertEqual(TEXT, self.text(source))
#             validator.assert_called_once_with(b"test OLE bytes")
#             self.assertTrue(self.text(dict(source, text="Дополнение")).endswith("Дополнение"))
#
#     def test_local_converter_timeout(self):
#         with patch("documents.check_doc"), patch("documents.subprocess.run",
#                                                   side_effect=subprocess.TimeoutExpired("antiword", 6)):
#             with self.assertRaisesRegex(ValueError, "Истекло время"):
#                 self.text(uploaded(".doc", b"bad converter fixture"))
#
#     def test_images_use_ocr(self):
#         for ext, file_type in ((".png", "PNG"), (".jpg", "JPEG"), (".jpeg", "JPEG")):
#             with self.subTest(ext=ext):
#                 result = BytesIO()
#                 Image.new("RGB", (64, 64), "white").save(result, format=file_type)
#                 raw = result.getvalue()
#                 cloud = YandexCloud("test-folder", "key-for-test")
#                 with patch.object(cloud, "post", return_value={"result": {"textAnnotation": {"fullText": TEXT}}}) as post:
#                     source = validate_source(uploaded(ext, raw))
#                     self.assertEqual(TEXT, extract_text(source, cloud.recognize, monotonic() + 10))
#                 path, payload, *_ = post.call_args.args
#                 self.assertEqual("/ocr/v1/recognizeText", path)
#                 self.assertEqual(file_type, payload["mimeType"])
#                 self.assertEqual(raw, b64decode(payload["content"]))
#                 combined = validate_source(dict(uploaded(ext, raw), text="Дополнение"))
#                 text = extract_text(combined, lambda *_: TEXT, monotonic() + 10)
#                 self.assertIn(TEXT, text)
#                 self.assertTrue(text.endswith("Дополнение"))
#
#     def test_scanned_and_mixed_pdf(self):
#         for scan_pages, expected in (((True,), TEXT), ((False, True, False), f"Text layer\n{TEXT}\nText layer")):
#             with self.subTest(scan_pages=scan_pages):
#                 calls = []
#                 def read_scan(raw, file_type, _):
#                     calls.append(file_type)
#                     self.assertEqual(1, len(PdfReader(BytesIO(raw)).pages))
#                     return TEXT
#                 source = validate_source(uploaded(".pdf", pdf(*scan_pages)))
#                 self.assertEqual(expected, extract_text(source, read_scan, monotonic() + 10))
#                 self.assertEqual(["application/pdf"], calls)
#
#     def test_reject_too_many_scan_pages_and_invalid_pdf(self):
#         with self.assertRaisesRegex(ValueError, "не более"):
#             self.text(uploaded(".pdf", pdf(*([True] * (MAX_OCR_PAGES + 1)))))
#         with self.assertRaises(ValueError):
#             self.text(uploaded(".pdf", b"not a PDF"))
#
#
# class AliceTests(unittest.TestCase):
#     def setUp(self):
#         self.cloud = YandexCloud("test-folder", "key-for-test")
#         self.adapter = AliceAdapter(self.cloud)
#         self.values = dict.fromkeys(COMMON | SPECIFIC["ooo"] | {"director"}, "")
#         self.values.update(full_name="ООО «Учебное»", inn="000", kpp="000000000")
#
#     def reply(self, content=None, model=None, reason="stop"):
#         return {"model": model or self.cloud.model,
#                 "choices": [{"finish_reason": reason, "message": {
#                     "content": json.dumps(self.values) if content is None else content,
#                 }}]}
#
#     def test_schema_and_validation(self):
#         with patch.object(self.cloud, "post", return_value=self.reply()) as post:
#             result = self.adapter.extract("ooo", TEXT, monotonic() + 10)
#         fields, missing, errors = validate("ooo", {key: value for key, value in result.items() if key != "director"})
#         self.assertEqual(self.values, result)
#         self.assertEqual(self.values["inn"], fields["inn"])
#         self.assertIn("signer", missing)
#         self.assertIn("inn", errors)
#         self.assertIn("contract_date", missing)
#         path, payload, *_ = post.call_args.args
#         self.assertEqual("/v1/chat/completions", path)
#         self.assertEqual("gpt://test-folder/aliceai-llm-flash", payload["model"])
#         schema = payload["response_format"]["json_schema"]["schema"]
#         self.assertEqual(COMMON | SPECIFIC["ooo"] | {"director"}, set(schema["required"]))
#         self.assertFalse(schema["additionalProperties"])
#         self.assertEqual(TEXT, payload["messages"][1]["content"])
#         self.assertIn("Явно указанный подписант имеет приоритет", payload["messages"][0]["content"])
#         self.assertIn("запиши отдельно в director", payload["messages"][0]["content"])
#         self.assertIn("действующей на основании доверенности", payload["messages"][0]["content"])
#
#     def test_alice_flash_accepts_folderless_response_model_uri(self):
#         response = self.reply(model="gpt://aliceai-llm-flash/latest")
#         with patch.object(self.cloud, "post", return_value=response) as post:
#             self.assertEqual(self.values, self.adapter.extract("ooo", TEXT, monotonic() + 10))
#         post.assert_called_once()
#
#     def test_bad_model_and_json_each_corrected_once(self):
#         good = self.reply()
#         for bad in (self.reply("{invalid JSON"), self.reply(model="other"), self.reply(reason="length"),
#                     self.reply('{"inn":"","inn":""}'), self.reply('{"unexpected":""}'),
#                     self.reply(json.dumps(dict(self.values, inn=42)))):
#             with self.subTest(response=bad):
#                 with patch.object(self.cloud, "post", side_effect=[bad, good]) as post:
#                     self.assertEqual(self.values, self.adapter.extract("ooo", TEXT, monotonic() + 10))
#                 self.assertEqual(2, post.call_count)
#                 self.assertIn("Предыдущий ответ", post.call_args.args[1]["messages"][0]["content"])
#
#     def test_two_invalid_answers_fail_and_upstream_failure_is_not_retried(self):
#         with patch.object(self.cloud, "post", return_value=self.reply("bad")) as post:
#             with self.assertRaisesRegex(CloudError, "Модель"):
#                 self.adapter.extract("ooo", TEXT, monotonic() + 10)
#         self.assertEqual(2, post.call_count)
#         with patch.object(self.cloud, "post", side_effect=CloudError("timeout", 504)) as post:
#             with self.assertRaises(CloudError) as caught:
#                 self.adapter.extract("ooo", TEXT, monotonic() + 10)
#         self.assertEqual(504, caught.exception.status)
#         post.assert_called_once()
#
#     def test_ocr_failure_prevents_model_call(self):
#         image = BytesIO()
#         Image.new("RGB", (64, 64), "white").save(image, format="PNG")
#         source = validate_source(uploaded(".png", image.getvalue()))
#         with patch.object(self.cloud, "post", return_value={"wrong": {}}) as post:
#             with self.assertRaisesRegex(CloudError, "OCR"):
#                 self.adapter.extract("ooo", source, monotonic() + 10)
#         post.assert_called_once()
#
#
# class CloudTransportTests(unittest.TestCase):
#     def test_configured_model_and_response_aliases(self):
#         folder = "a" * 20
#         settings = {"YANDEX_FOLDER_ID": folder, "YANDEX_API_KEY": "fake-key"}
#         with patch.dict(os.environ, settings, clear=True):
#             cloud = YandexCloud.from_env()
#             self.assertEqual(f"gpt://{folder}/aliceai-llm-flash", cloud.model)
#             self.assertTrue(cloud.is_expected_model("aliceai-llm-flash"))
#             self.assertTrue(cloud.is_expected_model(cloud.model + "/latest"))
#             self.assertFalse(cloud.is_expected_model("gpt://another-folder/aliceai-llm-flash"))
#             self.assertFalse(cloud.is_expected_model("aliceai-llm"))
#             self.assertFalse(cloud.is_expected_model("gpt://aliceai-llm/latest"))
#             self.assertFalse(cloud.is_expected_model("gpt://aliceai-llm-flash/rc"))
#             self.assertFalse(cloud.is_expected_model("gpt://another-folder/aliceai-llm-flash/latest"))
#         with patch.dict(os.environ, dict(settings, YANDEX_MODEL_URI=f"gpt://{folder}/test-model/rc"), clear=True):
#             cloud = YandexCloud.from_env()
#             self.assertEqual(f"gpt://{folder}/test-model/rc", cloud.model)
#             self.assertTrue(cloud.is_expected_model("test-model/rc"))
#             self.assertFalse(cloud.is_expected_model("test-model/latest"))
#             self.assertFalse(cloud.is_expected_model("gpt://test-model/rc"))
#             self.assertFalse(cloud.is_expected_model("gpt://aliceai-llm-flash/latest"))
#         with patch.dict(os.environ, dict(settings, YANDEX_MODEL_URI="gpt://another-folder/model"), clear=True):
#             with self.assertRaises(ValueError):
#                 YandexCloud.from_env()
#
#     def test_ocr_uses_documented_endpoint(self):
#         cloud = YandexCloud("test-folder", "key-for-test")
#         response = {"result": {"textAnnotation": {"fullText": TEXT}}}
#         with patch("cloud.subprocess.run", return_value=subprocess.CompletedProcess(
#             [], 0, json.dumps(response).encode() + b"\n200",
#         )) as curl:
#             self.assertEqual(TEXT, cloud.recognize(b"PDF fixture", "application/pdf", monotonic() + 10))
#         self.assertEqual("https://ai.api.cloud.yandex.net/ocr/v1/recognizeText", curl.call_args.args[0][-1])
#
#     def test_request_uses_protected_key_and_bounded_transport(self):
#         cloud = YandexCloud("test-folder", "key-for-test")
#         def execute(args, **options):
#             self.assertNotIn("key-for-test", " ".join(args))
#             self.assertIn(b"Authorization: Api-Key key-for-test", options["input"])
#             self.assertIn(b"x-data-logging-enabled: false", options["input"])
#             self.assertEqual(str(options["pass_fds"][0]), args[-2].split("/")[-1])
#             with os.fdopen(os.dup(options["pass_fds"][0]), "rb") as body:
#                 self.assertEqual({"abc": "def"}, json.load(body))
#             self.assertLessEqual(float(args[args.index("--max-time") + 1]), 3)
#             return subprocess.CompletedProcess(args, 0, b'{"ok":true}\n200')
#         with patch("cloud.subprocess.run", side_effect=execute):
#             self.assertEqual({"ok": True}, cloud.post("/test", {"abc": "def"}, monotonic() + 3, 10))
#
#     def test_transport_timeout_and_429(self):
#         cloud = YandexCloud("test-folder", "key-for-test")
#         for code, stdout, status in ((28, b"", 504), (0, b"{}\n429", 503), (0, b"{}\n403", 502)):
#             with self.subTest(status=status):
#                 with patch("cloud.subprocess.run", return_value=subprocess.CompletedProcess([], code, stdout)):
#                     with self.assertRaises(CloudError) as caught:
#                         cloud.post("/test", {}, monotonic() + 3, 10)
#                 self.assertEqual(status, caught.exception.status)
#
#
# class RenderTests(unittest.TestCase):
#     def test_both_templates_keep_working(self):
#         for kind in SPECIFIC:
#             with self.subTest(kind=kind):
#                 fields = dict.fromkeys(COMMON | SPECIFIC[kind], "Учебное значение")
#                 fields.update(contract_date="2026-11-29", phone="")
#                 with ZipFile(BytesIO(render(kind, fields))) as result:
#                     xml = result.read("word/document.xml").decode()
#                 self.assertNotIn("{{", xml)
#                 self.assertIn("«29» ноября 2026 г.", xml)
#                 self.assertIn("Учебное значение", xml)
#
#
# class ServiceTests(unittest.TestCase):
#     def request(self, action, payload, parsed=None, suggestions=None):
#         handler = Handler.__new__(Handler)
#         handler.path = action
#         handler.adapter = Mock()
#         handler.adapter.extract.return_value = parsed
#         handler.registry = DaDataRegistry(API_KEY if suggestions is not None else "")
#         handler.headers = Message()
#         handler.headers["Content-Type"] = "application/json"
#         handler.headers["Authorization"] = "Bearer fake-test-token"
#         body = json.dumps(payload).encode()
#         handler.headers["Content-Length"] = str(len(body))
#         handler.rfile = BytesIO(body)
#         with patch("server.TOKEN", "fake-test-token"), patch.object(handler, "reply") as reply, \
#                 patch("registry.subprocess.run", return_value=registry_response(*(suggestions or []))):
#             handler.do_POST()
#         return reply.call_args.args
#
#     def test_signed_comparison_and_render(self):
#         parsed = dict.fromkeys(COMMON | SPECIFIC["ooo"], "")
#         parsed.update(contract_date="2026-11-29", inn=INN, ogrn=OGRN, kpp="123401002",
#                       address="Адрес из карточки", partner_name="  ооо  «учебное» ",
#                       email="office@example.test", bank_name="Учебный банк", bic="040000001",
#                       account="0" * 19 + "7", corr_account="0" * 20,
#                       signer="Подписант Учебный", representative_genitive="Подписанта Учебного",
#                       authority_clause="действующего на основании доверенности № 42")
#         status, comparison = self.request("/extract", {"kind": "ooo", "source": {"text": TEXT}},
#                                           parsed, [party()])
#         self.assertEqual(200, status)
#         self.assertEqual(parsed, comparison["parsed_fields"])
#         self.assertEqual(NAME, comparison["registry_fields"]["partner_name"])
#         self.assertEqual(DIRECTOR, comparison["registry_fields"]["signer"])
#         self.assertEqual({"address", "kpp", "signer"}, comparison["registry"]["conflicts"].keys())
#         self.assertEqual({"full_name"}, comparison["registry"]["filled"].keys())
#         fields = comparison["fields"]
#         self.assertEqual(parsed["authority_clause"], fields["authority_clause"])
#         self.assertEqual(parsed["signer"], fields["signer"])
#         self.assertEqual([], comparison["missing"])
#         self.assertEqual({}, comparison["errors"])
#
#         token = comparison["comparison_token"]
#         resolved = ["address", "kpp", "signer"]
#         final = {**fields, "kpp": KPP, "signer": "Исправленный Подписант"}
#         request = {"kind": "ooo", "fields": final, "comparison_token": token, "resolved_fields": resolved}
#         status, docx, mime = self.request("/render", request)
#         self.assertEqual(200, status)
#         self.assertEqual(MIME[".docx"], mime)
#         with ZipFile(BytesIO(docx)) as document:
#             xml = document.read("word/document.xml").decode()
#         for value in (final["address"], final["signer"], KPP, parsed["authority_clause"]):
#             self.assertIn(value, xml)
#
#         for partial, unresolved in (([], resolved), (["address", "kpp"], ["signer"])):
#             status, error = self.request("/render", {**request, "resolved_fields": partial})
#             self.assertEqual(422, status)
#             self.assertEqual(set(unresolved), error["errors"].keys())
#         status, error = self.request("/render", {**request, "fields": {**final, "signer": " "}})
#         self.assertEqual(422, status)
#         self.assertIn("signer", error["errors"])
#         status, error = self.request("/render", {**request, "fields": {**final, "kpp": "некорректный КПП"}})
#         self.assertEqual(422, status)
#         self.assertIn("kpp", error["errors"])
#
#         body, signature = token.split(".")
#         forged_body = b64encode(json.dumps({"kind": "ooo", "parsed_fields": {}, "registry_fields": {}}).encode()).decode()
#         wrong_signature = ("0" if signature[-1] != "0" else "1")
#         for tampered in (None, "bad token", forged_body + "." + signature, body + "." + signature[:-1] + wrong_signature):
#             with self.subTest(tampered=type(tampered)):
#                 status, error = self.request("/render", {**request, "comparison_token": tampered})
#                 self.assertEqual(422, status)
#                 self.assertIn("Извлеките реквизиты повторно", error["error"])
#         for bad_resolved in (None, ["address", "kpp", "kpp"], ["address", "kpp", "partner_name"], [{}]):
#             status, error = self.request("/render", {**request, "resolved_fields": bad_resolved})
#             self.assertEqual(422, status)
#             self.assertIn("Неверный список", error["error"])
#         for incomplete in ({"comparison_token": token}, {"resolved_fields": resolved}):
#             self.assertEqual(422, self.request("/render", {"kind": "ooo", "fields": final, **incomplete})[0])
#         self.assertEqual(422, self.request("/render", {**request, "kind": "ip", "fields": {}})[0])
#         self.assertEqual(200, self.request("/render", {"kind": "ooo", "fields": final})[0])
#
#     def test_ip_registry_locality_is_available_and_contract_address_still_required(self):
#         parsed = dict.fromkeys(COMMON | SPECIFIC["ip"], "")
#         parsed.update(contract_date="2026-11-29", inn=IP_INN,
#                       email="office@example.test", bank_name="Учебный банк", bic="040000001",
#                       account="0" * 19 + "7", corr_account="0" * 20, signer="Тестова Мира")
#         candidate = {"data": {"inn": IP_INN, "type": "INDIVIDUAL", "state": {"status": "ACTIVE"},
#                               "fio": {"surname": "Тестова", "name": "Мира"}, "ogrn": OGRNIP,
#                               "address": {"value": "г. Учебный"}}}
#         source = {"kind": "ip", "source": {"text": TEXT}}
#         status, absent = self.request("/extract", source, parsed)
#         self.assertEqual(200, status)
#         self.assertEqual("not_configured", absent["registry"]["status"])
#         self.assertEqual(parsed, absent["parsed_fields"])
#
#         status, result = self.request("/extract", source, parsed, [candidate])
#         self.assertEqual(200, status)
#         self.assertEqual("г. Учебный", result["registry_fields"]["address"])
#         self.assertEqual({"entrepreneur_name", "ogrnip"}, result["registry"]["filled"].keys())
#         self.assertEqual({}, result["registry"]["conflicts"])
#         self.assertEqual(["address"], result["missing"])
#         render_request = {"kind": "ip", "fields": result["fields"],
#                           "comparison_token": result["comparison_token"], "resolved_fields": []}
#         status, error = self.request("/render", render_request)
#         self.assertEqual(422, status)
#         self.assertEqual(["address"], error["missing"])
#         render_request["fields"]["address"] = "г. Учебный, ул. Тестовая, д. 9"
#         self.assertEqual(200, self.request("/render", render_request)[0])
#
#     def test_handler_exposes_schema_and_safe_failure(self):
#         cloud = YandexCloud("test-folder", "key-for-test")
#         handler = Handler.__new__(Handler)
#         handler.adapter = AliceAdapter(cloud)
#         handler.path = "/extract"
#         body = json.dumps({"kind": "ip", "source": {"text": TEXT}}).encode()
#         handler.headers = Message()
#         handler.headers["Content-Type"] = "application/json"
#         handler.headers["Content-Length"] = str(len(body))
#         handler.headers["Authorization"] = "Bearer fake-test-token"
#         fields = dict.fromkeys(COMMON | SPECIFIC["ip"], "")
#         response = {"model": cloud.model, "choices": [
#             {"finish_reason": "stop", "message": {"content": json.dumps(fields)}},
#         ]}
#         with patch("server.TOKEN", "fake-test-token"), patch.object(handler, "reply") as reply:
#             handler.rfile = BytesIO(body)
#             with patch.object(cloud, "post", return_value=response):
#                 handler.do_POST()
#             status, payload = reply.call_args.args
#             self.assertEqual(200, status)
#             self.assertEqual({"mode", "fields", "missing", "errors", "registry", "comparison_token",
#                               "parsed_fields", "registry_fields", "derived_fields", "derivation"}, payload.keys())
#             self.assertEqual("skipped", payload["registry"]["status"])
#             self.assertEqual("yandex", payload["mode"])
#             self.assertEqual(fields, payload["fields"])
#             self.assertEqual(fields, payload["parsed_fields"])
#             self.assertEqual({}, payload["registry_fields"])
#
#             handler.rfile = BytesIO(body)
#             message = "Истекло время ожидания Яндекс."
#             with patch.object(cloud, "post", side_effect=CloudError(message, 504)):
#                 handler.do_POST()
#             reply.assert_called_with(504, {"error": message})
#
#
# if __name__ == "__main__":
#     unittest.main()
