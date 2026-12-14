import multiprocessing
import sqlite3
import tempfile
import unittest
from pathlib import Path

import store as store_mod
from store import Store, event, insert, one, rows, update

TABLES = {"runs", "assignments", "visits", "gates", "events", "scores", "publishes"}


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
            self.assertEqual(one(c, "PRAGMA user_version")[0], 5)
            names = {r["name"] for r in rows(c, "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue(TABLES <= names)

    def test_scores_table_exists_at_the_current_version(self):
        store = Store(self.path)
        with store.read() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 5)
            c.execute("SELECT state, tried_at FROM scores").fetchall()

    def test_version_1_store_is_upgraded_and_keeps_its_runs(self):
        self.path.parent.mkdir(parents=True)
        raw = sqlite3.connect(self.path)
        for statement in store_mod.SCHEMA.split(";"):
            if statement.strip():
                raw.execute(statement)
        raw.execute("INSERT INTO runs (id) VALUES ('r1')")
        raw.execute("PRAGMA user_version = 1")
        raw.commit()
        raw.close()
        store = Store(self.path)
        with store.read() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(one(c, "SELECT id FROM runs")["id"], "r1")
            c.execute("SELECT id FROM scores").fetchall()

    def test_version_2_store_gains_the_automation_columns(self):
        self.path.parent.mkdir(parents=True)
        raw = sqlite3.connect(self.path)
        for statement in (store_mod.SCHEMA + store_mod.SCHEMA_2).split(";"):
            if statement.strip():
                raw.execute(statement)
        raw.execute("INSERT INTO runs (id, request) VALUES ('r1', 'do it')")
        raw.execute("INSERT INTO scores (run_id, scorer, subject_kind, subject_id, score) "
                    "VALUES ('r1', 'S', 'run', 'r1', 0.5)")
        raw.execute("PRAGMA user_version = 2")
        raw.commit()
        raw.close()
        store = Store(self.path)
        with store.read() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 5)
            run = one(c, "SELECT * FROM runs")
            self.assertEqual((run["id"], run["request"], run["automation"], run["overrides"]),
                             ("r1", "do it", None, None))
            score = one(c, "SELECT * FROM scores")
            self.assertEqual((score["run_id"], score["scorer"], score["score"]), ("r1", "S", 0.5))

    def test_version_3_store_gains_the_events_index(self):
        self.path.parent.mkdir(parents=True)
        raw = sqlite3.connect(self.path)
        for statement in (store_mod.SCHEMA + store_mod.SCHEMA_2 + store_mod.SCHEMA_3).split(";"):
            if statement.strip():
                raw.execute(statement)
        raw.execute("INSERT INTO runs (id, automation) VALUES ('r1', 'sweep')")
        raw.execute("INSERT INTO events (run_id, at, kind, detail) VALUES ('r1', 1.0, 'firing_skipped', '{}')")
        raw.execute("PRAGMA user_version = 3")
        raw.commit()
        raw.close()
        store = Store(self.path)
        with store.read() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 5)
            index = one(c, "SELECT tbl_name, sql FROM sqlite_master WHERE type='index' AND name='events_run_kind'")
            self.assertEqual(index["tbl_name"], "events")
            self.assertIn("(run_id, kind)", index["sql"])
            self.assertEqual(one(c, "SELECT automation FROM runs")["automation"], "sweep")
            self.assertEqual(one(c, "SELECT COUNT(*) AS n FROM events WHERE run_id='r1' AND kind='firing_skipped'")["n"], 1)
        Store(self.path)   # opening again applies nothing twice

    def test_version_4_db_upgrades_to_5_keeping_rows(self):
        self.path.parent.mkdir(parents=True)
        raw = sqlite3.connect(self.path)
        for version, statements in store_mod.SCHEMAS:
            if version <= 4:
                for statement in statements.split(";"):
                    if statement.strip():
                        raw.execute(statement)
        raw.execute("INSERT INTO runs (id, request, automation) VALUES ('r1', 'do it', 'sweep')")
        raw.execute("PRAGMA user_version = 4")
        raw.commit()
        raw.close()
        store = Store(self.path)
        with store.read() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 5)
            run = one(c, "SELECT * FROM runs")
            self.assertEqual((run["id"], run["request"], run["automation"]), ("r1", "do it", "sweep"))
            self.assertEqual(c.execute("SELECT COUNT(*) FROM publishes").fetchone()[0], 0)
        with store.tx() as c:
            insert(c, "publishes", run_id="r1", repo="acme/app", state="open")
            with self.assertRaises(sqlite3.IntegrityError):   # one row per run and repository
                insert(c, "publishes", run_id="r1", repo="acme/app", state="open")
        with store.read() as c:
            self.assertEqual(one(c, "SELECT dirty FROM publishes")["dirty"], 0)
        Store(self.path)   # opening again applies nothing twice

    def test_one_score_row_per_scorer_and_subject(self):
        store = Store(self.path)
        with store.tx() as c:
            insert(c, "scores", scorer="S", subject_kind="task", subject_id="1", state="pending")
            with self.assertRaises(sqlite3.IntegrityError):
                insert(c, "scores", scorer="S", subject_kind="task", subject_id="1", state="pending")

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
