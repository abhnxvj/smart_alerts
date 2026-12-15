import json
import os
import sqlite3
import time
from datetime import datetime

import pytest

import mailer
import main
import news
import screen
import store

HOLDINGS = [
    {"symbol": "BIG", "name": "Big", "weight": 0.6, "keywords": ["big"]},
    {"symbol": "MID", "name": "Mid", "weight": 0.3, "keywords": ["mid"]},
    {"symbol": "SMALL", "name": "Small", "weight": 0.1, "keywords": ["small"]},
]

real_send_mail = mailer.send_mail
sent = []
batches = []
prompts = []
reply = {}


def fake_openai(model, prompt):
    if "You screen" in prompt:
        n = prompt.split("Headlines:\n")[1].split("\n\n")[0].count("\n") + 1
        batches.append(n)
        items = []
        for i in range(n):
            items.append({"i": i, "impact": reply["screen"], "type": "deal",
                          "relevant": reply["relevant"], "release": reply["maybe_release"]})
        return {"items": items}
    if "You track" in prompt:
        if reply["track_error"]:
            raise RuntimeError("model down")
        return {"event_id": reply["event_id"], "material_change": reply["material"], "summary": "deal",
                "what_changed": "new fact", "release": reply["release"], "has_fact": reply["has_fact"], "search": reply["search"]}
    if "You find comparison" in prompt:
        return reply["compare"]
    prompts.append(prompt)
    stocks = []
    for s, impact in reply["stocks"]:
        stocks.append({"symbol": s, "impact": impact, "direction": "positive", "why_it_matters": "x"})
    return {"stocks": stocks}


@pytest.fixture(autouse=True)
def setup(tmp_path, monkeypatch):
    # temp folder, fake model and fake mail for every test
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(news, "load_portfolio", lambda: HOLDINGS)
    monkeypatch.setattr(screen, "ask_openai", fake_openai)
    monkeypatch.setattr(main.mailer, "send_mail", lambda alerts: sent.append(alerts))
    monkeypatch.setattr(main, "MIN_IMPACT", 6)
    monkeypatch.setattr(main, "HIGH_IMPACT", 8)
    sent.clear()
    batches.clear()
    prompts.clear()
    reply.update({"screen": 8, "event_id": None, "track_error": False, "stocks": [("BIG", 8)],
                  "relevant": True, "material": True, "maybe_release": False, "release": None, "has_fact": True, "search": None, "compare": {}})


def write_news(titles):
    items = []
    for t in titles:
        items.append({"symbol": "BIG", "title": t, "source": "x", "link": "", "published": ""})
    f = open("s.json", "w")
    json.dump(items, f)
    f.close()


def count(db, table):
    con = sqlite3.connect(db)
    n = con.execute("select count(*) from " + table).fetchone()[0]
    con.close()
    return n


def test_all_news_in_batches_of_25():
    reply["screen"] = 2
    titles = []
    for i in range(60):
        titles.append("headline " + str(i))
    write_news(titles)
    main.run(sample="s.json")
    assert batches == [25, 25, 10]
    assert count("alerts.db", "seen") == 60


@pytest.mark.parametrize("stocks, mails", [
    ([("BIG", 6)], 0),
    ([("BIG", 7)], 1),
    ([("SMALL", 7)], 0),
    ([("SMALL", 8)], 1),
    ([("BIG", 6), ("SMALL", 7)], 0),
])
def test_alert_rule(stocks, mails):
    reply["stocks"] = stocks
    write_news(["big deal"])
    main.run(sample="s.json")
    assert len(sent) == mails


def test_one_event_many_stocks():
    reply["stocks"] = [("BIG", 8), ("SMALL", 9)]
    write_news(["big deal"])
    main.run(sample="s.json")
    assert count("alerts.db", "events") == 1
    assert count("alerts.db", "event_stocks") == 2
    assert len(sent[0]) == 1


def test_same_news_not_sent_twice():
    write_news(["big deal"])
    main.run(sample="s.json")
    main.run(sample="s.json")
    assert len(sent) == 1


def test_update_goes_in_same_card():
    write_news(["big deal"])
    main.run(sample="s.json")
    reply["event_id"] = 1
    write_news(["big deal raised", "big deal raised again"])
    main.run(sample="s.json")
    assert len(sent[1]) == 1
    assert len(sent[1][0]["updates"]) == 2


def test_failed_email_goes_in_next_run(monkeypatch):
    def bad(alerts):
        raise OSError("smtp down")

    write_news(["big deal"])
    with monkeypatch.context() as m:
        m.setattr(main.mailer, "send_mail", bad)
        with pytest.raises(OSError):
            main.run(sample="s.json")
    main.run(sample="s.json")
    assert len(sent) == 1
    assert count("alerts.db", "pending_alerts") == 0


def test_model_error_is_tried_again():
    reply["track_error"] = True
    write_news(["big deal"])
    with pytest.raises(SystemExit):
        main.run(sample="s.json")
    assert count("alerts.db", "seen") == 0

    reply["track_error"] = False
    main.run(sample="s.json")
    assert len(sent) == 1


def test_dry_run_does_not_touch_real_db(monkeypatch):
    item = {"id": "a1", "symbol": "BIG", "title": "big deal", "source": "x", "link": "", "time": 1}

    def fake_fetch(h, days):
        if h["symbol"] == "BIG":
            return [dict(item)], 0
        return [], 0

    monkeypatch.setattr(news, "fetch_news", fake_fetch)
    store.connect().close()
    before = open("alerts.db", "rb").read()

    # second dry run should show the same alert again
    for i in range(2):
        main.run(dry=True)
        assert os.path.exists("last_alert.html")
        os.remove("last_alert.html")
    assert open("alerts.db", "rb").read() == before
    assert sent == []

    main.run()
    assert len(sent) == 1

    # real run has seen it now, so dry run has nothing to show
    main.run(dry=True)
    assert not os.path.exists("last_alert.html")


def test_dry_run_without_real_db(monkeypatch):
    monkeypatch.setattr(news, "fetch_news", lambda h, days: ([], 0))
    main.run(dry=True)
    main.run(dry=True)
    assert not os.path.exists("alerts.db")


def test_dry_run_samples_share_events():
    write_news(["big deal"])
    main.run(sample="s.json", dry=True)
    reply["event_id"] = 1
    write_news(["big deal raised"])
    main.run(sample="s.json", dry=True)
    assert count("dry_run.db", "events") == 1
    assert not os.path.exists("alerts.db")


def test_failed_feed_keeps_last_run(monkeypatch):
    monkeypatch.setattr(news, "fetch_news", lambda h, days: ([], 1))
    with pytest.raises(SystemExit):
        main.run()
    assert store.get_last_run(store.connect()) is None


@pytest.mark.parametrize("hours, days", [(1, 1), (25, 2), (63, 3), (500, 7)])
def test_fetch_window(hours, days):
    con = store.connect()
    store.set_last_run(con, time.time() - hours * 3600)
    assert main.days_to_fetch(con) == days


def test_no_stock_names_in_actions_log(monkeypatch, capsys):
    monkeypatch.setattr(main, "SHOW_NAMES", False)
    write_news(["big deal"])
    main.run(sample="s.json")
    out = capsys.readouterr().out
    assert "alerts: 1" in out
    assert "BIG" not in out


# 11 Dec 2026 is a Friday
@pytest.mark.parametrize("news_time, now, minutes", [
    ("2026-12-14 16:16", "2026-12-14 18:00", 0),
    ("2026-12-14 16:16", "2026-12-15 09:00", 0),
    ("2026-12-14 16:16", "2026-12-15 10:00", 45),
    ("2026-12-14 10:00", "2026-12-14 12:30", 150),
    ("2026-12-14 08:00", "2026-12-14 18:00", 375),
    ("2026-12-11 16:00", "2026-12-14 09:00", 0),
    ("2026-12-11 15:00", "2026-12-14 09:45", 60),
])
def test_market_minutes(news_time, now, minutes):
    a = datetime.strptime(news_time, "%Y-%m-%d %H:%M").replace(tzinfo=mailer.IST)
    b = datetime.strptime(now, "%Y-%m-%d %H:%M").replace(tzinfo=mailer.IST)
    assert mailer.market_minutes(a, b) == minutes


def test_time_text():
    now = datetime(2026, 12, 15, 10, 0, tzinfo=mailer.IST)
    t = datetime(2026, 12, 14, 16, 16, tzinfo=mailer.IST).timestamp()
    s = mailer.time_text(t, now)
    assert "Mon 14 Dec 2026, 04:16 PM IST" in s
    assert "0h 45m" in s
    assert mailer.time_text(0) == ""


def test_each_update_has_its_time(monkeypatch):
    times = {"deal one": 1797000000, "deal two": 1797003600}

    def fake_fetch(h, days):
        res = []
        if h["symbol"] == "BIG":
            for t in times:
                res.append({"id": t, "symbol": "BIG", "title": t, "source": "x", "link": "", "time": times[t]})
        return res, 0

    old_track = screen.identify_event

    def track(n, events, typ, mock, all_news):
        if len(events) > 0:
            reply["event_id"] = events[0]["id"]
        return old_track(n, events, typ, mock, all_news)

    monkeypatch.setattr(news, "fetch_news", fake_fetch)
    monkeypatch.setattr(screen, "identify_event", track)
    main.run()
    assert sent[0][0]["times"] == [1797000000, 1797003600]
    assert mailer.build_html(sent[0]).count("News time:") == 2


def test_old_pending_alert_without_times():
    stock = {"symbol": "BIG", "impact": 8, "direction": "positive", "why_it_matters": "x", "weight": 0.6, "score": 14}
    old = {"event_id": 1, "score": 14, "stocks": [stock], "title": "t", "source": "x", "link": "",
           "what_changed": "a", "updates": ["a"], "summary": "s"}
    assert "News time" not in mailer.build_html([old])
    new = dict(old)
    new["updates"] = ["b"]
    new["times"] = [1797000000]
    new["compares"] = [None]
    alerts = [old]
    main.add_alert(alerts, new)
    assert alerts[0]["times"] == [0, 1797000000]
    assert mailer.build_html(alerts).count("News time:") == 1


def set_release(name):
    reply.update({"screen": 4, "relevant": False, "maybe_release": True, "release": name, "stocks": [("SMALL", 3)]})


@pytest.mark.parametrize("name", ["cpi", "rbi", "budget"])
def test_release_always_alerts(name):
    set_release(name)
    write_news(["announcement"])
    main.run(sample="s.json")
    assert len(sent) == 1
    assert sent[0][0]["stocks"][0]["symbol"] == "SMALL"


def test_release_alerts_only_once():
    set_release("cpi")
    write_news(["inflation at 6.17%"])
    main.run(sample="s.json")
    reply["event_id"] = 1
    write_news(["inflation rises to 6.17%", "inflation above 6%"])
    main.run(sample="s.json")
    assert len(sent) == 1


def test_big_update_after_release_still_alerts():
    set_release("budget")
    write_news(["budget presented"])
    main.run(sample="s.json")
    reply.update({"event_id": 1, "screen": 9, "relevant": True, "stocks": [("BIG", 9)]})
    write_news(["budget raises tax"])
    main.run(sample="s.json")
    assert len(sent) == 2


def test_forecast_is_not_a_release():
    # small model flagged it but the stronger one said no
    set_release(None)
    write_news(["inflation likely rose to 6.3%"])
    main.run(sample="s.json")
    assert sent == []
    assert count("alerts.db", "events") == 0


def test_release_on_event_tracked_before():
    # event already there from a forecast, so model may call the number not material
    reply["stocks"] = [("BIG", 6)]
    write_news(["inflation may jump"])
    main.run(sample="s.json")
    assert sent == []
    set_release("cpi")
    reply.update({"event_id": 1, "material": False})
    write_news(["inflation at 6.17%"])
    main.run(sample="s.json")
    assert len(sent) == 1


def test_release_without_affected_stocks(monkeypatch):
    mails = []

    class FakeSMTP:
        def __init__(self, host, port):
            pass

        def login(self, user, pwd):
            pass

        def sendmail(self, user, to, msg):
            mails.append(msg)

        def quit(self):
            pass

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(main.mailer, "send_mail", real_send_mail)
    monkeypatch.setenv("GMAIL_USER", "a@example.com")
    monkeypatch.setenv("ALERT_TO", "a@example.com")
    set_release("rbi")
    reply["stocks"] = []
    write_news(["RBI keeps repo rate unchanged"])
    main.run(sample="s.json")
    assert "Subject: Smart Alert: Market - new fact" in mails[0]
    assert count("alerts.db", "pending_alerts") == 0


def test_vague_headline_is_dropped():
    reply["has_fact"] = False
    write_news(["India's GDP Performance"])
    main.run(sample="s.json")
    assert sent == []
    assert count("alerts.db", "events") == 0
    assert count("alerts.db", "seen") == 1


def test_vague_release_waits_for_the_number():
    set_release("cpi")
    reply["has_fact"] = False
    write_news(["inflation data released"])
    main.run(sample="s.json")
    assert sent == []
    reply["has_fact"] = True
    write_news(["inflation at 6.17%"])
    main.run(sample="s.json")
    assert len(sent) == 1


def test_related_news():
    day = 24 * 3600
    titles = [("India\u2019s GDP Performance", 10 * day), ("GDP grew 7.1% in Q2", 10 * day), ("Maruti sales rise", 10 * day),
              ("GDP grew 6.8% in Q1", 2 * day)]
    items = []
    for t, when in titles:
        items.append({"id": t, "title": t, "time": when})
    res = screen.related_news(items[0], items)
    assert len(res) == 1
    assert res[0]["title"] == "GDP grew 7.1% in Q2"


TITLES = [
    "India's retail inflation at 6.17% in November (14 Dec 2026)",
    "Retail inflation likely rose to 6.3% in Nov: Reuters poll (09 Dec 2026)",
    "Inflation rises to 6.17% from 6.09% in October (14 Dec 2026)",
]


def set_compare(monkeypatch, expected):
    monkeypatch.setattr(news, "search_titles", lambda q: TITLES)
    reply["search"] = "India retail inflation November 2026"
    reply["compare"] = {
        "actual": {"text": "6.17% in November", "src": 0}, "expected": expected,
        "previous": {"text": "6.09% in October", "src": 2}, "last_year": None,
        "verdict": "Below the 6.3% estimate.",
    }


def test_comparison_in_mail_and_impact(monkeypatch):
    set_compare(monkeypatch, {"text": "6.3% (Reuters poll)", "src": 1})
    write_news(["inflation at 6.17%"])
    main.run(sample="s.json")
    html = mailer.build_html(sent[0])
    for text in ["6.17% in November", "6.3% (Reuters poll)", "6.09% in October", "Below the 6.3% estimate."]:
        assert text in html
    assert "Expected: 6.3% (Reuters poll)" in prompts[0]


@pytest.mark.parametrize("expected", [
    {"text": "6.5% (Reuters poll)", "src": 1},
    {"text": "6.3% (Reuters poll)", "src": 0},
    {"text": "6.3%", "src": 99},
    {"text": "higher", "src": 1},
    None,
])
def test_made_up_number_is_not_shown(monkeypatch, expected):
    set_compare(monkeypatch, expected)
    write_news(["inflation at 6.17%"])
    main.run(sample="s.json")
    c = sent[0][0]["compares"][0]
    assert "expected" not in c
    assert "verdict" not in c
    assert "not found in headlines" in mailer.build_html(sent[0])


def test_alert_goes_even_if_comparison_fails(monkeypatch):
    def bad(q):
        raise RuntimeError("down")

    monkeypatch.setattr(news, "search_titles", bad)
    reply["search"] = "x"
    write_news(["inflation at 6.17%"])
    main.run(sample="s.json")
    assert sent[0][0]["compares"] == [None]
    assert "Actual" not in mailer.build_html(sent[0])
