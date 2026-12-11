"""Where uploaded bills and register photos are kept.

On Render the app's own disk is wiped on every deploy/restart, so in production
files go to Supabase Storage (a private bucket). On your own PC (no Supabase
settings) they are saved in the local 'uploads' folder."""
import io
import os
import uuid
from datetime import datetime

import requests

ALLOWED = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "image/heic": ".heic", "image/heif": ".heif", "application/pdf": ".pdf",
}
MAX_BYTES = 10 * 1024 * 1024  # 10 MB per file

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")
BUCKET = os.environ.get("SUPABASE_BUCKET", "ims-uploads")
LOCAL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads")


class UploadError(Exception):
    pass


def using_supabase():
    return bool(SUPABASE_URL and SUPABASE_KEY)


def _shrink_image(data, mime):
    """Phone photos can be 5-8 MB. Resize to max 1800px to save storage."""
    if mime not in ("image/jpeg", "image/png", "image/webp"):
        return data, mime
    try:
        from PIL import Image, ImageOps
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)
        if max(img.size) <= 1800 and len(data) < 1_500_000:
            return data, mime
        img.thumbnail((1800, 1800))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        out = io.BytesIO()
        img.save(out, "JPEG", quality=82)
        return out.getvalue(), "image/jpeg"
    except Exception:
        return data, mime


def save_upload(file_storage, company_slug, kind):
    """Checks and stores one uploaded file. Returns (path, original_name, mime, size)."""
    if not file_storage or not file_storage.filename:
        raise UploadError("Please attach the file.")
    mime = (file_storage.mimetype or "").lower()
    if mime not in ALLOWED:
        raise UploadError("Only photos (JPG, PNG, WEBP, HEIC) or PDF files are allowed.")
    data = file_storage.read()
    if len(data) > MAX_BYTES:
        raise UploadError("File is too big. Maximum size is 10 MB.")
    if not data:
        raise UploadError("The file is empty.")
    data, mime = _shrink_image(data, mime)
    ext = ALLOWED.get(mime, ".bin")
    path = f"{company_slug}/{kind}/{datetime.utcnow():%Y/%m}/{uuid.uuid4().hex}{ext}"
    if using_supabase():
        r = requests.post(
            f"{SUPABASE_URL}/storage/v1/object/{BUCKET}/{path}",
            headers={"Authorization": f"Bearer {SUPABASE_KEY}", "apikey": SUPABASE_KEY,
                     "Content-Type": mime, "x-upsert": "false"},
            data=data, timeout=60)
        if r.status_code >= 300:
            raise UploadError(f"Could not save the file to storage ({r.status_code}). Please try again.")
    else:
        full = os.path.join(LOCAL_DIR, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(data)
    return path, file_storage.filename[:255], mime, len(data)


def file_url(path, expires=300):
    """A short-lived private link to view the file (Supabase), or None for local files."""
    if not using_supabase():
        return None
    r = requests.post(
        f"{SUPABASE_URL}/storage/v1/object/sign/{BUCKET}/{path}",
        headers={"Authorization": f"Bearer {SUPABASE_KEY}", "apikey": SUPABASE_KEY},
        json={"expiresIn": expires}, timeout=30)
    r.raise_for_status()
    signed = r.json().get("signedURL") or r.json().get("signedUrl")
    return f"{SUPABASE_URL}/storage/v1{signed}"


def local_path(path):
    full = os.path.abspath(os.path.join(LOCAL_DIR, path))
    if not full.startswith(os.path.abspath(LOCAL_DIR) + os.sep):
        raise UploadError("Bad path")
    return full


def delete(path):
    """Removes one file (used only by 'Free up space' after it is safe in Google Drive)."""
    if using_supabase():
        r = requests.delete(f"{SUPABASE_URL}/storage/v1/object/{BUCKET}",
                            headers={"Authorization": f"Bearer {SUPABASE_KEY}", "apikey": SUPABASE_KEY},
                            json={"prefixes": [path]}, timeout=60)
        if r.status_code >= 300:
            raise UploadError(f"Could not delete ({r.status_code})")
    else:
        full = local_path(path)
        if os.path.exists(full):
            os.remove(full)
