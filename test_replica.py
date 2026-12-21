from pathlib import Path
import random
import sqlite3
import tempfile
import unittest

from replica import inspect, incidents, reconcile, summarize


class LogTests(unittest.TestCase):
    def example(self, at):
        return inspect(Path("circuit.csv"), Path("factory.csv"), at, 100)["sessions"]["P1"]

    def test_delayed_retry_never_moves_original_send(self):
        s = self.example(650)
        self.assertEqual([m["lag_ms"] for m in s["matched"]], [32, 250, 140, 30])
        self.assertEqual((s["p50_ms"], s["p95_ms"]), (32, 250))
        self.assertEqual((s["source_retries"], s["factory_repeats"]), (1, 2))
        self.assertEqual(s["payload_conflicts"], ["104"])

    def test_rewind_and_recover_with_sparse_ids(self):
        s = self.example(305)
        self.assertEqual(s["source_events"], 4)
        self.assertEqual(s["replicated_through"], "101")
        self.assertEqual(s["received_beyond_gap"], ["105", "111"])
        self.assertEqual(s["pending"], [dict(event_id="104", age_ms=205, overdue=True)])
        self.assertEqual(self.example(350)["replicated_through"], "111")
        self.assertEqual(self.example(760)["pending"], [])

    def test_overlapping_and_open_delays(self):
        self.assertEqual(self.example(650)["incidents"], [
            dict(start_ms=200, recovered_ms=350, peak_overdue=2, duration_ms=150),
            dict(start_ms=600, recovered_ms=None, peak_overdue=1, duration_ms=50)])
        self.assertFalse(self.example(600)["pending"][0]["overdue"])

    def test_conflicting_sends_are_ambiguous(self):
        with self.assertRaisesRegex(ValueError, "conflicting source"):
            summarize({"lap": [(0, "a"), (5, "b")]}, {}, 10, 5)

    def test_early_or_wrong_payload_is_never_success(self):
        s = summarize({"x": [(25, "a")]}, {"x": [(20, "a"), (26, "b")], "y": [(0, "c")]}, 50, 25)
        self.assertEqual(s["early_arrivals"][0]["difference_ms"], -5)
        self.assertEqual(s["factory_only"], ["y"])
        self.assertIsNone(s["p95_ms"])
        self.assertEqual(s["incidents"], [])
        self.assertEqual(len(s["pending"]), 1)

    def test_offset_applied_before_cutoff_and_session_join(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a", Path(tmp) / "b"
            header = "session,event_id,time_ms,payload_id\n"
            a.write_text(header + "A,1,10,q\nB,1,12,q\n")
            b.write_text(header + "A,1,20,q\nB,1,23,q\n")
            result = inspect(a, b, 15, 2, 7)["sessions"]
            self.assertEqual(result["A"]["max_ms"], 3)
            self.assertEqual(result["B"]["matched"], [])
            b.write_text(header + "A,1,1.3,q\n")
            with self.assertRaisesRegex(ValueError, "line 2"):
                inspect(a, b, 15, 2)

    def test_nearest_rank_across_twenty_events(self):
        delays = {str(n): [(n, "x")] for n in range(1, 21)}
        s = summarize({key: [(0, "x")] for key in delays}, delays, 20, 19)
        self.assertEqual((s["p50_ms"], s["p95_ms"], s["max_ms"]), (10, 19, 20))
        self.assertEqual(s["incidents"][0]["duration_ms"], 1)

    def test_incident_sweep_matches_independent_millisecond_counts(self):
        rand = random.Random(34)
        for _ in range(100):
            spans = []
            for _ in range(rand.randrange(16)):
                start = rand.randrange(30)
                end = rand.randint(start + 1, 31)
                spans.append((start, end if end <= 30 else None))
            expected = [sum(a <= t < (b or 30) for a, b in spans) for t in range(30)]
            result = incidents(spans, 30)
            self.assertEqual(sum(i["duration_ms"] for i in result), sum(v > 0 for v in expected))
            for i in result:
                counts = expected[i["start_ms"]:i["recovered_ms"]]
                self.assertTrue(all(counts))
                self.assertEqual(i["peak_overdue"], max(counts))


class CopyTests(unittest.TestCase):
    @staticmethod
    def database(path, laps, sources):
        db = sqlite3.connect(path)
        try:
            db.execute("CREATE TABLE laps (id INTEGER PRIMARY KEY, session_id, lap_number, lap_time_ms)")
            db.execute("CREATE TABLE lap_sources (lap_id INTEGER PRIMARY KEY, source, imported_utc)")
            db.executemany("INSERT INTO laps VALUES (?,?,?,?)", laps)
            db.executemany("INSERT INTO lap_sources VALUES (?,?,?)", sources)
            db.commit()
        finally:
            db.close()

    def test_source_and_timing_drift_ignore_local_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "A ?.db", Path(tmp) / "B.db"
            self.database(a, [(1, "x", 1, 80000), (2, "x", 2, 81000), (3, "y", 1, 90000)],
                          [(2, "v1", "then")])
            self.database(b, [(4, "x", 1, 80000), (5, "x", 2, 81001), (6, "z", 1, 91000)],
                          [(5, "v2", "now")])
            before = (a.read_bytes(), b.read_bytes())
            r = reconcile(a, b)
            self.assertEqual(r["equal"], 1)
            self.assertEqual([x["issues"] for x in r["differences"]],
                             [["time", "source"], ["missing"], ["factory_only"]])
            self.assertEqual(before, (a.read_bytes(), b.read_bytes()))

    def test_missing_copy_is_not_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "absent.db"
            with self.assertRaises(sqlite3.OperationalError):
                reconcile(path, path)
            self.assertFalse(path.exists())
