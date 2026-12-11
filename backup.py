"""Nightly backup to Google Sheet + Google Drive, and the storage meter.

The backup goes through the same Google Apps Script as the emails
(apps_script/MailRelay.gs), so it is saved in YOUR Google Drive:
  - Google Sheet "Advance Inventory Management System - Backup": one tab per company per month in the
    old IMS layout, plus "Transactions" (every entry) and "Items".
  - Drive folder "Advance Inventory Management System - Backup/Uploads/...": every bill and register photo.
"""
import base64
import logging
import os
import threading
from datetime import datetime, timedelta

import requests
from sqlalchemy import func, text

import mailer
import reports
import stock
import storage
from models import Attachment, Company, Item, Setting, Txn, User, db

log = logging.getLogger("ims.backup")
_lock = threading.Lock()

DB_LIMIT_MB = float(os.environ.get("DB_LIMIT_MB", 500))       # Supabase free: 500 MB database
FILES_LIMIT_MB = float(os.environ.get("FILES_LIMIT_MB", 1024))  # Supabase free: 1 GB storage
WARN_AT = 80  # % - email warning
FILES_PER_RUN = 150  # photos copied per night (more are picked up the next night)


def configured():
    return os.environ.get("MAIL_PROVIDER", "").lower() == "appsscript" and bool(os.environ.get("MAIL_WEBHOOK_URL"))


def _call(payload, timeout=120):
    payload["key"] = os.environ.get("MAIL_WEBHOOK_KEY", "")
    r = requests.post(os.environ["MAIL_WEBHOOK_URL"], json=payload, timeout=timeout)
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError(f"Apps Script answered {r.status_code}: {r.text[:200]}")
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or "Apps Script error")
    return data


# ------------------------------------------------------------------ storage meter

def usage():
    """How full the free Supabase plan is."""
    db_bytes = None
    try:
        if db.engine.dialect.name == "postgresql":
            db_bytes = db.session.execute(text("select pg_database_size(current_database())")).scalar()
        else:
            path = db.engine.url.database
            if path and not os.path.isabs(path):
                path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "instance", path)
            db_bytes = os.path.getsize(path) if path and os.path.exists(path) else 0
    except Exception:
        db.session.rollback()
        log.exception("Could not read database size")
    files_bytes = (db.session.query(func.coalesce(func.sum(Attachment.size), 0))
                   .filter(Attachment.archived.is_(False)).scalar()) or 0
    out = []
    for name, used, limit_mb in (("Database (stock entries)", db_bytes, DB_LIMIT_MB),
                                 ("Photo & bill storage", files_bytes, FILES_LIMIT_MB)):
        used_mb = (used or 0) / 1024 / 1024
        pct = used_mb / limit_mb * 100 if limit_mb else 0
        out.append({"name": name, "used_mb": round(used_mb, 1), "limit_mb": limit_mb,
                    "pct": round(pct, 1), "known": used is not None,
                    "level": "red" if pct >= 90 else "yellow" if pct >= WARN_AT else "green"})
    return out


def warn_if_full(app_url=""):
    """Emails once a week while any storage is 80% or more full."""
    full = [u for u in usage() if u["pct"] >= WARN_AT]
    if not full:
        return False
    last = Setting.get("storage_warned", "")
    if last and datetime.fromisoformat(last) > datetime.utcnow() - timedelta(days=7):
        return False
    rows = "".join(f"<li><b>{u['name']}</b>: {u['used_mb']} MB of {u['limit_mb']:g} MB "
                   f"(<b>{u['pct']:.0f}%</b>)</li>" for u in full)
    ok = mailer.send("Storage almost full - Advance Inventory Management System",
                     f"<div style='font-family:Arial'><h2>Storage {full[0]['pct']:.0f}% full</h2><ul>{rows}</ul>"
                     "<p>Nothing is lost. To free space: Admin panel &rarr; Storage &rarr; "
                     "<b>Free up space</b> (removes old photos that are already safe in Google Drive), "
                     "or upgrade the Supabase plan.</p>"
                     + (f"<p><a href='{app_url}/admin#storage'>Open Admin panel</a></p>" if app_url else "")
                     + "</div>")
    if ok:
        Setting.put("storage_warned", datetime.utcnow().isoformat())
        db.session.commit()
    return ok


def free_up_space(months=24):
    """Removes from Supabase the photos older than `months` that are already in Drive.
    They stay viewable through their Google Drive link."""
    cutoff = datetime.utcnow() - timedelta(days=30 * months)
    atts = Attachment.query.filter(Attachment.archived.is_(False), Attachment.backup_id.isnot(None),
                                   Attachment.created_at < cutoff).all()
    n = 0
    for a in atts:
        try:
            storage.delete(a.storage_path)
            a.archived = True
            n += 1
        except Exception:
            log.exception("Could not remove %s", a.storage_path)
    db.session.commit()
    return n


# ------------------------------------------------------------------ backup

def _month_tab(c, ym):
    s = stock.month_summary(c, ym)
    days = list(range(1, s["ndays"] + 1))
    head = ["Code", "Item Name", "Monthly Requirement", "Qty. Type", "Previous month stock",
            "New stock added", "Total stock in month (Previous + New)", "Till date consumption", "Count adjustment",
            "Net stock in hand (carries forward)", "Stock %", "Status", "Suggested order"] + [str(d) for d in days]
    rows = [head]
    for r in s["rows"]:
        rows.append([r["code"], r["name"], r["req"], r["unit"], r["E"], r["F"], r["G"], r["H"], r["A"],
                     r["L"], round(r["pct"], 1) if r["pct"] is not None else "",
                     stock.STATUS_LABEL.get(r["status"], ""), r["order"]]
                    + [r["daily"].get(d, "") or "" for d in days])
    return rows


def _sheet_tabs():
    tabs, colors = {}, {}
    ym = stock.current_month()
    for c in Company.query.order_by(Company.id).all():
        months = [m for m in (stock.shift_month(ym, -1), ym) if m >= c.start_month]
        for m in months:
            name = f"{c.name.split(' & ')[0][:24]} {stock.month_bounds(m)[0]:%b %Y}"
            tabs[name] = _month_tab(c, m)
    users = {u.id: u.username for u in User.query.all()}
    comps = {c.id: c.name for c in Company.query.all()}
    tx = [["ID", "Company", "Date", "Type", "Item code", "Item", "Qty", "Unit", "Vendor", "Bill no",
           "Amount", "Note", "Entered by", "Entered at", "Deleted", "Delete reason", "Proof file"]]
    for t in (Txn.query.order_by(Txn.date, Txn.id).all()):
        a = t.attachment
        tx.append([t.id, comps.get(t.company_id, ""), t.date.strftime("%d/%m/%Y"), t.kind,
                   t.item.code if t.item else "", t.item.name if t.item else "", t.qty,
                   t.item.unit if t.item else "", t.vendor or "", t.bill_no or "", t.amount or "",
                   t.note or "", users.get(t.created_by, ""),
                   reports.dmy_time(t.created_at),
                   "YES" if t.deleted else "", t.delete_reason or "",
                   (a.backup_url or "") if a else ""])
    tabs["Transactions"] = tx
    it = [["Company", "Code", "Item", "Monthly requirement", "Qty type", "Active"]]
    for i in Item.query.order_by(Item.company_id, Item.sort).all():
        it.append([comps.get(i.company_id, ""), i.code, i.name, i.monthly_req, i.unit,
                   "Yes" if i.active else "No"])
    tabs["Items"] = it
    return tabs


def _read_file(a):
    if storage.using_supabase():
        r = requests.get(storage.file_url(a.storage_path, 600), timeout=120)
        r.raise_for_status()
        return r.content
    with open(storage.local_path(a.storage_path), "rb") as fh:
        return fh.read()


def run_backup():
    """Copies everything to Google. Returns a short text for the Admin panel."""
    if not configured():
        return "not set up (needs the Apps Script - guide Part C)"
    if not _lock.acquire(blocking=False):
        return "already running"
    try:
        tabs = _sheet_tabs()
        res = _call({"action": "backup_sheet", "tabs": tabs, "title": "Advance Inventory Management System - Backup"})
        Setting.put("backup_sheet_url", res.get("url", ""))
        db.session.commit()
        done, failed = 0, 0
        comps = {c.id: c.slug for c in Company.query.all()}
        todo = (Attachment.query.filter(Attachment.backup_id.is_(None), Attachment.archived.is_(False))
                .order_by(Attachment.id).limit(FILES_PER_RUN).all())
        for a in todo:
            try:
                data = _read_file(a)
                name = f"{a.created_at:%d-%m-%Y} {a.kind} #{a.id}{os.path.splitext(a.storage_path)[1]}"
                r = _call({"action": "backup_file", "folder": [comps.get(a.company_id, "other"), a.kind,
                                                               a.created_at.strftime("%Y-%m")],
                           "name": name, "mime": a.mime or "application/octet-stream",
                           "b64": base64.b64encode(data).decode()})
                a.backup_id, a.backup_url = r.get("id"), r.get("url")
                db.session.commit()
                done += 1
            except Exception:
                db.session.rollback()
                failed += 1
                log.exception("Backup of file %s failed", a.id)
        left = Attachment.query.filter(Attachment.backup_id.is_(None), Attachment.archived.is_(False)).count()
        msg = (f"Sheet updated ({len(tabs)} tabs); {done} photo(s) copied to Drive"
               + (f", {failed} failed" if failed else "") + (f", {left} waiting for tomorrow" if left else ""))
        return msg
    except Exception as e:
        db.session.rollback()
        log.exception("Backup failed")
        return f"ERROR - {e}"
    finally:
        _lock.release()


def nightly(app_url=""):
    """Backup + storage warning. Saves the result for the Admin panel."""
    msg = run_backup()
    try:
        warn_if_full(app_url)
    except Exception:
        db.session.rollback()
        log.exception("Storage warning failed")
    Setting.put("backup_last", f"{datetime.now(stock.IST):%d/%m/%Y %I:%M %p}: {msg}")
    db.session.commit()
    return msg
