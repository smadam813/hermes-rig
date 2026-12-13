import multiprocessing
import sqlite3
import tempfile
import unittest
from pathlib import Path

from store import Store, event, insert, one, rows, update

TABLES = {"runs", "assignments", "visits", "gates", "events"}


def _write_events(path, tag):
    store = Store(Path(path))
    for i in range(200):
        with store.tx() as c:
            event(c, tag, "tick", n=i)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "sub" / "runs.db"

    def test_schema_is_created_once(self):
        Store(self.path)
        store = Store(self.path)
        with store.tx() as c:
            self.assertEqual(one(c, "PRAGMA user_version")[0], 1)
            names = {r["name"] for r in rows(c, "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue(TABLES <= names)

    def test_tx_rolls_back_on_exception(self):
        store = Store(self.path)
        with self.assertRaises(RuntimeError):
            with store.tx() as c:
                event(c, "r1", "x")
                raise RuntimeError("boom")
        with store.tx() as c:
            self.assertEqual(rows(c, "SELECT * FROM events"), [])

    def test_insert_update_one_rows_event(self):
        store = Store(self.path)
        with store.tx() as c:
            insert(c, "runs", id="r1", factory="f", board="of-f", request="do", status="running",
                   workdir="/w", frames="[]", created_at=1.0, updated_at=1.0)
            update(c, "runs", "r1", status="paused", pause_reason="why")
            event(c, "r1", "paused", why={"a": [1, 2]})
        with store.tx() as c:
            run = one(c, "SELECT * FROM runs WHERE id=?", "r1")
            self.assertEqual((run["status"], run["pause_reason"]), ("paused", "why"))
            ev = rows(c, "SELECT * FROM events WHERE run_id=?", "r1")
            self.assertEqual(len(ev), 1)
            import json
            self.assertEqual(json.loads(ev[0]["detail"]), {"why": {"a": [1, 2]}})
            self.assertIsNone(one(c, "SELECT * FROM runs WHERE id=?", "nope"))
            aid = insert(c, "assignments", run_id="r1", kind="work", worker="w", state="pending", created_at=1.0)
            self.assertEqual(aid, 1)

    def test_two_processes_write_without_locking_errors(self):
        Store(self.path)
        procs = [multiprocessing.Process(target=_write_events, args=(str(self.path), t)) for t in ("a", "b")]
        for p in procs:
            p.start()
        for p in procs:
            p.join(120)
        self.assertEqual([p.exitcode for p in procs], [0, 0])
        with Store(self.path).tx() as c:
            self.assertEqual(one(c, "SELECT COUNT(*) FROM events")[0], 400)


if __name__ == "__main__":
    unittest.main()
