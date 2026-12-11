"""Database tables for the Advance Inventory Management System."""
from datetime import datetime

from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()


class Company(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    slug = db.Column(db.String(40), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    start_month = db.Column(db.String(7), nullable=False, default="2026-12")  # first month in the app
    import_report = db.Column(db.Text, default="[]")  # JSON: differences found when importing the old sheet


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(60), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="staff")  # admin | staff
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=True)  # None = all companies
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    company = db.relationship("Company")

    def set_password(self, pw):
        self.password_hash = generate_password_hash(pw)

    def check_password(self, pw):
        return check_password_hash(self.password_hash, pw)

    @property
    def is_admin(self):
        return self.role == "admin"

    def can_access(self, company):
        return self.is_admin or self.company_id is None or self.company_id == company.id


class Item(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False)
    code = db.Column(db.String(20), nullable=False)
    name = db.Column(db.String(160), nullable=False)
    monthly_req = db.Column(db.Float, default=0)
    unit = db.Column(db.String(30), default="Pcs")
    active = db.Column(db.Boolean, default=True)
    sort = db.Column(db.Integer, default=0)


class Attachment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False)
    kind = db.Column(db.String(20), nullable=False)  # bill | register
    storage_path = db.Column(db.String(400), nullable=False)
    original_name = db.Column(db.String(255))
    mime = db.Column(db.String(100))
    size = db.Column(db.Integer)
    uploaded_by = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    backup_id = db.Column(db.String(120))   # Google Drive file id once copied by the nightly backup
    backup_url = db.Column(db.String(400))  # Google Drive link
    archived = db.Column(db.Boolean, default=False)  # removed from Supabase to free space (kept in Drive)


class Txn(db.Model):
    """One stock movement. OPEN = opening stock, IN = purchase, OUT = consumption,
    ADJ = correction after a physical count (qty can be + or -)."""
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False, index=True)
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False, index=True)
    kind = db.Column(db.String(10), nullable=False)
    qty = db.Column(db.Float, nullable=False)
    batch = db.Column(db.String(40), index=True)  # entries saved together share a batch id
    attachment_id = db.Column(db.Integer, db.ForeignKey("attachment.id"))
    vendor = db.Column(db.String(160))
    bill_no = db.Column(db.String(80))
    amount = db.Column(db.Float)
    note = db.Column(db.String(300))
    created_by = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    deleted = db.Column(db.Boolean, default=False)
    deleted_by = db.Column(db.Integer, db.ForeignKey("user.id"))
    delete_reason = db.Column(db.String(300))
    item = db.relationship("Item")
    attachment = db.relationship("Attachment")
    creator = db.relationship("User", foreign_keys=[created_by])

    @property
    def signed_qty(self):
        return -self.qty if self.kind == "OUT" else self.qty


class AlertLog(db.Model):
    """Stops the same low-stock alert being emailed again and again on one day."""
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, nullable=False)
    item_id = db.Column(db.Integer, nullable=False)
    level = db.Column(db.String(10), nullable=False)
    date = db.Column(db.Date, nullable=False)


class Setting(db.Model):
    key = db.Column(db.String(60), primary_key=True)
    value = db.Column(db.Text)

    @staticmethod
    def get(key, default=None):
        s = db.session.get(Setting, key)
        return s.value if s and s.value is not None else default

    @staticmethod
    def put(key, value):
        s = db.session.get(Setting, key) or Setting(key=key)
        s.value = value
        db.session.add(s)


class PurchaseReq(db.Model):
    """An item sent to the Purchase Process FMS in GCS Autopilot. While it is open,
    the same item is not sent again; it closes by itself once the stock is back up."""
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, nullable=False, index=True)
    item_id = db.Column(db.Integer, nullable=False, index=True)
    level = db.Column(db.String(10), nullable=False)
    qty = db.Column(db.Float)
    run_ref = db.Column(db.String(80))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    closed_at = db.Column(db.DateTime)
