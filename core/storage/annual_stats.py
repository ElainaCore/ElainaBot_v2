"""每个机器人独立的年度统计。所有写入复用 statistics.db 日结事务。"""

import json
from collections import Counter, defaultdict
from datetime import date
from itertools import groupby

# 月份 0 专用于升级前只能确定年份的历史次数，绝不平摊到各月。
_SCHEMA = (
    """CREATE TABLE yearly_activity (
        kind TEXT, owner TEXT, year INTEGER, messages INTEGER NOT NULL, active_days INTEGER NOT NULL,
        first_day TEXT, last_day TEXT, months INTEGER NOT NULL, details TEXT NOT NULL,
        PRIMARY KEY(kind,owner,year)) WITHOUT ROWID""",
    """CREATE TABLE yearly_distribution (
        year INTEGER, kind TEXT, messages INTEGER, entities INTEGER NOT NULL,
        PRIMARY KEY(year,kind,messages)) WITHOUT ROWID""",
    """CREATE TABLE monthly_commands (
        kind TEXT, owner TEXT, year INTEGER, month INTEGER, counts TEXT NOT NULL,
        PRIMARY KEY(kind,owner,year,month)) WITHOUT ROWID""",
    """CREATE TABLE annual_daily (
        date TEXT PRIMARY KEY, interactions INTEGER NOT NULL, new_users INTEGER NOT NULL,
        hours TEXT, detailed INTEGER NOT NULL DEFAULT 0, command_total INTEGER,
        private_messages INTEGER, replies INTEGER) WITHOUT ROWID""",
    """CREATE TABLE monthly_activity (
        month TEXT PRIMARY KEY, users INTEGER NOT NULL, groups_count INTEGER NOT NULL) WITHOUT ROWID""",
)

_ACTIVITY_INSERT = 'INSERT OR REPLACE INTO yearly_activity VALUES (?,?,?,?,?,?,?,?,?)'
_BOT_COMMANDS = """CREATE TABLE bot_command_counts (
    year INTEGER, command TEXT, month INTEGER, uses INTEGER NOT NULL,
    PRIMARY KEY(year,command,month)) WITHOUT ROWID"""
_DAILY_INCREMENT = """INSERT INTO annual_daily(date,interactions,new_users) VALUES (?,?,?)
    ON CONFLICT(date) DO UPDATE SET interactions=interactions+excluded.interactions, new_users=new_users+excluded.new_users"""


def _dump(values):
    return json.dumps(values, ensure_ascii=False, separators=(',', ':'))


def _map(raw):
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return {k: n for k, n in value.items() if type(n) is int and n > 0} if isinstance(value, dict) else {}


def _months(db, totals):
    db.executemany(
        'INSERT INTO monthly_activity VALUES (?,?,?) ON CONFLICT(month) DO UPDATE SET '
        'users=users+excluded.users, groups_count=groups_count+excluded.groups_count',
        ((key, val[0], val[1]) for key, val in totals.items()),
    )


def _distribution(db, changes):
    # 查询百分位只需扫描不同的消息数量，无需为每份报告数百万行逐人计数。
    db.executemany(
        'INSERT INTO yearly_distribution VALUES (?,?,?,?) ON CONFLICT(year,kind,messages) DO UPDATE SET entities=entities+excluded.entities',
        ((year, kind, count, n) for (year, kind, count), n in changes.items() if n),
    )


def _commands(db, kind, owner, year, month, counts):
    if not counts:
        return
    if kind == 'bot':
        db.executemany(
            'INSERT INTO bot_command_counts VALUES (?,?,?,?) ON CONFLICT(year,command,month) DO UPDATE SET uses=uses+excluded.uses',
            ((year, name, month, n) for name, n in counts.items()),
        )
        return
    key = (kind, owner, year, month)
    previous = db.execute('SELECT counts FROM monthly_commands WHERE kind=? AND owner=? AND year=? AND month=?', key).fetchone()
    if previous:
        counts = Counter(counts)
        counts.update(_map(previous[0]))
    db.execute('INSERT OR REPLACE INTO monthly_commands VALUES (?,?,?,?,?)', (*key, _dump(counts)))


def _seed(db, kind, rows):
    """由旧逐日消息恢复活跃度。只迁移有总数校验、全部属于同一年的累计字段。"""
    days, new = Counter(), Counter()
    months = defaultdict(lambda: [0, 0])
    activities, command_rows = [], []
    for owner, daily, total, raw, private, groups in rows:
        years = defaultdict(dict)
        for day, amount in _map(daily).items():
            try:
                when = date.fromisoformat(day)
            except ValueError:
                continue
            if when.isoformat() == day:
                years[when.year][day] = amount
        if kind == 'user' and years:
            new[min(years[min(years)])] += 1
        for year, history in years.items():
            amount = sum(history.values())
            if kind == 'user':
                days.update(history)
            mask = 0
            for key in {day[:7] for day in history}:
                months[key][kind == 'group'] += 1
                mask |= 1 << (int(key[-2:]) - 1)
            details = {}
            if len(years) == 1 and total == amount:
                try:
                    valid = isinstance(json.loads(raw), dict)
                except (ValueError, TypeError):
                    valid = False
                if valid:
                    details.update(command_days=len(history), seeded_commands=True)
                    items = _map(raw)
                    if items:
                        month = int(min(history)[5:7]) if mask.bit_count() == 1 else 0
                        command_rows.append((kind, owner, year, month, _dump(items)))
                if kind == 'user' and isinstance(private, int) and 0 <= private <= amount:
                    group_counts = _map(groups)
                    if private + sum(group_counts.values()) == amount:
                        details.update(chat_days=len(history), private_messages=private, group_messages=group_counts, seeded_chat=True)
            activities.append((kind, owner, year, amount, len(history), min(history), max(history), mask, _dump(details)))
    db.executemany(_ACTIVITY_INSERT, activities)
    _distribution(db, Counter((r[2], kind, r[3]) for r in activities))
    db.executemany('INSERT INTO monthly_commands VALUES (?,?,?,?,?)', command_rows)
    db.executemany(_DAILY_INCREMENT, ((day, n, new[day]) for day, n in days.items()))
    _months(db, months)


def _index_bot_commands(db, *, migrating):
    # 旧库中可能有数百万个不同指令词。分批迁移只写用户记录，最后用 SQLite 外部排序一次汇总。
    # 已完成升级的旧版本直接取其机器人计数，包含无用户 ID 的指令。迁移途中则从已保存的用户行重建。
    db.execute(_BOT_COMMANDS)
    db.execute(
        'INSERT INTO bot_command_counts(year,command,month,uses) '
        'SELECT m.year,j.key,m.month,SUM(j.value) FROM monthly_commands AS m, json_each(m.counts) AS j '
        'WHERE m.kind=? GROUP BY m.year,j.key,m.month',
        ('user' if migrating else 'bot',),
    )
    db.execute("DELETE FROM monthly_commands WHERE kind='bot'")


def prepare(db):
    """分批迁移，进度与每批同事务。异常退出可以从上一个已提交的主键继续。"""
    if (
        db.execute("SELECT 1 FROM sqlite_master WHERE name='bot_command_counts'").fetchone()
        and not db.execute("SELECT 1 FROM sqlite_master WHERE name='yearly_upgrade'").fetchone()
    ):
        return
    db.execute('PRAGMA temp_store=FILE')
    while True:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='yearly_activity'").fetchone():
            for sql in _SCHEMA:
                db.execute(sql)
            db.execute('CREATE TABLE yearly_upgrade (kind TEXT PRIMARY KEY, cursor TEXT)')
            db.executemany("INSERT INTO yearly_upgrade VALUES (?, '')", [('user',), ('group',)])
        elif not db.execute("SELECT 1 FROM sqlite_master WHERE name='yearly_upgrade'").fetchone():
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='bot_command_counts'").fetchone():
                _index_bot_commands(db, migrating=False)
            db.commit()
            return
        progress = db.execute('SELECT kind,cursor FROM yearly_upgrade LIMIT 1').fetchone()
        if not progress:
            _index_bot_commands(db, migrating=True)
            db.execute('DROP TABLE yearly_upgrade')
            db.commit()
            return
        kind, cursor = progress
        columns = 'private_messages,group_messages' if kind == 'user' else 'NULL,NULL'
        rows = db.execute(
            f'SELECT {kind}id,daily_messages,total_messages,command_stats,{columns} FROM {kind}_stats WHERE {kind}id>? ORDER BY {kind}id LIMIT 4096',
            (cursor,),
        ).fetchall()
        if rows:
            _seed(db, kind, rows)
            db.execute('UPDATE yearly_upgrade SET cursor=? WHERE kind=?', (rows[-1][0], kind))
        else:
            db.execute('DELETE FROM yearly_upgrade WHERE kind=?', (kind,))
        db.commit()


def _first_or_last(details, key, stamp, *, first=False):
    if stamp and (not details.get(key) or (stamp < details[key] if first else stamp > details[key])):
        details[key] = stamp
        return True
    return False


def _increment(details, key, value):
    details[key] = details.get(key, 0) + value


def _merge(details, key, counts):
    merged = Counter(details.get(key, {}))
    merged.update(counts)
    details[key] = dict(merged)


def apply(db, day, interactions, bot_hours, replay, anonymous):
    """deltas 按实体主键读取，内存只保留当前实体。回放旧日志只补未保存的维度。"""
    stamp = date.fromisoformat(day)
    year, month = stamp.year, stamp.month
    bit = 1 << (month - 1)
    monthly = defaultdict(lambda: [0, 0])
    newcomers = Counter()
    changes = Counter()
    bot_commands = anonymous.copy()
    day_commands = anonymous.total()
    private = replies = 0
    rows = db.execute('SELECT kind,owner,metric,item,amount FROM deltas ORDER BY kind,owner,metric,item')
    for (kind, owner), values in groupby(rows, lambda r: r[:2]):
        metrics = defaultdict(dict)
        for _, _, metric, item, n in values:
            metrics[metric][item] = n
        amount = metrics['total'].get('', 0)
        key = kind, owner, year
        previous = db.execute(
            'SELECT messages,active_days,first_day,last_day,months,details FROM yearly_activity WHERE kind=? AND owner=? AND year=?', key
        ).fetchone()
        messages, active, first, last, mask, raw = previous or (0, 0, None, None, 0, '{}')
        details = json.loads(raw)
        if amount and not replay:
            if messages:
                changes[year, kind, messages] -= 1
            changes[year, kind, messages + amount] += 1
            if kind == 'user' and (not first or day < first):
                old = db.execute("SELECT MIN(first_day) FROM yearly_activity WHERE kind='user' AND owner=?", (owner,)).fetchone()[0]
                if not old or day < old:
                    newcomers[day] += 1
                    if old:
                        newcomers[old] -= 1
            messages += amount
            active += 1
            first, last = min(first or day, day), max(last or day, day)
            if not mask & bit:
                monthly[day[:7]][kind == 'group'] += 1
                mask |= bit
        if amount and not (replay and details.get('seeded_commands')):
            _increment(details, 'command_days', 1)
            _commands(db, kind, owner, year, month, metrics['commands'])
            if kind == 'user':
                bot_commands.update(metrics['commands'])
        if kind == 'user':
            day_commands += sum(metrics['commands'].values())
            private += metrics['private'].get('', 0)
            replies += metrics['replies'].get('', 0)
            if amount and not (replay and details.get('seeded_chat')):
                _increment(details, 'chat_days', 1)
                _increment(details, 'private_messages', metrics['private'].get('', 0))
                _merge(details, 'group_messages', metrics['groups'])
            if metrics['clock']:
                clock = metrics['clock']
                _merge(details, 'hours', _counter_hours(clock))
                _increment(details, 'timed_days', 1)
                _first_or_last(details, 'first_at', f'{day} {min(clock)}', first=True)
                _first_or_last(details, 'last_at', f'{day} {max(clock)}')
                # 以凌晨 5 点为夜晚边界，01:00 比 23:00 更晚。
                latest = max(clock, key=lambda t: (t < '05', t))
                old_time = details.get('latest_at', '')[11:]
                if not old_time or (latest < '05', latest) > (old_time < '05', old_time):
                    details['latest_at'] = f'{day} {latest}'
            if metrics['first']:
                candidate = min(metrics['first'])
                if _first_or_last(details, 'first_command_at', f'{day} {candidate[:8]}', first=True):
                    details['first_command'] = candidate[8:]
            _increment(details, 'replies', metrics['replies'].get('', 0))
        db.execute(_ACTIVITY_INSERT, (*key, messages, active, first, last, mask, _dump(details)))
    _commands(db, 'bot', '', year, month, bot_commands)
    _months(db, monthly)
    _distribution(db, changes)
    db.executemany(_DAILY_INCREMENT, ((d, 0, count) for d, count in newcomers.items()))
    db.execute(
        'INSERT INTO annual_daily(date,interactions,new_users,hours,detailed,command_total,private_messages,replies) '
        'VALUES (?,?,0,?,1,?,?,?) ON CONFLICT(date) DO UPDATE SET interactions=excluded.interactions, hours=excluded.hours, '
        'detailed=1, command_total=excluded.command_total, private_messages=excluded.private_messages, replies=excluded.replies',
        (day, interactions, _dump(bot_hours), day_commands, private, replies),
    )


def _counter_hours(clock):
    result = Counter()
    for t, n in clock.items():
        result[t[:2]] += n
    return result


def available(db):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return 'yearly_activity' in tables and 'yearly_upgrade' not in tables


def _read_commands(db, kind, owner, year):
    if kind == 'bot' and db.execute("SELECT 1 FROM sqlite_master WHERE name='bot_command_counts'").fetchone():
        # 排名有界，全部次数独立汇总，历史长尾保存在按名称索引的明细表。
        counts = dict(
            db.execute(
                'SELECT command,SUM(uses) AS n FROM bot_command_counts WHERE year=? GROUP BY command ORDER BY n DESC,command LIMIT 1000',
                (year,),
            )
        )
        total = db.execute('SELECT COALESCE(SUM(uses),0) FROM bot_command_counts WHERE year=?', (year,)).fetchone()[0]
        months = defaultdict(dict)
        for name, month, n in db.execute(
            'SELECT command,month,uses FROM bot_command_counts WHERE year=? AND command IN (SELECT value FROM json_each(?)) AND month>0',
            (year, _dump(list(counts))),
        ):
            months[month][name] = n
        return dict(command_stats=counts, command_total=total, top_commands=list(counts.items())[:10], monthly_commands=dict(months))
    rows = db.execute('SELECT month,counts FROM monthly_commands WHERE kind=? AND owner=? AND year=? ORDER BY month', (kind, owner, year))
    counts = Counter()
    monthly = {}
    for month, raw in rows:
        items = _map(raw)
        if month:
            monthly[month] = items
        counts.update(items)
    top = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:10]
    return dict(command_stats=dict(counts), command_total=counts.total(), top_commands=top, monthly_commands=monthly)


def entity(db, kind, owner, year):
    if not available(db):
        return None
    row = db.execute('SELECT * FROM yearly_activity WHERE kind=? AND owner=? AND year=?', (kind, owner, year)).fetchone()
    if not row:
        return None
    result = dict(row)
    result.update(json.loads(result.pop('details')))
    result.update(_read_commands(db, kind, owner, year))
    # 与年表读取同一快照。日结恰逢查询时，年内数据仍只算一次。
    daily = db.execute(f'SELECT daily_messages FROM {kind}_stats WHERE {kind}id=?', (owner,)).fetchone()
    result['daily_messages'] = {d: n for d, n in _map(daily[0] if daily else '{}').items() if d.startswith(f'{year}-')}
    if kind == 'user':
        result['group_count'] = len(result.get('group_messages', {}))
        result['night_messages'] = sum(n for h, n in result.get('hours', {}).items() if int(h) < 5)
        if result['messages']:
            below, population = db.execute(
                "SELECT SUM(CASE WHEN messages<? THEN entities ELSE 0 END), SUM(entities) FROM yearly_distribution WHERE year=? AND kind='user'",
                (result['messages'], year),
            ).fetchone()
            if population and population > 1:
                result['surpassed_percent'] = round(100 * below / (population - 1), 1)
    return result


def bot(db, year):
    if not available(db):
        return None
    daily = db.execute(
        'SELECT date,interactions,new_users,hours,detailed,command_total FROM annual_daily WHERE date BETWEEN ? AND ? ORDER BY date',
        (f'{year}-01-01', f'{year}-12-31'),
    ).fetchall()
    if not daily:
        return None
    hours = Counter()
    for row in daily:
        hours.update(_map(row[3]))
    monthly = dict(db.execute('SELECT month,users FROM monthly_activity WHERE month BETWEEN ? AND ? ORDER BY month', (f'{year}-01', f'{year}-12')))
    for row in daily:
        monthly.setdefault(row[0][:7], 0)
    result = _read_commands(db, 'bot', '', year)
    active = dict(db.execute('SELECT kind,SUM(entities) FROM yearly_distribution WHERE year=? GROUP BY kind', (year,)))
    result.update(
        active_users=active.get('user', 0),
        active_groups=active.get('group', 0),
        monthly_users=monthly,
        average_monthly_users=round(sum(monthly.values()) / len(monthly), 1),
        new_users=sum(r[2] for r in daily),
        daily_interactions={r[0]: r[1] for r in daily},
        daily_commands={r[0]: r[5] for r in daily if r[5] is not None},
        hours=dict(hours),
        detailed_days=sum(r[4] for r in daily),
        last_day=daily[-1][0],
    )
    return result


def read(db, kind, owner, year):
    with db:
        db.execute('BEGIN')
        return bot(db, year) if kind == 'bot' else entity(db, kind, owner, year)
