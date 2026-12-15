import os
import smtplib
from datetime import datetime, timedelta, timezone
from html import escape
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from screen import COMPARE_NAMES

COLORS = {"positive": "#1e8e3e", "negative": "#d93025", "mixed": "#e37400", "unclear": "#5f6368"}

IST = timezone(timedelta(hours=5, minutes=30))


def market_minutes(start, end):
    # minutes NSE was open between two times, holidays are not known here
    total = 0
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    while day <= end:
        if day.weekday() < 5:
            a = max(start, day + timedelta(hours=9, minutes=15))
            b = min(end, day + timedelta(hours=15, minutes=30))
            if b > a:
                total += int((b - a).total_seconds() / 60)
        day += timedelta(days=1)
    return total


def time_text(t, now=None):
    if not t:
        return ""
    if now is None:
        now = datetime.now(IST)
    d = datetime.fromtimestamp(t, IST)
    res = "News time: " + d.strftime("%a %d %b %Y, %I:%M %p") + " IST. "
    m = market_minutes(d, now)
    if m == 0:
        res += "Market has not opened since then, so the price has not reacted yet."
    else:
        res += "Market has been open for " + str(m // 60) + "h " + str(m % 60) + "m since then, so the price may have already adjusted."
    return res


def compare_html(c):
    if not c:
        return ""
    html = '<table style="font-size:14px;margin:6px 0;border-collapse:collapse">'
    for key, name in COMPARE_NAMES:
        text = c.get(key)
        if text is None:
            if key != "expected":
                continue
            text = "not found in headlines"
        html += '<tr><td style="color:#5f6368;padding:2px 14px 2px 0">' + name + '</td><td>' + escape(text) + '</td></tr>'
    html += '</table>'
    if c.get("verdict"):
        html += '<p style="margin:6px 0">' + escape(c["verdict"]) + '</p>'
    return html


def build_html(alerts):
    html = '<div style="font-family:Arial,sans-serif;max-width:640px">'
    html += '<h2 style="margin-bottom:4px">Smart Alerts</h2>'
    html += '<p style="color:#5f6368;margin-top:0">' + str(len(alerts)) + ' event(s) for your portfolio</p>'

    for a in alerts:
        color = "#5f6368"
        if len(a["stocks"]) > 0:
            color = COLORS.get(a["stocks"][0]["direction"], "#5f6368")
        html += '<div style="border-left:4px solid ' + color + ';padding:8px 12px;margin:14px 0;background:#f8f9fa">'
        times = a.get("times", [0] * len(a["updates"]))
        compares = a.get("compares", [None] * len(a["updates"]))
        for i in range(len(a["updates"])):
            html += '<p style="margin:6px 0"><b>' + escape(a["updates"][i]) + '</b>'
            when = time_text(times[i])
            if when != "":
                html += '<br><span style="color:#5f6368;font-size:13px">' + when + '</span>'
            html += '</p>'
            html += compare_html(compares[i])
        if len(a["stocks"]) == 0:
            html += '<p style="margin:8px 0">Market-wide news, no direct effect found on one of your holdings.</p>'
        for m in a["stocks"]:
            color = COLORS.get(m["direction"], "#5f6368")
            html += '<p style="margin:8px 0"><b>' + escape(m["symbol"]) + '</b> &middot; ' + str(round(m["weight"] * 100)) + '% of portfolio'
            html += ' &middot; impact ' + str(m["impact"]) + '/10'
            html += ' &middot; <span style="color:' + color + '">' + escape(m["direction"]) + '</span><br>'
            html += escape(m["why_it_matters"]) + '</p>'
        html += '<p style="margin:6px 0;color:#5f6368"><b>Story so far:</b> ' + escape(a["summary"]) + '</p>'
        html += '<a href="' + escape(a["link"]) + '">' + escape(a["title"]) + '</a> <span style="color:#5f6368">(' + escape(a["source"]) + ')</span>'
        html += '</div>'

    html += '<p style="color:#9aa0a6;font-size:12px">Not investment advice. Sorted by portfolio-weighted impact.</p></div>'
    return html


def send_mail(alerts):
    user = os.getenv("GMAIL_USER")
    pwd = os.getenv("GMAIL_APP_PASSWORD")
    to = os.getenv("ALERT_TO", user)

    names = []
    for a in alerts:
        for m in a["stocks"]:
            if m["symbol"] not in names:
                names.append(m["symbol"])
    short = ", ".join(names[:5])
    if short == "":
        short = "Market"
    if len(names) > 5:
        short += " +" + str(len(names) - 5) + " more"

    if len(alerts) == 1:
        subject = "Smart Alert: " + short + " - " + alerts[0]["what_changed"][:60]
    else:
        subject = "Smart Alerts: " + str(len(alerts)) + " updates (" + short + ")"

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = to
    msg.attach(MIMEText(build_html(alerts), "html"))

    server = smtplib.SMTP_SSL("smtp.gmail.com", 465)
    server.login(user, pwd)
    server.sendmail(user, [to], msg.as_string())
    server.quit()
