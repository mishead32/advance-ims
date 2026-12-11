"""Advance Inventory Management System - Bodyzone & SPA Kora."""
import io
import json
import logging
import os
import secrets
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from functools import wraps

from dotenv import load_dotenv
from sqlalchemy.orm import joinedload

load_dotenv()

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request,  # noqa: E402
                   send_file, session, url_for)

import autopilot  # noqa: E402
import backup  # noqa: E402
import mailer  # noqa: E402
import reports  # noqa: E402
import stock  # noqa: E402
import storage  # noqa: E402
from models import AlertLog, Attachment, Company, Item, PurchaseReq, Setting, Txn, User, db  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("ims")

app = Flask(__name__)
def _clean_db_url(url):
    """Makes the Supabase address safe even if the password has @ # / : ? or spaces in it."""
    from urllib.parse import quote, unquote
    url = (url or "").strip().strip('"').strip("'")
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    if "://" not in url or url.startswith("sqlite"):
        return url
    scheme, rest = url.split("://", 1)
    if "@" not in rest:
        return url
    creds, host = rest.rsplit("@", 1)  # the LAST @ separates the password from the server
    if ":" in creds:
        user, pw = creds.split(":", 1)
        pw = pw.strip()
        if pw.startswith("[") and pw.endswith("]"):  # [password] left in by mistake
            pw = pw[1:-1]
        creds = f"{user}:{quote(unquote(pw), safe='')}"
    return f"{scheme}://{creds}@{host}"


db_url = _clean_db_url(os.environ.get("DATABASE_URL", "sqlite:///ims_local.db"))
app.config.update(
    SQLALCHEMY_DATABASE_URI=db_url,
    SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True, "pool_recycle": 280},
    SECRET_KEY=os.environ.get("SECRET_KEY") or "dev-only-change-me",
    MAX_CONTENT_LENGTH=12 * 1024 * 1024,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("RENDER") is not None,
    SEND_FILE_MAX_AGE_DEFAULT=timedelta(days=30),
    COMPRESS_MIMETYPES=["text/html", "text/css", "application/javascript", "text/javascript",
                        "application/json", "image/svg+xml"],
    COMPRESS_MIN_SIZE=600,
)
db.init_app(app)
stock.install_cache_invalidation()
try:
    from flask_compress import Compress
    Compress(app)  # pages travel ~8x smaller
except ImportError:
    pass
ASSET_V = os.environ.get("RENDER_GIT_COMMIT", "")[:8] or str(int(time.time()))


@app.url_defaults
def _static_version(endpoint, values):
    """Adds ?v=<deploy> to static files so browsers can cache them for 30 days
    and still get the new version right after every update."""
    if endpoint == "static" and "v" not in values:
        values["v"] = ASSET_V
APP_URL = os.environ.get("APP_URL", "").rstrip("/")
CRON_KEY = os.environ.get("CRON_KEY", "")
SEED_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seed", "dec2026_seed.json")

# ------------------------------------------------------------------ first start

def init_db():
    """Creates the tables and, on the very first start, loads Bodyzone + Spa Kora
    items and their Dec-2026 stock from the old IMS sheets."""
    db.create_all()
    if db.engine.dialect.name == "postgresql":
        # Supabase also offers these tables through its public Data API. Turning on Row Level
        # Security with no rules closes that door; this app connects as the database owner,
        # so it is not affected.
        from sqlalchemy import text
        for t in db.metadata.sorted_tables:
            db.session.execute(text(f'alter table public."{t.name}" enable row level security'))
        db.session.commit()
    admin_user = os.environ.get("ADMIN_USERNAME", "admin")
    admin_pw = os.environ.get("ADMIN_PASSWORD")
    if not User.query.filter_by(role="admin").first():
        if not admin_pw:
            admin_pw = "admin123"
            log.warning("ADMIN_PASSWORD not set - using 'admin123'. Set it before going live!")
        u = User(username=admin_user, name="Administrator", role="admin")
        u.set_password(admin_pw)
        db.session.add(u)
    if not Company.query.first() and os.path.exists(SEED_FILE):
        seed = json.load(open(SEED_FILE, encoding="utf-8"))
        month = seed["month"]
        start = date(int(month[:4]), int(month[5:7]), 1)
        for c in seed["companies"]:
            comp = Company(slug=c["slug"], name=c["name"], start_month=month,
                           import_report=json.dumps(c.get("import_report", [])))
            db.session.add(comp)
            db.session.flush()
            for i, it in enumerate(c["items"]):
                item = Item(company_id=comp.id, code=it["code"], name=it["name"].strip(),
                            monthly_req=it["req"], unit=it["unit"], sort=i)
                db.session.add(item)
                db.session.flush()
                db.session.add(Txn(company_id=comp.id, item_id=item.id, date=start, kind="OPEN",
                                   qty=it["opening"], batch="import", note="Opening stock from old IMS sheet"))
                if it["new"]:
                    db.session.add(Txn(company_id=comp.id, item_id=item.id, date=start, kind="IN",
                                       qty=it["new"], batch="import",
                                       note="New stock from old IMS sheet (no bill uploaded)"))
                for d, q in it["daily"].items():
                    db.session.add(Txn(company_id=comp.id, item_id=item.id,
                                       date=date(start.year, start.month, int(d)), kind="OUT", qty=q,
                                       batch="import", note="Consumption from old IMS sheet"))
        log.info("Loaded starting data from %s", SEED_FILE)
    db.session.commit()


with app.app_context():
    init_db()

# ------------------------------------------------------------------ security helpers

_failed = {}  # (ip, username) -> [count, first_time]


def too_many_attempts(key):
    c = _failed.get(key)
    if c and c[0] >= 5 and time.time() - c[1] < 300:
        return True
    if c and time.time() - c[1] >= 300:
        _failed.pop(key, None)
    return False


def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(32)
    return session["_csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def load_user_and_check_csrf():
    g.user = None
    uid = session.get("uid")
    if uid:
        u = db.session.get(User, uid)
        if u and u.active:
            g.user = u
        else:
            session.clear()
    if request.method == "POST" and not request.path.startswith("/cron/"):
        token = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not token or token != session.get("_csrf"):
            abort(400, "Your session expired. Please go back, refresh the page and try again.")


def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not g.user:
            return redirect(url_for("login", next=request.path))
        return f(*a, **kw)
    return wrapper


def admin_required(f):
    @wraps(f)
    @login_required
    def wrapper(*a, **kw):
        if not g.user.is_admin:
            abort(403)
        return f(*a, **kw)
    return wrapper


def get_company(slug):
    c = Company.query.filter_by(slug=slug).first_or_404()
    if not g.user.can_access(c):
        abort(403)
    return c


@app.context_processor
def inject():
    return dict(APP_NAME="Advance Inventory Management System", APP_TAG="Bodyzone & SPA Kora", me=g.get("user"), STATUS_LABEL=stock.STATUS_LABEL, today=stock.today(), timedelta=timedelta,
                using_supabase=storage.using_supabase())


@app.template_filter("qty")
def fmt_qty(v):
    if v is None or v == "":
        return ""
    v = float(v)
    return f"{int(v)}" if v == int(v) else f"{v:.2f}".rstrip("0").rstrip(".")


@app.template_filter("dmy")
def tf_dmy(d):
    return reports.dmy(d)


@app.template_filter("dmyt")
def tf_dmyt(dt):
    return reports.dmy_time(dt)


@app.template_filter("monthname")
def fmt_month(ym):
    return datetime.strptime(ym, "%Y-%m").strftime("%B %Y")


# ------------------------------------------------------------------ login

@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("home"))
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        pw = request.form.get("password", "")
        key = (request.headers.get("X-Forwarded-For", request.remote_addr), username)
        if too_many_attempts(key):
            error = "Too many wrong attempts. Please wait 5 minutes and try again."
        else:
            u = User.query.filter(db.func.lower(User.username) == username).first()
            if u and u.active and u.check_password(pw):
                session.clear()
                session.permanent = True
                session["uid"] = u.id
                _failed.pop(key, None)
                nxt = request.args.get("next", "")
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("home"))
            c = _failed.setdefault(key, [0, time.time()])
            c[0] += 1
            error = "Wrong username or password."
    return render_template("login.html", error=error)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/account/password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        if not g.user.check_password(request.form.get("current", "")):
            flash("Current password is wrong.", "error")
        elif len(request.form.get("new", "")) < 8:
            flash("New password must be at least 8 characters.", "error")
        elif request.form.get("new") != request.form.get("confirm"):
            flash("New passwords do not match.", "error")
        else:
            g.user.set_password(request.form["new"])
            db.session.commit()
            flash("Password changed.", "success")
            return redirect(url_for("home"))
    return render_template("password.html")


# ------------------------------------------------------------------ company panel + dashboard

@app.route("/")
@login_required
def home():
    comps = [c for c in Company.query.order_by(Company.id).all() if g.user.can_access(c)]
    if len(comps) == 1 and not g.user.is_admin:
        return redirect(url_for("dashboard", slug=comps[0].slug))
    cards = [(c, stock.current_status(c)) for c in comps]
    return render_template("companies.html", cards=cards)


def pick_month(company):
    ym = request.args.get("month") or stock.current_month()
    try:
        datetime.strptime(ym, "%Y-%m")
    except ValueError:
        ym = stock.current_month()
    if ym < company.start_month:
        ym = company.start_month
    return ym


@app.route("/c/<slug>")
@login_required
def dashboard(slug):
    c = get_company(slug)
    ym = pick_month(c)
    s = stock.month_summary(c, ym)
    months = []
    m = c.start_month
    while m <= max(stock.current_month(), c.start_month):
        months.append(m)
        m = stock.shift_month(m, 1)
    return render_template("dashboard.html", c=c, s=s, months=list(reversed(months)))


# ------------------------------------------------------------------ entries

def _parse_date(value):
    return reports.parse(value)


def _items_for(c):
    return Item.query.filter_by(company_id=c.id, active=True).order_by(Item.sort, Item.id).all()


def _save_attachment(c, kind, field):
    path, name, mime, size = storage.save_upload(request.files.get(field), c.slug, kind)
    att = Attachment(company_id=c.id, kind=kind, storage_path=path, original_name=name,
                     mime=mime, size=size, uploaded_by=g.user.id)
    db.session.add(att)
    db.session.flush()
    return att


@app.route("/c/<slug>/stock-in", methods=["GET", "POST"])
@login_required
def stock_in(slug):
    c = get_company(slug)
    items = _items_for(c)
    if request.method == "POST":
        d = _parse_date(request.form.get("date"))
        lines = []
        for it in items:
            raw = request.form.get(f"q_{it.id}", "").strip()
            if raw:
                try:
                    q = float(raw)
                except ValueError:
                    q = -1
                if q <= 0:
                    flash(f"Quantity for {it.name} must be a number above 0.", "error")
                    return render_template("stock_in.html", c=c, items=items, form=request.form)
                lines.append((it, q))
        if not d or d > stock.today():
            flash("Please choose a valid date (not in the future).", "error")
        elif d < datetime.strptime(c.start_month, "%Y-%m").date():
            flash("That date is before this company's records start.", "error")
        elif not lines:
            flash("Enter the quantity for at least one item.", "error")
        else:
            try:
                att = _save_attachment(c, "bill", "bill")
            except storage.UploadError as e:
                db.session.rollback()
                flash(f"Bill upload: {e}", "error")
                return render_template("stock_in.html", c=c, items=items, form=request.form)
            batch = uuid.uuid4().hex[:12]
            amount = request.form.get("amount", "").strip()
            for it, q in lines:
                db.session.add(Txn(company_id=c.id, item_id=it.id, date=d, kind="IN", qty=q, batch=batch,
                                   attachment_id=att.id, vendor=request.form.get("vendor", "").strip()[:160],
                                   bill_no=request.form.get("bill_no", "").strip()[:80],
                                   amount=float(amount) if amount.replace(".", "", 1).isdigit() else None,
                                   note=request.form.get("note", "").strip()[:300], created_by=g.user.id))
            db.session.commit()
            autopilot.sync_in_background(app)
            flash(f"Stock added for {len(lines)} item(s). Bill saved.", "success")
            return redirect(url_for("dashboard", slug=c.slug, month=d.strftime("%Y-%m")))
    return render_template("stock_in.html", c=c, items=items, form={})


@app.route("/c/<slug>/consumption", methods=["GET", "POST"])
@login_required
def consumption(slug):
    c = get_company(slug)
    items = _items_for(c)
    on = _parse_date(request.values.get("date")) or stock.today()
    avail = stock.available_for_out_all([it.id for it in items], on)
    if request.method == "POST":
        lines, errors = [], []
        for it in items:
            raw = request.form.get(f"q_{it.id}", "").strip()
            if not raw:
                continue
            try:
                q = float(raw)
            except ValueError:
                q = -1
            if q <= 0:
                errors.append(f"{it.name}: quantity must be a number above 0.")
            elif q > avail[it.id] + 1e-9:
                errors.append(f"{it.name}: only {fmt_qty(avail[it.id])} {it.unit} in stock on {on:%d/%m/%Y} "
                              f"- you entered {fmt_qty(q)}. Add the purchase first or correct the quantity.")
            else:
                lines.append((it, q))
        if on > stock.today():
            errors.append("Date cannot be in the future.")
        if on < datetime.strptime(c.start_month, "%Y-%m").date():
            errors.append("That date is before this company's records start.")
        if not lines and not errors:
            errors.append("Enter the quantity used for at least one item.")
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("consumption.html", c=c, items=items, avail=avail, on=on, form=request.form)
        try:
            att = _save_attachment(c, "register", "register")
        except storage.UploadError as e:
            db.session.rollback()
            flash(f"Sign register photo: {e}", "error")
            return render_template("consumption.html", c=c, items=items, avail=avail, on=on, form=request.form)
        before = {r["id"]: r["status"] for r in stock.current_status(c)["rows"]}
        batch = uuid.uuid4().hex[:12]
        for it, q in lines:
            db.session.add(Txn(company_id=c.id, item_id=it.id, date=on, kind="OUT", qty=q, batch=batch,
                               attachment_id=att.id, note=request.form.get("note", "").strip()[:300],
                               created_by=g.user.id))
        db.session.commit()
        flash(f"Consumption saved for {len(lines)} item(s). Register photo saved.", "success")
        instant_alert(c, before)
        autopilot.sync_in_background(app)
        return redirect(url_for("dashboard", slug=c.slug, month=on.strftime("%Y-%m")))
    return render_template("consumption.html", c=c, items=items, avail=avail, on=on, form={})


@app.route("/c/<slug>/history")
@login_required
def history(slug):
    c = get_company(slug)
    kind = request.args.get("kind", "")
    q = Txn.query.filter(Txn.company_id == c.id)
    if kind in ("IN", "OUT", "ADJ", "OPEN"):
        q = q.filter(Txn.kind == kind)
    if not request.args.get("deleted"):
        q = q.filter(Txn.deleted.is_(False))
    rows = q.options(joinedload(Txn.item), joinedload(Txn.attachment), joinedload(Txn.creator)).order_by(Txn.date.desc(), Txn.id.desc()).limit(500).all()
    return render_template("history.html", c=c, rows=rows, kind=kind)


@app.route("/c/<slug>/txn/<int:tid>/delete", methods=["POST"])
@admin_required
def delete_txn(slug, tid):
    c = get_company(slug)
    t = Txn.query.filter_by(id=tid, company_id=c.id).first_or_404()
    reason = request.form.get("reason", "").strip()
    if not reason:
        flash("Please give a reason for removing the entry.", "error")
    else:
        t.deleted, t.deleted_by, t.delete_reason = True, g.user.id, reason[:300]
        db.session.commit()
        flash("Entry removed (kept in history as deleted).", "success")
    return redirect(url_for("history", slug=c.slug))


@app.route("/files/<int:aid>")
@login_required
def view_file(aid):
    att = db.session.get(Attachment, aid) or abort(404)
    c = db.session.get(Company, att.company_id)
    if not g.user.can_access(c):
        abort(403)
    if att.archived and att.backup_url:
        return redirect(att.backup_url)  # moved to Google Drive to free space
    if storage.using_supabase():
        return redirect(storage.file_url(att.storage_path))
    return send_file(storage.local_path(att.storage_path), mimetype=att.mime)


@app.route("/c/<slug>/uploads")
@login_required
def uploads(slug):
    c = get_company(slug)
    kind = request.args.get("kind", "")
    q = Attachment.query.filter_by(company_id=c.id)
    if kind in ("bill", "register"):
        q = q.filter_by(kind=kind)
    atts = q.order_by(Attachment.created_at.desc()).limit(300).all()
    linked = {}
    for t in Txn.query.filter(Txn.attachment_id.in_([a.id for a in atts] or [0])).all():
        linked.setdefault(t.attachment_id, []).append(t)
    return render_template("uploads.html", c=c, atts=atts, linked=linked, kind=kind)


# ------------------------------------------------------------------ reports

@app.route("/c/<slug>/reports")
@login_required
def company_reports(slug):
    c = get_company(slug)
    key = request.args.get("r", "")
    d1 = _parse_date(request.args.get("from")) or reports.default_range()[0]
    d2 = _parse_date(request.args.get("to")) or reports.default_range()[1]
    if d2 < d1:
        d1, d2 = d2, d1
    if (d2 - d1).days > reports.MAX_DAYS:
        d1 = d2 - timedelta(days=reports.MAX_DAYS)
        flash(f"Period shortened to {reports.MAX_DAYS} days.", "error")
    res = None
    if key in reports.NAMES:
        if request.args.get("format") == "xlsx":
            base = APP_URL or request.url_root.rstrip("/")
            res = reports.run(key, c, d1, d2, lambda ep, **kw: base + url_for(ep, **kw))
            return send_file(reports.to_xlsx(res, c, d1, d2), as_attachment=True,
                             download_name=f"{c.slug}-{key}-{d1:%d%m%Y}-{d2:%d%m%Y}.xlsx",
                             mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        res = reports.run(key, c, d1, d2, url_for)
    months = []
    m = c.start_month
    while m <= stock.current_month():
        months.append(m)
        m = stock.shift_month(m, 1)
    return render_template("reports.html", c=c, key=key, res=res, d1=d1, d2=d2,
                           reports_list=reports.REPORTS, months=list(reversed(months)))


# ------------------------------------------------------------------ Excel export (old IMS layout)

@app.route("/c/<slug>/export")
@login_required
def export(slug):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    c = get_company(slug)
    ym = pick_month(c)
    s = stock.month_summary(c, ym)
    wb = Workbook()
    ws = wb.active
    ws.title = datetime.strptime(ym, "%Y-%m").strftime("%b%Y")
    head = ["Code", "Item Name", "Monthly Requirement", "Qty. Type", "Previous month stock",
            "New stock added", "Total stock in month (Previous + New)", "Till date consumption",
            "Adjustment", "Net stock in hand (carries forward to next month)", "Stock in hand %", "Status"]
    ws.append([f"{c.name} - Stock for {fmt_month(ym)}"])
    ws.append(head + [str(d) for d in range(1, s["ndays"] + 1)])
    fills = {"green": "C6EFCE", "yellow": "FFEB9C", "red": "FFC7CE", "na": "EEEEEE"}
    navy = PatternFill("solid", fgColor="0F2A4A")
    thin = Side(style="thin", color="DDDDDD")
    for cell in ws[2]:
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), navy
        cell.alignment = Alignment(wrap_text=True, horizontal="center", vertical="center")
    ws["A1"].font = Font(bold=True, size=14)
    for r in s["rows"]:
        ws.append([r["code"], r["name"], r["req"], r["unit"], r["E"], r["F"], r["G"], r["H"], r["A"], r["L"],
                   (r["pct"] / 100) if r["pct"] is not None else None, stock.STATUS_LABEL[r["status"]]]
                  + [r["daily"].get(d) for d in range(1, s["ndays"] + 1)])
        row = ws.max_row
        ws.cell(row, 11).number_format = "0%"
        for col in (10, 11, 12):
            ws.cell(row, col).fill = PatternFill("solid", fgColor=fills[r["status"]])
        for col in range(1, len(head) + s["ndays"] + 1):
            ws.cell(row, col).border = Border(top=thin, bottom=thin, left=thin, right=thin)
    widths = [8, 30, 12, 9, 12, 12, 14, 13, 11, 12, 11, 22]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for d in range(1, s["ndays"] + 1):
        ws.column_dimensions[get_column_letter(len(head) + d)].width = 5
    ws.row_dimensions[2].height = 45
    ws.freeze_panes = "C3"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"IMS {c.name} {ym}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ------------------------------------------------------------------ admin

@app.route("/admin")
@admin_required
def admin():
    comps = Company.query.order_by(Company.id).all()
    users = User.query.order_by(User.role, User.username).all()
    reports = {c.id: json.loads(c.import_report or "[]") for c in comps}
    open_prs = PurchaseReq.query.filter_by(closed_at=None).order_by(PurchaseReq.created_at.desc()).all()
    items = {i.id: i for i in Item.query.filter(Item.id.in_([p.item_id for p in open_prs] or [0]))}
    return render_template("admin.html", comps=comps, users=users, reports=reports,
                           mail_provider=mailer.provider(), recipients=mailer.recipients(),
                           usage=backup.usage(), backup_ok=backup.configured(),
                           backup_last=Setting.get("backup_last", ""),
                           sheet_url=Setting.get("backup_sheet_url", ""),
                           waiting=Attachment.query.filter(Attachment.backup_id.is_(None),
                                                           Attachment.archived.is_(False)).count(),
                           ap=autopilot.settings(), ap_ok=autopilot.configured(),
                           open_prs=open_prs, pr_items=items,
                           comp_names={c.id: c.name for c in comps})


@app.route("/admin/users", methods=["POST"])
@admin_required
def admin_users():
    action = request.form.get("action")
    if action == "create":
        username = request.form.get("username", "").strip().lower()
        pw = request.form.get("password", "")
        if not username or len(pw) < 8:
            flash("Username is required and password must be at least 8 characters.", "error")
        elif User.query.filter(db.func.lower(User.username) == username).first():
            flash("That username already exists.", "error")
        else:
            cid = request.form.get("company_id") or None
            u = User(username=username, name=request.form.get("name", username).strip() or username,
                     role="admin" if request.form.get("role") == "admin" else "staff",
                     company_id=int(cid) if cid else None)
            u.set_password(pw)
            db.session.add(u)
            db.session.commit()
            flash(f"User '{username}' created.", "success")
    else:
        u = db.session.get(User, int(request.form.get("user_id", 0))) or abort(404)
        if action == "reset":
            pw = request.form.get("password", "")
            if len(pw) < 8:
                flash("Password must be at least 8 characters.", "error")
            else:
                u.set_password(pw)
                db.session.commit()
                flash(f"Password reset for '{u.username}'.", "success")
        elif action == "toggle":
            if u.id == g.user.id:
                flash("You cannot disable your own account.", "error")
            else:
                u.active = not u.active
                db.session.commit()
                flash(f"User '{u.username}' {'enabled' if u.active else 'disabled'}.", "success")
    return redirect(url_for("admin") + "#users")


@app.route("/admin/c/<slug>/items", methods=["GET", "POST"])
@admin_required
def admin_items(slug):
    c = get_company(slug)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add":
            name = request.form.get("name", "").strip()
            if not name:
                flash("Item name is required.", "error")
            else:
                codes = {i.code for i in Item.query.filter_by(company_id=c.id)}
                n = 1
                while f"IMS{n}" in codes:
                    n += 1
                last = Item.query.filter_by(company_id=c.id).count()
                it = Item(company_id=c.id, code=f"IMS{n}", name=name, unit=request.form.get("unit", "Pcs").strip() or "Pcs",
                          monthly_req=float(request.form.get("req") or 0), sort=last)
                db.session.add(it)
                db.session.commit()
                flash(f"Item '{name}' added as {it.code}.", "success")
        elif action == "save":
            for it in Item.query.filter_by(company_id=c.id):
                if f"name_{it.id}" in request.form:
                    it.name = request.form.get(f"name_{it.id}", it.name).strip() or it.name
                    it.unit = request.form.get(f"unit_{it.id}", it.unit).strip() or it.unit
                    try:
                        it.monthly_req = float(request.form.get(f"req_{it.id}", it.monthly_req) or 0)
                    except ValueError:
                        pass
                    it.active = request.form.get(f"active_{it.id}") == "on"
            db.session.commit()
            flash("Items saved.", "success")
        return redirect(url_for("admin_items", slug=c.slug))
    items = Item.query.filter_by(company_id=c.id).order_by(Item.sort, Item.id).all()
    return render_template("admin_items.html", c=c, items=items)


@app.route("/admin/c/<slug>/count", methods=["GET", "POST"])
@admin_required
def stock_count(slug):
    """Physical stock count: enter what is actually on the shelf; the app records the difference."""
    c = get_company(slug)
    items = _items_for(c)
    d = _parse_date(request.values.get("date")) or stock.today()
    system = {it.id: stock.balance(it.id, d) for it in items}
    if request.method == "POST":
        reason = request.form.get("note", "").strip() or "Physical stock count"
        n = 0
        batch = uuid.uuid4().hex[:12]
        for it in items:
            raw = request.form.get(f"q_{it.id}", "").strip()
            if raw == "":
                continue
            try:
                actual = float(raw)
            except ValueError:
                flash(f"{it.name}: counted quantity must be a number.", "error")
                return redirect(url_for("stock_count", slug=c.slug, date=d.isoformat()))
            diff = round(actual - system[it.id], 3)
            if abs(diff) > 1e-9 and actual >= 0:
                db.session.add(Txn(company_id=c.id, item_id=it.id, date=d, kind="ADJ", qty=diff, batch=batch,
                                   note=reason[:300], created_by=g.user.id))
                n += 1
        db.session.commit()
        autopilot.sync_in_background(app)
        flash(f"Stock count saved. {n} item(s) corrected.", "success")
        return redirect(url_for("dashboard", slug=c.slug, month=d.strftime("%Y-%m")))
    return render_template("stock_count.html", c=c, items=items, system=system, d=d)


@app.route("/admin/test-email", methods=["POST"])
@admin_required
def test_email():
    ok = mailer.send("Test email - Advance Inventory Management System",
                     "<p>This is a test email from the Advance Inventory Management System (Bodyzone & SPA Kora). Email alerts are working.</p>")
    flash("Test email sent - check the inbox (and spam folder)." if ok else
          f"Email NOT sent. Mail provider is '{mailer.provider()}'. Check the settings in Render (see the guide).",
          "success" if ok else "error")
    return redirect(url_for("admin") + "#email")


@app.route("/admin/send-reminder", methods=["POST"])
@admin_required
def send_reminder_now():
    sent, n = daily_reminder()
    flash(f"Reminder sent ({n} item(s) in yellow/red)." if sent else
          ("No items in yellow/red - nothing to send." if n == 0 else "Reminder could not be sent - check email settings."),
          "success" if sent or n == 0 else "error")
    return redirect(url_for("admin") + "#email")


# ------------------------------------------------------------------ backup + storage

def _in_background(fn, *args):
    def run():
        with app.app_context():
            try:
                fn(*args)
            except Exception:
                log.exception("Background job failed")
    threading.Thread(target=run, daemon=True).start()


@app.route("/admin/backup-now", methods=["POST"])
@admin_required
def backup_now():
    if not backup.configured():
        flash("Backup needs the Google Apps Script (guide Part C) and MAIL_PROVIDER=appsscript.", "error")
    else:
        _in_background(backup.nightly, APP_URL)
        flash("Backup started. Refresh this page in a minute to see the result.", "success")
    return redirect(url_for("admin") + "#storage")


@app.route("/admin/free-space", methods=["POST"])
@admin_required
def free_space():
    try:
        months = max(6, int(request.form.get("months", 24)))
    except ValueError:
        months = 24
    n = backup.free_up_space(months)
    flash(f"{n} old photo(s) removed from Supabase. They are still viewable from Google Drive."
          if n else "Nothing to remove (no backed-up photos older than that).", "success")
    return redirect(url_for("admin") + "#storage")


# ------------------------------------------------------------------ GCS Autopilot (Purchase FMS)

@app.route("/admin/autopilot", methods=["GET", "POST"])
@admin_required
def admin_autopilot():
    s = autopilot.settings()
    comps = Company.query.order_by(Company.id).all()
    flows, branches, problem = [], [], ""
    if autopilot.configured():
        try:
            flows = autopilot.load_flows()
            branches = autopilot.load_branches()
        except Exception as e:
            problem = str(e)
    else:
        problem = "AUTOPILOT_URL and AUTOPILOT_API_KEY are not set in Render yet (see the guide, Part H)."
    if request.method == "POST" and not problem:
        fid = request.form.get("flow_id", "")
        changed_flow = str(s.get("flow_id") or "") != fid
        s["flow_id"] = int(fid) if fid.isdigit() else None
        s["flow_name"] = next((f["name"] for f in flows if f["id"] == s["flow_id"]), "")
        s["enabled"] = request.form.get("enabled") == "1"
        s["levels"] = ["red", "yellow"] if request.form.get("levels") == "both" else ["red"]
        s["branches"] = {c.slug: request.form.get(f"branch_{c.slug}", "") for c in comps}
        if changed_flow:
            s["mapping"] = {}
        else:
            flow = next((f for f in flows if f["id"] == s["flow_id"]), None)
            s["mapping"] = {}
            for n, q in enumerate(flow["questions"] if flow else []):
                src = request.form.get(f"src_{n}", "blank")
                s["mapping"][q["label"]] = {"src": src if src in autopilot.SOURCES else "blank",
                                            "text": request.form.get(f"text_{n}", "").strip()[:500]}
        autopilot.save_settings(s)
        flash("Saved." + (" Now check how each question is filled, then Save again." if changed_flow else ""),
              "success")
        return redirect(url_for("admin_autopilot"))
    if not s["flow_id"] and flows:
        s["flow_id"] = next((f["id"] for f in flows if "purchase" in f["name"].lower()), None)
    flow = next((f for f in flows if f["id"] == s["flow_id"]), None)
    qrows = []
    for q in (flow["questions"] if flow else []):
        m = s["mapping"].get(q["label"]) or {"src": autopilot.guess_source(q), "text": ""}
        qrows.append((q, m))
    for c in comps:
        if not s["branches"].get(c.slug) and branches:
            s["branches"][c.slug] = autopilot.guess_branch(c, branches) or ""
    return render_template("autopilot.html", s=s, flows=flows, branches=branches, comps=comps,
                           problem=problem, flow=flow, qrows=qrows, sources=autopilot.SOURCES,
                           url=autopilot.base_url())


@app.route("/admin/autopilot/send-now", methods=["POST"])
@admin_required
def autopilot_send_now():
    out = autopilot.sync_all(APP_URL, force=True)
    bad = any("ERROR" in o for o in out)
    flash(" | ".join(out) or "Nothing to do.", "error" if bad else "success")
    return redirect(request.referrer or url_for("admin"))


@app.route("/admin/autopilot/reset/<int:pid>", methods=["POST"])
@admin_required
def autopilot_reset(pid):
    pr = db.session.get(PurchaseReq, pid) or abort(404)
    pr.closed_at = datetime.utcnow()
    db.session.commit()
    flash("Marked as closed. If the item is still low it will be sent again in the next run.", "success")
    return redirect(url_for("admin") + "#purchase")


# ------------------------------------------------------------------ alerts

def daily_reminder():
    sections, total = [], 0
    for c in Company.query.order_by(Company.id).all():
        rows = [r for r in stock.current_status(c)["rows"] if r["status"] in (stock.YELLOW, stock.RED)]
        total += len(rows)
        sections.append((c.name, rows))
    if total == 0:
        return False, 0
    reds = sum(1 for _, rows in sections for r in rows if r["status"] == stock.RED)
    subject = f"Stock reminder: {reds} RED, {total - reds} YELLOW items - {stock.today():%d/%m/%Y}"
    ok = mailer.send(subject, mailer.stock_alert_html(sections, APP_URL, "Daily stock reminder"))
    return ok, total


def instant_alert(c, before):
    """Emails straight away when a consumption entry pushes an item into yellow or red."""
    try:
        now_rows = stock.current_status(c)["rows"]
        rank = {stock.GREEN: 0, stock.NA: 0, stock.YELLOW: 1, stock.RED: 2}
        today = stock.today()
        worse = []
        for r in now_rows:
            if r["status"] in (stock.YELLOW, stock.RED) and rank[r["status"]] > rank.get(before.get(r["id"]), 0):
                if not AlertLog.query.filter_by(item_id=r["id"], level=r["status"], date=today).first():
                    worse.append(r)
                    db.session.add(AlertLog(company_id=c.id, item_id=r["id"], level=r["status"], date=today))
        if worse:
            db.session.commit()
            reds = sum(1 for r in worse if r["status"] == stock.RED)
            mailer.send(f"{c.name}: {len(worse)} item(s) just went low ({reds} RED)",
                        mailer.stock_alert_html([(c.name, worse)], APP_URL, f"Low stock alert - {c.name}"))
    except Exception:
        log.exception("Instant alert failed")


@app.route("/cron/daily-reminder", methods=["GET", "POST"])
def cron_daily():
    key = request.args.get("key") or request.headers.get("X-Cron-Key", "")
    if not CRON_KEY or not secrets.compare_digest(key, CRON_KEY):
        abort(403)
    sent, n = daily_reminder()
    fms = autopilot.sync_all(APP_URL) if autopilot.configured() else ["not set up"]
    return jsonify(ok=True, items=n, sent=sent, purchase_fms=fms)


@app.route("/cron/nightly-backup", methods=["GET", "POST"])
def cron_backup():
    key = request.args.get("key") or request.headers.get("X-Cron-Key", "")
    if not CRON_KEY or not secrets.compare_digest(key, CRON_KEY):
        abort(403)
    if not backup.configured():
        return jsonify(ok=False, error="backup not set up")
    _in_background(backup.nightly, APP_URL)
    return jsonify(ok=True, started=True)


@app.route("/favicon.ico")
def favicon():
    return send_file(os.path.join(app.static_folder, "icons", "app.ico"), mimetype="image/x-icon", max_age=86400)


@app.route("/health")
def health():
    return "ok"


@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", code=403, msg="You do not have access to this page."), 403


@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404, msg="Page not found."), 404


@app.errorhandler(413)
def too_big(e):
    return render_template("error.html", code=413, msg="File too big. Maximum 10 MB."), 413


@app.errorhandler(400)
def bad_request(e):
    return render_template("error.html", code=400, msg=getattr(e, "description", "Bad request")), 400


if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", 5000)))
