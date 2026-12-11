"""Stock calculations. Nothing here is typed by hand - every figure is worked out
from the stock movements (opening, purchases, consumption, adjustments).

For a month:
  E  Previous month stock   = everything before the 1st of the month (last month's closing)
  F  New stock added        = purchases (IN) during the month
  G  Total stock in month   = E + F
  H  Till date consumption  = consumption (OUT) during the month
  A  Adjustments            = corrections after a physical count during the month (+/-)
  L  Net stock in hand (carries forward to next month's E)      = G - H + A
  %  Stock in hand %        = L / monthly requirement
Status: above 50% = GREEN (sufficient), 26-50% = YELLOW (re-order by month end),
        25% or less = RED (re-order immediately).
"""
import calendar
import math
from collections import defaultdict
from datetime import date

from zoneinfo import ZoneInfo

from sqlalchemy import func

from models import Item, Txn, db

IST = ZoneInfo("Asia/Kolkata")
GREEN, YELLOW, RED, NA = "green", "yellow", "red", "na"
STATUS_LABEL = {
    GREEN: "Sufficient",
    YELLOW: "Re-order by month end",
    RED: "Re-order immediately",
    NA: "No requirement set",
}


def month_bounds(ym):
    y, m = int(ym[:4]), int(ym[5:7])
    last = calendar.monthrange(y, m)[1]
    return date(y, m, 1), date(y, m, last), last


def shift_month(ym, delta):
    y, m = int(ym[:4]), int(ym[5:7]) + delta
    while m > 12:
        y, m = y + 1, m - 12
    while m < 1:
        y, m = y - 1, m + 12
    return f"{y:04d}-{m:02d}"


def status_of(stock, req):
    if not req or req <= 0:
        return NA, None
    pct = stock / req * 100
    if pct > 50:
        return GREEN, pct
    if pct > 25:
        return YELLOW, pct
    return RED, pct


def suggested_order(stock, req):
    """Quantity to buy to get back to one full month's requirement."""
    if not req:
        return 0
    return max(0, math.ceil(req - stock))


# ---- small in-memory cache: a month's figures are worked out once and reused until any
# stock entry or item changes (the app runs as one process, so this is safe).
_cache = {}
_version = [0]


def _bump(session, *args):
    for obj in list(session.new) + list(session.dirty) + list(session.deleted):
        if isinstance(obj, (Txn, Item)):
            _version[0] += 1
            _cache.clear()
            return


def install_cache_invalidation():
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    event.listen(Session, "before_flush", _bump)


def month_summary(company, ym):
    key = (company.id, ym, today(), _version[0])
    hit = _cache.get(key)
    if hit is not None:
        return hit
    res = _month_summary(company, ym)
    if len(_cache) > 200:
        _cache.clear()
    _cache[key] = res
    return res


def _month_summary(company, ym):
    start, end, ndays = month_bounds(ym)
    items = (Item.query.filter_by(company_id=company.id, active=True)
             .order_by(Item.sort, Item.id).all())
    q = Txn.query.filter(Txn.company_id == company.id, Txn.deleted.is_(False), Txn.date <= end)
    before = defaultdict(float)
    F = defaultdict(float)
    H = defaultdict(float)
    A = defaultdict(float)
    daily = defaultdict(lambda: defaultdict(float))
    for t in q.all():
        if t.date < start:
            before[t.item_id] += t.signed_qty
        elif t.kind in ("IN",):
            F[t.item_id] += t.qty
        elif t.kind == "OPEN":
            before[t.item_id] += t.qty  # opening stock counts as previous month stock
        elif t.kind == "OUT":
            H[t.item_id] += t.qty
            daily[t.item_id][t.date.day] += t.qty
        elif t.kind == "ADJ":
            A[t.item_id] += t.qty
    rows = []
    for it in items:
        e = round(before[it.id], 3)
        f = round(F[it.id], 3)
        g = round(e + f, 3)
        h = round(H[it.id], 3)
        a = round(A[it.id], 3)
        l = round(g - h + a, 3)
        st, pct = status_of(l, it.monthly_req)
        rows.append(dict(
            id=it.id, code=it.code, name=it.name, req=it.monthly_req, unit=it.unit,
            E=e, F=f, G=g, H=h, A=a, L=l, pct=pct, status=st,
            daily={d: round(v, 3) for d, v in daily[it.id].items()},
            order=suggested_order(l, it.monthly_req) if st in (YELLOW, RED) else 0,
        ))
    counts = {GREEN: 0, YELLOW: 0, RED: 0, NA: 0}
    for r in rows:
        counts[r["status"]] += 1
    return dict(month=ym, start=start, end=end, ndays=ndays, rows=rows, counts=counts,
                consumed=round(sum(r["H"] for r in rows), 2),
                added=round(sum(r["F"] for r in rows), 2))


def balance(item_id, upto=None):
    q = db.session.query(Txn).filter(Txn.item_id == item_id, Txn.deleted.is_(False))
    if upto:
        q = q.filter(Txn.date <= upto)
    return round(sum(t.signed_qty for t in q.all()), 3)


def available_for_out_all(item_ids, on_date):
    """Same as available_for_out, for many items with a single database query."""
    ids = list(item_ids)
    by_item = defaultdict(list)
    if ids:
        for t in (Txn.query.filter(Txn.item_id.in_(ids), Txn.deleted.is_(False))
                  .order_by(Txn.date, Txn.id).all()):
            by_item[t.item_id].append(t)
    return {i: _available(by_item.get(i, []), on_date) for i in ids}


def _available(txns, on_date):
    running = 0.0
    at_date = None
    min_after = None
    for t in txns:
        if t.date > on_date and at_date is None:
            at_date = running
        running += t.signed_qty
        if t.date >= on_date:
            min_after = running if min_after is None else min(min_after, running)
    if at_date is None:
        at_date = running
    candidates = [at_date] + ([min_after] if min_after is not None else [])
    return max(0.0, round(min(candidates), 3))


def available_for_out(item_id, on_date):
    """Most that can be consumed on a date without stock going below zero,
    either on that date or on any later date (in case later entries exist)."""
    txns = (Txn.query.filter(Txn.item_id == item_id, Txn.deleted.is_(False))
            .order_by(Txn.date).all())
    running = 0.0
    at_date = None
    min_after = None
    for t in txns:
        if t.date > on_date and at_date is None:
            at_date = running
        running += t.signed_qty
        if t.date >= on_date:
            min_after = running if min_after is None else min(min_after, running)
    if at_date is None:
        at_date = running
    candidates = [at_date] + ([min_after] if min_after is not None else [])
    return max(0.0, round(min(candidates), 3))


def today():
    """Today's date in India time (the server itself runs in UTC)."""
    from datetime import datetime
    return datetime.now(IST).date()


def current_month():
    return today().strftime("%Y-%m")


def current_status(company):
    """Live status for the current month (used by the company cards and alerts)."""
    ym = current_month()
    if ym < company.start_month:
        ym = company.start_month
    return month_summary(company, ym)
