from base64 import b64encode
import json
import os
import re
import subprocess
from tempfile import TemporaryFile
from time import monotonic

from .audit import cloud_event

HOST = "https://ai.api.cloud.yandex.net"
DEFAULT_MODEL = "aliceai-llm-flash"
OCR_PATH = "/ocr/v1/recognizeText"
COMPLETIONS_PATH = "/v1/chat/completions"


class CloudError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


class InvalidCloudResponse(ValueError):
    pass


class YandexCloud:
    def __init__(self, folder_id, api_key, model_uri=None):
        self.folder_id = folder_id
        self.api_key = api_key
        self.model = model_uri or f"gpt://{folder_id}/{DEFAULT_MODEL}"

    @classmethod
    def from_env(cls):
        folder = os.environ.get("YANDEX_FOLDER_ID", "")
        key = os.environ.get("YANDEX_API_KEY", "")
        if not re.fullmatch(r"[a-z0-9]{20}", folder) or not re.fullmatch(r"[A-Za-z0-9_.-]+", key):
            raise ValueError("Set YANDEX_FOLDER_ID and YANDEX_API_KEY in .env.")
        model_uri = os.environ.get("YANDEX_MODEL_URI") or None
        if model_uri and not re.fullmatch(rf"gpt://{folder}/[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*)?", model_uri):
            raise ValueError("Set YANDEX_MODEL_URI to a model URI in YANDEX_FOLDER_ID.")
        return cls(folder, key, model_uri)

    def is_expected_model(self, model):
        if not isinstance(model, str):
            return False
        # Accept the configured URI or the same model name without the folder prefix.
        # Explicit versions must match. An unversioned URI can resolve to /latest.
        prefix = f"gpt://{self.folder_id}/"
        expected = self.model.removeprefix(prefix)
        # Chat Completions reports the latest Alice Flash URI without a folder ID.
        if expected == DEFAULT_MODEL and model == f"gpt://{DEFAULT_MODEL}/latest":
            return True
        actual = model.removeprefix(prefix)
        if "/" not in expected:
            actual = actual.removesuffix("/latest")
        return actual == expected

    def post(self, path, payload, deadline, timeout):
        remaining = min(deadline - monotonic(), timeout)
        if remaining <= 0:
            cloud_event(path, "deadline_exceeded")
            raise CloudError("Истекло время распознавания реквизитов.", 504)

        # Pass the key over stdin and the body through a private descriptor.
        # curl enforces the total timeout, including connection and response reads.
        config = (
            f'header = "Authorization: Api-Key {self.api_key}"\n'
            f'header = "x-folder-id: {self.folder_id}"\n'
            f'header = "OpenAI-Project: {self.folder_id}"\n'
            'header = "x-data-logging-enabled: false"\n'
            'header = "Content-Type: application/json"\n'
        ).encode("ascii")
        with TemporaryFile() as body:
            body.write(json.dumps(payload, ensure_ascii=False).encode())
            body.seek(0)
            fd = body.fileno()
            try:
                result = subprocess.run(
                    ["curl", "--disable", "--config", "-", "--silent", "--noproxy", "*",
                     "--proto", "=https", "--connect-timeout", "3", "--max-time", f"{max(remaining, 0.001):.3f}",
                     "--max-filesize", "4194304", "--write-out", "\n%{http_code}",
                     "--data-binary", f"@/proc/self/fd/{fd}", HOST + path],
                    input=config, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    pass_fds=(fd,), timeout=remaining + 1, env={"PATH": "/usr/bin:/bin"},
                )
            except subprocess.TimeoutExpired:
                cloud_event(path, "transport_timeout")
                raise CloudError("Истекло время ожидания Яндекс.", 504) from None
            except OSError:
                cloud_event(path, "transport_error")
                raise CloudError("Не удалось подключиться к сервису Яндекс.") from None
        if result.returncode == 28:
            cloud_event(path, "transport_timeout")
            raise CloudError("Истекло время ожидания Яндекс.", 504)
        if result.returncode == 63:
            cloud_event(path, "response_too_large")
            raise InvalidCloudResponse
        data, _, status = result.stdout.rpartition(b"\n")
        http_status = int(status) if re.fullmatch(rb"[1-5][0-9]{2}", status) else None
        cloud_event(path, http_status or "transport_error", data[:4194304])
        if status == b"429":
            raise CloudError("Сервис Яндекс перегружен. Повторите попытку позже.", 503)
        if result.returncode or status != b"200":
            raise CloudError("Сервис Яндекс не смог обработать запрос.")
        try:
            return json.loads(data)
        except (ValueError, RecursionError):
            raise InvalidCloudResponse from None

    def recognize(self, blob, file_type, deadline):
        try:
            response = self.post(OCR_PATH, {
                "mimeType": file_type,
                "languageCodes": ["ru", "en"],
                "model": "page",
                "content": b64encode(blob).decode("ascii"),
            }, deadline, 10)
            annotation = response.get("result", response)["textAnnotation"]
            text = annotation.get("fullText", "")
            if not isinstance(text, str):
                raise InvalidCloudResponse
        except (InvalidCloudResponse, TypeError, KeyError, AttributeError):
            raise CloudError("Яндекс OCR вернул некорректный ответ.") from None
        return text
