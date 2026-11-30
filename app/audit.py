from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from fcntl import flock, LOCK_EX
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from time import time
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo("Europe/Moscow")
STATE = Path("/var/lib/terra-contract")
CURRENT_REQUEST = ContextVar("current_audit_request", default=None)
MAX_EVENTS = 2000
MAX_EVENT_BYTES = 16 * 1024 * 1024


class AuditUnavailable(Exception):
    pass


def integer_setting(name, default, minimum, maximum):
    value = os.getenv(name, str(default))
    if not re.fullmatch(r"[0-9]{1,10}", value) or not minimum <= int(value) <= maximum:
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}.")
    return int(value)


class DailyQuota:
    def __init__(self, path, limit, clock=None):
        self.path = path
        self.limit = limit
        self.clock = clock or (lambda: datetime.now(MOSCOW))
        with self.connection() as db:
            db.execute("CREATE TABLE IF NOT EXISTS quota (day TEXT PRIMARY KEY, count INTEGER NOT NULL)")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=3, isolation_level=None)
        try:
            yield db
        finally:
            db.close()

    def available(self):
        if not self.limit:
            return True
        with self.connection() as db:
            day = self.clock().astimezone(MOSCOW).date().isoformat()
            row = db.execute("SELECT count FROM quota WHERE day = ?", (day,)).fetchone()
            return not row or row[0] < self.limit

    def take(self):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            day = self.clock().astimezone(MOSCOW).date().isoformat()
            row = db.execute("SELECT count FROM quota WHERE day = ?", (day,)).fetchone()
            if self.limit and row and row[0] >= self.limit:
                return False
            db.execute("DELETE FROM quota WHERE day < ?", (day,))
            db.execute("INSERT INTO quota VALUES (?, 1) ON CONFLICT(day) DO UPDATE SET count = count + 1", (day,))
            db.commit()
            return True


class Journal:
    def __init__(self, directory, retain_days, max_bytes, secrets=()):
        self.directory = directory
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.retain_seconds = retain_days * 86400
        self.max_bytes = max_bytes
        self.secrets = tuple(secret.encode() for secret in secrets if secret)

    @contextmanager
    def locked(self):
        with (self.directory / ".lock").open("a") as lock:
            flock(lock, LOCK_EX)
            for stale in self.directory.glob(".pending-*"):
                stale.unlink()
            yield

    def prune(self, incoming_bytes=0, clear=False):
        now = time()
        entries = []
        for path in self.directory.glob("*.json"):
            stat = path.stat()
            if clear or now - stat.st_mtime >= self.retain_seconds:
                path.unlink()
            else:
                entries.append((stat.st_mtime_ns, path, stat.st_size))
        total = sum(size for _, _, size in entries)
        count = len(entries) + bool(incoming_bytes)
        for _, path, size in sorted(entries):
            if total + incoming_bytes <= self.max_bytes and count <= MAX_EVENTS:
                break
            path.unlink()
            total -= size
            count -= 1

    def clean(self, clear=False):
        with self.locked():
            self.prune(clear=clear)

    def contains_secret(self, data):
        return any(secret in data for secret in self.secrets)

    def redact(self, data):
        for secret in self.secrets:
            placeholder = b"[redacted]" if len(secret) >= 10 else b"*" * len(secret)
            data = data.replace(secret, placeholder)
        return data

    def redact_values(self, value):
        if isinstance(value, str):
            # Surrogate escapes can occur in malformed input preserved for troubleshooting.
            return self.redact(value.encode("utf-8", errors="surrogatepass")).decode("utf-8", errors="surrogatepass")
        if isinstance(value, dict):
            return {key: entry if key == "base64" else self.redact_values(entry) for key, entry in value.items()}
        if isinstance(value, list):
            return [self.redact_values(entry) for entry in value]
        return value

    def write(self, request_id, sequence, event, data):
        entry = {"time": datetime.now(MOSCOW).isoformat(timespec="milliseconds"),
                 "request_id": request_id, "sequence": sequence, "event": event, **self.redact_values(data)}
        try:
            encoded = json.dumps(entry, ensure_ascii=False).encode("utf-8", errors="backslashreplace")
            if len(encoded) > min(MAX_EVENT_BYTES, self.max_bytes):
                raise AuditUnavailable
            with self.locked():
                self.prune(len(encoded))
                path = self.directory / f"{request_id}-{sequence:03d}.json"
                with NamedTemporaryFile(dir=self.directory, prefix=".pending-", delete=False) as pending:
                    pending.write(encoded)
                    pending.flush()
                    os.fsync(pending.fileno())
                os.replace(pending.name, path)
        except OSError as exc:
            raise AuditUnavailable from exc


class RequestAudit:
    def __init__(self, journal, request_id):
        self.journal = journal
        self.request_id = request_id
        self.sequence = 0

    def write(self, event, **data):
        self.sequence += 1
        self.journal.write(self.request_id, self.sequence, event, data)

    def request_body(self, payload):
        source = payload.get("source")
        if source and "base64" in source and self.journal.secrets:
            try:
                blob = b64decode(source["base64"], validate=True)
            except (Base64Error, ValueError):
                source.pop("base64")
                source["file_omitted"] = "invalid_base64"
            else:
                if self.journal.contains_secret(blob):
                    source.pop("base64")
                    source["file_omitted"] = "configured_secret"
        self.write("request_body", body=payload)


def cloud_event(path, status, body=None):
    audit = CURRENT_REQUEST.get()
    if audit is not None:
        if body is not None:
            body = audit.journal.redact(body)
            try:
                text = body.decode("utf-8")
            except UnicodeError:
                body = document_body(body)
            else:
                # Preserve malformed replies, even when JSON escaping would exceed the event limit.
                if len(json.dumps(text, ensure_ascii=False).encode()) > MAX_EVENT_BYTES // 2:
                    body = document_body(body)
                else:
                    body = text
        audit.write("cloud_response", endpoint=path, status=status, body=body)


def document_body(document):
    return {"base64": b64encode(document).decode("ascii")}


def open_journal(state=STATE):
    days = integer_setting("AUDIT_RETENTION_DAYS", 14, 1, 365)
    size = integer_setting("AUDIT_MAX_MIB", 256, 16, 2048) * 1024 * 1024
    return Journal(state / "audit", days, size,
                   (os.getenv("CONTRACT_SERVICE_TOKEN"), os.getenv("YANDEX_API_KEY"), os.getenv("DADATA_API_KEY")))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Remove expired or all audit events.")
    parser.add_argument("action", choices=("prune", "clear"))
    args = parser.parse_args()
    os.umask(0o077)
    open_journal().clean(clear=args.action == "clear")
