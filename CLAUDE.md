# CLAUDE.md — ERP Gissmatic

ERP web untuk **Gissmatic Automatisierung Pte Ltd** (Singapore): penawaran, penjualan, invoice, surat jalan, stok, pembelian, kas, retur, RMA.

## Cara kerja dengan pemilik (WAJIB)
- Jangan mengetik atau meminta kata sandi; pemilik login sendiri.
- Commit dan push hanya bila diminta.
- Jangan menjalankan perintah merusak di server tanpa izin (hapus data, `docker compose down -v`, dll.). Selalu backup sebelum deploy.
- Repo ini tidak boleh memuat data perusahaan lain: tidak ada price list, pelanggan, rekening, atau catatan server milik pihak lain. Data contoh di tes harus rekaan.

## Stack
Django 5.2, PostgreSQL, template biasa + JavaScript polos, WeasyPrint (PDF), openpyxl (Excel), Docker Compose (db, web, caddy).

## Aturan sistem ini
- **Satu cabang, satu gudang.** `init_setup` membuat cabang `SG` (Singapore) dan gudang `MAIN` (Main Warehouse). Mesin cabang (`Branch`, `core/branchscope.py`) tetap generik; penyaring cabang disembunyikan bila cabang hanya satu (`multi_branch`). Tes memakai dua cabang rekaan lewat `core/tests_base.TEST_BRANCHES`.
- **Antarmuka bahasa Inggris saja.** Teks sumber di kode dan template berbahasa Indonesia; terjemahan ada di `locale/en/LC_MESSAGES/django.po` dan dipasang saat render oleh `core/i18n.py`. Setelah mengubah `.po`, jalankan `python scripts/po2mo.py`. `scripts/i18n_missing.py` mendaftar teks yang belum diterjemahkan. Tes berjalan dalam bahasa sumber (`UI_LANGUAGE = "id"` saat `manage.py test`).
- **Satu katalog barang**, SKU unik. Cari barang lewat `inventory/catalog.py` (`find`, `pick`, `resolve`).
- **Awalan nomor dokumen `GIS`**: surat jalan/penjualan `GIS{yy}.{mm}{cabang}-000001`, pesanan `POGIS{cabang}-{urut}-{mm}-{yy}-{kode}`, PO supplier `GIS{ddmmyyyy}-{cabang}-{urut}`, penawaran `{urut}/QTT/{romawi}/{yy}[/kode]`.
- Lokasi rak barang berupa teks bebas (`inventory.services.set_location`).
- Hak akses per peran di `core/permissions.py` (`CAPABILITIES`); selalu diperiksa di server.
- Perubahan stok hanya lewat fungsi di `inventory/services.py`, di dalam transaksi, dengan catatan audit.

## Struktur aplikasi
| Aplikasi | Isi |
|---|---|
| `accounts` | Pengguna, peran, tanda tangan, stempel |
| `core` | Pengaturan perusahaan, cabang, gudang, audit, notifikasi, chat, i18n, kop surat |
| `inventory` | Barang, stok per gudang, pergerakan, opname |
| `pricing` | Price list (impor: `manage.py import_pricelist <file.csv>`) |
| `quotations` | Penawaran barang dan project, rekap, follow-up |
| `sales` | Pelanggan, penjualan, pembayaran, piutang, komisi, transaksi project |
| `invoicing` | Invoice, faktur Excel, ekspor pajak |
| `delivery` | Surat jalan, serial number |
| `purchasing` | Order ke principal, barang masuk, impor Excel |
| `finance` | Kas, tagihan, PO supplier dengan persetujuan |
| `returns`, `rma` | Retur/nota kredit, RMA |

## Pengembangan lokal
```
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
# PostgreSQL lokal, lalu:
DJANGO_DEBUG=1 DB_HOST=localhost DB_NAME=gissmatic_erp DB_USER=gissmatic DB_PASSWORD=... python manage.py migrate
python manage.py init_setup
ALLOW_DEMO_DATA=1 python manage.py seed_demo      # data contoh
python manage.py test --parallel 4
```
Tes PDF butuh pustaka sistem WeasyPrint (GTK/Pango); tanpa itu 16 tes PDF galat `cannot load library 'libgobject-2.0-0'`.

## Deploy
Server belum ada. Skrip di `scripts/` (`install-vps.sh`, `gissmatic-deploy`, `backup.sh`) memakai placeholder `gissmatic@SERVER-IP`.

## Belum disesuaikan untuk Singapore
- Kop surat bawaan (`static/img/kop-header.jpg`, `kop-footer.jpg`) masih gambar sementara tanpa logo; ikon aplikasi masih huruf "G".
- Peran "Karyawan" masih ada tanpa akses.
- Belum ada laporan GST F5 (hanya total pajak di laporan penjualan).

## Pajak (GST) dan dokumen cetak
- Pajak = **GST**: `CompanySetting.tax_name` "GST", `tax_rate` bawaan 9, dihitung dari nilai sebelum pajak dan dibulatkan ke sen. Aktif/tidaknya per penjualan (`tax_default_on`); penjualan tanpa GST (mis. ekspor) = pajak dimatikan.
- Invoice ber-GST berjudul **TAX INVOICE** dan mencetak `UEN` + `GST Reg. No.` perusahaan (`CompanySetting.uen`, `gst_reg_no`); tanpa GST berjudul INVOICE.
- Pelanggan: `uen` dan `billing_name` (nama di invoice). Tidak ada NPWP/NITKU/Coretax.
- **Dokumen cetak selalu berbahasa Inggris** dan ditulis langsung dalam bahasa Inggris di templat `core.i18n.DOCUMENTS` (tidak lewat katalog). Di dalamnya: tanggal pakai filter `|tgl_doc`, teks dari kode Python (status, pilihan) pakai `|en`. Cetakan Excel (`core/xlsx/*.xlsx`, `invoicing/faktur_excel.py`, `delivery/sj_excel.py`) juga Inggris.
- Teks baku yang tersimpan lalu dicetak (syarat penawaran, label dan syarat termin) ditulis Inggris di kode: `quotations/project.py`, `quotations/views.py`, `sales/terms.py`, `sales/project.py`.

## Mata uang
- Mata uang dasar **SGD**, dua desimal, tampil `S$ 1,234.56` (`core/money.py`: `round_money`, `format_money`, `terbilang` berbahasa Inggris). Jangan membulatkan ke bilangan bulat.
- Kurs EUR → S$ empat desimal (`CompanySetting.eur_rate`, bawaan 1.45). Price list bermata uang `EUR` atau `SGD`.
- JavaScript memakai `toLocaleString("en-SG")` dan membulatkan ke sen; tampilan Inggris memakai titik desimal (`config/formats/en/formats.py`).
- **Mata uang dokumen: SGD, EUR, atau USD.** Penawaran barang memilihnya di form (`Quotation.currency`); penjualan dari penawaran ikut mata uang penawarannya (`Sale.currency`, `currency_fixed`). Tanpa penawaran (penjualan langsung, penawaran project, pemanggil service tanpa `currency`) ikut jenis pelanggan (`Customer.market`: Lokal = SGD, Overseas = EUR). Baris, total, pembayaran, invoice, termin, dan retur memakai mata uang dokumen.
- Kurs: `eur_rate` = S$ per 1 EUR, `usd_rate` = US$ per 1 EUR (`CompanySetting`, disalin ke dokumen). `Sale.sgd_rate` = S$ per 1 unit mata uang dokumen (wajib untuk dokumen non-SGD). Angka gabungan lintas dokumen (dashboard, laporan, piutang total, profit, komisi, buku kas) dikonversi ke S$: `core.money.sgd_expr()` untuk `Sum` di ORM, `to_sgd(value, currency, sgd_rate)` di Python.
- Tampilkan nominal dokumen dengan `{{ x|money:sale.currency }}`; `|money` tanpa argumen = S$. Di form, `{% doc_currency %}` + `ERPCur` (`static/js/app.js`) menentukan simbol dan konversi harga dasar lewat EUR: `core.money.fx()` / `ERPCur.fx()`.
- Mata uang bawaan baris price list / harga dasar: SGD (dulu EUR); baris baru di form ikut mata uang dokumen.


## Penawaran barang ("Quotation Desk")
- Form `templates/quotations/form.html` + `static/js/quotation.js`: panel Customer, Commercial Terms, Part Numbers, Default Rates. Mengirim penanda `desk=1`; isian surat lama (subject, intro, closing, tanda tangan, dll.) tidak ada di form dan dipertahankan dari nilai tersimpan/bawaan (`LETTER_FIELDS` di `quotations/views.py`). Penawaran project dan transaksi project memakai tata letak Desk (kepala logo, panel `qd-panel`, kolom samping `qd-side`), tetapi isian dan hitungannya tetap sistem lama (`project.js`, `ptx.js`, Up/Level/Minus, SF, nilai PO, termin).
- Harga jual = harga dasar price list → mata uang penawaran ÷ (1 − margin%) × (1 − diskon tambahan%), dibulatkan ke sen (`quotations.services.margin_price`; di JS `autoPrice`). Unit Price kosong = dihitung saat simpan (`price_lines`); barang di luar price list wajib diisi harganya. Level P/Up/Minus tidak dipakai di form ini (kolomnya masih ada untuk data lama dan penawaran project).
- `Quotation.gst_on` (Singapore · GST / Overseas · no GST) → cetakan menampilkan GST dan `tax_enabled` penjualan hasil konversi. Pemanggil service tanpa `gst_on`: bawaan `tax_default_on`, pelanggan overseas tanpa GST.
- Tombol "Save as defaults" menyimpan kurs bawaan (`quotation_save_rates`, hak `pricelist.manage`).
- **Form penjualan barang memakai tata letak dan JS yang sama** (`templates/sales/sale_form.html` + `static/js/quotation.js`, `SaleDeskHeaderForm`/`SaleDeskLineFormSet`): Customer, Commercial terms (lokasi GST → `tax_enabled`, currency, payment terms, incoterms, PO date, margin, diskon tambahan, prepared by, remarks = `notes`), Part numbers (delivery → `SaleLine.delivery_note`), Default rates, Transactions, Sales order (nomor, tanggal, gudang). Harga kosong dihitung dengan `quotations.services.price_lines`. Diskon per baris dan P1/Up/Minus tidak ada di form ini. POST tanpa `desk=1` masih memakai form lama (`_legacy_sale_form`, untuk tes/klien lama). Nama/alamat yang diketik tidak ditimpa data pelanggan saat konfirmasi.

## Tampilan dokumen cetak
- A4, Liberation Sans, kepala `documents/_m_top.html` (logo `CompanySetting.logo` · lencana `doc_badges` · judul) + `documents/_m_company.html`, garis hijau, tabel berkepala biru tua, kotak GRAND TOTAL, footer halaman "Perusahaan | nomor" + "Page x of y" (`string-set` di `documents/_doc_css.html`). Gambar kop lama (`kop-header.jpg`) tidak dipakai lagi di dokumen ini.
- `core.letterhead.letterhead()` menambahkan `doc_logo`, `doc_badges`, `doc_co` ke konteks dokumen.
