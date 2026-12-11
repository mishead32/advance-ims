"""Sending emails.

Render's free plan blocks normal email (SMTP) ports, so emails are sent over
HTTPS instead, using ONE of:
  MAIL_PROVIDER=appsscript  - a tiny Google Apps Script web app that sends from your
                              own Gmail (free). Needs MAIL_WEBHOOK_URL + MAIL_WEBHOOK_KEY.
  MAIL_PROVIDER=brevo       - Brevo email API (free 300 emails/day). Needs BREVO_API_KEY
                              and MAIL_FROM (a sender email verified in Brevo).
  MAIL_PROVIDER=none        - emails are only written to the log (for testing).
"""
import html
import logging
import os

import requests

log = logging.getLogger("ims.mail")


def provider():
    return os.environ.get("MAIL_PROVIDER", "none").strip().lower()


def recipients():
    raw = os.environ.get("ALERT_EMAILS", "rajsinghrana45@gmail.com")
    return [e.strip() for e in raw.split(",") if e.strip()]


def send(subject, html_body, to=None):
    to = to or recipients()
    p = provider()
    try:
        if p == "appsscript":
            r = requests.post(os.environ["MAIL_WEBHOOK_URL"], json={
                "key": os.environ.get("MAIL_WEBHOOK_KEY", ""), "to": ",".join(to),
                "subject": subject, "html": html_body, "name": "Advance Inventory Management System"}, timeout=30)
            ok = r.ok and '"ok":true' in r.text.replace(" ", "")
            if not ok:
                log.error("Apps Script mail failed: %s %s", r.status_code, r.text[:300])
            return ok
        if p == "brevo":
            r = requests.post("https://api.brevo.com/v3/smtp/email", headers={
                "api-key": os.environ["BREVO_API_KEY"], "content-type": "application/json"}, json={
                "sender": {"email": os.environ["MAIL_FROM"], "name": "Advance Inventory Management System"},
                "to": [{"email": e} for e in to], "subject": subject, "htmlContent": html_body},
                timeout=30)
            if not r.ok:
                log.error("Brevo mail failed: %s %s", r.status_code, r.text[:300])
            return r.ok
        log.info("[mail disabled] To %s | %s", to, subject)
        return False
    except Exception as e:  # never let an email problem break a stock entry
        log.exception("Email error: %s", e)
        return False


def stock_alert_html(sections, app_url="", title="Low stock alert"):
    """sections: list of (company_name, rows) where rows are month_summary rows in yellow/red."""
    esc = html.escape
    parts = [f"""<div style="font-family:Segoe UI,Arial,sans-serif;max-width:760px">
<h2 style="color:#0f2a4a;margin:0 0 6px">{esc(title)}</h2>
<p style="color:#555;margin:0 0 16px">Items below are YELLOW (re-order by month end) or RED (re-order immediately).
Suggested order = quantity needed to get back to one month's requirement.</p>"""]
    for cname, rows in sections:
        if not rows:
            continue
        parts.append(f'<h3 style="color:#0f2a4a;margin:18px 0 6px">{esc(cname)}</h3>'
                     '<table cellpadding="7" cellspacing="0" style="border-collapse:collapse;width:100%;font-size:14px">'
                     '<tr style="background:#0f2a4a;color:#fff"><th align="left">Item</th><th>Stock in hand</th>'
                     '<th>Monthly req.</th><th>%</th><th>Status</th><th>Suggested order</th></tr>')
        for r in sorted(rows, key=lambda x: (x["status"] != "red", x["pct"] or 0)):
            red = r["status"] == "red"
            bg = "#fde2e2" if red else "#fff4cc"
            label = "RED - re-order now" if red else "YELLOW - by month end"
            pct = f'{r["pct"]:.0f}%' if r["pct"] is not None else "-"
            parts.append(f'<tr style="background:{bg};border-bottom:1px solid #eee">'
                         f'<td>{esc(r["code"])} &middot; <b>{esc(r["name"])}</b></td>'
                         f'<td align="center">{r["L"]:g} {esc(r["unit"])}</td>'
                         f'<td align="center">{r["req"]:g}</td><td align="center">{pct}</td>'
                         f'<td align="center"><b>{label}</b></td>'
                         f'<td align="center"><b>{r["order"]:g} {esc(r["unit"])}</b></td></tr>')
        parts.append("</table>")
    if app_url:
        parts.append(f'<p style="margin-top:18px"><a href="{esc(app_url)}" style="background:#16a34a;color:#fff;'
                     'padding:10px 16px;border-radius:8px;text-decoration:none">Open Inventory System</a></p>')
    parts.append('<p style="color:#999;font-size:12px;margin-top:20px">Automatic email from Advance Inventory Management System - Bodyzone & SPA Kora.</p></div>')
    return "".join(parts)
