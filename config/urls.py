from django.conf import settings
from django.contrib.auth import views as auth_views
from django.urls import path
from django.views.static import serve

from accounts import views as acc
from core import chat_views, push_views
from core import views as core
from inventory import issue_views as bk
from inventory import views as inv
from invoicing import views as invc
from delivery import views as dlv
from finance import views as fin
from pricing import views as prc
from purchasing import views as pur
from quotations import project_views as proj
from quotations import views as quo
from returns import views as ret
from rma import views as rma
from sales import ar_views as ar
from sales import profit_views as prof
from sales import project_views as ptx
from sales import reports
from sales import views as sales

handler403 = "core.views.permission_denied"
handler404 = "core.views.not_found"

urlpatterns = [
    path("healthz", core.healthz),
    path("robots.txt", core.robots_txt),
    path("favicon.ico", core.favicon),
    path("sw.js", push_views.service_worker),
    path(".well-known/assetlinks.json", push_views.assetlinks),
    path("push/langganan/", push_views.push_subscribe, name="push_subscribe"),
    path("push/berhenti/", push_views.push_unsubscribe, name="push_unsubscribe"),
    path("masuk/", acc.LoginView.as_view(), name="login"),
    path("keluar/", auth_views.LogoutView.as_view(), name="logout"),
    path("akun/kata-sandi/", acc.password_change, name="password_change"),
    path("akun/profil/", acc.profile, name="profile"),
    path("", core.dashboard, name="dashboard"),
    path("dashboard/susunan/", core.dashboard_layout, name="dashboard_layout"),
    path("panduan/", core.guide, name="guide"),


    # Stok
    path("barang/", inv.product_list, name="product_list"),
    path("barang/baru/", inv.product_form, name="product_create"),
    path("barang/<int:pk>/", inv.product_detail, name="product_detail"),
    path("barang/<int:pk>/ubah/", inv.product_form, name="product_edit"),
    path("barang/<int:pk>/catatan/", inv.product_note, name="product_note"),
    path("barang/<int:pk>/hapus/", inv.product_delete, name="product_delete"),
    path("barang/hapus/", inv.product_bulk_delete, name="product_bulk_delete"),
    path("barang/kategori/", inv.category_list, name="category_list"),
    path("barang/deskripsi/", inv.product_desc_upload, name="product_desc_upload"),
    path("barang/impor-stok/", inv.stock_import, name="stock_import"),
    path("barang/update-stok/format.xlsx", inv.stock_update_template, name="stock_update_template"),
    path("barang/deskripsi/format.xlsx", inv.product_desc_template, name="product_desc_template"),
    path("stok/rendah/", inv.low_stock, name="low_stock"),
    path("stok/pergerakan/", inv.movement_list, name="movement_list"),
    path("barang-keluar/", bk.issue_list, name="issue_list"),
    path("barang-keluar/baru/", bk.issue_form, name="issue_create"),
    path("barang-keluar/cari-barang/", bk.issue_lookup, name="issue_lookup"),
    path("barang-keluar/<int:pk>/", bk.issue_detail, name="issue_detail"),
    path("barang-keluar/<int:pk>/batal/", bk.issue_void, name="issue_void"),
    path("stok/catat/<str:kind>/", inv.movement_new, name="movement_new"),
    path("stok/update/", inv.stock_update, name="stock_update"),
    path("barang/<int:pk>/booking/", inv.product_booking, name="product_booking"),
    path("barang/<int:pk>/lokasi/", inv.product_locations, name="product_locations"),
    path("stok/booking/<int:pk>/lepas/", inv.booking_release, name="booking_release"),

    # Penjualan
    path("pelanggan/", sales.customer_list, name="customer_list"),
    path("pelanggan/baru/", sales.customer_form, name="customer_create"),
    path("pelanggan/impor/", sales.customer_import, name="customer_import"),
    path("pelanggan/<int:pk>/", sales.customer_detail, name="customer_detail"),
    path("pelanggan/<int:pk>/ubah/", sales.customer_form, name="customer_edit"),
    path("pelanggan/<int:pk>/hapus/", sales.customer_delete, name="customer_delete"),
    path("pelanggan/<int:pk>/piutang/", ar.customer_statement, name="customer_statement"),
    path("piutang/", ar.receivable_list, name="receivable_list"),
    path("pengingat/", ar.reminder_page, name="reminders"),
    path("notifikasi/panel/", core.notif_panel, name="notif_panel"),
    path("notifikasi/jumlah/", core.notif_count, name="notif_count"),
    path("notifikasi/baca-semua/", core.notif_read_all, name="notif_read_all"),
    path("notifikasi/<int:pk>/", core.notif_open, name="notif_open"),
    path("chat/", chat_views.chat_panel, name="chat_panel"),
    path("chat/jumlah/", chat_views.chat_count, name="chat_count"),
    path("chat/kirim/", chat_views.chat_send, name="chat_send"),
    path("chat/<int:pk>/hapus/", chat_views.chat_delete, name="chat_delete"),
    path("penjualan/", sales.sale_list, name="sale_list"),
    path("penjualan/baru/", sales.sale_form, name="sale_create"),
    path("penjualan/export/", sales.sale_export, name="sale_export"),
    path("penjualan/<int:pk>/", sales.sale_detail, name="sale_detail"),
    path("penjualan/cari-barang/", sales.product_search, name="product_search"),
    path("penjualan/<int:pk>/ubah/", sales.sale_form, name="sale_form"),
    path("penjualan/<int:pk>/nomor/", sales.sale_renumber, name="sale_renumber"),
    path("penjualan/<int:pk>/po-info/", sales.sale_po_info, name="sale_po_info"),
    path("penjualan/<int:pk>/jasa/", sales.sale_service, name="sale_service"),
    path("penjualan/<int:pk>/berita-acara/", sales.sale_berita_acara, name="sale_berita_acara"),
    path("penjualan/<int:pk>/konfirmasi/", sales.sale_confirm, name="sale_confirm"),
    path("penjualan/<int:pk>/batal/", sales.sale_cancel, name="sale_cancel"),
    path("penjualan/<int:pk>/hapus/", sales.sale_delete, name="sale_delete"),
    path("penjualan/hapus/", sales.sale_bulk_delete, name="sale_bulk_delete"),
    path("penjualan/<int:pk>/salin/", sales.sale_copy, name="sale_copy"),
    path("penjualan/<int:pk>/po/unggah/", sales.sale_po_upload, name="sale_po_upload"),
    path("penjualan/<int:pk>/po/", sales.sale_po_download, name="sale_po_download"),
    path("penjualan/<int:pk>/po/hapus/", sales.sale_po_remove, name="sale_po_remove"),
    path("penjualan/<int:pk>/bayar/", sales.payment_add, name="payment_add"),
    path("pembayaran/", sales.payment_list, name="payment_list"),
    path("pembayaran/<int:pk>/void/", sales.payment_void, name="payment_void"),
    path("laporan/penjualan/", reports.sales_report, name="sales_report"),
    path("laporan/laba-kotor/", prof.profit_report, name="profit_report"),
    path("laporan/komisi/", prof.commission_report, name="commission_report"),

    # Penawaran
    path("penawaran/", quo.quotation_list, name="quotation_list"),
    path("penawaran/baru/", quo.quotation_form, name="quotation_create"),
    path("penawaran/rekap/", quo.quotation_recap, name="offer_recap"),
    path("penawaran/hapus/", quo.quotation_bulk_delete, name="quotation_bulk_delete"),
    path("penawaran/<int:pk>/booking/", quo.quotation_booking, name="quotation_booking"),
    path("penawaran/<int:pk>/booking/lepas/", quo.quotation_booking_release, name="quotation_booking_release"),
    path("penawaran/draft-otomatis/", quo.autosave_save, name="quotation_autosave"),
    path("penawaran/kurs-bawaan/", quo.save_rates, name="quotation_save_rates"),
    path("penawaran/draft-otomatis/<int:pk>/buang/", quo.autosave_discard, name="quotation_autosave_discard"),
    path("penawaran/<int:pk>/", quo.quotation_detail, name="quotation_detail"),
    path("penawaran/<int:pk>/ubah/", quo.quotation_form, name="quotation_form"),
    path("penawaran/<int:pk>/pdf/", quo.quotation_pdf, name="quotation_pdf"),
    path("penawaran/<int:pk>/excel/", quo.quotation_xlsx, name="quotation_xlsx"),
    path("penawaran/<int:pk>/status/", quo.quotation_status, name="quotation_status"),
    path("penawaran/<int:pk>/jadikan-penjualan/", quo.quotation_convert, name="quotation_convert"),
    path("penawaran/<int:pk>/revisi/", quo.quotation_revise, name="quotation_revise"),

    # Penawaran project (material + jasa)
    path("penawaran-project/", proj.project_list, name="project_list"),
    path("penawaran-project/baru/", proj.project_form, name="project_create"),
    path("penawaran-project/<int:pk>/", proj.project_detail, name="project_detail"),
    path("penawaran-project/<int:pk>/ubah/", proj.project_form, name="project_form"),
    path("penawaran-project/<int:pk>/pdf/", proj.project_pdf, name="project_pdf"),
    path("penawaran-project/<int:pk>/excel/", proj.project_xlsx, name="project_xlsx"),
    path("penawaran-project/<int:pk>/status/", proj.project_status, name="project_status"),
    path("penawaran-project/<int:pk>/revisi/", proj.project_revise, name="project_revise"),
    path("penawaran-project/<int:pk>/lampiran/", proj.project_attach_upload, name="project_attach_upload"),
    path("penawaran-project/<int:pk>/lampiran/<int:att>/", proj.project_attach_download, name="project_attach_download"),
    path("penawaran-project/<int:pk>/lampiran/<int:att>/hapus/", proj.project_attach_delete, name="project_attach_delete"),

    # Transaksi project (v1.10.19): material + jasa, termin & invoice per termin, BAST
    path("transaksi-project/", ptx.ptx_list, name="ptx_list"),
    path("transaksi-project/baru/", ptx.ptx_form, name="ptx_create"),
    path("transaksi-project/<int:pk>/", ptx.ptx_detail, name="ptx_detail"),
    path("transaksi-project/<int:pk>/ubah/", ptx.ptx_form, name="ptx_form"),
    path("transaksi-project/<int:pk>/hapus/", ptx.ptx_delete, name="ptx_delete"),
    path("transaksi-project/<int:pk>/salin/", ptx.ptx_copy, name="ptx_copy"),
    path("transaksi-project/<int:pk>/bast/", ptx.ptx_bast, name="ptx_bast"),
    path("transaksi-project/<int:pk>/bast.pdf", ptx.ptx_bast_pdf, name="ptx_bast_pdf"),
    path("transaksi-project/<int:pk>/bast.docx", ptx.ptx_bast_docx, name="ptx_bast_docx"),
    path("transaksi-project/termin/<int:pk>/", ptx.ptx_term_doc, name="ptx_term_doc"),
    path("transaksi-project/termin/<int:pk>/invoice/", ptx.ptx_term_invoice, name="ptx_term_invoice"),
    path("transaksi-project/termin/<int:pk>/ubah/", ptx.ptx_term_edit, name="ptx_term_edit"),
    path("transaksi-project/termin/<int:pk>/excel/", ptx.ptx_term_xlsx, name="ptx_term_xlsx"),
    path("transaksi-project/termin/<int:pk>/batal/", ptx.ptx_term_cancel, name="ptx_term_cancel"),

    # Surat jalan & garansi
    path("surat-jalan/", dlv.delivery_list, name="delivery_list"),
    path("surat-jalan/baru/<int:sale_pk>/", dlv.delivery_create, name="delivery_create"),
    path("surat-jalan/po-indent/<int:pk>/", dlv.indent_line_edit, name="indent_line_edit"),
    path("surat-jalan/<int:pk>/", dlv.delivery_detail, name="delivery_detail"),
    path("surat-jalan/<int:pk>/excel/", dlv.delivery_xlsx, name="delivery_xlsx"),
    path("surat-jalan/<int:pk>/pdf/", dlv.delivery_pdf, name="delivery_pdf"),
    path("surat-jalan/<int:pk>/ubah/", dlv.delivery_edit, name="delivery_edit"),
    path("surat-jalan/<int:pk>/batal/", dlv.delivery_void, name="delivery_void"),
    path("penjualan/<int:pk>/serial-number/", dlv.sale_serials, name="sale_serials"),
    path("garansi/", dlv.warranty, name="warranty"),
    path("garansi/klaim/", rma.claim_list, name="claim_list"),
    path("garansi/klaim/baru/", rma.claim_create, name="claim_create"),
    path("garansi/klaim/<int:pk>/", rma.claim_detail, name="claim_detail"),
    path("retur/", ret.return_list, name="return_list"),
    path("retur/baru/<int:sale_pk>/", ret.return_create, name="return_create"),
    path("retur/<int:pk>/", ret.return_detail, name="return_detail"),
    path("retur/<int:pk>/batal/", ret.return_cancel, name="return_cancel"),

    # Order ke principal & barang masuk
    path("order/", pur.order_list, name="order_list"),
    path("order/baru/", pur.po_form, name="po_create"),
    path("order/<int:pk>/", pur.po_detail, name="po_detail"),
    path("order/baris/<int:pk>/batal/", pur.po_line_cancel, name="po_line_cancel"),
    path("barang-masuk/", pur.receipt_list, name="receipt_list"),
    path("barang-masuk/baru/", pur.receipt_form, name="receipt_create"),
    path("barang-masuk/unggah/", pur.receipt_upload, name="receipt_upload"),
    path("barang-masuk/format.xlsx", pur.upload_template, name="upload_template"),
    path("barang-masuk/<int:pk>/", pur.receipt_detail, name="receipt_detail"),
    path("barang-masuk/<int:pk>/batal/", pur.receipt_void, name="receipt_void"),

    # Price list
    path("price-list/", prc.pricelist, name="pricelist"),
    path("price-list/unggah/", prc.pricelist_upload, name="pricelist_upload"),

    # Invoice
    path("invoice/", invc.invoice_list, name="invoice_list"),
    path("invoice/hapus/", invc.invoice_bulk_delete, name="invoice_bulk_delete"),
    path("invoice/buat/<int:sale_pk>/", invc.invoice_create, name="invoice_create"),
    path("invoice/<int:pk>/", invc.invoice_detail, name="invoice_detail"),
    path("invoice/<int:pk>/ubah/", invc.invoice_edit, name="invoice_edit"),
    path("invoice/<int:pk>/excel/", invc.invoice_xlsx, name="invoice_xlsx"),

    # Pengaturan
    path("pengaturan/perusahaan/", core.company_settings, name="company_settings"),
    path("pengaturan/pengguna/", acc.user_list, name="user_list"),
    path("pengaturan/pengguna/baru/", acc.user_create, name="user_create"),
    path("pengaturan/pengguna/<int:pk>/", acc.user_edit, name="user_edit"),
    path("pengaturan/audit/", core.audit_list, name="audit_list"),

    # Kirim barang antar cabang

    # Finance
    path("finance/pembelian/", fin.purchase_overview, name="finance_purchase"),
    path("finance/penjualan/", fin.sales_overview, name="finance_sales"),
    path("finance/stok/", fin.stock_value, name="finance_stock"),
    path("finance/kas/<str:book>/", fin.cash_book, name="cash_book"),
    path("finance/kas/<str:book>/catat/", fin.cash_add, name="cash_add"),
    path("finance/kas/<str:book>/transfer/", fin.cash_transfer, name="cash_transfer"),
    path("finance/kas/transaksi/<int:pk>/batal/", fin.cash_void, name="cash_void"),
    path("finance/kas/transaksi/<int:pk>/bukti/", fin.cash_file, name="cash_file"),
    path("finance/po/baru/", fin.po_form, name="supplier_po_create"),
    path("finance/po/<int:pk>/", fin.po_detail, name="supplier_po_detail"),
    path("finance/po/<int:pk>/ubah/", fin.po_form, name="supplier_po_edit"),
    path("finance/po/<int:pk>/pdf/", fin.po_pdf, name="supplier_po_pdf"),
    path("finance/po/<int:pk>/batal/", fin.po_cancel, name="supplier_po_cancel"),
    path("finance/po/<int:pk>/setujui/", fin.po_approve, name="supplier_po_approve"),
    path("finance/po/<int:pk>/tolak/", fin.po_reject, name="supplier_po_reject"),
    path("finance/tagihan/", fin.bill_list, name="bill_list"),
    path("finance/tagihan/baru/", fin.bill_create, name="bill_create"),
    path("finance/tagihan/<int:pk>/", fin.bill_detail, name="bill_detail"),
    path("finance/tagihan/<int:pk>/batal/", fin.bill_void, name="bill_void"),
    path("finance/tagihan/<int:pk>/file/", fin.bill_file, name="bill_file"),
    path("finance/tagihan/bayar/<int:pk>/batal/", fin.bill_payment_void, name="bill_payment_void"),
]

# Logo perusahaan. Di produksi Caddy melayani /media/ langsung; ini cadangan.
urlpatterns += [path("media/<path:path>", serve, {"document_root": settings.MEDIA_ROOT})]
