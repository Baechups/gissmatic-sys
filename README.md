# ERP Gissmatic

A web ERP application for Gissmatic Automatisierung Pte Ltd (Singapore).
Modules: **Quotations**, **Sales & Reports**, **Stock**, **Purchasing**, **Delivery**, **Invoices**, **Returns / RMA**, **Finance**.
One branch, one warehouse. The interface is English only.

> Parts of this document are still being adapted.

**Stack:** Python 3.12 · Django 5.2 · PostgreSQL 16 · Gunicorn · Caddy (automatic HTTPS) · Docker Compose · WeasyPrint (PDF) · openpyxl (Excel).
Why: it is stable and long-lived (LTS), and already provides authentication, CSRF protection, database migrations, and transactions. The code is also easy for a single developer to maintain. No CDN or external service is needed.

---

## 1. Running on a VPS (production)

Recommended specification: 2 vCPU, 4 GB RAM, 40 GB SSD, Ubuntu 22.04/24.04, with a domain pointed (A record) at the VPS IP.

```bash
# 1) Install Docker
curl -fsSL https://get.docker.com | sh

# 2) Copy the application folder to /opt/gissmatic-erp, then:
cd /opt/gissmatic-erp
cp .env.example .env
nano .env        # fill in DOMAIN, DJANGO_SECRET_KEY, DB_PASSWORD, INIT_OWNER_*; ALLOW_DEMO_DATA=0

# 3) Start
docker compose up -d --build
docker compose logs -f web      # wait for "Listening at: http://0.0.0.0:8000"
```

Open `https://YOUR-DOMAIN`, then log in with `INIT_OWNER_USERNAME`/`INIT_OWNER_PASSWORD`. After that:

1. **Change the password** right away (top-right menu), then remove `INIT_OWNER_PASSWORD` from `.env`.
2. **Settings → Company & Tax** (Pengaturan → Perusahaan & Pajak): fill in the address, logo, bank account, payment notes, and the tax name and rate (according to your company's rules).
3. **Settings → Working Hours & Holidays** (Pengaturan → Jam Kerja & Libur): default hours are 08:15–17:15, Monday–Friday. Add national holidays.
4. **Employee Data** (Data Karyawan): enter the 50 employees.
5. **Users & Roles** (Pengguna & Peran): create an account for each employee, choose the role, then **link it to the employee record** (required for check-in).
6. **Items & Stock** (Barang & Stok): enter the items, then record the **Opening stock** (Stok awal) per warehouse.
7. **Customers** (Pelanggan): enter the customer data.

On start-up the application automatically runs the database migrations and `init_setup`, which creates the roles, the Singapore branch, the Main Warehouse, and the default settings.

### Updating to a new version
```bash
cd /opt/gissmatic-erp && ./scripts/backup.sh && docker compose up -d --build
```

## 2. Backup & restore

```bash
./scripts/backup.sh                                   # → backups/erp-YYYYmmdd-HHMM.dump + media-*.tar.gz
./scripts/restore.sh backups/erp-20261023-0115.dump backups/media-20261023-0115.tar.gz
```
- Schedule a daily backup: `crontab -e` → `15 1 * * * cd /opt/gissmatic-erp && ./scripts/backup.sh >> backups/backup.log 2>&1`
- The script keeps the last 30 backups. **Copy the `backups/` folder somewhere else** (Google Drive, S3, or an office PC), because a backup that only exists on the same VPS does not protect against losing that VPS.
- Test a restore into a trial database at least once a month.

## 3. Sample data (separate from operational data)

Sample data can only be loaded when `ALLOW_DEMO_DATA=1`. Without this flag the command is refused. Use a separate database, for example:
```bash
DB_NAME=gissmatic_demo ALLOW_DEMO_DATA=1 python manage.py migrate
DB_NAME=gissmatic_demo ALLOW_DEMO_DATA=1 python manage.py seed_demo
```
All sample data is prefixed with `DEMO`. Available demo accounts: `demo.owner`, `demo.admin`, `demo.sales`, `demo.gudang` (password `DemoGissmatic2026`).

## 4. Local development (without Docker)

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
# prepare a local PostgreSQL with the gissmatic user/db
export DJANGO_DEBUG=1 DB_HOST=localhost DB_NAME=gissmatic_erp DB_USER=gissmatic DB_PASSWORD=...
python manage.py migrate && python manage.py init_setup --owner-username owner --owner-password "SandiKuat-12345"
python manage.py runserver
python manage.py test          # 57 tests
```

---

## 5. How to test each stage (manual)

| Stage | Test step | Correct result |
|---|---|---|
| Access rights | Log in as Employee (Karyawan), then open `/penjualan/` | An "Access denied" (403) page, not merely a hidden menu |
| | Log in as Sales, open `/stok/catat/in/` | 403 |
| | Log in as Admin, open the Owner account | 403 |
| Stock | Record opening stock 10 → stock out 11 | Refused with "insufficient stock"; balance stays 10 |
| | Stock opname: physical count 8 | An adjustment of −2 is recorded with the reason and user name |
| | Transfer between two warehouses | Two movements; the balance of both warehouses changes |
| Sales | Save a draft | Stock does **not** change; not included in reports |
| | Confirm, then click confirm again | Stock decreases only **once** (see the stock trail) |
| | Edit a confirmed transaction through the URL `/penjualan/ID/ubah/` | Redirected to the detail page and refused |
| | Admin cancels (reason required) | Stock is returned once, status becomes Cancelled, recorded in the audit |
| | Cancel a transaction that has payments | Refused; the payments must be voided first |
| Payments | Total 2 million → pay 500 thousand | Partially paid, 1.5 million remaining; paying more than the remainder is refused |
| Invoices | Create an invoice → number `INV-YYYYMM-0001` | Clicking create again still leads to the same invoice |
| | Change the item name/price & bank account, open an old invoice | The old invoice is unchanged |
| | Print / download the PDF repeatedly | Stock, sales, and numbers do not increase |
| Reports | Create a draft + 1 cancelled + 2 confirmed | Only the 2 confirmed transactions are counted; ①②③ are distinguished |

The automated tests (`python manage.py test`) cover all the flows above, plus **concurrent request** tests: 6 parallel confirmations produce 1 stock deduction, 5 sales competing for stock never make stock negative, 6 parallel invoices get unique sequential numbers, and parallel cancellations reverse stock only once.

## 6. Important rules enforced

- Money is stored as `NUMERIC(18,2)` and calculated with `Decimal`. Amounts are in Singapore dollars (S$); rounding to the cent uses ROUND_HALF_UP per line and for tax.
- Every stock change goes through a single function (`inventory/services.apply_movement`) with a row lock (`SELECT … FOR UPDATE`). The database also rejects negative stock (`CHECK`) and double deduction per sales line (`UNIQUE` constraint).
- Forms use a one-time token to prevent double recording when a button is clicked repeatedly, and the button is disabled after the click.
- Confirmed sales, payments, and stock movements cannot be deleted. Only cancellation or voiding with a reason is available. Django's built-in admin panel is deliberately turned off so this rule cannot be bypassed.

## 6b. v1.8 features

- **P1 price list** (menu Sales → Price List P1). Load your own list: `python manage.py import_pricelist <file.csv>`
  (2,384 types from PRICE FA 08 Feb 2024, PL FA CP including DCP & CP 3 June 2026, and NET PRICE INOVANCE 10 Sept 2024).
  Later updates: upload a PDF/Excel/CSV on the Price List page (Admin/Owner). Types are matched ignoring spaces/hyphens.
- **Selling price = P1 × exchange rate × factor**, rounded up to S$ 1,000 (configurable). The EUR rate, default factor, and shipping cost
  are entered on the quotation & sales forms; the price can still be typed manually. Shipping cost is subject to GST and shown on invoices & quotations.
- **Order list** (menu Stock → Order List) and **Goods received** (Stock → Barang Masuk): manual entry or upload of an Excel file in the DEL ORDER format.
  The upload is idempotent — the same file may be uploaded again; only new rows are added. Arrivals dated ≤ the "opening stock date limit"
  are recorded as history only. Initial history: `python manage.py import_del_order "DEL ORDER.xlsx" --cutoff 2026-10-21`.
- **Delivery notes** (menu Delivery / Pengiriman): stock decreases when the delivery note is created (not at confirmation); partial delivery is allowed.
  Sales confirmed before v1.8 already deducted stock at confirmation; their delivery notes do not deduct stock again.
- **Serial numbers**: recorded on the order and/or delivery note; an SN is unique per type while its delivery note is active. Warranty check is in the Delivery menu.

## 7. Code structure

```
config/        Django settings & URLs
core/          roles/permissions, audit log, settings, numbering, money, exports, dashboard
accounts/      users & login
inventory/     items, stock per warehouse, movements
sales/         customers, sales, payments, reports
invoicing/     invoices, F4 printing, PDF
quotations/    quotations (QTT) + PDF
pricing/       P1 price list (Siemens EUR, Inovance Rupiah), PDF/Excel/CSV import
purchasing/    order list to principals, goods received, DEL ORDER Excel import
delivery/      delivery notes, serial numbers, warranty check
templates/ static/   interface (no CDN)
docker/ scripts/     deploy, backup, restore
```
Business logic lives in `*/services.py` (separate from the views) so it is easy to test and change.
