import json
import os
import sqlite3
import time

import pytest

import main
import news
import screen
import store

HOLDINGS = [
    {"symbol": "BIG", "name": "Big", "weight": 0.6, "keywords": ["big"]},
    {"symbol": "MID", "name": "Mid", "weight": 0.3, "keywords": ["mid"]},
    {"symbol": "SMALL", "name": "Small", "weight": 0.1, "keywords": ["small"]},
]

sent = []
batches = []
reply = {}


def fake_openai(model, prompt):
    if "You screen" in prompt:
        n = prompt.split("Headlines:\n")[1].split("\n\n")[0].count("\n") + 1
        batches.append(n)
        items = []
        for i in range(n):
            items.append({"i": i, "relevant": True, "impact": reply["screen"], "type": "deal"})
        return {"items": items}
    if "You track" in prompt:
        if reply["track_error"]:
            raise RuntimeError("model down")
        return {"event_id": reply["event_id"], "material_change": True, "summary": "deal", "what_changed": "new fact"}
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
    reply.update({"screen": 8, "event_id": None, "track_error": False, "stocks": [("BIG", 8)]})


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
