from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import Mock, patch

from audit import CURRENT_REQUEST, DailyQuota
from cloud import COMPLETIONS_PATH, CloudError, YandexCloud
from fields import AliceAdapter
from registry import DaDataRegistry
from result_cache import CacheWaitExpired, ResultCache, cache_key
from server import Handler
from test_registry import API_KEY, INN, IP_INN, party, response

TOKEN = "test-contract-service-token"
MODEL_KEY = "test-model-api-key"
TEXT = "Учебные реквизиты"
DATE = "2026-10-15"


class ResultCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.clock = Mock(return_value=1000.0)
        self.cache = self.make_cache("model")

    def make_cache(self, name, ttl=20, max_bytes=1024 * 1024):
        return ResultCache(name, ttl, max_bytes, (TOKEN, MODEL_KEY, API_KEY), self.clock, self.state)

    def test_expiry_persistence_eviction_and_clear(self):
        cache = self.make_cache("model", max_bytes=26)
        load = Mock(side_effect=["a" * 10, "b" * 10, "c" * 10, "d" * 10, "e" * 30, "f"])
        first, second, third = (cache_key(number) for number in range(3))
        deadline = monotonic() + 10
        self.assertEqual("a" * 10, cache.get_or_create(first, deadline, load))
        self.clock.return_value += 1
        cache.get_or_create(second, deadline, load)
        self.clock.return_value += 1
        cache = self.make_cache("model", max_bytes=26)
        self.assertEqual("a" * 10, cache.get_or_create(first, deadline, load))
        self.assertEqual(2, load.call_count)
        cache.get_or_create(third, deadline, load)
        self.assertIsNone(cache.read(first, deadline))
        self.clock.return_value += 19
        self.assertIsNone(cache.read(second, deadline))
        self.assertEqual("c" * 10, cache.read(third, deadline))
        cache.get_or_create(first, deadline, load)
        self.assertEqual("e" * 30, cache.get_or_create(second, deadline, load))
        self.assertIsNone(cache.read(second, deadline))
        cache.clean(clear=True)
        self.assertEqual([], list(cache.directory.glob("*.json")))
        self.assertEqual("f", cache.get_or_create(first, deadline, load))

    def test_disabled_cache_and_secrets_leave_no_payloads(self):
        key = cache_key("request")
        for ttl, size in ((0, 1000), (100, 0)):
            cache = self.make_cache("model", ttl, size)
            load = Mock(return_value="public")
            for _ in range(2):
                cache.get_or_create(key, monotonic() + 10, load)
            self.assertEqual(2, load.call_count)
        for secret in (TOKEN, MODEL_KEY, API_KEY):
            self.cache.get_or_create(key, monotonic() + 10, lambda: {"field": secret})
        self.assertEqual([], list(self.cache.directory.glob("*.json")))

    def test_waiters_share_failure_and_obey_deadline(self):
        entered, release, shared = Event(), Event(), Event()

        def fail():
            entered.set()
            release.wait(5)
            raise CloudError("Учебный сбой")

        load = Mock(side_effect=fail)
        key = cache_key("request")

        def waiter():
            audit = Mock()
            audit.write.side_effect = lambda *args, **kwargs: shared.set()
            token = CURRENT_REQUEST.set(audit)
            try:
                return self.cache.get_or_create(key, monotonic() + 5, load)
            finally:
                CURRENT_REQUEST.reset(token)

        with ThreadPoolExecutor(2) as executor:
            owner = executor.submit(self.cache.get_or_create, key, monotonic() + 5, load)
            self.assertTrue(entered.wait(2))
            other = executor.submit(waiter)
            self.assertTrue(shared.wait(2))
            with self.assertRaises(CacheWaitExpired):
                self.cache.get_or_create(key, monotonic() + 0.02, load)
            release.set()
            for result in (owner, other):
                with self.assertRaises(CloudError):
                    result.result(2)
        load.assert_called_once()
        self.assertEqual("recovered", self.cache.get_or_create(key, monotonic() + 5, lambda: "recovered"))

    def test_separate_instances_share_one_persisted_result(self):
        other = self.make_cache("model")
        key = cache_key("request")
        entered, release = Event(), Event()

        def work():
            entered.set()
            release.wait(5)
            return {"a": "b"}

        load = Mock(side_effect=work)
        with ThreadPoolExecutor(2) as executor:
            first = executor.submit(self.cache.get_or_create, key, monotonic() + 5, load)
            self.assertTrue(entered.wait(2))
            second = executor.submit(other.get_or_create, key, monotonic() + 5, load)
            release.set()
            self.assertEqual(first.result(2), second.result(2))
        load.assert_called_once()


class ExtractionCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.quota = DailyQuota(self.state / "quota.sqlite3", 1)
        self.model_cache = ResultCache("model", 86400, 100000, (MODEL_KEY, TOKEN), state=self.state)
        self.registry_clock = Mock(return_value=1000.0)
        self.dadata_cache = ResultCache("dadata", 10, 100000, (API_KEY,), self.registry_clock, self.state)
        self.registry = DaDataRegistry(API_KEY, self.dadata_cache)
        self.cloud = YandexCloud("test-folder", MODEL_KEY)
        self.addCleanup(patch.stopall)
        patch("server.TOKEN", TOKEN).start()

    def request(self, source=None, kind="ooo"):
        handler = Handler.__new__(Handler)
        handler.path = "/extract"
        handler.adapter = AliceAdapter(self.cloud)
        handler.model_cache = self.model_cache
        handler.quota = self.quota
        handler.registry = self.registry
        handler.headers = Message()
        handler.headers["Content-Type"] = "application/json"
        handler.headers["Authorization"] = "Bearer " + TOKEN
        body = json.dumps({"kind": kind, "source": source or {"text": TEXT}}).encode()
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile = BytesIO(body)
        handler.reply = Mock()
        handler.do_POST()
        return handler.reply.call_args.args

    @staticmethod
    def completion(path, payload, deadline, timeout):
        if path != COMPLETIONS_PATH:
            raise AssertionError(path)
        properties = payload["response_format"]["json_schema"]["schema"]["properties"]
        fields = dict.fromkeys(properties, "")
        fields.update(contract_date=DATE, inn=INN if "kpp" in fields else IP_INN)
        return {"model": payload["model"], "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(fields)}},
        ]}

    def test_repeat_does_not_run_ocr_or_model_and_registry_refreshes_after_expiry(self):
        moments = [datetime(2026, 11, 24, tzinfo=timezone.utc), datetime(2026, 11, 25, tzinfo=timezone.utc)]
        source = {"name": "source.pdf", "mime": "application/pdf", "base64": b64encode(b"fixture").decode()}
        newer = party(address={"value": "Новый учебный адрес"}, raw_private="raw registry marker")
        with patch.object(self.cloud, "post", side_effect=self.completion) as model, \
                patch("fields.extract_text", return_value=TEXT) as ocr_pipeline, \
                patch("registry.subprocess.run", side_effect=[response(party()), response(newer)]) as registry, \
                patch("registry.datetime") as dates:
            dates.now.side_effect = moments
            status, first = self.request(source)
            self.assertEqual(200, status)
            status, repeated = self.request(dict(reversed(tuple(source.items()))))
            self.assertEqual(200, status)
            self.assertEqual(moments[0].isoformat(), repeated["registry"]["fetched_at"])
            self.assertEqual(first["registry_fields"], repeated["registry_fields"])
            self.assertEqual(DATE, repeated["fields"]["contract_date"])
            self.assertNotEqual(first["comparison_token"], repeated["comparison_token"])
            self.registry_clock.return_value += 10
            status, refreshed = self.request(source)
            self.assertEqual(200, status)
            self.assertEqual(moments[1].isoformat(), refreshed["registry"]["fetched_at"])
            self.assertEqual("Новый учебный адрес", refreshed["fields"]["address"])
            self.assertEqual("DaData", refreshed["registry"]["source"])
            self.assertEqual(DATE, refreshed["fields"]["contract_date"])
            self.assertEqual(429, self.request({"text": TEXT + " отличающийся"})[0])
        model.assert_called_once()
        ocr_pipeline.assert_called_once()
        self.assertEqual(2, registry.call_count)
        for cache, forbidden in ((self.model_cache, (TEXT, TOKEN, MODEL_KEY)),
                                 (self.dadata_cache, (API_KEY, "raw registry marker"))):
            for record in cache.directory.glob("*.json"):
                self.assertRegex(record.name, r"^[0-9a-f]{64}\.json$")
                for value in forbidden:
                    self.assertNotIn(value, record.read_text())

    def test_file_text_kind_and_model_version_change_cache_key(self):
        self.quota.limit = 0
        self.registry = DaDataRegistry()
        source = {"name": "one.txt", "mime": "text/plain", "base64": "dGVzdA==", "text": TEXT}
        with patch.object(self.cloud, "post", side_effect=self.completion) as model:
            self.assertEqual(200, self.request(source)[0])
            self.assertEqual(200, self.request({**source, "name": "two.txt"})[0])
            self.assertEqual(1, model.call_count)
            for change in ({"text": TEXT + " ещё"}, {"base64": "dGVzdAo="}):
                self.assertEqual(200, self.request({**source, **change})[0])
            self.assertEqual(200, self.request(source, "ip")[0])
            self.cloud.model += "/next"
            self.assertEqual(200, self.request(source)[0])
            with patch("server.EXTRACTION_VERSION", 2):
                self.assertEqual(200, self.request(source)[0])
            self.assertEqual(6, model.call_count)

    def test_ocr_error_keeps_quota_and_incomplete_model_response_is_not_saved(self):
        self.registry = DaDataRegistry()
        with patch("fields.extract_text", side_effect=CloudError("OCR failed")), \
                patch.object(self.cloud, "post") as model:
            self.assertEqual(502, self.request()[0])
        model.assert_not_called()
        self.assertTrue(self.quota.available())
        incomplete = {"model": self.cloud.model, "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps({"inn": INN})}},
        ]}
        with patch.object(self.cloud, "post", return_value=incomplete) as model:
            self.assertEqual(502, self.request()[0])
            self.assertEqual(2, model.call_count)
            self.assertEqual(429, self.request()[0])
            self.assertEqual(2, model.call_count)
        self.quota.limit = 0
        with patch.object(self.cloud, "post", side_effect=self.completion) as model:
            self.assertEqual(200, self.request()[0])
            self.assertEqual(200, self.request()[0])
            model.assert_called_once()

    def test_parallel_identical_and_distinct_inputs_share_atomic_quota(self):
        self.registry = DaDataRegistry()
        started, release = Event(), Event()

        def complete(*args):
            started.set()
            release.wait(5)
            return self.completion(*args)

        with patch.object(self.cloud, "post", side_effect=complete) as model, ThreadPoolExecutor(7) as executor:
            winner = executor.submit(self.request)
            self.assertTrue(started.wait(2))
            repeats = [executor.submit(self.request) for _ in range(4)]
            distinct = executor.submit(self.request, {"text": TEXT + " другой документ"})
            self.assertEqual(429, distinct.result(2)[0])
            release.set()
            self.assertEqual(200, winner.result(2)[0])
            for repeat in repeats:
                self.assertEqual(200, repeat.result(2)[0])
        model.assert_called_once()

    def test_registry_coalesces_success_and_separates_lookup_parameters(self):
        entered, release = Event(), Event()

        def transport(*args, **kwargs):
            entered.set()
            release.wait(5)
            return response()

        def lookup(kind="ooo", inn=INN):
            return self.registry.enrich(kind, {"inn": inn}, monotonic() + 5)

        with patch("registry.subprocess.run", side_effect=transport) as api, ThreadPoolExecutor(3) as executor:
            first = executor.submit(lookup)
            self.assertTrue(entered.wait(2))
            second = executor.submit(lookup)
            release.set()
            self.assertEqual(first.result(2), second.result(2))
            self.assertEqual("not_found", lookup()[1]["status"])
            api.assert_called_once()
            self.assertEqual("not_found", lookup("ip", IP_INN)[1]["status"])
            with patch.object(self.registry, "query_body", return_value={"query": INN, "count": 1, "type": "LEGAL"}):
                self.assertEqual("not_found", lookup()[1]["status"])
            self.assertEqual(3, api.call_count)

    def test_registry_errors_are_retried_and_status_is_preserved(self):
        responses = [TimeoutExpired("curl", 1), response(status=403),
                     CompletedProcess([], 0, b"broken\n200"), response({"data": {}}),
                     response(party(), party(branch_type="BRANCH"))]
        with patch("registry.subprocess.run", side_effect=responses) as api:
            for expected in ("unavailable", "unavailable", "unavailable", "not_found", "ambiguous", "ambiguous"):
                fields, registry = self.registry.enrich("ooo", {"inn": INN}, monotonic() + 5)
                self.assertEqual(expected, registry["status"])
                self.assertEqual({}, fields)
            self.assertEqual(len(responses), api.call_count)


if __name__ == "__main__":
    unittest.main()
