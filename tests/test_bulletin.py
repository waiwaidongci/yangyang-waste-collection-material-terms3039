"""Contract tests for the placement bulletin (布点公报) feature.

Covers the task's hard invariants:

* 20 points x 100 appellations = 2000 vocabulary rows and the anchored margins
  (East 9, citywide paper-sack 15, East/paper-sack true count 4);
* report numbers freeze exact district x container counts and stay queryable
  after later withdrawals;
* the protected East/paper cell is only ever released as [0, 4] ("不足五处");
* folding every bulletin of one batch keeps 0..4 individually possible;
* fleet / procurement receive their exact margin tables;
* concurrent claims and same-order retries print once and never rewrite numbers;
* issuing from 2000 terms stays under 500 ms;
* CLI and HTTP entry points expose the same actions.
"""
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from service.application import Application
from service.domain import bulletin, workflow
from service.errors import ServiceError
from service.http_api import ApiServer
from service.scenario import load_steps, play
from tests import FIXTURE_DIRECTORY

ROOT = FIXTURE_DIRECTORY.parent
CANONICAL_ROLL = json.loads((FIXTURE_DIRECTORY / "placement-roll.json").read_text(encoding="utf-8"))
EAST_PAPER = ("east-quay", "paper-sack")
FULL_BUCKET = [0, 1, 2, 3, 4]


def east_paper_cell(result):
    return next(c for c in result["cells"]
                if c["region"] == EAST_PAPER[0] and c["container"] == EAST_PAPER[1])


class BulletinTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "bulletin.sqlite3"
        self.app = Application(self.path, workflow.configure, workflow.ACTIONS,
                               workflow.REPLAY_ACTIONS)

    def call(self, action, data=None, request_id=None):
        return self.app.dispatch(action, data or {}, request_id)[0]

    def stage_canonical(self):
        return self.call("stage-placement-roll", CANONICAL_ROLL)


class CanonicalRollTests(BulletinTestCase):
    def test_fixture_has_twenty_points_and_two_thousand_names(self):
        staged = self.stage_canonical()
        self.assertEqual(staged["point_count"], 20)
        self.assertEqual(staged["term_count"], 2000)
        self.assertEqual(staged["accepted_terms"], 2000)

    def test_anchored_margins_and_protected_cell_truth(self):
        self.stage_canonical()
        report = self.call("issue-placement-bulletin",
                           {"report_id": "PB-CANON", "batch_id": "CANON"})
        self.assertEqual(report["total_points"], 20)
        self.assertEqual(report["total_terms"], 2000)
        self.assertEqual(report["region_counts"]["east-quay"], 9)
        self.assertEqual(report["container_counts"]["paper-sack"], 15)
        self.assertEqual(east_paper_cell(report)["count"], 4)

    def test_protected_cell_is_range_zero_to_four_in_public_bulletin(self):
        self.stage_canonical()
        report = self.call("issue-placement-bulletin", {"batch_id": "PRIV"})
        public_cell = next(c for c in report["bulletin"]["cells"]
                           if c["region"] == EAST_PAPER[0] and c["container"] == EAST_PAPER[1])
        self.assertEqual(public_cell["range"], [0, 4])
        self.assertEqual(public_cell["possible_values"], FULL_BUCKET)
        self.assertEqual(public_cell["label_zh"], "不足五处")
        # The range envelope must not carry the hidden exact count.
        self.assertNotIn("count", public_cell)
        self.assertNotIn("point_count", public_cell)
        # Non-protected cells remain exact.
        east_plastic = next(c for c in report["bulletin"]["cells"]
                            if c["region"] == "east-quay" and c["container"] == "hard-plastics")
        self.assertEqual(east_plastic["disclosure"], "exact")
        self.assertEqual(east_plastic["count"], 2)

    def test_report_generation_from_2000_terms_is_under_500ms(self):
        self.stage_canonical()
        started = time.perf_counter()
        report = self.call("issue-placement-bulletin", {"batch_id": "PERF"})
        wall_ms = (time.perf_counter() - started) * 1000
        self.assertLess(wall_ms, 500, f"issue took {wall_ms:.1f} ms")
        self.assertLess(report["generation_ms"], 500)

    def test_report_is_frozen_and_readable_after_application_restart(self):
        self.stage_canonical()
        printed = self.call("issue-placement-bulletin", {"report_id": "PB-PERSIST"})
        reopened = Application(self.path, workflow.configure, workflow.ACTIONS,
                              workflow.REPLAY_ACTIONS)
        read_back = reopened.dispatch("read-placement-bulletin",
                                     {"report_id": "PB-PERSIST"})[0]
        self.assertEqual(read_back["report_id"], "PB-PERSIST")
        self.assertEqual(read_back["total_points"], printed["total_points"])
        self.assertEqual(east_paper_cell(read_back)["count"], 4)
        self.assertEqual(read_back["region_counts"]["east-quay"], 9)

    def test_unknown_report_number_is_404(self):
        with self.assertRaises(ServiceError) as caught:
            self.call("read-placement-bulletin", {"report_id": "PB-MISSING"})
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(caught.exception.code, "report_unknown")


class RoleViewTests(BulletinTestCase):
    def setUp(self):
        super().setUp()
        self.stage_canonical()

    def test_fleet_receives_exact_district_counts_without_cross_matrix(self):
        fleet = self.call("claim-placement-bulletin",
                          {"order_id": "fleet-order", "role": "fleet", "batch_id": "ROLES"})
        self.assertEqual(fleet["view"], "fleet")
        self.assertEqual(fleet["region_counts"],
                         {"east-quay": 9, "old-town": 4, "south-market": 2, "west-yard": 5})
        self.assertEqual(fleet["district_counts"], fleet["region_counts"])
        # Role margin view must not leak the exact protected cross cell.
        self.assertNotIn("cells", fleet)
        self.assertNotIn("point_roster", fleet)
        self.assertEqual(fleet["bulletin"]["protected"][0]["range"], [0, 4])

    def test_procurement_receives_exact_container_counts(self):
        procurement = self.call("claim-placement-bulletin",
                                {"order_id": "proc-order", "role": "procurement",
                                 "batch_id": "ROLES"})
        self.assertEqual(procurement["view"], "procurement")
        self.assertEqual(procurement["container_counts"],
                         {"glass-bell": 1, "hard-plastics": 2, "paper-sack": 15,
                          "residual": 1, "staffed-dropoff": 1})
        self.assertNotIn("cells", procurement)

    def test_read_view_selectors(self):
        report = self.call("issue-placement-bulletin",
                           {"report_id": "PB-VIEWS", "batch_id": "VIEWS"})
        rid = report["report_id"]
        public = self.call("read-placement-bulletin", {"report_id": rid, "view": "public"})
        self.assertEqual(public["view"], "public")
        self.assertEqual(public["protected"][0]["possible_values"], FULL_BUCKET)
        fleet = self.call("read-placement-bulletin", {"report_id": rid, "view": "fleet"})
        self.assertEqual(fleet["region_counts"]["east-quay"], 9)
        procurement = self.call("read-placement-bulletin",
                                {"report_id": rid, "view": "procurement"})
        self.assertEqual(procurement["container_counts"]["paper-sack"], 15)

    def test_unknown_role_is_rejected(self):
        with self.assertRaises(ServiceError) as caught:
            self.call("claim-placement-bulletin", {"role": "spy"})
        self.assertEqual(caught.exception.status, 422)


class BatchCompositionTests(BulletinTestCase):
    def test_folding_ranges_intersects(self):
        folded = bulletin.fold_claims([
            {"key": "east-quay/paper-sack", "range": [0, 4]},
            {"key": "east-quay/paper-sack", "range": [1, 4]},
        ])
        self.assertEqual(folded["possible"]["east-quay/paper-sack"], [1, 2, 3, 4])

    def test_every_bulletin_in_batch_keeps_zero_to_four_possible(self):
        self.stage_canonical()
        self.call("issue-placement-bulletin", {"batch_id": "BATCH-FOLD"})
        self.call("claim-placement-bulletin",
                  {"order_id": "fleet-1", "role": "fleet", "batch_id": "BATCH-FOLD"})
        self.call("claim-placement-bulletin",
                  {"order_id": "proc-1", "role": "procurement", "batch_id": "BATCH-FOLD"})
        # Same-order retry must not add another printed bulletin.
        self.call("claim-placement-bulletin",
                  {"order_id": "fleet-1", "role": "fleet", "batch_id": "BATCH-FOLD"})
        composition = self.call("compose-placement-batch", {"batch_id": "BATCH-FOLD"})
        self.assertEqual(composition["report_count"], 3)
        self.assertTrue(composition["composition_holds"])
        self.assertEqual(composition["east_paper_possible"], FULL_BUCKET)
        for entry in composition["folded"]:
            if entry["key"] == "east-quay/paper-sack":
                self.assertEqual(entry["range"], [0, 4])

    def test_inline_composition_accepts_bulletin_envelopes(self):
        result = self.call("compose-placement-batch", {"bulletins": [
            {"protected": [{"key": "east-quay/paper-sack", "range": [0, 4]}]},
            {"protected": [{"key": "east-quay/paper-sack", "range": [0, 4]}]},
        ]})
        self.assertEqual(result["mode"], "inline")
        self.assertEqual(result["east_paper_possible"], FULL_BUCKET)
        self.assertTrue(result["composition_holds"])

    def test_unknown_batch_is_404(self):
        with self.assertRaises(ServiceError) as caught:
            self.call("compose-placement-batch", {"batch_id": "NO-BATCH"})
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(caught.exception.code, "batch_unknown")


class LifecycleTests(BulletinTestCase):
    ROLL = {
        "roll_id": "lifecycle-roll",
        "points": [
            {"point_id": "solo-east-paper", "district": "east-quay",
             "container": "paper-sack", "terms": ["最后一个纸袋叫法"]},
            {"point_id": "west-paper", "district": "west-yard",
             "container": "paper-sack", "terms": ["西区纸袋名", "西区纸兜"]},
        ],
    }

    def test_withdraw_last_name_delists_next_issue_but_old_report_remains(self):
        self.call("stage-placement-roll", self.ROLL)
        first = self.call("issue-placement-bulletin",
                          {"report_id": "PB-OLD", "batch_id": "B1"})
        self.assertEqual(first["total_points"], 2)
        self.assertEqual(east_paper_cell(first)["count"], 1)

        withdrawn = self.call("withdraw-placement-term", {"point_id": "solo-east-paper"})
        self.assertEqual(withdrawn["removed_count"], 1)
        self.assertEqual(withdrawn["term_count"], 0)
        self.assertTrue(withdrawn["delisted"])

        second = self.call("issue-placement-bulletin",
                           {"report_id": "PB-NEW", "batch_id": "B2"})
        self.assertEqual(second["total_points"], 1)
        self.assertEqual(second["region_counts"], {"west-yard": 1})
        self.assertNotIn("east-quay", second["region_counts"])

        # The old report still answers with the original numbers.
        old = self.call("read-placement-bulletin", {"report_id": "PB-OLD"})
        self.assertEqual(old["total_points"], 2)
        self.assertEqual(old["region_counts"]["east-quay"], 1)
        self.assertEqual(east_paper_cell(old)["count"], 1)
        new = self.call("read-placement-bulletin", {"report_id": "PB-NEW"})
        self.assertEqual(new["total_points"], 1)

        history = self.call("list-placement-bulletins")
        self.assertEqual(history["total"], 2)
        self.assertEqual({r["report_id"] for r in history["reports"]},
                         {"PB-OLD", "PB-NEW"})

    def test_roll_identifier_is_digest_guarded(self):
        first = self.call("stage-placement-roll", self.ROLL)
        again = self.call("stage-placement-roll", self.ROLL)
        self.assertEqual(first["point_count"], again["point_count"])
        self.assertTrue(again["replayed"])
        changed = json.loads(json.dumps(self.ROLL))
        changed["points"][1]["terms"].append("新增叫法")
        with self.assertRaises(ServiceError) as caught:
            self.call("stage-placement-roll", changed)
        self.assertEqual(caught.exception.code, "roll_reused")

    def test_withdraw_unknown_point_and_term(self):
        self.call("stage-placement-roll", self.ROLL)
        with self.assertRaises(ServiceError) as caught:
            self.call("withdraw-placement-term", {"point_id": "ghost"})
        self.assertEqual(caught.exception.code, "point_unknown")
        with self.assertRaises(ServiceError) as caught:
            self.call("withdraw-placement-term",
                      {"point_id": "west-paper", "term": "不存在的叫法"})
        self.assertEqual(caught.exception.code, "term_unknown")

    def test_empty_roll_is_rejected(self):
        with self.assertRaises(ServiceError) as caught:
            self.call("stage-placement-roll", {"roll_id": "empty", "points": []})
        self.assertEqual(caught.exception.status, 422)


class ConcurrencyTests(BulletinTestCase):
    def test_concurrent_same_business_order_prints_once(self):
        self.stage_canonical()
        data = {"order_id": "same-order", "role": "fleet", "batch_id": "BATCH-CONC"}
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.call("claim-placement-bulletin", data),
                                    range(8)))
        self.assertEqual(len({r["report_id"] for r in results}), 1)
        rid = results[0]["report_id"]
        self.assertTrue(all(r["region_counts"] == results[0]["region_counts"] for r in results))
        with self.app.storage.connection() as db:
            count = db.execute("SELECT COUNT(*) FROM bulletin_report WHERE order_id=?",
                               ("same-order",)).fetchone()[0]
        self.assertEqual(count, 1)
        self.assertEqual(self.call("read-placement-bulletin", {"report_id": rid})
                         ["region_counts"]["east-quay"], 9)

    def test_two_parties_concurrent_claims_fold_safely(self):
        self.stage_canonical()
        jobs = [
            {"order_id": "party-fleet", "role": "fleet", "batch_id": "BATCH-PARTIES"},
            {"order_id": "party-proc", "role": "procurement", "batch_id": "BATCH-PARTIES"},
        ]
        with ThreadPoolExecutor(max_workers=2) as pool:
            fleet, procurement = list(pool.map(
                lambda data: self.call("claim-placement-bulletin", data), jobs))
        self.assertEqual(fleet["region_counts"]["east-quay"], 9)
        self.assertEqual(procurement["container_counts"]["paper-sack"], 15)
        composition = self.call("compose-placement-batch", {"batch_id": "BATCH-PARTIES"})
        self.assertEqual(composition["report_count"], 2)
        self.assertEqual(composition["east_paper_possible"], FULL_BUCKET)

    def test_transport_idempotency_key_concurrent_issue_applies_once(self):
        self.stage_canonical()
        with ThreadPoolExecutor(max_workers=10) as pool:
            outcomes = list(pool.map(
                lambda _: self.app.dispatch("issue-placement-bulletin",
                                            {"batch_id": "BATCH-IDEM"}, "idem-print-1"),
                range(10)))
        self.assertEqual(sum(1 for _, replayed in outcomes if not replayed), 1)
        ids = {result["report_id"] for result, _ in outcomes}
        self.assertEqual(len(ids), 1)
        composition = self.call("compose-placement-batch", {"batch_id": "BATCH-IDEM"})
        self.assertEqual(composition["report_count"], 1)

    def test_retry_same_order_after_state_change_keeps_printed_numbers(self):
        roll = {"roll_id": "frozen-order-roll", "points": [
            {"point_id": "ep1", "district": "east-quay", "container": "paper-sack",
             "terms": ["a"]},
            {"point_id": "ep2", "district": "east-quay", "container": "paper-sack",
             "terms": ["b"]},
            {"point_id": "wp1", "district": "west-yard", "container": "paper-sack",
             "terms": ["c"]},
        ]}
        self.call("stage-placement-roll", roll)
        first = self.call("claim-placement-bulletin",
                          {"order_id": "ord-frozen", "role": "fleet", "batch_id": "B1"})
        rid = first["report_id"]
        self.assertEqual(first["region_counts"]["east-quay"], 2)
        # The ledger changes after the order was printed; the order's numbers freeze.
        self.call("withdraw-placement-term", {"point_id": "ep2"})
        retry = self.call("claim-placement-bulletin",
                          {"order_id": "ord-frozen", "role": "fleet", "batch_id": "B1"})
        self.assertEqual(retry["report_id"], rid)
        self.assertTrue(retry["order_replayed"])
        self.assertEqual(retry["region_counts"]["east-quay"], 2)
        frozen = self.call("read-placement-bulletin", {"report_id": rid})
        self.assertEqual(east_paper_cell(frozen)["count"], 2)
        next_issue = self.call("issue-placement-bulletin", {"batch_id": "B2"})
        self.assertEqual(east_paper_cell(next_issue)["count"], 1)


class AliasAndLabelTests(BulletinTestCase):
    def test_chinese_labels_and_alias_action_share_policy_cell(self):
        roll = {"roll_id": "chinese-roll", "points": [
            {"point_id": "cn1", "district": "东区", "container": "纸袋", "terms": ["甲"]},
            {"point_id": "cn2", "district": "东区", "container": "纸袋", "terms": ["乙"]},
            {"point_id": "cn3", "district": "东区", "container": "塑料桶", "terms": ["丙"]},
        ]}
        self.call("stage-placement-roll", roll)
        report = self.call("publish-bulletin", {"batch_id": "CNB"})
        self.assertEqual(report["district_counts"]["east-quay"], 3)
        self.assertEqual(report["container_counts"]["paper-sack"], 2)
        protected = report["protected"][0]
        self.assertEqual((protected["district"], protected["container"], protected["range"]),
                         ("east-quay", "paper-sack", [0, 4]))
        self.assertEqual(protected["possible_values"], FULL_BUCKET)

    def test_all_registered_action_aliases_are_discoverable(self):
        for name in ("stage-placement-roll", "issue-placement-bulletin",
                     "publish-placement-bulletin", "read-placement-bulletin",
                     "claim-placement-bulletin", "list-placement-bulletins",
                     "compose-placement-batch", "issue-bulletin", "read-bulletin",
                     "claim-bulletin", "compose-bulletin-batch"):
            self.assertIn(name, workflow.ACTIONS)


class BulletinScenarioFileTests(unittest.TestCase):
    def test_bulletin_demo_scenario_passes_through_play(self):
        with TemporaryDirectory() as temporary:
            app = Application(Path(temporary) / "demo.sqlite3",
                              workflow.configure, workflow.ACTIONS)
            steps = load_steps(FIXTURE_DIRECTORY / "bulletin-demo.json")
            report = play(app, steps)
            self.assertEqual(report["passed"], len(steps))
            self.assertGreaterEqual(len(steps), 10)


class BulletinCliTests(unittest.TestCase):
    def test_cli_stages_canonical_roll_and_reads_report(self):
        with TemporaryDirectory() as temporary:
            db = Path(temporary) / "cli.sqlite3"
            stage = subprocess.run(
                [sys.executable, "-m", "service", "--db", str(db),
                 "stage-placement-roll", "--input",
                 str(FIXTURE_DIRECTORY / "placement-roll.json")],
                cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(stage.returncode, 0, stage.stderr)
            staged = json.loads(stage.stdout)["result"]
            self.assertEqual((staged["point_count"], staged["term_count"]), (20, 2000))

            issue = subprocess.run(
                [sys.executable, "-m", "service", "--db", str(db),
                 "issue-placement-bulletin", "--json",
                 json.dumps({"report_id": "PB-CLI-1", "batch_id": "CLI"}), ],
                cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(issue.returncode, 0, issue.stderr)
            issued = json.loads(issue.stdout)["result"]
            self.assertEqual(issued["report_id"], "PB-CLI-1")
            self.assertEqual(issued["region_counts"]["east-quay"], 9)

            read = subprocess.run(
                [sys.executable, "-m", "service", "--db", str(db),
                 "read-placement-bulletin", "--json",
                 json.dumps({"report_id": "PB-CLI-1"})],
                cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(read.returncode, 0, read.stderr)
            body = json.loads(read.stdout)["result"]
            self.assertEqual(body["container_counts"]["paper-sack"], 15)
            self.assertEqual(east_paper_cell(body)["count"], 4)


class BulletinHttpRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        app = Application(Path(cls.temporary.name) / "http.sqlite3",
                          workflow.configure, workflow.ACTIONS, workflow.REPLAY_ACTIONS)
        cls.api = ApiServer(("127.0.0.1", 0), app)
        cls.addClassCleanup(cls.api.server_close)
        worker = Thread(target=cls.api.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join, 2)
        cls.addClassCleanup(cls.api.shutdown)

    def request(self, method, path, body=None):
        conn = HTTPConnection(*self.api.server_address, timeout=5)
        self.addCleanup(conn.close)
        payload = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        conn.request(method, path, payload, headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_action_and_rest_routes(self):
        roll = {"roll_id": "http-roll", "points": [
            {"point_id": "h1", "district": "east-quay", "container": "paper-sack",
             "terms": ["甲"]},
            {"point_id": "h2", "district": "west-yard", "container": "paper-sack",
             "terms": ["乙"]},
        ]}
        code, body = self.request("POST", "/v1/actions/stage-placement-roll", roll)
        self.assertEqual(code, 200, body)
        self.assertEqual(body["result"]["point_count"], 2)

        code, body = self.request("POST", "/v1/actions/issue-placement-bulletin",
                                  {"report_id": "PB-HTTP-1", "batch_id": "HTTPB"})
        self.assertEqual(code, 200, body)
        self.assertEqual(body["result"]["report_id"], "PB-HTTP-1")

        code, body = self.request("GET", "/v1/placement-bulletins/PB-HTTP-1")
        self.assertEqual(code, 200, body)
        self.assertEqual(body["report_id"], "PB-HTTP-1")
        self.assertEqual(east_paper_cell(body)["count"], 1)

        code, body = self.request("GET", "/v1/bulletins/PB-HTTP-1")
        self.assertEqual(code, 200, body)
        self.assertEqual(body["view"], "exact")

        code, body = self.request("GET", "/v1/placement-batches/HTTPB/composition")
        self.assertEqual(code, 200, body)
        self.assertEqual(body["east_paper_possible"], FULL_BUCKET)

        code, body = self.request("GET", "/v1/placement-bulletins?batch_id=HTTPB")
        self.assertEqual(code, 200, body)
        self.assertEqual(len(body["reports"]), 1)

        # Transport Idempotency-Key dedupes a retried claim for the real
        # workflow replay set and returns the same printed report number.
        headers = {"Content-Type": "application/json", "Idempotency-Key": "bulletin-http-key"}
        conn1 = HTTPConnection(*self.api.server_address, timeout=5)
        self.addCleanup(conn1.close)
        payload = json.dumps({"order_id": "keyed-http-order", "role": "fleet",
                              "batch_id": "HTTPB"}).encode()
        conn1.request("POST", "/v1/actions/claim-placement-bulletin", payload, headers)
        first_response = json.loads(conn1.getresponse().read())
        conn2 = HTTPConnection(*self.api.server_address, timeout=5)
        self.addCleanup(conn2.close)
        conn2.request("POST", "/v1/actions/claim-placement-bulletin", payload, headers)
        second_response = json.loads(conn2.getresponse().read())
        self.assertFalse(first_response["replayed"])
        self.assertTrue(second_response["replayed"])
        self.assertEqual(first_response["result"]["report_id"],
                         second_response["result"]["report_id"])

        code, body = self.request("GET", "/v1/placement-bulletins/PB-MISSING")
        self.assertEqual(code, 404)
        self.assertEqual(body["error"]["code"], "report_unknown")


if __name__ == "__main__":
    unittest.main()
