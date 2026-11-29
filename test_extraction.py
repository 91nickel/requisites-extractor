from base64 import b64decode, b64encode
from io import BytesIO
from email.message import Message
import json
import os
import subprocess
from time import monotonic
import unittest
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from zipfile import ZipFile

from cloud import CloudError, YandexCloud
from documents import MAX_OCR_PAGES, MIME, WORD, extract_text, render, validate_source
from fields import AliceAdapter, COMMON, SPECIFIC, validate
from server import Handler


TEXT = "Карточка испытательной организации"


def uploaded(ext, raw):
    return {"name": "source" + ext, "mime": MIME[ext], "base64": b64encode(raw).decode("ascii")}


def document_xml():
    result = BytesIO()
    types = (
        '<Types><Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '</Types>'
    )
    with ZipFile(result, "w") as archive:
        archive.writestr("[Content_Types].xml", types)
        archive.writestr("_rels/.rels", "<Relationships/>")
        archive.writestr("word/document.xml", (
            '<w:document xmlns:w="' + WORD[1:-1] + '"><w:body><w:tbl><w:tr><w:tc>'
            '<w:p><w:r><w:t>ИНН</w:t></w:r><w:r><w:tab/><w:t>0000</w:t></w:r></w:p>'
            '</w:tc></w:tr></w:tbl></w:body></w:document>'
        ))
    return result.getvalue()


def pdf(*scan_pages):
    writer = PdfWriter()
    for scan in scan_pages:
        page = writer.add_blank_page(width=100, height=100)
        if scan:
            continue
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        content = DecodedStreamObject()
        content.set_data(b"BT /F1 10 Tf 10 20 Td (Text layer) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(content)
    result = BytesIO()
    writer.write(result)
    return result.getvalue()


class SourceTests(unittest.TestCase):
    def text(self, source):
        def unused(*_):
            self.fail("OCR was called for a local text source")
        return extract_text(validate_source(source), unused, monotonic() + 10)

    def test_text_and_both_txt_encodings(self):
        self.assertEqual(TEXT, self.text({"text": TEXT}))
        for encoding in ("utf-8-sig", "cp1251"):
            with self.subTest(encoding=encoding):
                self.assertEqual(TEXT, self.text(uploaded(".txt", TEXT.encode(encoding))))

    def test_word_table_and_fragments(self):
        self.assertEqual("ИНН 0000", self.text(uploaded(".docx", document_xml())))

    def test_text_pdf(self):
        self.assertEqual("Text layer", self.text(uploaded(".pdf", pdf(False))))

    def test_old_doc_uses_bounded_converter(self):
        source = uploaded(".doc", b"test OLE bytes")
        def simulate_converter(args, **options):
            self.assertEqual("prlimit", args[0])
            self.assertIn("--cpu=5", args)
            self.assertIn("--fsize=32769", args)
            self.assertEqual(["antiword", "-m", "UTF-8.txt", "source.doc"], args[-4:])
            self.assertNotIn("YANDEX_API_KEY", options["env"])
            self.assertLessEqual(options["timeout"], 6)
            options["stdout"].write(TEXT.encode())
        with patch("documents.check_doc") as validator, patch("documents.subprocess.run", side_effect=simulate_converter):
            self.assertEqual(TEXT, self.text(source))
            validator.assert_called_once_with(b"test OLE bytes")

    def test_local_converter_timeout(self):
        with patch("documents.check_doc"), patch("documents.subprocess.run",
                                                  side_effect=subprocess.TimeoutExpired("antiword", 6)):
            with self.assertRaisesRegex(ValueError, "Истекло время"):
                self.text(uploaded(".doc", b"bad converter fixture"))

    def test_images_use_ocr(self):
        for ext, file_type in ((".png", "PNG"), (".jpg", "JPEG"), (".jpeg", "JPEG")):
            with self.subTest(ext=ext):
                result = BytesIO()
                Image.new("RGB", (64, 64), "white").save(result, format=file_type)
                raw = result.getvalue()
                cloud = YandexCloud("test-folder", "key-for-test")
                with patch.object(cloud, "post", return_value={"result": {"textAnnotation": {"fullText": TEXT}}}) as post:
                    source = validate_source(uploaded(ext, raw))
                    self.assertEqual(TEXT, extract_text(source, cloud.recognize, monotonic() + 10))
                path, payload, *_ = post.call_args.args
                self.assertEqual("/ocr/v1/recognizeText", path)
                self.assertEqual(file_type, payload["mimeType"])
                self.assertEqual(raw, b64decode(payload["content"]))

    def test_scanned_and_mixed_pdf(self):
        for scan_pages, expected in (((True,), TEXT), ((False, True, False), f"Text layer\n{TEXT}\nText layer")):
            with self.subTest(scan_pages=scan_pages):
                calls = []
                def read_scan(raw, file_type, _):
                    calls.append(file_type)
                    self.assertEqual(1, len(PdfReader(BytesIO(raw)).pages))
                    return TEXT
                source = validate_source(uploaded(".pdf", pdf(*scan_pages)))
                self.assertEqual(expected, extract_text(source, read_scan, monotonic() + 10))
                self.assertEqual(["application/pdf"], calls)

    def test_reject_too_many_scan_pages_and_invalid_pdf(self):
        with self.assertRaisesRegex(ValueError, "не более"):
            self.text(uploaded(".pdf", pdf(*([True] * (MAX_OCR_PAGES + 1)))))
        with self.assertRaises(ValueError):
            self.text(uploaded(".pdf", b"not a PDF"))


class AliceTests(unittest.TestCase):
    def setUp(self):
        self.cloud = YandexCloud("test-folder", "key-for-test")
        self.adapter = AliceAdapter(self.cloud)
        self.values = dict.fromkeys(COMMON | SPECIFIC["ooo"], "")
        self.values.update(full_name="ООО «Учебное»", inn="000", kpp="000000000")

    def reply(self, content=None, model=None, reason="stop"):
        return {"model": model or self.cloud.model,
                "choices": [{"finish_reason": reason, "message": {
                    "content": json.dumps(self.values) if content is None else content,
                }}]}

    def test_schema_and_validation(self):
        with patch.object(self.cloud, "post", return_value=self.reply()) as post:
            result = self.adapter.extract("ooo", TEXT, monotonic() + 10)
        fields, missing, errors = validate("ooo", result)
        self.assertEqual(self.values, fields)
        self.assertIn("signer", missing)
        self.assertIn("inn", errors)
        self.assertIn("contract_date", missing)
        path, payload, *_ = post.call_args.args
        self.assertEqual("/v1/chat/completions", path)
        self.assertEqual("gpt://test-folder/aliceai-llm-flash", payload["model"])
        schema = payload["response_format"]["json_schema"]["schema"]
        self.assertEqual(COMMON | SPECIFIC["ooo"], set(schema["required"]))
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(TEXT, payload["messages"][1]["content"])

    def test_alice_flash_accepts_folderless_response_model_uri(self):
        response = self.reply(model="gpt://aliceai-llm-flash/latest")
        with patch.object(self.cloud, "post", return_value=response) as post:
            self.assertEqual(self.values, self.adapter.extract("ooo", TEXT, monotonic() + 10))
        post.assert_called_once()

    def test_bad_model_and_json_each_corrected_once(self):
        good = self.reply()
        for bad in (self.reply("{invalid JSON"), self.reply(model="other"), self.reply(reason="length"),
                    self.reply('{"inn":"","inn":""}'), self.reply('{"unexpected":""}'),
                    self.reply(json.dumps(dict(self.values, inn=42)))):
            with self.subTest(response=bad):
                with patch.object(self.cloud, "post", side_effect=[bad, good]) as post:
                    self.assertEqual(self.values, self.adapter.extract("ooo", TEXT, monotonic() + 10))
                self.assertEqual(2, post.call_count)
                self.assertIn("Предыдущий ответ", post.call_args.args[1]["messages"][0]["content"])

    def test_two_invalid_answers_fail_and_upstream_failure_is_not_retried(self):
        with patch.object(self.cloud, "post", return_value=self.reply("bad")) as post:
            with self.assertRaisesRegex(CloudError, "Модель"):
                self.adapter.extract("ooo", TEXT, monotonic() + 10)
        self.assertEqual(2, post.call_count)
        with patch.object(self.cloud, "post", side_effect=CloudError("timeout", 504)) as post:
            with self.assertRaises(CloudError) as caught:
                self.adapter.extract("ooo", TEXT, monotonic() + 10)
        self.assertEqual(504, caught.exception.status)
        post.assert_called_once()

    def test_ocr_failure_prevents_model_call(self):
        image = BytesIO()
        Image.new("RGB", (64, 64), "white").save(image, format="PNG")
        source = validate_source(uploaded(".png", image.getvalue()))
        with patch.object(self.cloud, "post", return_value={"wrong": {}}) as post:
            with self.assertRaisesRegex(CloudError, "OCR"):
                self.adapter.extract("ooo", source, monotonic() + 10)
        post.assert_called_once()


class CloudTransportTests(unittest.TestCase):
    def test_configured_model_and_response_aliases(self):
        folder = "a" * 20
        settings = {"YANDEX_FOLDER_ID": folder, "YANDEX_API_KEY": "fake-key"}
        with patch.dict(os.environ, settings, clear=True):
            cloud = YandexCloud.from_env()
            self.assertEqual(f"gpt://{folder}/aliceai-llm-flash", cloud.model)
            self.assertTrue(cloud.is_expected_model("aliceai-llm-flash"))
            self.assertTrue(cloud.is_expected_model(cloud.model + "/latest"))
            self.assertFalse(cloud.is_expected_model("gpt://another-folder/aliceai-llm-flash"))
            self.assertFalse(cloud.is_expected_model("aliceai-llm"))
            self.assertFalse(cloud.is_expected_model("gpt://aliceai-llm/latest"))
            self.assertFalse(cloud.is_expected_model("gpt://aliceai-llm-flash/rc"))
            self.assertFalse(cloud.is_expected_model("gpt://another-folder/aliceai-llm-flash/latest"))
        with patch.dict(os.environ, dict(settings, YANDEX_MODEL_URI=f"gpt://{folder}/test-model/rc"), clear=True):
            cloud = YandexCloud.from_env()
            self.assertEqual(f"gpt://{folder}/test-model/rc", cloud.model)
            self.assertTrue(cloud.is_expected_model("test-model/rc"))
            self.assertFalse(cloud.is_expected_model("test-model/latest"))
            self.assertFalse(cloud.is_expected_model("gpt://test-model/rc"))
            self.assertFalse(cloud.is_expected_model("gpt://aliceai-llm-flash/latest"))
        with patch.dict(os.environ, dict(settings, YANDEX_MODEL_URI="gpt://another-folder/model"), clear=True):
            with self.assertRaises(ValueError):
                YandexCloud.from_env()

    def test_ocr_uses_documented_endpoint(self):
        cloud = YandexCloud("test-folder", "key-for-test")
        response = {"result": {"textAnnotation": {"fullText": TEXT}}}
        with patch("cloud.subprocess.run", return_value=subprocess.CompletedProcess(
            [], 0, json.dumps(response).encode() + b"\n200",
        )) as curl:
            self.assertEqual(TEXT, cloud.recognize(b"PDF fixture", "application/pdf", monotonic() + 10))
        self.assertEqual("https://ai.api.cloud.yandex.net/ocr/v1/recognizeText", curl.call_args.args[0][-1])

    def test_request_uses_protected_key_and_bounded_transport(self):
        cloud = YandexCloud("test-folder", "key-for-test")
        def execute(args, **options):
            self.assertNotIn("key-for-test", " ".join(args))
            self.assertIn(b"Authorization: Api-Key key-for-test", options["input"])
            self.assertIn(b"x-data-logging-enabled: false", options["input"])
            self.assertEqual(str(options["pass_fds"][0]), args[-2].split("/")[-1])
            with os.fdopen(os.dup(options["pass_fds"][0]), "rb") as body:
                self.assertEqual({"abc": "def"}, json.load(body))
            self.assertLessEqual(float(args[args.index("--max-time") + 1]), 3)
            return subprocess.CompletedProcess(args, 0, b'{"ok":true}\n200')
        with patch("cloud.subprocess.run", side_effect=execute):
            self.assertEqual({"ok": True}, cloud.post("/test", {"abc": "def"}, monotonic() + 3, 10))

    def test_transport_timeout_and_429(self):
        cloud = YandexCloud("test-folder", "key-for-test")
        for code, stdout, status in ((28, b"", 504), (0, b"{}\n429", 503), (0, b"{}\n403", 502)):
            with self.subTest(status=status):
                with patch("cloud.subprocess.run", return_value=subprocess.CompletedProcess([], code, stdout)):
                    with self.assertRaises(CloudError) as caught:
                        cloud.post("/test", {}, monotonic() + 3, 10)
                self.assertEqual(status, caught.exception.status)


class RenderTests(unittest.TestCase):
    def test_both_templates_keep_working(self):
        for kind in SPECIFIC:
            with self.subTest(kind=kind):
                fields = dict.fromkeys(COMMON | SPECIFIC[kind], "Учебное значение")
                fields.update(contract_date="2026-11-29", phone="")
                with ZipFile(BytesIO(render(kind, fields))) as result:
                    xml = result.read("word/document.xml").decode()
                self.assertNotIn("{{", xml)
                self.assertIn("«29» ноября 2026 г.", xml)
                self.assertIn("Учебное значение", xml)


class ServiceTests(unittest.TestCase):
    def test_handler_exposes_schema_and_safe_failure(self):
        cloud = YandexCloud("test-folder", "key-for-test")
        handler = Handler.__new__(Handler)
        handler.adapter = AliceAdapter(cloud)
        handler.path = "/extract"
        body = json.dumps({"kind": "ip", "source": {"text": TEXT}}).encode()
        handler.headers = Message()
        handler.headers["Content-Type"] = "application/json"
        handler.headers["Content-Length"] = str(len(body))
        handler.headers["Authorization"] = "Bearer fake-test-token"
        fields = dict.fromkeys(COMMON | SPECIFIC["ip"], "")
        response = {"model": cloud.model, "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(fields)}},
        ]}
        with patch("server.TOKEN", "fake-test-token"), patch.object(handler, "reply") as reply:
            handler.rfile = BytesIO(body)
            with patch.object(cloud, "post", return_value=response):
                handler.do_POST()
            status, payload = reply.call_args.args
            self.assertEqual(200, status)
            self.assertEqual({"mode", "fields", "missing", "errors"}, payload.keys())
            self.assertEqual("yandex", payload["mode"])
            self.assertEqual(fields, payload["fields"])

            handler.rfile = BytesIO(body)
            message = "Истекло время ожидания Яндекс."
            with patch.object(cloud, "post", side_effect=CloudError(message, 504)):
                handler.do_POST()
            reply.assert_called_with(504, {"error": message})


if __name__ == "__main__":
    unittest.main()
