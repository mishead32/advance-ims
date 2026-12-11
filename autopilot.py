"""Low stock -> Purchase Process FMS in GCS Autopilot.

When items go low (RED, or RED + YELLOW - set in the Admin panel), the app starts
ONE run of the Purchase Process FMS per company, listing every low item with the
quantity to buy. An item that was already sent is not sent again until its stock
comes back up (a purchase is entered, or a physical count corrects it).

GCS Autopilot API (its /api/v1): POST /flows/{id}/start with the start-form answers.
Needs in Render: AUTOPILOT_URL and AUTOPILOT_API_KEY (key with "Start FMS runs").
"""
import json
import logging
import os
import threading
from datetime import datetime

import requests

import stock
from models import Company, PurchaseReq, Setting, db

log = logging.getLogger("ims.autopilot")
_lock = threading.Lock()

# What the IMS can fill into a start-form question
SOURCES = {
    "items": "List of low items with quantity to buy",
    "company": "Company name (Bodyzone / Spa Kora)",
    "count": "Number of items",
    "total_qty": "Total quantity to buy",
    "urgency": "Urgency (Immediately / By month end)",
    "needed_by": "Date needed (today for RED, month end for YELLOW)",
    "today": "Today's date",
    "link": "Link to the IMS dashboard",
    "fixed": "Fixed answer (type below)",
    "blank": "Leave blank",
}


def base_url():
    return os.environ.get("AUTOPILOT_URL", "").strip().rstrip("/")


def configured():
    return bool(base_url() and os.environ.get("AUTOPILOT_API_KEY"))


def _headers():
    return {"Authorization": f"Bearer {os.environ.get('AUTOPILOT_API_KEY', '')}"}


def api(method, path, timeout=75, **kw):
    """Calls GCS Autopilot. Its free Render server may be asleep, so the first call
    can take up to a minute - hence the long timeout and one retry."""
    last = None
    for _ in range(2):
        try:
            r = requests.request(method, f"{base_url()}/api/v1{path}", headers=_headers(),
                                 timeout=timeout, **kw)
            if r.status_code in (502, 503, 504):
                last = f"Autopilot not ready ({r.status_code})"
                continue
            return r
        except requests.RequestException as e:
            last = str(e)
    raise RuntimeError(last or "Autopilot did not answer")


def _err(r):
    try:
        return r.json().get("detail") or r.text[:300]
    except Exception:
        return r.text[:300]


# ----------------------------------------------------------------- settings

def settings():
    try:
        s = json.loads(Setting.get("autopilot", "{}") or "{}")
    except ValueError:
        s = {}
    s.setdefault("enabled", False)
    s.setdefault("levels", ["red"])       # red only by default
    s.setdefault("flow_id", None)
    s.setdefault("flow_name", "")
    s.setdefault("branches", {})          # company slug -> Autopilot branch id
    s.setdefault("mapping", {})           # question label -> {"src": ..., "text": ...}
    s.setdefault("last", "")              # last result, shown in Admin
    return s


def save_settings(s):
    Setting.put("autopilot", json.dumps(s))
    db.session.commit()


def guess_source(q):
    """A sensible first choice for each start-form question, from its wording."""
    label = q["label"].lower()
    kind = q["type"]
    if kind == "file":
        return "blank"
    if kind in ("date", "datetime"):
        return "needed_by" if any(w in label for w in ("need", "require", "by", "due", "deliver")) else "today"
    if kind == "number":
        return "count"
    if kind == "select":
        for o in q.get("options") or []:
            if any(w in o.lower() for w in ("body", "spa", "kora")):
                return "company"
        if any(w in label for w in ("urgen", "priority")):
            return "urgency"
        return "fixed"
    if kind == "person":
        return "fixed"
    if any(w in label for w in ("company", "branch", "vertical", "unit", "location")):
        return "company"
    if any(w in label for w in ("urgen", "priority")):
        return "urgency"
    if any(w in label for w in ("link", "url")):
        return "link"
    if any(w in label for w in ("item", "material", "requirement", "description", "detail",
                                "product", "what", "particular", "list", "purchase")):
        return "items"
    return "blank"


def load_flows():
    r = api("GET", "/flows")
    if r.status_code != 200:
        raise RuntimeError(f"Could not read FMS list: {_err(r)}")
    return r.json().get("flows", [])


def load_branches():
    r = api("GET", "/branches")
    if r.status_code != 200:
        raise RuntimeError(f"Could not read companies: {_err(r)}")
    return r.json().get("branches", [])


def guess_branch(company, branches):
    words = [w for w in company.name.lower().replace("&", " ").split() if len(w) > 2][:2]
    for b in branches:
        if any(w in b["name"].lower() for w in words):
            return b["id"]
    return None


# ----------------------------------------------------------------- sending

def _answer(src, q, c, rows, app_url, fixed=""):
    today = stock.today()
    red = any(r["status"] == stock.RED for r in rows)
    if src == "items":
        lines = []
        for r in rows:
            tag = "RED" if r["status"] == stock.RED else "YELLOW"
            pct = f'{r["pct"]:.0f}%' if r["pct"] is not None else "-"
            lines.append(f'{r["name"]} ({r["code"]}): buy {r["order"]:g} {r["unit"]} '
                         f'- in hand {r["L"]:g}, monthly need {r["req"]:g} ({pct}, {tag})')
        return "\n".join(lines)
    if src == "company":
        if q["type"] == "select":
            words = [w for w in c.name.lower().replace("&", " ").split() if len(w) > 2][:2]
            for o in q.get("options") or []:
                if any(w in o.lower() for w in words):
                    return o
        return c.name
    if src == "count":
        return str(len(rows))
    if src == "total_qty":
        return f'{sum(r["order"] for r in rows):g}'
    if src == "urgency":
        want = "Immediately" if red else "By month end"
        if q["type"] == "select":
            opts = q.get("options") or []
            keys = ("high", "urgent", "immed") if red else ("medium", "normal", "month")
            for o in opts:
                if any(k in o.lower() for k in keys):
                    return o
            return opts[0] if opts else want
        return want
    if src == "needed_by":
        d = today if red else stock.month_bounds(today.strftime("%Y-%m"))[1]
        return d.strftime("%Y-%m-%d")
    if src == "today":
        return today.strftime("%Y-%m-%d")
    if src == "link":
        return f"{app_url}/c/{c.slug}" if app_url else ""
    if src == "fixed":
        return fixed
    return ""


def close_restocked(c, rows_by_id, levels):
    """Closes open requests for items that are no longer low."""
    changed = False
    for pr in PurchaseReq.query.filter_by(company_id=c.id, closed_at=None).all():
        r = rows_by_id.get(pr.item_id)
        if r is None or r["status"] not in levels:
            pr.closed_at = datetime.utcnow()
            changed = True
    if changed:
        db.session.commit()


def sync_company(c, app_url="", force=False):
    """Starts a Purchase Process FMS run for this company's new low items.
    Returns a short text for the Admin panel."""
    s = settings()
    if not configured():
        return "not set up"
    if not (s["enabled"] or force):
        return "switched off"
    if not s["flow_id"]:
        return "no FMS chosen"
    levels = set(s["levels"] or ["red"])
    rows = stock.current_status(c)["rows"]
    by_id = {r["id"]: r for r in rows}
    close_restocked(c, by_id, levels)
    open_ids = {p.item_id for p in PurchaseReq.query.filter_by(company_id=c.id, closed_at=None)}
    new = [r for r in rows if r["status"] in levels and r["id"] not in open_ids and r["order"] > 0]
    if not new:
        return f"{c.name}: nothing new to order"
    new.sort(key=lambda r: (r["status"] != stock.RED, r["pct"] or 0))

    flow = next((f for f in load_flows() if f["id"] == s["flow_id"]), None)
    if not flow:
        raise RuntimeError("The chosen Purchase FMS was not found in GCS Autopilot (switched off or deleted?).")
    answers = {}
    for q in flow["questions"]:
        m = s["mapping"].get(q["label"]) or {"src": guess_source(q)}
        val = _answer(m.get("src", "blank"), q, c, new, app_url, m.get("text", ""))
        if val:
            answers[q["label"]] = val
    reds = sum(1 for r in new if r["status"] == stock.RED)
    ref = f"{c.name} - low stock {stock.today():%d %b %Y} ({len(new)} item{'s' if len(new) > 1 else ''}"
    ref += f", {reds} RED)" if reds else ")"
    body = {"answers": answers, "reference": ref[:200]}
    if s["branches"].get(c.slug):
        body["branch_id"] = int(s["branches"][c.slug])
    r = api("POST", f"/flows/{s['flow_id']}/start", json=body)
    if r.status_code != 201:
        raise RuntimeError(f"{c.name}: GCS Autopilot refused the run - {_err(r)}")
    run = r.json()
    run_ref = str(run.get("ref") or run.get("run_id") or "")
    for row in new:
        db.session.add(PurchaseReq(company_id=c.id, item_id=row["id"], level=row["status"],
                                   qty=row["order"], run_ref=run_ref))
    db.session.commit()
    return f"{c.name}: FMS run {run_ref} started for {len(new)} item(s)"


def sync_all(app_url="", force=False):
    """Runs for every company; never raises. Saves the result for the Admin panel."""
    if not _lock.acquire(blocking=False):
        return ["already running"]
    out = []
    try:
        for c in Company.query.order_by(Company.id).all():
            try:
                out.append(sync_company(c, app_url, force))
            except Exception as e:  # one company failing must not stop the other
                db.session.rollback()
                log.exception("Autopilot sync failed")
                out.append(f"{c.name}: ERROR - {e}")
        if out and out[0] not in ("not set up",):
            s = settings()
            s["last"] = f"{datetime.now(stock.IST):%d %b %Y %I:%M %p}: " + " | ".join(out)
            save_settings(s)
        return out
    finally:
        _lock.release()


def sync_in_background(app):
    """Used right after a consumption entry so the page does not wait for Autopilot."""
    if not configured():
        return

    def run():
        with app.app_context():
            sync_all(os.environ.get("APP_URL", "").rstrip("/"))
    threading.Thread(target=run, daemon=True).start()
