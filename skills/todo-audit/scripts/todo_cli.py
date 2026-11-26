#!/usr/bin/env python3
"""待辦 CLI —— DB 是真相來源，本檔是唯一官方入口。

為什麼不讓人／agent 直接讀儲存層：條目裡的行號與數字都是稽核當下的快照，
直接讀出來的內容看起來完整、格式漂亮，於是不會被質疑。本檔的每一條讀取
指令都強制在最前面印出新鮮度，並讓每個條目自帶 state 標籤，使過期資料
無法偽裝成現況。
"""
import argparse
import json
import os
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import todo_coord
import todo_deps
import todo_flags
import todo_store


def audit_dir():
    return Path(os.environ.get('HOME', Path.home())) / '.claude' / 'todos' / '.audit'


def db_for(project):
    return audit_dir() / f'{project}.sqlite'


def mirror_path(project):
    return (Path(os.environ.get('HOME', Path.home()))
            / '.claude' / 'todos' / f'{project}.view.md')


def header(con):
    f = todo_store.freshness(con)
    if f['last_run'] is None:
        return ('⚠️ 從未稽核 —— 本清單沒有任何新鮮度證據。\n'
                '   動工前請跑：todo_cli.py audit\n')
    age = f['age_hours']
    when = f'{age:.0f} 小時前' if age < 48 else f'{age/24:.0f} 天前'
    mark = '🔴' if f['stale'] else '⚠️'
    return (f"{mark} 上次稽核 {f['last_run'][:16]}（{when}）"
            f"· 標紅 {f['flagged']} 條 · 其中 {f['unreviewed']} 條從未人工複驗\n"
            f"   本輸出為稽核當下的觀察，動工前請重跑：todo_cli.py audit\n")


def rows(con, include_all=False, section=None, only_doing=False, by=None):
    q = ('SELECT short_id, key, raw_title, status, status_by, status_at,'
         ' progress, spec_path, memory_ref'
         ' FROM todo WHERE sort_order IS NOT NULL')
    p = []
    if not include_all:
        q += " AND status IN ('pending','doing')"
    if only_doing:
        q += " AND status='doing'"
    if by:
        q += ' AND status_by=?'
        p.append(by)
    if section:
        q += ' AND section=?'
        p.append(section)
    q += ' ORDER BY sort_order'
    return con.execute(q, p).fetchall()


def claim_tag(status, status_by, status_at):
    """認領資訊的顯示形式。pending 不印任何東西 —— 沒認領的條目
    多一段括號只是噪音；有認領的則必須同時帶「誰」與「多久前」，
    缺後者就分不出這是活著的 session 還是三天前的殘留。"""
    if not status or status == 'pending':
        return ''
    who = status_by or '(未署名)'
    return f' ({status} by {who} · {todo_store.humanize_age(status_at)})'


def body_of(con, key):
    return [t for (t,) in con.execute(
        'SELECT text FROM todo_line WHERE todo_key=? ORDER BY seq', (key,))]


_FLAG_LABELS = {'implemented': 'implemented', 'reviewed': 'reviewed',
               'committed': 'committed', 'compiled': 'compiled',
               'tested': 'tested', 'live_tested': 'live_tested',
               'deployed': 'deployed'}


def progress_bar(progress):
    p = progress or 0
    return ' '.join(
        f"{'✅' if todo_flags.has(p, name) else '⬜'}{_FLAG_LABELS[name]}"
        for name in todo_flags.ORDER)


def item_progress_lines(progress, spec_path, memory_ref, indent='  '):
    """進度視覺化＋非空 spec/memory 參照的顯示行，供 list/show/dump 三處共用
    ——避免三個指令各自重複同一段列印邏輯。"""
    lines = [f'{indent}進度：{progress_bar(progress)}']
    if spec_path:
        lines.append(f'{indent}spec: {spec_path}')
    if memory_ref:
        lines.append(f'{indent}memory: {memory_ref}')
    return lines


def cmd_list(con, args):
    # list 刻意不印進度／spec／memory —— 那些是「要這條的細節時」才需要
    # 的資訊（show/dump 已經提供），每條都印只會讓這份本來就長的清單
    # 更長，而多數項目根本還沒動過任何旗標。
    print(header(con))
    # --ready：只列 pending 且未被任何 blocks 邊卡住的條目——集合先算好，
    # 逐條比對 key 是否在集合內，不改動 rows() 既有的 SQL 過濾邏輯。
    ready = set(todo_store.ready_keys(con)) if args.ready else None
    for (sid, key, raw, status, sby, sat, _progress, _spec_path,
        _memory_ref) in rows(con, section=args.section, only_doing=args.doing,
                             by=args.by):
        if ready is not None and key not in ready:
            continue
        st = todo_store.state_of(con, key)
        print(f'  {sid}  [{st}]{claim_tag(status, sby, sat)} {raw[6:]}')


def cmd_show(con, args):
    key = todo_store.resolve_ref(con, args.ref)
    print(header(con))
    r = con.execute('SELECT short_id, raw_title, status, status_note,'
                    ' status_by, status_at, progress, spec_path, memory_ref'
                    ' FROM todo WHERE key=?', (key,)).fetchone()
    owner = (f'  by={r[4] or "(未署名)"} @ {r[5] or "時間不明"}'
             f'（{todo_store.humanize_age(r[5])}）'
             if r[2] and r[2] != 'pending' else '')
    print(f'  {r[0]}  [{todo_store.state_of(con, key)}]  status={r[2]}{owner}'
          + (f'  note={r[3]}' if r[3] else ''))
    print(f'  {r[1]}')
    for line in item_progress_lines(r[6], r[7], r[8], indent='  '):
        print(line)
    events = todo_store.list_events(con, key)
    if events:
        print('  變更軌跡：')
        for action, old, new, by, at in events:
            who = f'（by {by}）' if by else ''
            if action == 'status':
                print(f'    {at}  status: {old} → {new}{who}')
            elif action in ('dep_add', 'dep_rm'):
                # old_value/new_value 存的是 f'{kind}:{key}'，key 是內部
                # sha1 key（16 碼 hash），不是使用者看得懂的 short_id——
                # 比照 list_deps() 的既有慣例轉成 short_id 才印，查無條目
                # （已被刪除）時 fallback 成 key[:8]，不讓查詢直接失敗。
                raw = new if action == 'dep_add' else old
                kind, other_key = raw.split(':', 1)
                sid = con.execute('SELECT short_id FROM todo WHERE key=?',
                                  (other_key,)).fetchone()
                other_sid = sid[0] if sid else other_key[:8]
                print(f'    {at}  {action}: {kind}:{other_sid}{who}')
    # 印出 seq —— edit --line / rm --line 要靠它指名，不顯示就沒法用
    for seq, text in con.execute(
            'SELECT seq, text FROM todo_line WHERE todo_key=? ORDER BY seq',
            (key,)):
        print(f'{seq:>3} {text}' if args.seq else text)


def cmd_dump(con, args):
    if args.format == 'json':
        out = []
        for (sid, key, raw, status, sby, sat, progress, spec_path,
            memory_ref) in rows(con, include_all=args.all,
                                section=args.section):
            out.append({'short_id': sid, 'key': key, 'title': raw[6:],
                        'status': status, 'status_by': sby, 'status_at': sat,
                        'state': todo_store.state_of(con, key),
                        'progress': todo_flags.summary(progress),
                        'spec_path': spec_path, 'memory_ref': memory_ref,
                        'body': body_of(con, key)})
        print(json.dumps({'freshness': todo_store.freshness(con), 'items': out},
                         ensure_ascii=False, indent=2))
        return
    print(header(con))
    for (sid, key, raw, status, sby, sat, progress, spec_path,
        memory_ref) in rows(con, include_all=args.all, section=args.section):
        st = todo_store.state_of(con, key)
        print(f'\n{sid} [{st}]{claim_tag(status, sby, sat)} {raw}')
        for line in item_progress_lines(progress, spec_path, memory_ref,
                                        indent='    '):
            print(line)
        for text in body_of(con, key):
            print(text)


def cmd_search(con, args):
    print(header(con))
    hits = todo_store.search(con, args.pattern, include_all=args.all)
    print(f'「{args.pattern}」命中 {len(hits)} 條：')
    for sid, key, raw, status in hits:
        st = todo_store.state_of(con, key)
        tag = '' if status == 'pending' else f' ({status})'
        print(f'  {sid}  [{st}]{tag} {raw[6:]}')


def cmd_note(con, args):
    key = todo_store.resolve_ref(con, args.ref)
    seq = todo_store.append_note(con, key, args.text)
    todo_store.write_mirror(con, args.project_resolved,
                            mirror_path(args.project_resolved))
    sid = con.execute('SELECT short_id FROM todo WHERE key=?',
                      (key,)).fetchone()[0]
    print(f'{sid} 追加第 {seq} 行')


def cmd_edit(con, args):
    key = todo_store.resolve_ref(con, args.ref)
    if (args.title is None and args.line is None and args.spec is None
            and args.memory is None and args.section is None):
        print('需指定 --title、--line N <text>、--spec、--memory 或 --section',
              file=sys.stderr)
        return 5
    if args.title is not None:
        key = todo_store.edit_title(con, key, args.title)
    if args.line is not None:
        if args.text is None:
            print('--line 需搭配新內容（位置參數 text）', file=sys.stderr)
            return 5
        todo_store.edit_line(con, key, args.line, args.text)
    if args.spec is not None:
        todo_store.set_spec_path(con, key, args.spec)
    if args.memory is not None:
        todo_store.set_memory_ref(con, key, args.memory)
    if args.section is not None:
        todo_store.set_section(con, key, args.section)
    todo_store.write_mirror(con, args.project_resolved,
                            mirror_path(args.project_resolved))
    sid = con.execute('SELECT short_id FROM todo WHERE key=?',
                      (key,)).fetchone()[0]
    print(f'{sid} 已更新')


def cmd_rm(con, args):
    key = todo_store.resolve_ref(con, args.ref)
    sid, raw = con.execute('SELECT short_id, raw_title FROM todo WHERE key=?',
                           (key,)).fetchone()
    if args.line is not None:
        todo_store.remove_line(con, key, args.line)
        print(f'{sid} 已刪除第 {args.line} 行')
    else:
        # 刪整條是抹除，不是完成 —— 要求明示，避免手滑
        if not args.force:
            print(f'即將**永久刪除** {sid}：{raw[6:]}', file=sys.stderr)
            print('這是抹除不是完成。若只是做完了，用 todo-done.sh 或 '
                  'mark done（會保留記錄）。', file=sys.stderr)
            print('確定要刪請加 --force。', file=sys.stderr)
            return 5
        todo_store.remove_item(con, key)
        print(f'{sid} 已永久刪除')
    todo_store.write_mirror(con, args.project_resolved,
                            mirror_path(args.project_resolved))


PRUNE_MIN_DAYS = 30


def cmd_prune(con, args):
    """依年齡清除「未開工」的 pending —— 每週 cron 呼叫，不經 audit 證據。

    判準刻意收窄到最沒爭議的一類：done/unpick 是歷史、doing 有人認領、
    點過任何交付旗標（progress != 0）的 pending 已經開工，一律不動。
    date='1970-01-01' 是標題解析不到日期時的預設值，代表「未知」而非
    「最舊」—— 不排除的話，它們會是第一批被刪的。
    """
    if args.older_than_days < PRUNE_MIN_DAYS:
        # 打錯一個數字（0、-60、6）就會一次清光所有 pending，且不留備份
        print(f'--older-than-days 至少 {PRUNE_MIN_DAYS}（收到 '
              f'{args.older_than_days}）', file=sys.stderr)
        return 2
    today = (date.fromisoformat(args.today) if args.today else date.today())
    cutoff = (today - timedelta(days=args.older_than_days)).isoformat()
    # 選取與刪除必須在同一個寫入 transaction 內：否則選完之後、刪之前，
    # 別的 session 可以 mark doing / flag set，而 remove_item 只看 key，
    # 會把剛被認領的條目抹掉，對方下一個指令只拿到「查無條目」。
    # IMMEDIATE 讓對方的寫入在這段期間等鎖，一次 commit 也順帶消除
    # 中途失敗留下半套狀態的可能。
    con.execute('BEGIN IMMEDIATE')
    try:
        victims = con.execute(
            "SELECT key, short_id, raw_title FROM todo"
            " WHERE sort_order IS NOT NULL AND status='pending'"
            " AND COALESCE(progress, 0)=0"
            " AND date < ? AND date != '1970-01-01'"
            " ORDER BY date", (cutoff,)).fetchall()
        verb = '將刪除' if args.dry_run else '已刪除'
        for key, sid, raw in victims:
            print(f'{verb} {sid}：{raw[6:]}')
            # 被刪的條目若擋著別人，對方會默默變成 ready —— 留痕在 log
            for a, kind, b in con.execute(
                    'SELECT f.short_id, d.kind, t.short_id FROM todo_dep d'
                    ' LEFT JOIN todo f ON f.key=d.from_key'
                    ' LEFT JOIN todo t ON t.key=d.to_key'
                    ' WHERE d.from_key=? OR d.to_key=?', (key, key)).fetchall():
                print(f'  ↳ 解除依賴：{a} {kind} {b}')
            if not args.dry_run:
                todo_store.remove_item(con, key, commit=False)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    print(f'[{args.project_resolved}] 早於 {cutoff} 的未開工 pending：'
          f'{verb} {len(victims)} 條')
    if victims and not args.dry_run:
        todo_store.write_mirror(con, args.project_resolved,
                                mirror_path(args.project_resolved))


def cmd_stats(con, args):
    print(header(con))
    total = 0
    for k, v in con.execute(
            'SELECT status, COUNT(*) FROM todo WHERE sort_order IS NOT NULL'
            ' GROUP BY status'):
        print(f'  {k or "(null)":<10} {v}')
        total += v
    print(f'  {"total":<10} {total}')


def cmd_mark(con, args):
    key = todo_store.resolve_ref(con, args.ref)
    todo_store.set_status(con, key, args.status, by=args.by, note=args.note,
                          force=args.force)
    todo_store.write_mirror(con, args.project_resolved,
                            mirror_path(args.project_resolved))
    # pending 時 by 已在 store 層被清掉，印出來會誤導成「仍掛在他名下」
    who = ('（已釋放認領）' if args.status == 'pending'
           else f'（by {args.by}）' if args.by else '')
    print(f'{args.ref} → {args.status}{who}')
    # 純資訊提示：done/unpick 才可能讓下游解阻塞，pending 本身仍是
    # blocker，查了也是空結果——不觸發任何會改 status 的呼叫。
    if args.status in ('done', 'unpick'):
        unblocked = todo_store.newly_unblocked_after(con, key)
        if unblocked:
            print(f'→ 因此變為可動手（無阻塞）：{", ".join(unblocked)}')


def cmd_flag(con, args):
    key = todo_store.resolve_ref(con, args.ref)
    before_status, before_by = con.execute(
        'SELECT status, status_by FROM todo WHERE key=?', (key,)).fetchone()
    new_progress = todo_store.set_progress(con, key, args.op, args.name)
    after_status = con.execute(
        'SELECT status FROM todo WHERE key=?', (key,)).fetchone()[0]
    todo_store.write_mirror(con, args.project_resolved,
                            mirror_path(args.project_resolved))
    sid = con.execute('SELECT short_id FROM todo WHERE key=?',
                      (key,)).fetchone()[0]
    print(f'{sid} 進度 {args.op} {args.name} → {progress_bar(new_progress)}')
    # set_progress() 在七旗標補滿時會靜默把 status 轉成 done（不經過
    # set_status() 的認領守衛）——CLI 這裡補一行公告，避免條目在下一次
    # list 時無聲從清單消失，讓認領者摸不著頭緒（見 SKILL.md 的教訓）。
    if before_status != 'done' and after_status == 'done':
        who = f'（原認領者 {before_by} 保留）' if before_by else ''
        print(f'  → 七旗標全滿，status 自動轉為 done{who}')


def cmd_dep(con, args):
    """依賴關係子指令：`dep list <ref>`／`dep add <from_ref> <kind> <to_ref>`／
    `dep rm <from_ref> <kind> <to_ref>`。

    kind 的合法值由 argparse 的 `choices=todo_deps.KINDS` 在解析階段就擋掉
    未知值（exit code 2，錯誤訊息含被拒的字面值），不需要在這裡重複判斷。

    from_ref/to_ref 各自 resolve_ref 失敗時分開 catch KeyError——main() 的
    通用 handler 只認得單一 `args.ref` 屬性，`dep add`/`dep rm` 卻有兩個
    ref 參數；若讓例外原樣往上冒，to_ref 查無條目時使用者會看到「查無
    條目：{from_ref 的值}」這種指錯對象的誤導訊息，所以在此就地攔截、
    各自印出真正查無的那個 ref。

    resolve_ref() 除了 KeyError 還會拋 AmbiguousRef（同一個 ref 命中多筆
    條目）——同樣的道理：main() 的通用 handler 只認 args.ref，若讓
    AmbiguousRef 原樣冒上去，to_ref 命中多筆時使用者會看到「args.ref 命中
    N 筆」這種指錯對象的誤導訊息，所以比照 KeyError 的作法也在此就地攔截。
    """
    if args.action == 'list':
        key = todo_store.resolve_ref(con, args.ref)
        sid = con.execute('SELECT short_id FROM todo WHERE key=?',
                          (key,)).fetchone()[0]
        deps = todo_store.list_deps(con, key)
        if not deps:
            print(f'{sid} 沒有任何依賴關係')
            return
        # 同時涵蓋雙方向：out（本條目阻塞誰／指向誰）與 in（誰阻塞本條目／
        # 誰指向本條目），list_deps() 已把兩個方向都算好，這裡只管排版。
        for direction, kind, _other_key, other_sid in deps:
            arrow = (f'{sid} -{kind}-> {other_sid}' if direction == 'out'
                     else f'{other_sid} -{kind}-> {sid}')
            print(f'  {arrow}')
        return

    if args.kind is None or args.to_ref is None:
        print('dep add/rm 需要三個參數：<from_ref> <kind> <to_ref>',
              file=sys.stderr)
        return 5

    try:
        from_key = todo_store.resolve_ref(con, args.ref)
    except KeyError:
        print(f'查無條目：{args.ref}', file=sys.stderr)
        return 4
    except todo_store.AmbiguousRef as e:
        print(f'「{args.ref}」命中 {len(e.candidates)} 筆，請指名：', file=sys.stderr)
        for sid, key, title in e.candidates:
            print(f'  {sid}  {title[:60]}', file=sys.stderr)
        return 3
    try:
        to_key = todo_store.resolve_ref(con, args.to_ref)
    except KeyError:
        print(f'查無條目：{args.to_ref}', file=sys.stderr)
        return 4
    except todo_store.AmbiguousRef as e:
        print(f'「{args.to_ref}」命中 {len(e.candidates)} 筆，請指名：', file=sys.stderr)
        for sid, key, title in e.candidates:
            print(f'  {sid}  {title[:60]}', file=sys.stderr)
        return 3

    if args.action == 'add':
        todo_store.add_dep(con, from_key, to_key, args.kind, by=args.by)
        print(f'{args.ref} -{args.kind}-> {args.to_ref} 已新增')
    else:
        # remove_dep() 的 KeyError 是「這條邊不存在」，不是「args.ref 這個
        # 條目查無」——不能讓它冒到 main() 的通用 except KeyError（那裡只認
        # args.ref，會印出指錯對象、更容易誤導使用者的訊息）。就地攔截，
        # 讓 remove_dep() 自己組好的訊息原樣印出。
        try:
            todo_store.remove_dep(con, from_key, to_key, args.kind, by=args.by)
        except KeyError as e:
            print(e.args[0] if e.args else e, file=sys.stderr)
            return 4
        print(f'{args.ref} -{args.kind}-> {args.to_ref} 已刪除')


def cmd_add(con, args):
    # 重複提示（不阻擋）—— 沿用 todo-add.sh 原有行為。
    # 刻意設計成「提示但不阻擋」：高相似不等於重複，實測錨點共現滿分的
    # 兩條（preview 超時／dry-run 超時）其實是同一件事的兩半，都得做。
    # 自動合併或忽略會靜默吃掉待辦。
    if not args.no_similar:
        try:
            import contextlib
            import todo_audit
            # 提示一律走 stderr —— stdout 是 short_id 的專用通道，
            # 呼叫端（todo-add.sh 的使用者、腳本）靠它取回新條目編號。
            # 原 todo-add.sh:80 也是 >&2，這個約定不能在薄殼化時弄丟。
            with contextlib.redirect_stdout(sys.stderr):
                todo_audit.similar_mode(db_for(args.project_resolved),
                                        args.title, topn=5)
        except Exception as e:
            print(f'[add] (相似度檢查跳過：{e} — 不影響寫入)', file=sys.stderr)
    sid = todo_store.append_item(con, args.project_resolved,
                                 args.title, args.tags, args.note)
    todo_store.write_mirror(con, args.project_resolved,
                            mirror_path(args.project_resolved))
    print(sid)


def cmd_render(con, args):
    todo_store.write_mirror(con, args.project_resolved,
                            mirror_path(args.project_resolved))
    print(mirror_path(args.project_resolved))


def cmd_similar(con, args):
    key = todo_store.resolve_ref(con, args.ref)
    r = con.execute('SELECT short_id, title FROM todo WHERE key=?',
                    (key,)).fetchone()
    query = f"{r[1]} {' '.join(body_of(con, key))}"
    import todo_audit
    print(header(con))
    print(f'與 {r[0]} 相似的條目：')
    todo_audit.similar_mode(db_for(args.project_resolved), query,
                            topn=args.top, exclude_title=r[1])


def cmd_audit(con, args):
    import subprocess
    con.close()
    script = Path(__file__).resolve().parent / 'todo_audit.py'
    return subprocess.call([sys.executable, str(script),
                            str(db_for(args.project_resolved)), '.'])


def _resolve_ref_path(base, value):
    """spec_path／memory_ref 皆相對 repo root 解析（spec §7）；
    絕對路徑原樣使用。"""
    p = Path(value)
    return p if p.is_absolute() else base / value


def _me(args):
    return getattr(args, 'by', None) or todo_coord.name_for_current_process() or '(未知 session)'


def cmd_board(con, args):
    print(todo_coord.board_text(con, max_chars=10_000))
    return 0


def cmd_role(con, args):
    if args.action == 'set':
        if not args.name or not args.role:
            print('用法：role set <session> <role> [--reports-to <session>]', file=sys.stderr)
            return 2
        try:
            todo_coord.role_set(con, args.name, args.role, reports_to=args.reports_to)
        except ValueError as e:
            print(f'❌ {e}', file=sys.stderr)
            return 2
        print(f'{todo_coord.short_name(args.name)} → {todo_coord.ROLES[args.role]}'
              + (f'（←{todo_coord.short_name(args.reports_to)}）' if args.reports_to else ''))
        return 0
    for r in con.execute('SELECT name, role, reports_to, updated_at FROM coord_role ORDER BY name'):
        print(f'{r[0]}  {todo_coord.ROLES.get(r[1], r[1])}'
              + (f'  ←{r[2]}' if r[2] else '') + f'  @ {r[3]}')
    return 0


def _print_owner(o):
    extra = '  '.join(x for x in (o['role'] and f'角色={o["role"]}',
                                  o['todo_ids'] and f'todo={o["todo_ids"]}') if x)
    tail = f'  ⌛ 無編號且逾 {todo_coord.OWNER_NOID_TTL_H} 小時未更新，視為已結案' if o.get('expired') else ''
    print(f'{o["topic"]}  →  {o["owner"]}  {extra}  @ {o["updated_at"]} by {o["updated_by"] or "?"}{tail}')


def cmd_owner(con, args):
    if args.action == 'set':
        if not args.topic or not args.owner:
            print('用法：owner set <題目> <session> [--role R] [--todo T-NNN]', file=sys.stderr)
            return 2
        todo_coord.owner_set(con, args.topic, args.owner, role=args.role,
                             todo_ids=args.todo, by=_me(args))
        print(f'{args.topic} → {todo_coord.short_name(args.owner)}')
        return 0
    if args.action == 'prune':
        for msg in todo_coord.owner_prune(con, dry_run=args.dry_run):
            print(msg)
        return 0
    if args.action == 'rm':
        ok = todo_coord.owner_rm(con, args.topic or '')
        print('已移除' if ok else '查無此題目')
        return 0 if ok else 1
    rows = (todo_coord.owner_who(con, args.topic, include_expired=args.all)
            if args.action == 'who' else todo_coord.owner_list(con))
    if not rows:
        print('查無擁有者登記。若有人在做卻沒登記，請先 owner set。')
        return 1 if args.action == 'who' else 0
    for o in rows:
        _print_owner(o)
    return 0


def cmd_orphans(con, args):
    orphans = todo_coord.orphan_claims(con)
    stale = todo_coord.stale_claims(con)
    if not orphans and not stale:
        print(f'沒有可疑認領（doing 的工作區都在，且 {todo_coord.STALE_DAYS} 天內都有活動）。')
        return 0
    if orphans:
        print(f'孤兒認領 {len(orphans)} 條：認領者是 ws:<名稱>，但 {todo_coord.WS_ROOT} 下已無該工作區。')
    for r in orphans:
        print(f'  {r["short_id"]}  {r["by"]}  認領 {r["claimed_at"]}'
              f'  最後活動 {r["last_activity"]}（{todo_store.humanize_age(r["last_activity"])}）'
              f'  {r["title"]}')
    if stale:
        print(f'停滯認領 {len(stale)} 條：{todo_coord.STALE_DAYS} 天內沒有狀態變更、note、'
              '工作區 commit 或未提交修改。')
    for r in stale:
        print(f'  {r["short_id"]}  {r["by"]}  認領 {r["claimed_at"]}'
              f'  最後活動 {r["last_activity"]}（{todo_store.humanize_age(r["last_activity"])}）'
              f'  {r["title"]}')
    print('不一定是遺棄 —— 可能在等部署後驗收或外部環境。逐條判斷：')
    print('  沒人在做 → mark <T> pending --by <原認領者> --note "釋放理由"')
    print('  等的環境已不存在（例：testnet 停擺、key 停用）→ 重評驗收條件，改寫條目或拆出後置驗收條目後釋放')
    return 0


def cmd_inbox(con, args):
    if args.action == 'post':
        try:
            r = todo_coord.inbox_post(con, args.text, _me(args), to=args.to, todo_ids=args.todo)
        except ValueError as e:
            print(f'❌ {e}', file=sys.stderr)
            return 2
        print(f'已寫入收件匣 → {r["to"]}（未讀 {r["unread"]} 則，最舊 {r["oldest_min"]} 分鐘）。'
              '窗口下次被喚醒時會一次看到，不需要另外通知。')
        if r['flush']:
            print(f'⚠ 收件匣積壓已超過 {todo_coord.INBOX_FLUSH_MIN} 分鐘，請另外 SendMessage 給 {r["to"]} 一則：'
                  f'「【彙整】收件匣有 {r["unread"]} 則未讀，最舊 {r["oldest_min"]} 分鐘。」'
                  '（不必附內容，窗口醒來會自動看到全部）')
        return 0
    rows = todo_coord.inbox_list(con, to=args.to, unread_only=args.unread, limit=args.limit)
    if not rows:
        print('收件匣沒有符合的條目。')
        return 0
    for r in rows:
        state = '未讀' if not r['read_at'] else f'已讀 {r["read_at"]}'
        tid = f'（{r["todo_ids"]}）' if r['todo_ids'] else ''
        print(f'#{r["id"]}  {r["created_at"]}  {r["from_name"] or "?"} → {r["to_name"]}{tid}  [{state}]')
        print(f'    {r["body"]}')
    return 0


_DECISION_ADD_USAGE = ('decision add --topic … --quote …（Cast 原文） [--summary …]'
                       ' [--supersedes D-NNN [--verified "查了什麼"]]'
                       f'（推翻建立未滿 {todo_coord.QUICK_SUPERSEDE_MIN} 分鐘的裁決時 --verified 必填）')


def cmd_decision(con, args):
    if args.action == 'add':
        if not args.topic or not args.quote:
            print(f'用法：{_DECISION_ADD_USAGE}', file=sys.stderr)
            return 2
        try:
            did = todo_coord.decision_add(con, args.topic, args.quote, summary=args.summary,
                                          supersedes=args.supersedes,
                                          asked_by=args.asked_by or _me(args),
                                          decided_at=args.at, id=args.id,
                                          verified=args.verified)
        except todo_coord.SupersedeTooSoon as e:
            print(f'❌ {e}', file=sys.stderr)
            print(f'用法：{_DECISION_ADD_USAGE}', file=sys.stderr)
            return 2
        except (ValueError, sqlite3.IntegrityError) as e:
            print(f'❌ {e}', file=sys.stderr)
            return 2
        print(did + (f'（取代 {args.supersedes}）' if args.supersedes else ''))
        return 0
    rows = (todo_coord.decision_match(con, args.text or '', limit=5) if args.action == 'match'
            else todo_coord.decision_list(con, topic=args.text, include_all=args.all))
    if not rows:
        print('查無裁決。')
        return 0
    for d in rows:
        tag = '' if d['status'] == 'active' else f'［{d["status"]}］'
        print(f'{d["id"]}{tag}  {d["decided_at"]}  {d["topic"]}')
        print(f'    原文：{d["cast_quote"]}')
        if d['summary']:
            print(f'    摘要：{d["summary"]}')
        if d['supersedes']:
            print(f'    取代：{d["supersedes"]}')
        if d['verified']:
            print(f'    查證：{d["verified"]}')
    return 0


def cmd_doctor(con, args):
    """自我診斷（REQ-3）。逐行 OK/WARN/FAIL 前綴、純文字無顏色、可 grep，
    exit code 恆為 0 —— 診斷工具的職責是印出發現，不是自己跑不起來。

    `con` 可能是 None：main() 依 G-3（零寫入副作用）在觸碰
    `todo_store.connect()` 之前就把「DB 不存在」的案例分流到這裡 ——
    `connect()` 對不存在的路徑會直接建檔（executescript(BASE_SCHEMA)），
    這本身就是診斷動作不該有的副作用，所以連呼叫都不能發生。

    「repo root」用執行時的 cwd（與 cmd_audit 把 `'.'` 傳給
    todo_audit.py 的既有慣例一致），不是靠 `--path` 或往上找 marker。

    search_dirs 的來源層級直接消費 `todo_config.load_config()` 回傳的
    provenance（'builtin'/'user-global'/'per-repo'，逐字沿用，不翻譯、
    不自行重做三層探測 —— 兩份合併邏輯遲早分歧）。
    """
    import todo_audit
    import todo_config
    import todo_deps

    repo = Path.cwd()
    db = db_for(args.project_resolved)
    home = Path(os.environ.get('HOME', Path.home()))

    print(f'OK   project={args.project_resolved}  path={repo}')

    if con is None:
        print(f'FAIL DB 不存在：{db}')
        print(f'     請先建庫：python3 {Path(__file__).resolve()} init '
              f'--project {args.project_resolved}')
    else:
        print(f'OK   DB 存在：{db}')
        f = todo_store.freshness(con)
        if f['last_run'] is None:
            print('WARN 從未稽核 —— 動工前請跑：todo_cli.py audit')
        else:
            age = f['age_hours']
            when = f'{age:.0f} 小時前' if age < 48 else f'{age / 24:.0f} 天前'
            print(f'OK   上次稽核 {f["last_run"][:16]}（{when}）')
            row = con.execute(
                'SELECT degraded FROM run ORDER BY id DESC LIMIT 1').fetchone()
            if row and row[0]:
                print('WARN 上次稽核處於 WEAK_AUDIT 降級狀態 —— '
                      'search_dirs 零命中，死碼偵測（GONE 判定）當次失效')
            else:
                print('OK   上次稽核未處於降級狀態')

    if con is not None:
        for sid, spec_path, memory_ref in con.execute(
                "SELECT short_id, spec_path, memory_ref FROM todo"
                " WHERE sort_order IS NOT NULL"
                " AND (spec_path IS NOT NULL OR memory_ref IS NOT NULL)"):
            if spec_path and not _resolve_ref_path(repo, spec_path).exists():
                print(f'WARN {sid} 的 spec_path 指向不存在的檔案：{spec_path}')
            if memory_ref and not _resolve_ref_path(repo, memory_ref).exists():
                print(f'WARN {sid} 的 memory_ref 指向不存在的檔案：{memory_ref}')

    # REQ-8：todo_dep 依賴圖完整性 —— 懸空邊（from_key/to_key 指向不存在
    # 的條目）與環狀依賴，只 WARN 不修復（不刪邊、不斷環），exit code
    # 仍恆為 0。懸空檢查同時查 from_key 與 to_key 兩側，缺一側會漏掉
    # 「正常條目被刪除後留下的孤兒邊」這種情況。環檢測依 kind 分開跑
    # （blocks 一張圖、parent-child 一張圖），related/discovered-from
    # 是無序或非阻塞語意，不做環檢測。WARN 訊息一律轉成 short_id 呈現，
    # 不印 todo_dep 表裡的原始 sha1 hash key（不可讀）。
    if con is not None:
        for from_key, to_key, kind in con.execute(
                'SELECT from_key, to_key, kind FROM todo_dep'):
            for k, role in ((from_key, 'from_key'), (to_key, 'to_key')):
                if con.execute('SELECT 1 FROM todo WHERE key=?',
                              (k,)).fetchone() is None:
                    print(f'WARN todo_dep 有懸空 {role}'
                          f'（{kind} 邊指向不存在的條目）：{k}')
        for kind in ('blocks', 'parent-child'):
            edges = con.execute(
                'SELECT from_key, to_key FROM todo_dep WHERE kind=?',
                (kind,)).fetchall()
            cyc = todo_deps.any_cycle(edges)
            if cyc:
                names = ' → '.join(
                    (con.execute('SELECT short_id FROM todo WHERE key=?',
                                (k,)).fetchone() or [k])[0] for k in cyc)
                print(f'WARN {kind} 邊存在環狀依賴：{names}')

    defaults = {'search_dirs': list(todo_audit.SEARCH_DIRS),
               'scan_exts': list(todo_audit.SCAN_EXTS)}
    config, provenance, config_warnings = todo_config.load_config(repo, defaults, home=home)
    # Stage 7 第五輪：某一層 config 被拒絕（JSON 語法錯誤／型別錯誤）時，
    # 先前只印到 stderr——若 fallback 到的下一層剛好也命中檔案，下面的
    # search_dirs 分支會印出一行乾淨的 OK，使用者完全看不出 config 其實
    # 被拒絕過。這裡把每個被拒絕層的原因印在 OK/WARN 命中判定之前，
    # 用 doctor 既有的 WARN 前綴格式（可被同一套 PREFIX_RE 抓到）。
    for w in config_warnings:
        print(f'WARN config 層被忽略：{w}')
    files, _by_name = todo_audit.collect_source_files(repo, config)
    hit_count = len(files)
    source = provenance.get('search_dirs', 'builtin')
    # 判定規則（「未設定」vs「設定但零命中」）與 todo_audit.py 的降級警告
    # 共用同一份實作，不各自重做一份〔finding 3〕。
    diag = todo_config.zero_hit_diagnosis(repo, config, provenance, home=home)

    if hit_count == 0:
        print('WARN search_dirs 命中 0 個檔案 —— 死碼偵測（GONE 判定）將失效')
        if diag['configured']:
            print(f'     目前生效的 search_dirs = {diag["search_dirs"]}'
                  f'（來源：{diag["source"]}）')
            print(f'     請檢查設定內容：{diag["per_repo_path"]} 或 {diag["user_global_path"]}')
        else:
            print(f'     本專案未設定 search_dirs'
                  f'（找不到 {diag["per_repo_path"]} 或 {diag["user_global_path"]}）')
            print(f'     建立設定檔以縮小掃描範圍，例如 {diag["per_repo_path"]}：')
            print(f'     {json.dumps(diag["example"])}')
    else:
        # REQ-3 明文要求涵蓋「search_dirs 生效值與其來源層級」——
        # 命中分支先前只印數量與來源，沒印生效值本身，設好 config 之後
        # 使用者恰恰最需要確認「到底哪幾個目錄生效了」〔finding 2〕。
        print(f'OK   search_dirs 命中 {hit_count} 個檔案（來源：{source}，'
              f'生效值：{config["search_dirs"]}）')

    return 0


def cmd_init(con, args):
    """為新專案建立待辦庫。**唯一會建庫的指令。**

    建庫本身已由 main() 的 todo_store.connect(db) 完成 —— connect 是
    idempotent 的（CREATE TABLE IF NOT EXISTS ＋ 容錯 migration），
    故本函式只負責回報，不重複建表。

    為什麼需要這支指令（2026-08-20）：建庫能力原本只綁在
    migrate_md_to_db.py 裡，而那支對沒有舊 md 的專案輸出 "skip: no md"
    直接返回、不建庫 —— 於是全新專案永遠開不了第一條待辦，而錯誤訊息
    還指向那支不會建庫的腳本。

    為什麼不讓任何讀寫指令自動建庫：專案名打錯時會靜默生出一個空庫，
    把「打錯字」偽裝成「這個專案還沒有待辦」。這兩者的正確反應相反，
    而錯的那個不會有任何錯誤訊息。建庫必須是明確意圖。
    """
    db = db_for(args.project_resolved)

    if not args.db_existed:
        print(f'✅ 已建立 {db}')
        print(f'   專案：{args.project_resolved}')
        print('   下一步：bash ~/.claude/hooks/todo-add.sh "標題" '
              '"🏷️  tags" "💡  上次做到哪：X，下一步：Y"')
        return 0

    # ── TODO：DB 已存在時的行為（見下方說明，待決定）──
    # 目前先以「明確告知＋不改動」收尾，回傳 0。
    print(f'ℹ️  {db} 已存在，未做任何改動。')
    return 0


def main():
    # --project 同時掛在頂層與每個子指令上，讓兩種順序都能用：
    #   todo_cli.py --project x list   ／   todo_cli.py list --project x
    # 只掛頂層的話後者會被 argparse 判成 unrecognized arguments，
    # 而那正是最自然的打法。
    # ⚠️ default 一律用 SUPPRESS，不可用 None。
    # parents=[common] 會讓子 parser 也帶這些選項，而子 parser 解析時會用
    # 自己的 default 覆蓋頂層已解析到的值 —— 於是
    # `todo_cli.py --project X list`（選項在子指令前）會被洗成 None，
    # 靜默退回 cwd 名稱。兩個 helper 薄殼用的正是這個順序，
    # 只因為它們在對應 repo root 執行、cwd 名稱剛好相同才沒出事。
    # SUPPRESS 表示「沒給就別建這個屬性」，子 parser 便不會覆蓋。
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--project', default=argparse.SUPPRESS)
    # 由 todo-add.sh / todo-done.sh 從 project-resolve.sh 取得後傳入。
    # 有給就驗專案綁定（md 首行 marker 的 DB 版），沒給就跳過 ——
    # 直接手打 CLI 的情境不強制，但經 helper 的寫入一律驗。
    common.add_argument('--path', default=argparse.SUPPRESS)
    common.add_argument('--remote', default=argparse.SUPPRESS)

    ap = argparse.ArgumentParser(prog='todo_cli.py', parents=[common])
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('list', parents=[common])
    p.add_argument('--section')
    p.add_argument('--doing', action='store_true')
    # 「session 結束前列出仍掛在自己名下的項目」要能真的查得出來，
    # 而不是查出全體 session 的 doing 讓人自己認
    p.add_argument('--by', help='只列這個認領者的條目')
    p.add_argument('--ready', action='store_true',
                   help='只列 pending 且未被 blocks 邊卡住的條目')
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser('show', parents=[common])
    p.add_argument('ref')
    p.add_argument('--seq', action='store_true',
                   help='顯示 body 行序號（給 edit --line / rm --line 用）')
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser('dump', parents=[common])
    p.add_argument('--format', default='md', choices=['md', 'json'])
    p.add_argument('--all', action='store_true')
    p.add_argument('--section')
    p.set_defaults(fn=cmd_dump)

    p = sub.add_parser('search', parents=[common])
    p.add_argument('pattern')
    p.add_argument('--all', action='store_true')
    p.set_defaults(fn=cmd_search)

    p = sub.add_parser('note', parents=[common])
    p.add_argument('ref')
    p.add_argument('text', help='需自帶 marker，如 "🔍  2026-08-09 複驗：…"')
    p.set_defaults(fn=cmd_note)

    p = sub.add_parser('edit', parents=[common])
    p.add_argument('ref')
    p.add_argument('text', nargs='?', help='--line 時的新內容（需自帶 marker）')
    p.add_argument('--title', help='新標題（日期前綴自動保留）')
    p.add_argument('--line', type=int, help='要改的 body 行序號（見 show）')
    p.add_argument('--spec', help='規格文件路徑參照（只存字串，不驗證存在）')
    p.add_argument('--memory', help='auto memory 系統的相關檔案路徑參照')
    p.add_argument('--section', choices=['urgent', 'decision', 'normal', 'later'],
                   help='人工搬章節（優先序裁示，非稽核判定）')
    p.set_defaults(fn=cmd_edit)

    p = sub.add_parser('rm', parents=[common])
    p.add_argument('ref')
    p.add_argument('--line', type=int, help='只刪某一行；不給則刪整條')
    p.add_argument('--force', action='store_true', help='刪整條時必須明示')
    p.set_defaults(fn=cmd_rm)

    p = sub.add_parser('prune', parents=[common],
                       help='刪除建立超過 N 天、未開工的 pending（每週 cron 用）')
    p.add_argument('--older-than-days', type=int, required=True)
    p.add_argument('--dry-run', action='store_true', help='只列出，不刪')
    p.add_argument('--today', help='YYYY-MM-DD，覆寫今天（測試用）')
    p.set_defaults(fn=cmd_prune)

    p = sub.add_parser('stats', parents=[common])
    p.set_defaults(fn=cmd_stats)

    p = sub.add_parser('mark', parents=[common])
    p.add_argument('ref')
    p.add_argument('status', choices=['pending', 'doing', 'done', 'unpick'])
    p.add_argument('--note')
    # 預設刻意留空：舊版 default='claude' 讓所有 session 同名，
    # 認領資訊看起來存在、實際上無法辨識任何人。doing 現在強制必填。
    p.add_argument('--by')
    p.add_argument('--force', action='store_true',
                   help='接管他人的 doing —— 先確認對方 session 真的結束了')
    p.set_defaults(fn=cmd_mark)

    p = sub.add_parser('flag', parents=[common])
    p.add_argument('ref')
    p.add_argument('op', choices=['set', 'clear', 'toggle'])
    p.add_argument('name', choices=list(todo_flags.FLAGS.keys()))
    p.set_defaults(fn=cmd_flag)

    p = sub.add_parser('dep', parents=[common])
    p.add_argument('action', choices=['add', 'rm', 'list'])
    p.add_argument('ref', help='list 時是查詢對象；add/rm 時是 from_ref')
    p.add_argument('kind', nargs='?', choices=sorted(todo_deps.KINDS))
    p.add_argument('to_ref', nargs='?')
    p.add_argument('--by')
    p.set_defaults(fn=cmd_dep)

    p = sub.add_parser('add', parents=[common])
    p.add_argument('title')
    p.add_argument('tags')
    p.add_argument('note')
    p.add_argument('--no-similar', action='store_true')
    p.set_defaults(fn=cmd_add)

    p = sub.add_parser('render', parents=[common])
    p.set_defaults(fn=cmd_render)

    p = sub.add_parser('similar', parents=[common])
    p.add_argument('ref')
    p.add_argument('--top', type=int, default=10)
    p.set_defaults(fn=cmd_similar)

    p = sub.add_parser('audit', parents=[common])
    p.set_defaults(fn=cmd_audit)

    p = sub.add_parser('init', parents=[common],
                       help='為新專案建立待辦庫（唯一會建庫的指令）')
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser('board', parents=[common], help='誰在做什麼：存活 session × 角色 × 負責題目')
    p.set_defaults(fn=cmd_board)

    p = sub.add_parser('role', parents=[common], help='session 角色')
    p.add_argument('action', choices=['set', 'list'])
    p.add_argument('name', nargs='?')
    p.add_argument('role', nargs='?', choices=sorted(todo_coord.ROLES))
    p.add_argument('--reports-to')
    p.set_defaults(fn=cmd_role)

    p = sub.add_parser('owner', parents=[common], help='題目擁有者（一題一 session）')
    p.add_argument('action', choices=['set', 'who', 'list', 'rm', 'prune'])
    p.add_argument('topic', nargs='?')
    p.add_argument('owner', nargs='?')
    p.add_argument('--role')
    p.add_argument('--todo')
    p.add_argument('--by')
    p.add_argument('--all', action='store_true',
                   help=f'who：含無編號且逾 {todo_coord.OWNER_NOID_TTL_H} 小時的紀錄（list 一律全列）')
    p.add_argument('--dry-run', action='store_true', help='prune：只列出會做什麼，不寫入')
    p.set_defaults(fn=cmd_owner)

    p = sub.add_parser('orphans', parents=[common],
                       help='可疑認領：工作區已不存在，或 7 天無活動（只列出、不改狀態）')
    p.set_defaults(fn=cmd_orphans)

    p = sub.add_parser('inbox', parents=[common],
                       help='收件匣：不需窗口回應的回報（D-048）；post 寫入、list 查看')
    p.add_argument('action', choices=['post', 'list'])
    p.add_argument('text', nargs='?', default='', help='post：內容')
    p.add_argument('--to', help='收件者（預設窗口）')
    p.add_argument('--todo', help='相關待辦，如 T-1021')
    p.add_argument('--by', help='寄件者（預設自動取本 session 名稱）')
    p.add_argument('--unread', action='store_true', help='list：只列未讀')
    p.add_argument('--limit', type=int, default=30)
    p.set_defaults(fn=cmd_inbox)

    p = sub.add_parser('decision', parents=[common], help='Cast 裁決紀錄')
    p.add_argument('action', choices=['add', 'list', 'match'])
    p.add_argument('text', nargs='?', help='list：題目關鍵字；match：要比對的問題文字')
    p.add_argument('--topic')
    p.add_argument('--quote', help='Cast 原文（必填）')
    p.add_argument('--summary')
    p.add_argument('--supersedes', help='被取代的裁決編號 D-NNN')
    p.add_argument('--verified', help='查證依據（查了什麼）；推翻建立未滿 '
                   f'{todo_coord.QUICK_SUPERSEDE_MIN} 分鐘的裁決時必填，會寫進紀錄')
    p.add_argument('--asked-by')
    p.add_argument('--at', help='裁決時間（預設現在）')
    p.add_argument('--id', help='指定編號（遷移用）')
    p.add_argument('--all', action='store_true', help='含已被取代的')
    p.add_argument('--by')
    p.set_defaults(fn=cmd_decision)

    p = sub.add_parser('doctor', parents=[common],
                       help='自我診斷：DB／search_dirs／稽核新鮮度是否正常'
                            '（唯讀，零寫入副作用，exit code 恆為 0）')
    p.set_defaults(fn=cmd_doctor)

    args = ap.parse_args()
    # SUPPRESS 的選項沒給時屬性不存在，故一律用 getattr
    project = getattr(args, 'project', None) or Path.cwd().name
    args.project_resolved = project
    args.path = getattr(args, 'path', None)
    args.remote = getattr(args, 'remote', '(no-remote)')
    db = db_for(project)
    # 必須在 connect() 之前快照 —— connect 會把 DB 建出來，
    # 等 cmd_init 拿到 con 時「原本存不存在」已被自己的副作用抹掉。
    args.db_existed = db.exists()
    # doctor 是第二個豁免的指令，但豁免理由與 init 相反：init 要把
    # 「不存在」變成「存在」，doctor 只是要**報告**「不存在」，兩者都不能
    # 被下面這道「找不到 db 就攔下」的關卡擋住——差別在於 doctor 連
    # connect() 都不能碰（G-3：零寫入副作用，connect() 對不存在的路徑
    # 會直接建檔），所以必須在碰 connect() 之前就把它送進 cmd_doctor()，
    # 而不是走下面 init 共用的 `con = todo_store.connect(db)` 那條路。
    if args.cmd == 'doctor' and not args.db_existed:
        return cmd_doctor(None, args)
    # init 是唯一「自動建庫」的指令：它的職責就是把「不存在」變成「存在」。
    # 其餘指令一律擋下而非自動建庫 —— 理由見 cmd_init 的 docstring。
    if args.cmd != 'init' and not args.db_existed:
        print(f'找不到 {db}', file=sys.stderr)
        print(f'  新專案 → python3 {Path(__file__).resolve()} init', file=sys.stderr)
        print('  舊 md 遷移 → python3 migrate_md_to_db.py', file=sys.stderr)
        return 2
    if args.cmd == 'init':
        # sqlite3.connect 會建檔，但不會建父目錄 —— 首次安裝時 .audit/
        # 還不存在，直接 connect 會拋 OperationalError。
        # 只在 init 建目錄：放進 todo_store.connect() 會讓任何一次讀取都
        # 默默造出目錄，繞過「建庫必須是明確意圖」這條規則。
        db.parent.mkdir(parents=True, exist_ok=True)
    # doctor 的第三種豁免：DB 檔案存在，但不是合法 sqlite（寫入中斷、磁碟
    # 滿、被 `echo >` 誤覆蓋…）。connect() 對這種檔案會拋
    # sqlite3.DatabaseError（executescript(BASE_SCHEMA) 踩到壞檔），
    # 且這個例外不在下面 except 清單裡 —— 一旦漏接就直接 traceback + exit
    # 1，違反 REQ-3「exit code 恆為 0、不 traceback」。只在 doctor 這裡
    # 攔，是因為只有 doctor 的職責是「診斷並回報」，其他指令 DB 壞了本來
    # 就該讓使用者看到真正的失敗，不該被吞掉。
    if args.cmd == 'doctor':
        try:
            con = todo_store.connect(db)
        except sqlite3.DatabaseError as e:
            print(f'FAIL DB 檔案損毀（{e}）：{db}')
            print(f'     請確認檔案完整性，必要時重新 init：'
                  f'python3 {Path(__file__).resolve()} init '
                  f'--project {args.project_resolved}')
            return 0
    else:
        con = todo_store.connect(db)
    try:
        # doctor 的第四種豁免：bind_project() 檢查跳過。doctor 繼承了
        # common parser 的 --path/--remote，若使用者對一個已綁定到別處的
        # project 名跑 `doctor --path <另一路徑>`，bind_project() 會拋
        # ProjectBindingConflict，診斷還沒開始就被下面的 except 攔截、
        # exit=6、零診斷輸出——這正是 doctor 存在的理由要避免的失效模式：
        # 自我診斷工具不該因為別的安全檢查而自己先跑不起來（Stage 7 第三輪
        # 用戶裁決）。其餘指令仍照常走綁定檢查。
        if args.path and args.cmd != 'doctor':
            todo_store.bind_project(con, project, args.path, args.remote)
        rc = args.fn(con, args)
        return rc or 0
    except todo_store.ProjectBindingConflict as e:
        print(f'❌ {e}', file=sys.stderr)
        return 6
    except todo_store.ClaimConflict as e:
        print(f'🔒 {e}', file=sys.stderr)
        return 7
    except todo_store.AmbiguousRef as e:
        print(f'「{args.ref}」命中 {len(e.candidates)} 筆，請指名：', file=sys.stderr)
        for sid, key, title in e.candidates:
            print(f'  {sid}  {title[:60]}', file=sys.stderr)
        return 3
    except KeyError:
        print(f'查無條目：{args.ref}', file=sys.stderr)
        return 4
    except ValueError as e:
        print(e, file=sys.stderr)
        return 5
    finally:
        try:
            con.close()
        except Exception:
            pass


if __name__ == '__main__':
    sys.exit(main())
