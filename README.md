# GCS Advance IMS System

Password-protected stock management for **Bodyzone Fitness & Spa** and **Spa Kora**.

- Company panel, live dashboards (green / yellow / red stock), day-wise consumption
- New stock requires a bill upload; daily consumption requires a sign-register photo
- Automatic carry-forward of stock month to month; stock can never go negative
- Admin panel: users, items, physical stock count, all uploads, Excel export
- Email alerts (instant + daily 9 AM) to the purchase owner

Stack: Flask, SQLAlchemy (Supabase Postgres), Supabase Storage, Render, Google Apps Script mail relay, GitHub Actions.

**Setup: see `SETUP_GUIDE.txt`.** Never commit `.env`.
