#!/bin/bash
# ~/.claude/hooks/window-inbox.sh
# UserPromptSubmit —— 窗口被任何理由喚醒時，注入收件匣未讀並標為已讀（B 案，D-048，2026-11-17）。
#
# 為什麼：#13 被 peer 喚醒的 153 段中，「讀完沒回」占 18% cache read（原估「只回收到」13% 經逐則檢查是裁決轉達，不計）。
# peer 改把不需回應的回報寫收件匣（todo_cli inbox post），窗口醒來時一次看完，不另外喚醒。
# 同一個時機順帶提醒可疑認領（孤兒／停滯，D-086），每 24 小時最多一次。
# 也提醒閒置的實作 session（閒置 30 分鐘以上、未登記 doing），同一 session 每 2 小時最多一次（A1，2026-11-26）。
# 非窗口不注入、也不標已讀。任何錯誤都放行；提醒的失敗／逾時記到 ~/.claude/logs/window-inbox.log。
INPUT="$(cat)"
_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$_SCRIPT_DIR/lib/project-resolve.sh"
_resolve_project 2>/dev/null || exit 0
DB="$HOME/.claude/todos/.audit/${PROJECT}.sqlite"
[ -f "$DB" ] || exit 0

HOOK_INPUT="$INPUT" timeout 5 python3 - "$DB" <<'PYEOF' 2>/dev/null
import json, math, os, sys, time
from pathlib import Path
_T0 = time.monotonic()
sys.path.insert(0, str(Path.home() / '.claude/skills/todo-audit/scripts'))


def _elapsed():
    """本程序啟動至今的秒數（含 import 前的直譯器啟動）；讀不到 /proc 退回 _T0 起算。"""
    try:
        start = int(Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19])
        return float(Path('/proc/uptime').read_text().split()[0]) - start / os.sysconf('SC_CLK_TCK')
    except (OSError, ValueError, IndexError):
        return time.monotonic() - _T0


def _log(what):
    """提醒失敗不能打斷收件匣，但也不該完全靜默：記一行到 log（超過 256KB 就從頭寫）。"""
    try:
        f = Path.home() / '.claude' / 'logs' / 'window-inbox.log'
        f.parent.mkdir(parents=True, exist_ok=True)
        mode = 'w' if f.exists() and f.stat().st_size > 256 * 1024 else 'a'
        with f.open(mode) as fh:
            fh.write(f'{time.strftime("%Y-%m-%dT%H:%M:%S")} {what}\n')
    except Exception:
        pass


try:
    import todo_store, todo_coord, coord_guards
    todo_store.BUSY_TIMEOUT_S = 2
    inp = json.loads(os.environ.get('HOOK_INPUT') or '{}')
    con = todo_store.connect(sys.argv[1])
    me = todo_coord.short_name(todo_coord.name_for_session_id(inp.get('session_id', '')) or '')
    win = todo_coord.window_name(con)
    if not me or me != win:
        sys.exit(0)
    items = todo_coord.inbox_take_unread(con, win, mark=False)
    msg = coord_guards.inbox_inject_text(items)
except Exception:
    sys.exit(0)
# 閒置產能提醒（A1）與可疑認領提醒（D-086）共用一個鬧鐘：外層 timeout 5 秒，鬧鐘用剩餘預算
# 4.5 - 已耗時，留 0.5 秒給送出與記時（高負載下啟動、import、等鎖就可能吃掉 2 秒以上，
# 寫死 3 秒會超過外層 timeout）。剩不到 0.5 秒就不跑提醒、直接送收件匣（再給 0.5 秒必然超過
# 5 秒，python 會在 print 前被殺）。卡住時放棄提醒、照送收件匣。閒置提醒只讀 session JSON 與 DB，
# 排在要跑 git 的可疑認領掃描前面，免得被它吃光時間。
# 提醒函式只回傳文案與待記的節流 key、不寫 DB；送出之後才記時（見 coord_guards.Reminder）。
# WINDOW_INBOX_BUDGET_S 只供測試調整總預算（預設 4.5 秒）。
reminders = []
import signal
# 繼承 BaseException：鬧鐘可能落在任何 except Exception 裡（_log、git 掃描），繼承 Exception 會被吞掉，
# 之後的 git 掃描就沒有鬧鐘保護、整支被外層 timeout 殺掉，收件匣這次送不出去。
# 也不可用 TimeoutError：它是 OSError，會被 git 掃描內的 except OSError 吞掉。
class _Late(BaseException):
    pass
def _give_up(*_):
    raise _Late
try:
    _budget = float(os.environ.get('WINDOW_INBOX_BUDGET_S') or 4.5)
except ValueError:
    _budget = 4.5
# 只能調小：大於 4.5 時鬧鐘會晚於外層 timeout 5，提醒一卡住收件匣就送不出去；nan／inf 退回預設
_budget = min(4.5, _budget) if math.isfinite(_budget) else 4.5
_left = _budget - _elapsed()
_skipped = False
try:
    if _left < 0.5:
        # 先寫 log 再放棄：排查時要分得出「逾時」與「根本沒跑」（此時鬧鐘尚未設定）
        _skipped = True
        _log(f'預算不足，跳過提醒（已耗時 {_elapsed():.1f} 秒，預算 {_budget} 秒）')
        raise _Late
    signal.signal(signal.SIGALRM, _give_up)
    signal.setitimer(signal.ITIMER_REAL, _left)
    for fn in (coord_guards.idle_impl_reminder, coord_guards.suspect_claims_reminder):
        try:
            r = fn(con)
        except _Late:
            raise
        except Exception as e:
            r = None  # 單一提醒失敗不影響另一個
            _log(f'{fn.__name__} 失敗：{type(e).__name__}: {e}')
        if r:
            reminders.append(r)
except _Late:
    signal.setitimer(signal.ITIMER_REAL, 0)  # 先關鬧鐘再寫 log
    if not _skipped:
        _log(f'提醒逾時（已耗時 {_elapsed():.1f} 秒），已取得 {len(reminders)} 則照送')
except Exception as e:
    _log(f'提醒流程失敗：{type(e).__name__}: {e}')
finally:
    signal.setitimer(signal.ITIMER_REAL, 0)
try:
    if con.in_transaction:
        con.rollback()  # 被鬧鐘打斷的讀取不能留著交易，免得混進下面的 commit
except Exception:
    pass
for r in reminders:
    msg = f'{msg}\n\n{r.text}' if msg else r.text
if msg:
    # 先送出再標已讀、再記節流：中途被 timeout 打斷時，下次重複注入，不會遺失
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit',
                                             'additionalContext': msg}}, ensure_ascii=False), flush=True)
    try:
        coord_guards.mark_reminded(con, [m for r in reminders for m in r.marks], commit=False)
    except Exception as e:
        # 記節流失敗不能連帶跳過標已讀，否則之後每次喚醒都重送同一批收件匣
        try:
            con.rollback()
        except Exception:
            pass
        _log(f'記節流失敗：{type(e).__name__}: {e}')
    try:
        todo_coord.inbox_mark_read(con, [i['id'] for i in items])  # 與節流同一筆 commit
    except Exception as e:
        _log(f'標已讀失敗：{type(e).__name__}: {e}')
PYEOF
exit 0
