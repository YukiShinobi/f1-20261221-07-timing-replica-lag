from collections import Counter
import json
from pathlib import Path
import random
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from recovery import example, plan, search, verify, Window


def study(budget=2, target=8):
    return plan(*example(), ["A", "B"], budget, target)


def replay(factory, requests):
    result = factory.copy()
    for request in requests:
        body = request["body"]
        for row in body.get("laps", [body]):
            key = body["sessionId"], row["lapNumber"]
            if key in result:
                raise AssertionError("duplicate insert")
            result[key] = (row["lapTimeMs"], body.get("source"))
    return result


class PlanningTests(unittest.TestCase):
    def test_baseline_and_recovery_curve(self):
        for budget, first, length in [(0, 13, 3), (1, 6, 4), (2, 1, 9), (99, 1, 9)]:
            report = study(budget)
            w = report["chosen"]
            self.assertEqual((w["first"], w["length"]), (first, length))
            self.assertEqual(report["baseline"]["length"], 3)
            self.assertEqual(report["minimum_for_target"]["posts"], 2)
            self.assertEqual(len(report["requests"]), w["posts"])
        self.assertIsNone(study(target=10)["minimum_for_target"])
        self.assertEqual(study(1)["requests"][0]["body"]["laps"], [dict(lapNumber=8, lapTimeMs=81355)])

    def test_barriers_prevent_copying_other_car_across_corruption(self):
        a, b = example()
        del b["B", 10]
        b["A", 11] = (7, "synthetic:A")
        b["B", 12] = (1, None)
        b["B", 13] = (7, "wrong")
        r = plan(a, b, ["A", "B"], 30, 1)
        self.assertEqual([list(e["states"].values()) for e in r["evidence"][9:13]], [
            ["source", "missing"], ["time", "equal"], ["equal", "factory_only"],
            ["equal", "time_and_source"]])
        self.assertNotIn(("B", 10), replay(b, r["requests"]))

    def test_sparse_ids_and_target_tie(self):
        a = {(s, n): (99, None) for s in "AB" for n in (8, 2**31 - 1)}
        r = plan(a, {}, ["A", "B"], 2, 2)
        self.assertEqual(r["absent_ranges"], [[9, 2**31 - 2]])
        self.assertEqual(r["chosen"]["first"], 8)
        self.assertIsNone(r["minimum_for_target"])

    def test_group_by_exact_source_session_and_endpoint(self):
        a = {(s, i): (100, tag) for s in "AB"
             for i, tag in enumerate(["s", "S", "s", None, None], 1)}
        r = plan(a, {}, ["A", "B"], 8, 5)
        self.assertEqual(r["chosen"]["posts"], 8)
        self.assertEqual(Counter(req["path"] for req in r["requests"]),
                         {"/api/imports": 4, "/api/laps": 4})
        self.assertEqual(replay({}, r["requests"]), a)

    def test_five_hundred_row_limit_and_removal(self):
        a = {(s, n): (100, "same") for s in "AB" for n in range(1, 502)}
        b = {k:v for k, v in a.items() if k[0] == "A"}
        r = plan(a, b, ["A", "B"], 1, 501)
        self.assertEqual(r["chosen"], Window(1, 500, 1, 500).summary())
        self.assertEqual(r["minimum_for_target"]["posts"], 2)
        batches = plan(a, b, ["A", "B"], 2, 501)["requests"]
        self.assertEqual([len(x["body"]["laps"]) for x in batches], [500, 1])
        self.assertEqual(replay(b, batches), a)

    def test_contract_and_unknown_sessions(self):
        a, b = example()
        for pair, budget, target in [(["A", "A"], 1, 2), (["A", "Z"], 0, 2),
                                     (["A", "B"], -1, 2), (["A", "B"], 0, 0)]:
            with self.assertRaises(ValueError):
                plan(a, b, pair, budget, target)
        for row in [(2**31, None), (0, "ok"), (1.1, None), (True, None), (1, "bad tag")]:
            with self.assertRaises(ValueError):
                plan(a, {("A", 2): row}, ["A", "B"], 1, 2)

    def test_both_searches_against_enumeration(self):
        rng = random.Random(420)
        for _ in range(1500):
            points = []
            for i in range(1, rng.randrange(2, 20)):
                if rng.randrange(10) == 0:
                    continue
                groups = [(s, rng.choice([None, "x", "x", "y"])) for s in "AB" if rng.randrange(2)]
                points.append((i, groups if rng.randrange(7) else None))
            candidates = []
            for start, (first, _) in enumerate(points):
                missing = []
                for j, (lap, groups) in enumerate(points[start:]):
                    if groups is None or lap != first + j:
                        break
                    missing.extend(groups)
                    posts = sum(tag is None for _, tag in missing) + len({g for g in missing if g[1]})
                    candidates.append(Window(first, lap, posts, len(missing)))
            budget, target = rng.randrange(9), rng.randrange(1, 10)
            def rank(w):
                return -w.length, w.posts, w.inserts, w.first
            for mode, value in [("budget", budget), ("target", target)]:
                options = [w for w in candidates if
                           (w.posts <= value if mode == "budget" else w.length == value)]
                self.assertEqual(search(points, **{mode: value}), min(options, key=rank, default=Window()))


class RecoveryTests(unittest.TestCase):
    def test_replay_then_replan_without_duplicates(self):
        a, b = example()
        p = study()
        mid = replay(b, p["requests"][:1])
        v = verify(p, a, b, mid)
        self.assertFalse(v["verified"])
        self.assertEqual(v["requests"], ["present", "absent"])
        fresh = plan(a, mid, ["A", "B"], 1, 8)
        self.assertEqual(fresh["requests"], p["requests"][1:])
        after = replay(mid, fresh["requests"])
        self.assertTrue(verify(p, a, b, after)["verified"])
        self.assertEqual(plan(a, after, ["A", "B"], 0, 8)["chosen"]["length"], 9)

    def test_partial_batch_and_wrong_version(self):
        a, b = example()
        after = b | {("A", 2): a["A", 2], ("B", 4): (a["B", 4][0], "stale")}
        v = verify(study(), a, b, after)
        self.assertEqual(v["requests"], ["partial", "conflict"])
        self.assertFalse(v["verified"])

    def test_originals_and_unrelated_laps_are_protected(self):
        a, b = example()
        p = study()
        after = replay(b, p["requests"])
        after["C", 10] = (123, None)
        self.assertFalse(verify(p, a, b, after)["verified"])
        with self.assertRaisesRegex(ValueError, "changed"):
            verify(p, a, after, after)
        p["requests"][0]["body"]["laps"][0]["lapTimeMs"] += 1
        with self.assertRaisesRegex(ValueError, "changed"):
            verify(p, a, b, after)
        with self.assertRaises(ValueError):
            verify({"sessions": [{}, "B"]}, a, b, after)

    def test_empty_window_cannot_pass(self):
        a, _ = example()
        p = plan(a, {}, ["A", "B"], 0, 1)
        self.assertFalse(verify(p, a, {}, {})["verified"])


def database(path, values, orphan=False):
    db = sqlite3.connect(path)
    try:
        db.execute("CREATE TABLE laps(id INTEGER PRIMARY KEY, session_id, lap_number, lap_time_ms)")
        db.execute("CREATE TABLE lap_sources(lap_id INTEGER PRIMARY KEY, source)")
        for i, ((s, n), (ms, tag)) in enumerate(values.items()):
            db.execute("INSERT INTO laps VALUES(?,?,?,?)", (i, s, n, ms))
            if tag is not None:
                db.execute("INSERT INTO lap_sources VALUES(?,?)", (i, tag))
        if orphan:
            db.execute("INSERT INTO lap_sources VALUES(-1,'lost')")
        db.commit()
    finally:
        db.close()


class CommandTests(unittest.TestCase):
    def call(self, *args, code=0):
        r = subprocess.run([sys.executable, "recovery.py", *args], capture_output=True, text=True)
        self.assertEqual(r.returncode, code, r.stderr)
        return r.stderr if code == 2 else json.loads(r.stdout)

    def test_sqlite_roundtrip_read_only_and_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b, c, saved, bad = [Path(tmp) / n for n in ("A", "B", "C", "plan", "bad")]
            src, dest = example()
            database(a, src)
            database(b, dest)
            database(bad, dest, orphan=True)
            before = a.read_bytes(), b.read_bytes()
            p = self.call("plan", a, b, "A", "B")
            self.assertEqual(p, study())
            saved.write_text(json.dumps(p))
            database(c, replay(dest, p["requests"]))
            self.assertTrue(self.call("verify", a, b, saved, c)["verified"])
            self.assertFalse(self.call("verify", a, b, saved, b, code=1)["verified"])
            self.assertIn("orphaned", self.call("plan", a, bad, "A", "B", code=2))
            self.assertEqual(before, (a.read_bytes(), b.read_bytes()))

    def test_offline_report_refuses_to_replace_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.html"
            self.call("demo", "--html", path)
            saved = path.read_text(encoding="utf8")
            self.assertIn("synthetic:A", saved)
            self.assertIn("13–15", saved)
            self.assertIn("1–9", saved)
            self.call("demo", "--budget", "0", "--html", path, code=2)
            self.assertEqual(saved, path.read_text(encoding="utf8"))
