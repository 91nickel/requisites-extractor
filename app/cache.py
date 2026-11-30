from concurrent.futures import Future, wait
from contextlib import contextmanager
from fcntl import flock, LOCK_EX, LOCK_NB
from hashlib import sha256
import json
import os
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic, sleep, time

from .audit import CURRENT_REQUEST, STATE, integer_setting

MAX_ENTRIES = 10000


class CacheWaitExpired(Exception):
    pass


def canonical_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def cache_key(*parts):
    return sha256(canonical_json(parts)).hexdigest()


class ResultCache:
    def __init__(self, name, ttl, max_bytes, secrets=(), clock=time, state=STATE):
        self.name = name
        self.ttl = ttl
        self.max_bytes = max_bytes
        self.clock = clock
        self.flights = {}
        self.flights_lock = Lock()
        self.secrets = tuple(secret.encode() for secret in secrets if secret)
        self.directory = state / (name + "-cache")
        self.directory.mkdir(mode=0o700, exist_ok=True)

    @contextmanager
    def locked(self, name, deadline):
        fd = os.open(self.directory / name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "rb") as lock:
            while True:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise CacheWaitExpired
                try:
                    flock(lock, LOCK_EX | LOCK_NB)
                    break
                except BlockingIOError:
                    sleep(min(0.025, remaining))
            yield

    def read(self, key, deadline):
        with self.locked(".storage", deadline):
            path = self.directory / (key + ".json")
            try:
                if self.clock() - path.stat().st_mtime < self.ttl:
                    return json.loads(path.read_bytes())
            except FileNotFoundError:
                return None
            except (ValueError, RecursionError):
                pass
            path.unlink()
            return None

    def prune(self, incoming=0, reserve_entry=False, clear=False):
        for path in self.directory.glob(".pending-*"):
            path.unlink()
        now = self.clock()
        items = []
        for path in self.directory.glob("*.json"):
            stat = path.stat()
            if clear or now - stat.st_mtime >= self.ttl:
                path.unlink()
            else:
                items.append((stat.st_mtime_ns, path, stat.st_size))
        size = sum(item[2] for item in items)
        count = len(items) + reserve_entry
        for _, path, item_size in sorted(items):
            if size + incoming <= self.max_bytes and count <= MAX_ENTRIES:
                break
            path.unlink()
            size -= item_size
            count -= 1

    def write(self, key, value, deadline):
        encoded = canonical_json(value)
        # Check both JSON and its decoded Unicode spelling for configured credentials.
        unescaped = json.dumps(value, ensure_ascii=False).encode("utf-8", errors="backslashreplace")
        if len(encoded) > self.max_bytes or any(
            secret in encoded or secret in unescaped for secret in self.secrets
        ):
            return
        with self.locked(".storage", deadline):
            self.prune(len(encoded), reserve_entry=True)
            with NamedTemporaryFile(dir=self.directory, prefix=".pending-", delete=False) as pending:
                temporary = pending.name
                try:
                    pending.write(encoded)
                    pending.flush()
                    now = self.clock()
                    os.utime(temporary, (now, now))
                    os.replace(temporary, self.directory / (key + ".json"))
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)

    def clean(self, clear=False):
        with self.locked(".storage", monotonic() + 3):
            self.prune(clear=clear or not self.ttl or not self.max_bytes)

    def audit_event(self, status):
        audit = CURRENT_REQUEST.get()
        if audit is not None:
            audit.write("cache", cache=self.name, status=status)

    def get_or_create(self, key, deadline, load, cacheable=lambda value: value is not None):
        if not self.ttl or not self.max_bytes:
            self.audit_event("disabled")
            return load()
        with self.flights_lock:
            future = self.flights.get(key)
            if future is None:
                flight = self.flights[key] = Future()
        if future is not None:
            self.audit_event("shared")
            done, _ = wait((future,), timeout=max(0, deadline - monotonic()))
            if not done:
                raise CacheWaitExpired
            return future.result()
        try:
            value = self.load_or_read(key, deadline, load, cacheable)
            flight.set_result(value)
            return value
        except BaseException as exc:
            flight.set_exception(exc)
            raise
        finally:
            with self.flights_lock:
                del self.flights[key]

    def load_or_read(self, key, deadline, load, cacheable):
        # Keep the lock file names bounded. A worker crash releases its kernel locks.
        with self.locked(".flight-" + key[:2], deadline):
            value = self.read(key, min(deadline, monotonic() + 3))
            if value is not None and cacheable(value):
                self.audit_event("hit")
                return value
            self.audit_event("miss")
            value = load()
            if cacheable(value):
                self.write(key, value, min(deadline, monotonic() + 3))
            return value


def open_cache(name, state=STATE):
    prefix = name.upper() + "_CACHE_"
    ttl = integer_setting(prefix + "TTL_SECONDS", 86400, 0, 86400)
    size = integer_setting(prefix + "MAX_MIB", 256, 0, 1024) * 1024 ** 2
    secrets = (os.getenv(name, "") for name in ("CONTRACT_SERVICE_TOKEN", "YANDEX_API_KEY", "DADATA_API_KEY"))
    return ResultCache(name, ttl, size, secrets, state=state)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Maintain the contract extraction caches.")
    parser.add_argument("cache", choices=("model", "dadata"))
    parser.add_argument("action", choices=("prune", "clear"))
    args = parser.parse_args()
    os.umask(0o077)
    try:
        open_cache(args.cache).clean(clear=args.action == "clear")
    except (OSError, CacheWaitExpired):
        parser.exit(1, "Contract cache cleanup failed.\n")
    except ValueError as exc:
        parser.exit(1, str(exc) + "\n")
