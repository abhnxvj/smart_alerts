import json
import sqlite3
from datetime import datetime, timedelta


def connect(path="alerts.db"):
    con = sqlite3.connect(path)
    cur = con.cursor()
    cur.execute("""create table if not exists seen (
        id text primary key, symbol text, title text, seen_at text)""")
    cur.execute("""create table if not exists event_stocks (
        event_id integer, symbol text, impact integer, direction text, updated_at text,
        primary key (event_id, symbol))""")
    migrate_events(con)
    cur.execute("""create table if not exists events (
        id integer primary key autoincrement, summary text, type text, created_at text, updated_at text)""")
    cur.execute("""create table if not exists alerts (
        id integer primary key autoincrement, symbol text, event_id integer,
        title text, what_changed text, score real, sent_at text)""")
    cur.execute("""create table if not exists pending_alerts (
        event_id integer primary key, data text)""")
    cur.execute("create table if not exists releases (event_id integer primary key, name text, created_at text)")
    cur.execute("create table if not exists meta (key text primary key, value text)")
    con.commit()
    return con


def migrate_events(con):
    # old alerts.db had one symbol per event, move that into event_stocks
    cols = []
    for row in con.execute("pragma table_info(events)"):
        cols.append(row[1])
    if "symbol" not in cols:
        return
    con.execute("begin")
    con.execute("""insert or ignore into event_stocks
        select id, symbol, impact, direction, updated_at from events""")
    con.execute("alter table events rename to events_old")
    con.execute("""create table events (
        id integer primary key autoincrement, summary text, type text, created_at text, updated_at text)""")
    con.execute("""insert into events
        select id, symbol || ': ' || summary, 'other', created_at, updated_at from events_old""")
    con.execute("drop table events_old")
    con.commit()


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def is_seen(con, news_id):
    cur = con.cursor()
    cur.execute("select 1 from seen where id = ?", (news_id,))
    return cur.fetchone() is not None


def mark_seen(con, n):
    con.execute("insert or ignore into seen values (?, ?, ?, ?)", (n["id"], ",".join(n["symbols"]), n["title"], now()))
    con.commit()


def open_events(con, days=7):
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    cur = con.cursor()
    cur.execute("select id, summary from events where updated_at >= ? order by updated_at desc", (cutoff,))
    res = []
    for row in cur.fetchall():
        res.append({"id": row[0], "summary": row[1]})
    return res


def save_event(con, event_id, summary, typ, stocks):
    # event and its stocks are committed together
    cur = con.cursor()
    if event_id is None:
        cur.execute("insert into events (summary, type, created_at, updated_at) values (?, ?, ?, ?)",
                    (summary, typ, now(), now()))
        event_id = cur.lastrowid
    else:
        cur.execute("update events set summary = ?, updated_at = ? where id = ?", (summary, now(), event_id))
    for m in stocks:
        cur.execute("insert or replace into event_stocks values (?, ?, ?, ?, ?)",
                    (event_id, m["symbol"], m["impact"], m["direction"], now()))
    con.commit()
    return event_id


def release_done(con, event_id):
    return con.execute("select 1 from releases where event_id = ?", (event_id,)).fetchone() is not None


def save_release(con, event_id, name):
    con.execute("insert or ignore into releases values (?, ?, ?)", (event_id, name, now()))
    con.commit()


def save_pending(con, a):
    con.execute("insert or replace into pending_alerts values (?, ?)", (a["event_id"], json.dumps(a)))
    con.commit()


def pending_alerts(con):
    res = []
    for row in con.execute("select data from pending_alerts order by event_id"):
        res.append(json.loads(row[0]))
    return res


def get_last_run(con):
    row = con.execute("select value from meta where key = 'last_run'").fetchone()
    if row is None:
        return None
    return float(row[0])


def set_last_run(con, t):
    con.execute("insert or replace into meta values ('last_run', ?)", (str(t),))
    con.commit()


def mark_sent(con, alerts):
    for a in alerts:
        for m in a["stocks"]:
            con.execute("insert into alerts (symbol, event_id, title, what_changed, score, sent_at) values (?, ?, ?, ?, ?, ?)",
                        (m["symbol"], a["event_id"], a["title"], a["what_changed"], m["score"], now()))
        con.execute("delete from pending_alerts where event_id = ?", (a["event_id"],))
    con.commit()
