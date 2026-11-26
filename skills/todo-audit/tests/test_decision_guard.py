"""裁決快速推翻守衛（A2，2026-11-26）：推翻建立未滿 15 分鐘的裁決，必須附上查證依據。
證據：28 次推翻中 14 次發生在原裁決 15 分鐘內；T-1106 推翻 9 次、歷時 16.5 小時，
起因是轉述前沒查證（~/.superpowers/diagnosing-superpowers/tb11-tb13-20261126/report.md 損失 5）。"""
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import todo_store  # noqa: E402
import todo_coord  # noqa: E402

FMT = '%Y-%m-%dT%H:%M:%S'


def _ago(**kw):
    return (datetime.now() - timedelta(**kw)).strftime(FMT)


class _DB(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.con = todo_store.connect(Path(self.tmp.name) / 't.sqlite')

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def _status(self):
        return {d['id']: d['status'] for d in todo_coord.decision_list(self.con, include_all=True)}


class TestQuickSupersedeCore(_DB):
    def test_quick_supersede_without_verified_rejected_and_nothing_written(self):
        todo_coord.decision_add(self.con, topic='t', quote='a', decided_at=_ago(minutes=5))
        with self.assertRaises(todo_coord.SupersedeTooSoon) as cm:
            todo_coord.decision_add(self.con, topic='t', quote='b', supersedes='D-001')
        self.assertIn('D-001', str(cm.exception))
        self.assertIn('15 分鐘', str(cm.exception))
        self.assertEqual(self._status(), {'D-001': 'active'})

    def test_quick_supersede_with_verified_ok_and_recorded(self):
        todo_coord.decision_add(self.con, topic='t', quote='a', decided_at=_ago(minutes=5))
        did = todo_coord.decision_add(self.con, topic='t', quote='b', supersedes='D-001',
                                      verified='查 queue.sqlite：T-1106 確實 FAIL')
        self.assertEqual(did, 'D-002')
        self.assertEqual(self._status(), {'D-001': 'superseded', 'D-002': 'active'})
        d = todo_coord.decision_list(self.con)[0]
        self.assertEqual(d['verified'], '查 queue.sqlite：T-1106 確實 FAIL')

    def test_blank_verified_counts_as_missing(self):
        todo_coord.decision_add(self.con, topic='t', quote='a', decided_at=_ago(minutes=5))
        with self.assertRaises(todo_coord.SupersedeTooSoon):
            todo_coord.decision_add(self.con, topic='t', quote='b', supersedes='D-001', verified='  ')

    def test_old_enough_needs_no_verified(self):
        todo_coord.decision_add(self.con, topic='t', quote='a', decided_at=_ago(minutes=16))
        todo_coord.decision_add(self.con, topic='t', quote='b', supersedes='D-001')
        self.assertEqual(self._status(), {'D-001': 'superseded', 'D-002': 'active'})

    def test_boundary_15_minutes(self):
        base = datetime(2026, 11, 26, 10, 0, 0)
        todo_coord.decision_add(self.con, topic='t', quote='a', decided_at=base.strftime(FMT))
        with self.assertRaises(todo_coord.SupersedeTooSoon):
            todo_coord.decision_add(self.con, topic='t', quote='b', supersedes='D-001',
                                    decided_at=(base + timedelta(minutes=14, seconds=59)).strftime(FMT))
        todo_coord.decision_add(self.con, topic='t', quote='b', supersedes='D-001',
                                decided_at=(base + timedelta(minutes=15)).strftime(FMT))
        self.assertEqual(self._status()['D-001'], 'superseded')

    def test_backfill_measures_gap_between_decision_times(self):
        # --at 補登歷史裁決：以兩條裁決的時間差判斷，不是以「現在」判斷
        todo_coord.decision_add(self.con, topic='t', quote='a', decided_at='2026-11-01T10:00:00')
        with self.assertRaises(todo_coord.SupersedeTooSoon):
            todo_coord.decision_add(self.con, topic='t', quote='b', supersedes='D-001',
                                    decided_at='2026-11-01T10:05:00')

    def test_verified_recorded_without_supersede(self):
        todo_coord.decision_add(self.con, topic='t', quote='a', verified='讀過 RULES.md §3')
        self.assertEqual(todo_coord.decision_list(self.con)[0]['verified'], '讀過 RULES.md §3')

    def test_unknown_supersede_still_reports_missing(self):
        with self.assertRaises(ValueError) as cm:
            todo_coord.decision_add(self.con, topic='t', quote='q', supersedes='D-099')
        self.assertNotIsInstance(cm.exception, todo_coord.SupersedeTooSoon)


class TestMigration(unittest.TestCase):
    def test_existing_db_gains_verified_column(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'old.sqlite'
            raw = sqlite3.connect(db)
            raw.execute("CREATE TABLE coord_decision(id TEXT PRIMARY KEY, decided_at TEXT,"
                        " topic TEXT NOT NULL, cast_quote TEXT NOT NULL, summary TEXT,"
                        " supersedes TEXT, asked_by TEXT, status TEXT NOT NULL DEFAULT 'active')")
            raw.execute("INSERT INTO coord_decision(id, decided_at, topic, cast_quote)"
                        " VALUES('D-001','2026-11-01T00:00:00','舊題','舊原文')")
            raw.execute('PRAGMA user_version = 1')
            raw.commit()
            raw.close()
            con = todo_store.connect(db)
            rows = todo_coord.decision_list(con)
            self.assertEqual([(r['id'], r['verified']) for r in rows], [('D-001', None)])
            con.close()


def run_cli(*args, home):
    return subprocess.run([sys.executable, str(SCRIPTS / 'todo_cli.py'), *args],
                          capture_output=True, text=True,
                          env={'HOME': str(home), 'PATH': '/usr/bin:/bin:/usr/local/bin'})


class TestQuickSupersedeCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        audit = self.home / '.claude' / 'todos' / '.audit'
        audit.mkdir(parents=True)
        con = todo_store.connect(audit / 'demo.sqlite')
        todo_coord.decision_add(con, topic='T-1106 驗收', quote='PASS 可以上線', decided_at=_ago(minutes=3))
        con.close()

    def tearDown(self):
        self.tmp.cleanup()

    def _add(self, *extra):
        return run_cli('decision', 'add', '--project', 'demo', '--topic', 'T-1106 驗收',
                       '--quote', '其實 FAIL，不可上線', '--supersedes', 'D-001', '--by', 'tester',
                       *extra, home=self.home)

    def test_missing_verified_exits_nonzero_with_reason_and_usage(self):
        r = self._add()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('未滿 15 分鐘', r.stderr)
        self.assertIn('--verified', r.stderr)
        self.assertIn('用法', r.stderr)
        listing = run_cli('decision', 'list', '--project', 'demo', home=self.home).stdout
        self.assertIn('D-001', listing)
        self.assertNotIn('D-002', listing)

    def test_with_verified_succeeds_and_list_shows_basis(self):
        r = self._add('--verified', '查 tester queue.sqlite：T-1106 最新一筆 FAIL')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('D-002（取代 D-001）', r.stdout)
        listing = run_cli('decision', 'list', '--project', 'demo', home=self.home).stdout
        self.assertIn('查證：查 tester queue.sqlite：T-1106 最新一筆 FAIL', listing)


if __name__ == '__main__':
    unittest.main()
