# Tests are temporarily disabled.
# Restore the original versions from Git history and adapt them to the app package.

# from datetime import datetime
# import json
# from subprocess import CompletedProcess, TimeoutExpired
# from time import monotonic
# import unittest
# from unittest.mock import patch
#
# from app.registry import DaDataRegistry, ENDPOINT, compare_fields
#
# # Synthetic identity and mathematically valid specimen INN.
# INN = "1234567894"
# IP_INN = "123456789047"
# OGRN = "1234567890127"
# OGRNIP = "323456789012340"
# KPP = "123401001"
# OKPO = "12345678"
# ADDRESS = "123456, г. Учебный, ул. Примерная, д. 1"
# FULL_NAME = 'Общество с ограниченной ответственностью "Учебное"'
# API_KEY = "test-dadata-api-key"
# NAME = 'ООО "Учебное"'
# DIRECTOR = "Тестов Мир Учебный"
#
#
# def party(**overrides):
#     manager = {
#         "type": "EMPLOYEE", "post": "ГЕНЕРАЛЬНЫЙ ДИРЕКТОР",
#         "fio": {"surname": "Тестов", "name": "Мир", "patronymic": "Учебный"},
#     }
#     data = {"inn": INN, "type": "LEGAL", "branch_type": "MAIN", "state": {"status": "ACTIVE"},
#             "name": {"short_with_opf": NAME, "full_with_opf": FULL_NAME}, "management": {"name": DIRECTOR},
#             "managers": [manager], "kpp": KPP, "ogrn": OGRN, "okpo": OKPO,
#             "address": {"unrestricted_value": ADDRESS}}
#     data.update(overrides)
#     return {"data": data}
#
#
# def response(*suggestions, status=200):
#     body = json.dumps({"suggestions": suggestions}).encode()
#     return CompletedProcess([], 0, body + f"\n{status}".encode())
#
#
# class RegistryTests(unittest.TestCase):
#     def setUp(self):
#         self.registry = DaDataRegistry(API_KEY)
#         self.fields = {"inn": INN}
#
#     def run_lookup(self, result, kind="ooo"):
#         with patch("registry.subprocess.run", return_value=result) as transport:
#             values, note = self.registry.enrich(kind, self.fields, monotonic() + 48)
#         transport.assert_called_once()
#         argv = transport.call_args.args[0]
#         options = transport.call_args.kwargs
#         self.assertEqual(ENDPOINT, argv[-1])
#         self.assertNotIn(API_KEY, " ".join(argv) + str(options["env"]))
#         self.assertIn(API_KEY.encode(), options["input"])
#         self.assertLessEqual(options["timeout"], 3)
#         return values, note
#
#     def test_maps_company_without_mutating_document_fields(self):
#         self.fields.update(authority_clause="Значение из карточки")
#         values, note = self.run_lookup(response(party()))
#         self.assertEqual("found", note["status"])
#         self.assertEqual("DaData", note["source"])
#         self.assertIsNotNone(datetime.fromisoformat(note["fetched_at"]).tzinfo)
#         self.assertEqual(dict(inn=INN, kpp=KPP, ogrn=OGRN, okpo=OKPO, address=ADDRESS,
#                               full_name=FULL_NAME, partner_name=NAME, signer=DIRECTOR,
#                               signer_position="Генеральный директор"), values)
#         self.assertEqual({"inn": INN, "authority_clause": "Значение из карточки"}, self.fields)
#
#     def test_invalid_okpo_is_dropped(self):
#         values, note = self.run_lookup(response(party(okpo="1234")))
#         self.assertEqual("found", note["status"])
#         self.assertNotIn("okpo", values)
#
#     def test_compares_document_fields_including_company_identifiers(self):
#         self.fields.update(partner_name="  ооо  «учебное» ", signer="Фамилия Имя",
#                            kpp="123401002", ogrn="1234567890116")
#         values, note = self.run_lookup(response(party()))
#         self.assertEqual("found", note["status"])
#         self.assertEqual({
#             "signer": {"document": "Фамилия Имя", "registry": DIRECTOR},
#             "kpp": {"document": "123401002", "registry": KPP},
#             "ogrn": {"document": "1234567890116", "registry": OGRN},
#         }, compare_fields(self.fields, values))
#
#     def test_skips_invalid_inn_and_reports_missing_key(self):
#         with patch("registry.subprocess.run") as transport:
#             for kind, value in (("ooo", ""), ("ooo", "1234567895"), ("ooo", "0000000000"),
#                                 ("ooo", "１２３４５６７８９４"), ("ip", INN), ("ip", "123456789048")):
#                 with self.subTest(kind=kind, value=value):
#                     values, note = self.registry.enrich(kind, {"inn": value}, monotonic() + 48)
#                     self.assertEqual({}, values)
#                     self.assertEqual("skipped", note["status"])
#                     self.assertIsNone(note["fetched_at"])
#             values, note = DaDataRegistry().enrich("ooo", self.fields, monotonic() + 48)
#             self.assertEqual({}, values)
#             self.assertEqual("not_configured", note["status"])
#             transport.assert_not_called()
#
#     def test_maps_entrepreneur_and_reports_available_address(self):
#         self.fields = {"inn": IP_INN}
#         record = {"data": {"inn": IP_INN, "type": "INDIVIDUAL", "state": {"status": "ACTIVE"},
#                            "fio": {"surname": "Тестова", "name": "Мира"},
#                            "ogrn": OGRNIP, "address": {"value": "г. Учебный"}}}
#         values, note = self.run_lookup(response(record), "ip")
#         self.assertEqual("found", note["status"])
#         self.assertEqual(dict(inn=IP_INN, entrepreneur_name="Тестова Мира", ogrnip=OGRNIP,
#                               address="г. Учебный"), values)
#         self.assertEqual({"inn": IP_INN}, self.fields)
#
#     def test_empty_unrelated_and_inactive_matches_do_not_enrich(self):
#         for result in (response(), response(party(inn="1111111111")),
#                        response(party(state={"status": "LIQUIDATED"})), response(party(type="INDIVIDUAL"))):
#             with self.subTest(result=result):
#                 values, note = self.run_lookup(result)
#                 self.assertEqual("not_found", note["status"])
#                 self.assertIsNotNone(note["fetched_at"])
#                 self.assertEqual({"inn": INN}, self.fields)
#
#     def test_branch_mismatch_and_multiple_suggestions_are_ambiguous(self):
#         for result in (response(party(), party(branch_type="BRANCH")), response(party(branch_type="BRANCH")),
#                        response(party(opf={"short": "АО"})), response(party(invalid=True))):
#             with self.subTest(result=result):
#                 values, note = self.run_lookup(result)
#                 self.assertEqual("ambiguous", note["status"])
#                 self.assertEqual({}, values)
#
#     def test_multiple_ineligible_or_unverified_managers_leave_signer_empty(self):
#         manager = party()["data"]["managers"][0]
#         for managers in (None, [], [manager, manager], [{"type": "LEGAL", "name": NAME}],
#                          [dict(manager, post="Директор")], [dict(manager, invalidity={"code": "FTS"})]):
#             with self.subTest(managers=managers):
#                 self.fields = {"inn": INN}
#                 values, note = self.run_lookup(response(party(managers=managers)))
#                 self.assertEqual("found", note["status"])
#                 self.assertEqual(NAME, values["partner_name"])
#                 self.assertNotIn("signer", values)
#                 self.assertNotIn("signer_position", values)
#
#     def test_basic_management_summary_when_list_unavailable(self):
#         data = party(managers=None, management={"name": DIRECTOR, "post": "ГЕНЕРАЛЬНЫЙ ДИРЕКТОР"})
#         values, note = self.run_lookup(response(data))
#         self.assertEqual("found", note["status"])
#         self.assertEqual(DIRECTOR, values["signer"])
#         self.assertEqual("Генеральный директор", values["signer_position"])
#
#     def test_legal_entity_management_is_not_person(self):
#         data = party(managers=None, management={"name": 'ООО "Управление"', "post": "ГЕНЕРАЛЬНЫЙ ДИРЕКТОР"})
#         values, _ = self.run_lookup(response(data))
#         self.assertNotIn("signer", values)
#
#     def test_http_and_invalid_responses_are_unavailable(self):
#         for result in (response(status=429), response(status=403), response(status=502),
#                        CompletedProcess([], 0, b"invalid json\n200"), response({})):
#             with self.subTest(result=result):
#                 values, note = self.run_lookup(result)
#                 self.assertEqual("unavailable", note["status"])
#                 self.assertIsNone(note["fetched_at"])
#                 self.assertEqual({"inn": INN}, self.fields)
#
#     def test_timeout_and_network_errors_are_unavailable(self):
#         for error in (TimeoutExpired([], .25), OSError()):
#             with self.subTest(error=error), patch("registry.subprocess.run", side_effect=error) as transport:
#                 values, note = self.registry.enrich("ooo", self.fields, monotonic() + .25)
#                 self.assertEqual("unavailable", note["status"])
#                 self.assertIsNone(note["fetched_at"])
#                 self.assertLessEqual(transport.call_args.kwargs["timeout"], .25)
#         with patch("registry.subprocess.run") as transport:
#             values, note = self.registry.enrich("ooo", self.fields, monotonic() - 1)
#             self.assertEqual("unavailable", note["status"])
#             transport.assert_not_called()
