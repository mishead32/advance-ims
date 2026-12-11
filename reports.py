"""Reports for one company over a date range (From - To). Every date is DD/MM/YYYY.

Each report returns a dict:
  title, note, columns [(label, align)], rows [[cell, ...]], summary [(label, value)]
A cell can be plain text/number, or a dict {"v": text, "link": url} / {"v": text, "pill": colour}.
"""
from collections import defaultdict
from datetime import date, datetime, timedelta

import stock
from models import Attachment, Item, PurchaseReq, Txn, User

MAX_DAYS = 400

REPORTS = [
    ("consumption", "Daily consumption report", "📋"),
    ("green", "Green items list (sufficient)", "🟢"),
    ("yellow", "Yellow items list (re-order by month end)", "🟡"),
    ("red", "Red items list (re-order immediately)", "🔴"),
    ("bills", "Uploaded bills", "🧾"),
    ("registers", "Uploaded register images", "📸"),
    ("frequent", "Frequently consuming items", "🔥"),
    ("double", "Double consumption in a day", "⚠️"),
    ("purchase", "Tasks assigned in Purchase Process FMS", "🛒"),
]
NAMES = {k: n for k, n, _ in REPORTS}


def dmy(d):
    """Date -> DD/MM/YYYY."""
    if not d:
        return ""
    if isinstance(d, datetime):
        d = d.date()
    return d.strftime("%d/%m/%Y")


def dmy_time(dt_utc):
    """UTC datetime -> DD/MM/YYYY hh:mm AM (India time)."""
    if not dt_utc:
        return ""
    from datetime import timezone
    return dt_utc.replace(tzinfo=timezone.utc).astimezone(stock.IST).strftime("%d/%m/%Y %I:%M %p")


def parse(value):
    """Accepts DD/MM/YYYY (shown everywhere) and YYYY-MM-DD (what date pickers send)."""
    value = (value or "").strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    return None


def default_range():
    t = stock.today()
    return t.replace(day=1), t


def _users():
    return {u.id: u.name for u in User.query.all()}


def _items(c, active_only=False):
    q = Item.query.filter_by(company_id=c.id)
    if active_only:
        q = q.filter_by(active=True)
    return {i.id: i for i in q.order_by(Item.sort, Item.id).all()}


def _view(aid, url_for):
    return {"v": "View", "link": url_for("view_file", aid=aid)} if aid else "–"


# ------------------------------------------------------------------ 1. daily consumption

def consumption(c, d1, d2, url_for):
    users, items = _users(), _items(c)
    txns = (Txn.query.filter(Txn.company_id == c.id, Txn.kind == "OUT", Txn.deleted.is_(False),
                             Txn.date >= d1, Txn.date <= d2).order_by(Txn.date, Txn.id).all())
    rows, per_item, days = [], defaultdict(float), set()
    for t in txns:
        it = items.get(t.item_id)
        rows.append([dmy(t.date), it.code if it else "", it.name if it else "?", t.qty, it.unit if it else "",
                     users.get(t.created_by, "Old sheet"), _view(t.attachment_id, url_for)])
        per_item[t.item_id] += t.qty
        days.add(t.date)
    top = sorted(per_item.items(), key=lambda x: -x[1])[:1]
    return {"columns": [("Date", "l"), ("Code", "l"), ("Item", "l"), ("Qty used", "r"), ("Unit", "l"),
                        ("Entered by", "l"), ("Register photo", "c")],
            "rows": rows,
            "summary": [("Entries", len(rows)), ("Days with consumption", len(days)),
                        ("Items used", len(per_item)),
                        ("Most used", f"{items[top[0][0]].name} ({top[0][1]:g} {items[top[0][0]].unit})" if top else "–")],
            "note": "Every consumption entry in the period, day by day."}


# ------------------------------------------------------------------ 2-4. colour lists

def _daily_status(c, d1, d2):
    """For every active item: stock and colour on each day of the period."""
    items = _items(c, active_only=True)
    bal = defaultdict(float)
    by_day = defaultdict(lambda: defaultdict(float))
    used = defaultdict(float)
    for t in Txn.query.filter(Txn.company_id == c.id, Txn.deleted.is_(False), Txn.date <= d2).all():
        if t.date < d1:
            bal[t.item_id] += t.signed_qty
        else:
            by_day[t.date][t.item_id] += t.signed_qty
            if t.kind == "OUT":
                used[t.item_id] += t.qty
    out = {i: {"days": defaultdict(int), "first": {}, "end": None, "end_stock": 0} for i in items}
    d = d1
    while d <= d2:
        for iid, it in items.items():
            bal[iid] += by_day[d].get(iid, 0)
            st, _ = stock.status_of(bal[iid], it.monthly_req)
            rec = out[iid]
            rec["days"][st] += 1
            rec["first"].setdefault(st, d)
            rec["end"], rec["end_stock"] = st, bal[iid]
        d += timedelta(days=1)
    return items, out, used


def colour_list(colour, c, d1, d2, url_for):
    items, out, used = _daily_status(c, d1, d2)
    ndays = (d2 - d1).days + 1
    rows = []
    for iid, it in items.items():
        rec = out[iid]
        n = rec["days"].get(colour, 0)
        if not n:
            continue
        end_st = rec["end"]
        pct = rec["end_stock"] / it.monthly_req * 100 if it.monthly_req else None
        rows.append([it.code, it.name, it.monthly_req, it.unit, dmy(rec["first"][colour]),
                     f"{n} of {ndays}", round(rec["end_stock"], 2), f"{pct:.0f}%" if pct is not None else "–",
                     {"v": stock.STATUS_LABEL[end_st], "pill": end_st},
                     stock.suggested_order(rec["end_stock"], it.monthly_req) if colour != stock.GREEN else "",
                     used.get(iid, 0)])
    rows.sort(key=lambda r: -int(r[5].split()[0]))
    label = {"green": "GREEN (above 50%)", "yellow": "YELLOW (26%-50%)", "red": "RED (25% or less)"}[colour]
    still = sum(1 for r in rows if r[8]["pill"] == colour)
    return {"columns": [("Code", "l"), ("Item", "l"), ("Monthly need", "r"), ("Unit", "l"),
                        (f"First day {colour}", "c"), (f"Days {colour}", "c"), (f"Stock on {dmy(d2)}", "r"),
                        ("Stock %", "r"), (f"Status on {dmy(d2)}", "c"),
                        ("Suggested order" if colour != stock.GREEN else "", "r"), ("Used in period", "r")],
            "rows": rows,
            "summary": [("Items that were " + colour, len(rows)), (f"Still {colour} on {dmy(d2)}", still),
                        ("Days in period", ndays)],
            "note": f"Items that were {label} on at least one day in the period. "
                    f"Stock % = stock in hand / monthly need."}


# ------------------------------------------------------------------ 5-6. uploads

def _uploads(kind, c, d1, d2, url_for):
    users, items = _users(), _items(c)
    start = datetime.combine(d1 - timedelta(days=1), datetime.min.time())
    end = datetime.combine(d2 + timedelta(days=2), datetime.min.time())
    atts = (Attachment.query.filter(Attachment.company_id == c.id, Attachment.kind == kind,
                                    Attachment.created_at >= start, Attachment.created_at < end)
            .order_by(Attachment.created_at).all())
    txmap = defaultdict(list)
    for t in Txn.query.filter(Txn.attachment_id.in_([a.id for a in atts] or [0])).all():
        txmap[t.attachment_id].append(t)
    rows, total_amt, total_qty = [], 0.0, 0.0
    for a in atts:
        ts = [t for t in txmap[a.id] if not t.deleted] or txmap[a.id]
        on = ts[0].date if ts else a.created_at.date()
        if not (d1 <= on <= d2):
            continue
        lines = ", ".join(f"{items[t.item_id].name} {t.qty:g} {items[t.item_id].unit}" for t in ts if t.item_id in items)
        qty = sum(t.qty for t in ts)
        total_qty += qty
        if kind == "bill":
            amt = next((t.amount for t in ts if t.amount), None)
            total_amt += amt or 0
            rows.append([dmy(on), ts[0].vendor if ts else "", ts[0].bill_no if ts else "",
                         f"₹{amt:,.0f}" if amt else "–", len(ts), lines,
                         users.get(a.uploaded_by, ""), dmy_time(a.created_at), _view(a.id, url_for)])
        else:
            rows.append([dmy(on), len(ts), qty, lines, users.get(a.uploaded_by, ""),
                         dmy_time(a.created_at), _view(a.id, url_for)])
    if kind == "bill":
        return {"columns": [("Bill date", "l"), ("Vendor", "l"), ("Bill no.", "l"), ("Amount", "r"),
                            ("Items", "c"), ("Items received", "l"), ("Uploaded by", "l"),
                            ("Uploaded at", "l"), ("Bill", "c")],
                "rows": rows,
                "summary": [("Bills", len(rows)), ("Total amount", f"₹{total_amt:,.0f}")],
                "note": "Every bill uploaded with new stock."}
    return {"columns": [("Date", "l"), ("Items", "c"), ("Total qty", "r"), ("Items used", "l"),
                        ("Uploaded by", "l"), ("Uploaded at", "l"), ("Photo", "c")],
            "rows": rows,
            "summary": [("Register photos", len(rows)), ("Total qty", f"{total_qty:g}")],
            "note": "Every sign-register photo uploaded with daily consumption."}


# ------------------------------------------------------------------ 7. frequent

def frequent(c, d1, d2, url_for):
    items = _items(c)
    ndays = (d2 - d1).days + 1
    qty, days, entries = defaultdict(float), defaultdict(set), defaultdict(int)
    for t in Txn.query.filter(Txn.company_id == c.id, Txn.kind == "OUT", Txn.deleted.is_(False),
                              Txn.date >= d1, Txn.date <= d2).all():
        qty[t.item_id] += t.qty
        days[t.item_id].add(t.date)
        entries[t.item_id] += 1
    rows = []
    for iid in sorted(qty, key=lambda i: (-len(days[i]), -qty[i])):
        it = items.get(iid)
        if not it:
            continue
        per_month = qty[iid] / ndays * 30
        rows.append([it.code, it.name, len(days[iid]), entries[iid], qty[iid], it.unit,
                     round(qty[iid] / ndays, 2), round(per_month, 1), it.monthly_req,
                     f"{per_month / it.monthly_req * 100:.0f}%" if it.monthly_req else "–"])
    return {"columns": [("Code", "l"), ("Item", "l"), ("Days used", "c"), ("Entries", "c"),
                        ("Total used", "r"), ("Unit", "l"), ("Avg per day", "r"), ("At this rate / month", "r"),
                        ("Monthly need set", "r"), ("Rate vs need", "r")],
            "rows": rows,
            "summary": [("Items used", len(rows)), ("Days in period", ndays)],
            "note": "Items used most often (most days first). 'Rate vs need' above 100% means the item is "
                    "being used faster than its monthly requirement - consider raising it."}


# ------------------------------------------------------------------ 8. double consumption

def double(c, d1, d2, url_for):
    users, items = _users(), _items(c)
    groups = defaultdict(list)
    for t in Txn.query.filter(Txn.company_id == c.id, Txn.kind == "OUT", Txn.deleted.is_(False),
                              Txn.date >= d1, Txn.date <= d2).order_by(Txn.id).all():
        groups[(t.date, t.item_id)].append(t)
    rows = []
    for (d, iid), ts in sorted(groups.items()):
        if len(ts) < 2:
            continue
        it = items.get(iid)
        same = len({t.qty for t in ts}) == 1
        rows.append([dmy(d), it.code if it else "", it.name if it else "?", len(ts),
                     " + ".join(f"{t.qty:g}" for t in ts), sum(t.qty for t in ts), it.unit if it else "",
                     ", ".join(sorted({users.get(t.created_by, "Old sheet") for t in ts})),
                     {"v": "Same qty - check duplicate", "pill": "red"} if same else {"v": "Different qty", "pill": "yellow"}])
    return {"columns": [("Date", "l"), ("Code", "l"), ("Item", "l"), ("Entries", "c"), ("Quantities", "c"),
                        ("Total", "r"), ("Unit", "l"), ("Entered by", "l"), ("Check", "c")],
            "rows": rows,
            "summary": [("Cases", len(rows)),
                        ("Same quantity twice", sum(1 for r in rows if r[8]["pill"] == "red"))],
            "note": "The same item entered as consumption more than once on the same day. "
                    "Same quantity twice is often a duplicate entry - an admin can remove it in History."}


# ------------------------------------------------------------------ 9. purchase FMS

def purchase(c, d1, d2, url_for):
    items = _items(c)
    start = datetime.combine(d1, datetime.min.time()) - timedelta(hours=6)
    end = datetime.combine(d2 + timedelta(days=1), datetime.min.time())
    prs = (PurchaseReq.query.filter(PurchaseReq.company_id == c.id, PurchaseReq.created_at >= start,
                                    PurchaseReq.created_at < end).order_by(PurchaseReq.created_at).all())
    rows = []
    for p in prs:
        sent = p.created_at.replace(tzinfo=None)
        from datetime import timezone
        sent_ist = p.created_at.replace(tzinfo=timezone.utc).astimezone(stock.IST).date()
        if not (d1 <= sent_ist <= d2):
            continue
        it = items.get(p.item_id)
        closed = p.closed_at
        days_open = ((closed or datetime.utcnow()) - sent).days
        rows.append([dmy_time(p.created_at), p.run_ref or "", it.code if it else "", it.name if it else "?",
                     {"v": p.level.upper(), "pill": p.level}, p.qty, it.unit if it else "",
                     {"v": "Restocked" if closed else "Waiting for stock", "pill": "green" if closed else "yellow"},
                     dmy_time(closed) if closed else "–", days_open])
    open_n = sum(1 for r in rows if r[7]["pill"] == "yellow")
    return {"columns": [("Sent on", "l"), ("FMS run", "l"), ("Code", "l"), ("Item", "l"), ("Level", "c"),
                        ("Qty to buy", "r"), ("Unit", "l"), ("Status", "c"), ("Closed on", "l"), ("Days open", "c")],
            "rows": rows,
            "summary": [("Items sent to Purchase FMS", len(rows)), ("FMS runs", len({r[1] for r in rows})),
                        ("Still waiting", open_n)],
            "note": "Low-stock items the IMS sent to the Purchase Process FMS in GCS Autopilot. "
                    "An item is 'Restocked' once its stock came back up."}


def run(key, c, d1, d2, url_for):
    fn = {"consumption": consumption, "bills": lambda *a: _uploads("bill", *a),
          "registers": lambda *a: _uploads("register", *a), "frequent": frequent, "double": double,
          "purchase": purchase}.get(key)
    if key in ("green", "yellow", "red"):
        res = colour_list(key, c, d1, d2, url_for)
    else:
        res = fn(c, d1, d2, url_for)
    res["title"] = NAMES[key]
    # drop an empty heading column (green list has no suggested order)
    keep = [i for i, (lbl, _) in enumerate(res["columns"]) if lbl]
    if len(keep) != len(res["columns"]):
        res["columns"] = [res["columns"][i] for i in keep]
        res["rows"] = [[r[i] for i in keep] for r in res["rows"]]
    return res


def to_xlsx(res, c, d1, d2):
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = res["title"][:30].replace("/", "-")
    ws.append([f"{c.name} - {res['title']}"])
    ws.append([f"Period: {dmy(d1)} to {dmy(d2)}"])
    ws.append([" | ".join(f"{k}: {v}" for k, v in res["summary"])])
    ws.append([])
    ws.append([lbl for lbl, _ in res["columns"]])
    ws["A1"].font = Font(bold=True, size=14)
    hdr = ws.max_row
    for cell in ws[hdr]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0F2A4A")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    fills = {"green": "C6EFCE", "yellow": "FFEB9C", "red": "FFC7CE"}
    for r in res["rows"]:
        vals = []
        for v in r:
            vals.append(v.get("v") if isinstance(v, dict) and "link" not in v else
                        ("" if isinstance(v, dict) else v))
        ws.append(vals)
        for i, v in enumerate(r, start=1):
            cell = ws.cell(row=ws.max_row, column=i)
            if isinstance(v, dict) and v.get("pill") in fills:
                cell.fill = PatternFill("solid", fgColor=fills[v["pill"]])
            if isinstance(v, dict) and v.get("link"):
                cell.value = "Open"
                cell.hyperlink = v["link"]
                cell.font = Font(color="0563C1", underline="single")
    for i, (lbl, _) in enumerate(res["columns"], start=1):
        width = max([len(str(lbl))] + [len(str(ws.cell(row=r, column=i).value or "")) for r in range(hdr + 1, ws.max_row + 1)])
        ws.column_dimensions[get_column_letter(i)].width = min(60, max(10, width + 2))
    ws.freeze_panes = ws.cell(row=hdr + 1, column=1)
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return out
