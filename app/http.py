"""HTTP transport: authentication, request limits, routing, and error mapping."""

from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import sqlite3
import sys
from threading import BoundedSemaphore
from time import monotonic
from uuid import uuid4

from .audit import AuditUnavailable, CURRENT_REQUEST, RequestAudit, document_body
from .auth import actor
from .cache import CacheWaitExpired
from .cloud import DEFAULT_MODEL, CloudError
from .config import SANDBOX_MODE, STATIC_DIR, TOKEN
from .documents import MAX_FILE, MAX_TEXT, MIME
from .fields import SPECIFIC, universal_extraction_schema
from .prompts import extraction_prompt
from .service import Response

MAX_REQUEST = 4 * ((MAX_FILE + 2) // 3) + 6 * MAX_TEXT + 16384
MAX_RENDER_REQUEST = 256 * 1024
SLOTS = BoundedSemaphore(8)
UNAVAILABLE = {"error": "Сервис договоров временно недоступен. Повторите попытку позже."}
ACTIONS = ("/extract", "/render")


def local_sandbox_request(headers):
    # The sandbox is a local tool. Accept it only through a loopback host name;
    # other containers reach the service by its Compose name and keep the token check.
    host = headers.get("Host", "").strip().lower()
    return SANDBOX_MODE and re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?", host) is not None


def sandbox_page():
    folder = os.environ.get("YANDEX_FOLDER_ID", "")
    defaults = {
        "prompt": extraction_prompt(),
        "schema": universal_extraction_schema(),
        "model": os.environ.get("YANDEX_MODEL_URI") or (
            f"gpt://{folder}/{DEFAULT_MODEL}" if folder else DEFAULT_MODEL),
    }
    # Escape a closing tag so a prompt can never terminate the inline script block.
    script = json.dumps(defaults, ensure_ascii=False).replace("</", "<\\/")
    page = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    return page.replace("__DEFAULTS__", script).encode("utf-8")


def allowed_actions():
    return ACTIONS + (("/sandbox", "/sandbox/extract") if SANDBOX_MODE else ())


class Handler(BaseHTTPRequestHandler):
    service = None
    journal = None
    request_id = None

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *_):
        pass  # Payloads, query strings and request headers may contain sensitive data.

    def reply(self, status, data, mime="application/json; charset=utf-8"):
        if mime.startswith("application/json"):
            data = json.dumps(data, ensure_ascii=True).encode("ascii")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if self.request_id:
            self.send_header("X-Request-ID", self.request_id)
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not local_sandbox_request(self.headers) or self.path not in ("/sandbox", "/sandbox/"):
            self.reply(404, {"error": "Действие не найдено."})
            return
        try:
            page = sandbox_page()
        except OSError:
            self.reply(503, {"error": "Страница песочницы недоступна."})
            return
        self.reply(200, page, "text/html; charset=utf-8")

    def do_POST(self):
        if not (self.path in ("/sandbox", "/sandbox/extract") and local_sandbox_request(self.headers)):
            auth = self.headers.get_all("Authorization", [])
            if not TOKEN or len(auth) != 1 or not compare_digest(auth[0].encode(), ("Bearer " + TOKEN).encode()):
                self.reply(403, {"error": "Доступ закрыт."})
                return
        self.request_id = uuid4().hex
        audit = RequestAudit(self.journal, self.request_id) if self.journal is not None else None
        context = CURRENT_REQUEST.set(audit)
        mime = "application/json; charset=utf-8"
        try:
            try:
                user = actor(self.headers)
            except ValueError as exc:
                if audit:
                    audit.write("request_started", action=self.action, actor=None)
                response = Response(400, {"error": str(exc)})
            else:
                if audit:
                    audit.write("request_started", action=self.action, actor=user)
                response = self.process(audit)
            if audit:
                body = response.data
                if response.mime == MIME[".docx"]:
                    body = {"file_omitted": "configured_secret"} if response.document_has_secret else document_body(response.data)
                elif isinstance(response.data, dict) and "comparison_token" in response.data:
                    body = {key: value for key, value in response.data.items() if key != "comparison_token"}
                audit.write("result", status=response.status, mime=response.mime, body=body)
        except AuditUnavailable:
            print("Contract audit write failed.", file=sys.stderr)
            response = Response(503, UNAVAILABLE)
        finally:
            CURRENT_REQUEST.reset(context)
        try:
            if response.mime.startswith("application/json"):
                self.reply(response.status, response.data)
            else:
                self.reply(response.status, response.data, response.mime)
        except OSError:
            if audit:
                try:
                    audit.write("response_write_failed", status=response.status)
                except AuditUnavailable:
                    print("Contract audit write failed.", file=sys.stderr)

    @property
    def action(self):
        return self.path if self.path in allowed_actions() else "unknown"

    def process(self, audit):
        mime = "application/json; charset=utf-8"
        try:
            if self.path not in allowed_actions():
                return Response(404, {"error": "Действие не найдено."})
            if self.headers.get("Content-Type", "").lower() != "application/json":
                return Response(415, {"error": "Ожидаются данные JSON."})
            lengths = self.headers.get_all("Content-Length", [])
            if self.headers.get_all("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,9}", lengths[0]):
                return Response(400, {"error": "Неверный размер запроса."})
            length = int(lengths[0])
            if not 0 < length <= (MAX_RENDER_REQUEST if self.path == "/render" else MAX_REQUEST):
                return Response(413, {"error": "Превышен размер запроса."})
            data = bytearray()
            deadline = monotonic() + 10
            while len(data) < length:
                if monotonic() >= deadline:
                    raise TimeoutError
                piece = self.rfile.read1(min(length - len(data), 65536))
                if not piece:
                    raise ValueError("Запрос прочитан частично.")
                data.extend(piece)
            payload = json.loads(data)
            if self.path == "/sandbox":
                return self.service.sandbox(payload, audit)
            if self.path == "/sandbox/extract":
                return self.service.sandbox_extract(payload)
            if not isinstance(payload, dict):
                raise ValueError("Неверный формат запроса.")
            if self.path == "/extract":
                if set(payload) not in ({"source"}, {"kind", "source"}):
                    raise ValueError("Неверный формат запроса.")
                if "kind" in payload and (not isinstance(payload["kind"], str)
                                          or payload["kind"] not in SPECIFIC):
                    raise ValueError("Неверный формат запроса.")
                return self.service.extract(payload["source"], monotonic() + 48, audit)
            return self.service.render(payload, audit)
        except CloudError as exc:
            return Response(exc.status, {"error": str(exc)}, mime)
        except TimeoutError:
            return Response(408, {"error": "Истекло время чтения запроса."}, mime)
        except (json.JSONDecodeError, UnicodeError, RecursionError):
            return Response(400, {"error": "Некорректный JSON."}, mime)
        except ValueError as exc:
            return Response(422, {"error": str(exc)}, mime)
        except AuditUnavailable:
            raise
        except CacheWaitExpired:
            return Response(504, {"error": "Истекло время ожидания распознавания реквизитов."}, mime)
        except (OSError, sqlite3.Error):
            print("Contract state storage failed.", file=sys.stderr)
            return Response(503, UNAVAILABLE, mime)
        except Exception:
            return Response(500, {"error": "Ошибка формирования договора."}, mime)


class Server(ThreadingHTTPServer):
    def process_request(self, request, address):
        if not SLOTS.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except Exception:
            SLOTS.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            SLOTS.release()
