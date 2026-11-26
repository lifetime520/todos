"""閒置產能提醒（A1，2026-11-26）：實作 session 閒置超過 30 分鐘、名下沒有 doing 待辦時，
窗口被喚醒時提醒排工。證據：#13 讓 3 個實作 session 同時待命 14.8 小時，#1 閒置 33.5 小時
（~/.superpowers/diagnosing-superpowers/tb11-tb13-20261126/report.md 第 4 節損失 3）。"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
import todo_store  # noqa: E402
import todo_coord  # noqa: E402
import coord_guards  # noqa: E402

NOW = datetime(2026, 11, 26, 18, 0, 0)


def _ms(dt):
    return int(dt.timestamp() * 1000)


def _my_proc_start():
    return Path(f'/proc/{os.getpid()}/stat').read_text().rsplit(')', 1)[1].split()[19]


class _DB(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.con = todo_store.connect(Path(self.tmp.name) / 't.sqlite')
        self.sess = Path(self.tmp.name) / 'sessions'
        self.sess.mkdir()
        # 工作區根目錄指向空的暫存目錄：不讓真實 ~/WorkSpace/ws 的建立者紀錄（T-1138）滲進測試
        self.ws_root = Path(self.tmp.name) / 'ws'
        self.ws_root.mkdir()
        orig_root = todo_coord.WS_ROOT
        todo_coord.WS_ROOT = self.ws_root
        self.addCleanup(setattr, todo_coord, 'WS_ROOT', orig_root)
        todo_coord.role_set(self.con, 'tradingbot #13', 'window')
        todo_coord.role_set(self.con, 'tradingbot #1', 'impl', reports_to='tradingbot #13')
        todo_coord.role_set(self.con, 'tradingbot #4', 'impl', reports_to='tradingbot #13')

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def _session(self, fname, name, status='idle', idle_min=45, pid=None, **extra):
        d = {'pid': os.getpid() if pid is None else pid, 'sessionId': f'sid-{fname}',
             'name': name, 'status': status, 'cwd': '/var/repos/tradingbot'}
        if idle_min is not None:
            d['statusUpdatedAt'] = _ms(NOW - timedelta(minutes=idle_min))
        d.update(extra)
        (self.sess / f'{fname}.json').write_text(json.dumps(d))

    def _add(self, title):
        todo_store.append_item(self.con, 'p', title, '', '')
        key, sid = self.con.execute(
            'SELECT key, short_id FROM todo ORDER BY sort_order DESC LIMIT 1').fetchone()
        if not sid:
            todo_store.assign_short_ids(self.con)
            sid = self.con.execute('SELECT short_id FROM todo WHERE key=?', (key,)).fetchone()[0]
        return key, sid

    def _idle(self, **kw):
        return [(r['name'], r['idle_min'])
                for r in todo_coord.idle_impl_sessions(self.con, self.sess, now=NOW, **kw)]


class TestIdleImplSessions(_DB):
    def test_idle_impl_over_threshold_listed_with_minutes(self):
        self._session('a', 'tradingbot #4｜實作｜←#13', idle_min=158)
        self.assertEqual(self._idle(), [('tradingbot #4', 158)])

    def test_under_threshold_not_listed(self):
        self._session('a', 'tradingbot #4｜實作｜←#13', idle_min=29)
        self.assertEqual(self._idle(), [])

    def test_busy_shell_waiting_not_idle(self):
        # shell＝回合已結束但背景 bash 仍在跑（多半是等 tester 的輪詢），不算閒置
        for i, st in enumerate(('busy', 'shell', 'waiting')):
            self._session(f's{i}', 'tradingbot #4｜實作', status=st, idle_min=600)
        self.assertEqual(self._idle(), [])

    def test_only_impl_role(self):
        self._session('w', 'tradingbot #13｜窗口', idle_min=600)
        self._session('x', 'tradingbot #7｜實作', idle_min=600)  # 角色表沒有 → 不判定
        self.assertEqual(self._idle(), [])

    def test_missing_status_updated_at_skipped(self):
        self._session('a', 'tradingbot #4｜實作', idle_min=None)
        self.assertEqual(self._idle(), [])

    def test_dead_pid_skipped(self):
        self._session('a', 'tradingbot #4｜實作', pid=999999999, idle_min=600)
        self.assertEqual(self._idle(), [])

    def test_pid_reused_by_other_process_skipped(self):
        # session 結束後 pid 被別的程序拿走：檔案還在、/proc/<pid> 也在，但 procStart 對不上
        self._session('a', 'tradingbot #4｜實作', idle_min=600, procStart='1')
        self.assertEqual(self._idle(), [])

    def test_matching_proc_start_counts_as_alive(self):
        self._session('a', 'tradingbot #4｜實作', idle_min=600, procStart=_my_proc_start())
        self.assertEqual(self._idle(), [('tradingbot #4', 600)])

    def test_doing_claimed_by_session_name_suppresses(self):
        key, _ = self._add('做某事')
        todo_store.set_status(self.con, key, 'doing', by='tradingbot #4｜實作｜←#13')
        self._session('a', 'tradingbot #4｜實作', idle_min=600)
        self.assertEqual(self._idle(), [])

    def test_owner_record_with_doing_todo_suppresses(self):
        key, sid = self._add('派給 #4 的題')
        todo_store.set_status(self.con, key, 'doing', by='ws:some-ws')
        todo_coord.owner_set(self.con, f'{sid} 派給 #4 的題', 'tradingbot #4')
        self._session('a', 'tradingbot #4｜實作', idle_min=600)
        self.assertEqual(self._idle(), [])

    def test_owner_record_with_pending_todo_still_idle(self):
        _, sid = self._add('排了但還沒開工')
        todo_coord.owner_set(self.con, f'{sid} 排了但還沒開工', 'tradingbot #4')
        self._session('a', 'tradingbot #4｜實作', idle_min=600)
        self.assertEqual(self._idle(), [('tradingbot #4', 600)])

    def test_other_session_doing_does_not_suppress(self):
        key, _ = self._add('別人的')
        todo_store.set_status(self.con, key, 'doing', by='tradingbot #1')
        self._session('a', 'tradingbot #4｜實作', idle_min=600)
        self.assertEqual(self._idle(), [('tradingbot #4', 600)])

    def test_other_project_session_skipped(self):
        self.con.execute("INSERT OR REPLACE INTO doc_meta"
                         " VALUES('tradingbot','project_path','/var/repos/tradingbot')")
        self.con.commit()
        self._session('a', 'tradingbot #4｜實作', idle_min=600, cwd='/home/u')
        self.assertEqual(self._idle(), [])

    def test_sorted_longest_idle_first(self):
        self._session('a', 'tradingbot #1｜實作', idle_min=40)
        self._session('b', 'tradingbot #4｜實作', idle_min=2010)
        self.assertEqual(self._idle(), [('tradingbot #4', 2010), ('tradingbot #1', 40)])


class TestIdleImplReminder(_DB):
    def _remind(self, now, record=True):
        """提醒函式只回傳文案與待記的節流 key，不寫 DB；送出後由 hook 記時（這裡模擬送出成功）。"""
        r = coord_guards.idle_impl_reminder(self.con, now=now, sessions_dir=self.sess)
        if r is None:
            return None
        if record:
            coord_guards.mark_reminded(self.con, r.marks)
        return r.text

    def _throttle_rows(self):
        return self.con.execute("SELECT COUNT(*) FROM doc_meta WHERE project='_coord'"
                                " AND k LIKE 'idle_impl_notified_at:%'").fetchone()[0]

    def test_reminder_names_session_and_duration(self):
        self._session('a', 'tradingbot #4｜實作', idle_min=158)
        self._session('b', 'tradingbot #1｜實作', idle_min=45)
        text = self._remind(NOW)
        self.assertIn('tradingbot #4 閒置 2.6 小時', text)
        self.assertIn('tradingbot #1 閒置 45 分鐘', text)
        self.assertIn('排工', text)

    def test_none_when_nobody_idle(self):
        self._session('a', 'tradingbot #4｜實作', status='busy')
        self.assertIsNone(self._remind(NOW))
        self.assertEqual(self._throttle_rows(), 0)

    def test_same_session_throttled_2h(self):
        self._session('a', 'tradingbot #4｜實作', idle_min=60)
        self.assertIsNotNone(self._remind(NOW))
        self.assertIsNone(self._remind(NOW + timedelta(minutes=119)))
        self.assertIn('tradingbot #4', self._remind(NOW + timedelta(minutes=121)))

    def test_throttle_is_per_session(self):
        self._session('a', 'tradingbot #4｜實作', idle_min=60)
        self.assertIsNotNone(self._remind(NOW))
        self._session('b', 'tradingbot #1｜實作', idle_min=31 - 10)  # 10 分鐘後才滿 31 分鐘
        text = self._remind(NOW + timedelta(minutes=10))
        self.assertIn('tradingbot #1', text)
        self.assertNotIn('tradingbot #4', text)

    def test_reminder_itself_writes_nothing(self):
        """審查發現：函式內就記時並 commit，hook 還沒 print 就被 timeout 殺掉時，這個 session
        會被標成已提醒 2 小時、實際沒送出。記時改由 hook 在送出之後做。"""
        self._session('a', 'tradingbot #4｜實作', idle_min=60)
        r = coord_guards.idle_impl_reminder(self.con, now=NOW, sessions_dir=self.sess)
        self.assertEqual([k for k, _ in r.marks], ['idle_impl_notified_at:tradingbot #4'])
        self.assertEqual(self._throttle_rows(), 0)
        self.assertFalse(self.con.in_transaction)
        # 沒記時 → 下一次喚醒照樣提醒
        self.assertIsNotNone(coord_guards.idle_impl_reminder(self.con, now=NOW, sessions_dir=self.sess))

    def test_wording_says_unregistered_not_no_doing(self):
        """認領者是 ws:<名稱> 時查不出是哪個 session：文案只能說「未登記」，不能斷言「名下沒有」。"""
        self._session('a', 'tradingbot #4｜實作', idle_min=60)
        text = self._remind(NOW)
        self.assertIn('未登記 doing', text)
        self.assertNotIn('名下沒有 doing', text)

    def test_ws_claim_without_owner_reported_as_unmapped(self):
        """真實資料：doing 認領者全是 ws:<名稱>，沒有 owner set。session 仍列入（無從排除），
        但提醒要說明另有 N 條 ws: 認領對不到 session，免得窗口照單全收、重複派工。"""
        _, s1 = self._add('換 key')
        _, s2 = self._add('停止補倉')
        for sid, ws in ((s1, 'ws:dnrgkey'), (s2, 'ws:stoptopup')):
            key = self.con.execute('SELECT key FROM todo WHERE short_id=?', (sid,)).fetchone()[0]
            todo_store.set_status(self.con, key, 'doing', by=ws)
        self._session('a', 'tradingbot #4｜實作', idle_min=60)
        self.assertEqual(self._idle(), [('tradingbot #4', 60)])
        self.assertEqual(todo_coord.unmapped_ws_claims(self.con), sorted([s1, s2]))
        text = self._remind(NOW)
        self.assertIn('tradingbot #4', text)
        self.assertIn('另有 2 條 ws: 認領對不到 session', text)
        self.assertIn(s1, text)
        self.assertIn(s2, text)

    def test_ws_claim_mapped_by_owner_not_unmapped(self):
        key, sid = self._add('派給 #4 的題')
        todo_store.set_status(self.con, key, 'doing', by='ws:dnrgkey')
        todo_coord.owner_set(self.con, f'{sid} 派給 #4 的題', 'tradingbot #4')
        self._session('a', 'tradingbot #1｜實作', idle_min=60)
        self.assertEqual(todo_coord.unmapped_ws_claims(self.con), [])
        text = self._remind(NOW)
        self.assertIn('tradingbot #1', text)
        self.assertNotIn('對不到 session', text)

    def test_session_named_claim_not_unmapped(self):
        key, _ = self._add('直接認領')
        todo_store.set_status(self.con, key, 'doing', by='tradingbot #1｜實作')
        self.assertEqual(todo_coord.unmapped_ws_claims(self.con), [])


class TestWsOwnerSession(_DB):
    """T-1138：tradingbot 的 session-ws.sh new 把建立者 session 名稱寫進工作區 .git/config 的
    session-ws.owner-session；讀取端據此把 ws:<名稱> 認領對回 session。沒紀錄的舊工作區沿用「對不到」。"""

    def _ws(self, name, owner=None):
        import subprocess
        p = self.ws_root / f'tradingbot-{name}'
        subprocess.run(['git', 'init', '-q', str(p)], check=True)
        if owner is not None:
            subprocess.run(['git', '-C', str(p), 'config', 'session-ws.owner-session', owner], check=True)
        return p

    def _doing_ws(self, title, ws):
        key, sid = self._add(title)
        todo_store.set_status(self.con, key, 'doing', by=ws)
        return sid

    def test_reads_owner_short_name(self):
        self._ws('dnrgkey', 'tradingbot #4｜實作｜←#13')
        self.assertEqual(todo_coord.ws_owner_session(self.ws_root, 'dnrgkey'), 'tradingbot #4')
        self.assertEqual(todo_coord.ws_owner_session(self.ws_root, 'dnrgkey', 'tradingbot'), 'tradingbot #4')

    def test_no_record_or_missing_ws_returns_none(self):
        self._ws('old')
        self.assertIsNone(todo_coord.ws_owner_session(self.ws_root, 'old'))
        self.assertIsNone(todo_coord.ws_owner_session(self.ws_root, 'gone'))
        self.assertIsNone(todo_coord.ws_owner_session(self.ws_root, '../x'))

    def test_ignores_global_config(self):
        """--file 只讀工作區自己那份：全域設了同名 key 也不能讓沒紀錄的工作區被認成某 session。"""
        import subprocess
        self._ws('old')
        home = Path(self.tmp.name) / 'home'
        home.mkdir()
        subprocess.run(['git', 'config', '--file', str(home / '.gitconfig'), 'session-ws.owner-session',
                        'tradingbot #9'], check=True)
        from unittest import mock
        with mock.patch.dict(os.environ, {'HOME': str(home), 'GIT_CONFIG_GLOBAL': str(home / '.gitconfig')}):
            self.assertEqual(subprocess.run(['git', 'config', '--global', '--get', 'session-ws.owner-session'],
                                            capture_output=True, text=True).stdout.strip(), 'tradingbot #9')
            self.assertIsNone(todo_coord.ws_owner_session(self.ws_root, 'old'))

    def test_ws_claim_with_owner_suppresses_idle_and_not_unmapped(self):
        self._ws('dnrgkey', 'tradingbot #4｜實作｜←#13')
        self._doing_ws('換 key', 'ws:dnrgkey')
        self._session('a', 'tradingbot #4｜實作', idle_min=600)
        self.assertEqual(self._idle(), [])
        self.assertEqual(todo_coord.unmapped_ws_claims(self.con), [])

    def test_other_session_ws_owner_does_not_suppress(self):
        self._ws('dnrgkey', 'tradingbot #1｜實作')
        self._doing_ws('換 key', 'ws:dnrgkey')
        self._session('a', 'tradingbot #4｜實作', idle_min=600)
        self.assertEqual(self._idle(), [('tradingbot #4', 600)])
        self.assertEqual(todo_coord.unmapped_ws_claims(self.con), [])

    def test_mixed_old_and_new_workspaces(self):
        """有紀錄的照常判斷，沒紀錄的舊工作區沿用「對不到」文案、只列它的編號。"""
        self._ws('new', 'tradingbot #1｜實作')
        self._ws('old')
        s_new = self._doing_ws('新工作區', 'ws:new')
        s_old = self._doing_ws('舊工作區', 'ws:old')
        s_gone = self._doing_ws('工作區已刪', 'ws:gone')
        self._session('a', 'tradingbot #4｜實作', idle_min=60)
        self._session('b', 'tradingbot #1｜實作', idle_min=60)
        self.assertEqual(self._idle(), [('tradingbot #4', 60)])
        self.assertEqual(todo_coord.unmapped_ws_claims(self.con), sorted([s_old, s_gone], key=lambda x: int(x[2:])))
        text = coord_guards.idle_impl_reminder(self.con, now=NOW, sessions_dir=self.sess).text
        self.assertIn('tradingbot #4 閒置', text)
        self.assertNotIn('tradingbot #1 閒置', text)
        self.assertIn('另有 2 條 ws: 認領對不到 session', text)
        self.assertNotIn(s_new, text)

    def test_creator_without_role_stays_unmapped(self):
        """建立時還是自動名（之後才改名）或角色表沒有的 session：不算對上，照舊列入「對不到」。"""
        self._ws('auto', 'castiello-tsai-a5')
        sid = self._doing_ws('自動名建立的', 'ws:auto')
        self._session('a', 'tradingbot #4｜實作', idle_min=60)
        self.assertEqual(todo_coord.unmapped_ws_claims(self.con), [sid])
        self.assertIn('另有 1 條 ws: 認領對不到 session',
                      coord_guards.idle_impl_reminder(self.con, now=NOW, sessions_dir=self.sess).text)

    def test_owner_record_overrides_ws_creator(self):
        """換手：建立者 #1、窗口 owner set 給 #4。現在的擁有者是 #4，#1 閒置要照常提醒。"""
        self._ws('handover', 'tradingbot #1｜實作')
        sid = self._doing_ws('換手的題', 'ws:handover')
        todo_coord.owner_set(self.con, f'{sid} 換手的題', 'tradingbot #4')
        self._session('a', 'tradingbot #4｜實作', idle_min=60)
        self._session('b', 'tradingbot #1｜實作', idle_min=60)
        self.assertEqual(self._idle(), [('tradingbot #1', 60)])

    def test_explicit_ws_root_param(self):
        other = Path(self.tmp.name) / 'other-ws'
        other.mkdir()
        import subprocess
        subprocess.run(['git', 'init', '-q', str(other / 'tradingbot-x')], check=True)
        subprocess.run(['git', '-C', str(other / 'tradingbot-x'), 'config', 'session-ws.owner-session',
                        'tradingbot #4｜實作'], check=True)
        sid = self._doing_ws('x', 'ws:x')
        self._session('a', 'tradingbot #4｜實作', idle_min=60)
        self.assertEqual(todo_coord.unmapped_ws_claims(self.con), [sid])
        self.assertEqual(todo_coord.unmapped_ws_claims(self.con, other), [])
        self.assertIsNone(coord_guards.idle_impl_reminder(self.con, now=NOW, sessions_dir=self.sess, ws_root=other))


class TestWindowHookInjectsIdle(unittest.TestCase):
    """跑 clone 裡的 hooks/window-inbox.sh，HOME 指向假家目錄、skill 連回本 checkout。"""
    REPO = Path(__file__).resolve().parents[3]

    def setUp(self):
        import subprocess
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.home = base / 'home'
        skills = self.home / '.claude' / 'skills'
        skills.mkdir(parents=True)
        (skills / 'todo-audit').symlink_to(self.REPO / 'skills' / 'todo-audit')
        audit = self.home / '.claude' / 'todos' / '.audit'
        audit.mkdir(parents=True)
        self.proj = base / 'demo'
        self.proj.mkdir()
        subprocess.run(['git', 'init', '-q', str(self.proj)], check=True)
        con = todo_store.connect(audit / 'demo.sqlite')
        todo_coord.role_set(con, 'demo #13', 'window')
        todo_coord.role_set(con, 'demo #4', 'impl')
        con.close()
        sess = self.home / '.claude' / 'sessions'
        sess.mkdir()
        now = datetime.now()
        for sid, name, idle in (('sid-win', 'demo #13｜窗口', 1), ('sid-imp', 'demo #4｜實作', 95)):
            (sess / f'{sid}.json').write_text(json.dumps(
                {'pid': os.getpid(), 'sessionId': sid, 'name': name, 'cwd': str(self.proj),
                 'status': 'idle', 'statusUpdatedAt': _ms(now - timedelta(minutes=idle))}))
        self.env = {'HOME': str(self.home), 'PATH': os.environ.get('PATH', '/usr/bin:/bin')}

    def _run(self, sid):
        import subprocess
        r = subprocess.run(['bash', str(self.REPO / 'hooks' / 'window-inbox.sh')], cwd=self.proj,
                           input=json.dumps({'session_id': sid}), capture_output=True, text=True,
                           env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)['hookSpecificOutput'] if r.stdout.strip() else None

    def test_window_wake_reminds_once_then_throttled(self):
        self.assertIsNone(self._run('sid-imp'))  # 非窗口不注入
        out = self._run('sid-win')
        self.assertIn('demo #4 閒置 1.6 小時', out['additionalContext'])
        self.assertIsNone(self._run('sid-win'))  # 2 小時內同一 session 不再提醒


# hook 層的失敗注入：子程序啟動時由 sitecustomize 先載入 coord_guards 並換掉指定函式，
# hook 之後的 import 拿到的就是被換過的模組。
_SITECUSTOMIZE = '''
import os, sys, time, builtins
from pathlib import Path
sys.path.insert(0, str(Path.home() / '.claude/skills/todo-audit/scripts'))
import coord_guards
mode = os.environ.get('INBOX_TEST_MODE', '')
if mode == 'idle_raises':
    def _boom(*a, **k):
        raise RuntimeError('注入的失敗')
    coord_guards.idle_impl_reminder = _boom
elif mode == 'suspect_hangs':
    def _hang(*a, **k):
        time.sleep(30)
    coord_guards.suspect_claims_reminder = _hang
elif mode == 'mark_raises':
    def _bad_mark(*a, **k):
        raise RuntimeError('注入的失敗')
    coord_guards.mark_reminded = _bad_mark
elif mode == 'alarm_during_log':
    # 第一次建 log 目錄時卡住，讓鬧鐘落在 _log 的 try 裡；可疑認領再掛住，
    # 若 _Late 被 _log 的 except Exception 吞掉，就只能等外層 timeout 殺掉、收件匣送不出去
    # 只在提醒真的跑過之後才卡住：預算不足的路徑也會先寫 log，那時鬧鐘還沒設，不能在那裡卡住
    _ran = [False]
    def _boom(*a, **k):
        _ran[0] = True
        raise RuntimeError('注入的失敗')
    def _hang(*a, **k):
        time.sleep(30)
    coord_guards.idle_impl_reminder = _boom
    coord_guards.suspect_claims_reminder = _hang
    _mkdir, _first = Path.mkdir, [True]
    def _slow_mkdir(self, *a, **k):
        if self.name == 'logs' and _ran[0] and _first[0]:
            _first[0] = False
            Path(os.environ['INBOX_TEST_MARK']).write_text('1')  # 證明確實進了 _log 才被鬧鐘打斷
            time.sleep(30)
        return _mkdir(self, *a, **k)
    Path.mkdir = _slow_mkdir
elif mode in ('killed_before_print', 'print_raises'):
    _orig = builtins.print
    def _print(*a, **k):
        if a and 'hookSpecificOutput' in str(a[0]):
            if mode == 'killed_before_print':
                os._exit(137)
            raise BrokenPipeError('注入的失敗')
        return _orig(*a, **k)
    builtins.print = _print
'''


class TestWindowHookFailureIsolation(TestWindowHookInjectsIdle):
    """審查要求的 hook 層整合測試：單一提醒失敗、逾時、送出前被殺。"""
    test_window_wake_reminds_once_then_throttled = None  # 父類測試不重跑

    def setUp(self):
        super().setUp()
        self.db = self.home / '.claude' / 'todos' / '.audit' / 'demo.sqlite'
        con = todo_store.connect(self.db)
        todo_coord.inbox_post(con, '已推送待 tester', 'demo #1', todo_ids='T-9')
        con.close()
        site = Path(self.tmp.name) / 'site'
        site.mkdir()
        (site / 'sitecustomize.py').write_text(_SITECUSTOMIZE)
        self.env['PYTHONPATH'] = str(site)

    def _mode(self, mode):
        self.env['INBOX_TEST_MODE'] = mode
        return self._run('sid-win')

    def _state(self):
        con = todo_store.connect(self.db)
        try:
            marks = con.execute("SELECT COUNT(*) FROM doc_meta WHERE project='_coord'"
                                " AND k LIKE 'idle_impl_notified_at:%'").fetchone()[0]
            unread = con.execute('SELECT COUNT(*) FROM coord_inbox WHERE read_at IS NULL').fetchone()[0]
        finally:
            con.close()
        return marks, unread

    def test_one_reminder_raising_still_delivers_inbox(self):
        out = self._mode('idle_raises')
        self.assertIn('已推送待 tester', out['additionalContext'])
        self.assertNotIn('閒置', out['additionalContext'])
        self.assertEqual(self._state(), (0, 0))  # 收件匣已讀；沒送出的提醒不記時

    def test_timeout_delivers_reminders_already_collected(self):
        # 不量子程序總耗時（含 bash 與專案解析，Pi5 高負載會誤報）；真的掛住時下面的 assertIn 就會失敗
        out = self._mode('suspect_hangs')
        self.assertIn('已推送待 tester', out['additionalContext'])
        self.assertIn('demo #4 閒置', out['additionalContext'])
        self.assertEqual(self._state(), (1, 0))  # 送出了 → 記時、標已讀

    def test_mark_reminded_failure_still_marks_inbox_read(self):
        out = self._mode('mark_raises')
        self.assertIn('demo #4 閒置', out['additionalContext'])
        self.assertEqual(self._state(), (0, 0))  # 節流沒記上，但收件匣標為已讀，不會每次重送

    def test_budget_exhausted_skips_reminders_and_delivers_inbox(self):
        self.env['WINDOW_INBOX_BUDGET_S'] = '0'
        out = self._run('sid-win')
        self.assertIn('已推送待 tester', out['additionalContext'])
        self.assertNotIn('閒置', out['additionalContext'])
        self.assertEqual(self._state(), (0, 0))

    def test_alarm_inside_log_not_swallowed(self):
        mark = Path(self.tmp.name) / 'entered-log'
        self.env['INBOX_TEST_MARK'] = str(mark)
        out = self._mode('alarm_during_log')
        if not mark.exists():
            self.skipTest('高負載下預算在進入提醒前就耗盡，未覆蓋 _log 內的鬧鐘情境')
        self.assertIsNotNone(out, '_Late 被吞掉：hook 被外層 timeout 殺掉，收件匣沒送出')
        self.assertIn('已推送待 tester', out['additionalContext'])
        self.assertEqual(self._state(), (0, 0))

    def test_oversized_budget_clamped_to_default(self):
        """預算只能調小：設成 60 秒時若沒夾回 4.5，鬧鐘晚於外層 timeout 5，提醒掛住就整支被殺、收件匣送不出去。"""
        self.env['WINDOW_INBOX_BUDGET_S'] = '60'
        out = self._mode('suspect_hangs')
        self.assertIsNotNone(out, '預算沒夾在 4.5：hook 被外層 timeout 殺掉')
        self.assertIn('已推送待 tester', out['additionalContext'])
        self.assertIn('demo #4 閒置', out['additionalContext'])

    def test_killed_before_print_leaves_no_throttle(self):
        self.assertIsNone(self._mode('killed_before_print'))
        self.assertEqual(self._state(), (0, 1))
        self.env.pop('INBOX_TEST_MODE')
        out = self._run('sid-win')  # 下次喚醒：提醒與收件匣都還在
        self.assertIn('demo #4 閒置', out['additionalContext'])
        self.assertIn('已推送待 tester', out['additionalContext'])

    def test_print_raising_leaves_no_throttle(self):
        self.assertIsNone(self._mode('print_raises'))
        self.assertEqual(self._state(), (0, 1))


if __name__ == '__main__':
    unittest.main()
