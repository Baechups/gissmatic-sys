import datetime as dt

from django.core.management.base import BaseCommand, CommandError

from core.models import CompanySetting, Warehouse
from purchasing.excel import import_workbook


class Command(BaseCommand):
    help = ("Impor Excel DEL ORDER (order + kedatangan). Kedatangan bertanggal <= --cutoff hanya dicatat sebagai "
            "riwayat (tanpa menambah stok). Idempoten: aman dijalankan ulang.")

    def add_arguments(self, parser):
        parser.add_argument("file")
        parser.add_argument("--cutoff", default="2026-10-21", help="YYYY-MM-DD (default 2026-10-21 = tanggal stok awal)")
        parser.add_argument("--mj-gudang", default="", help="Kode gudang penerima (default gudang aktif pertama)")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *a, **o):
        try:
            cutoff = dt.date.fromisoformat(o["cutoff"]) if o["cutoff"] else None
        except ValueError:
            raise CommandError("Format --cutoff harus YYYY-MM-DD")
        wh = Warehouse.objects.filter(code__iexact=o["mj_gudang"]).first() if o["mj_gudang"] else None
        st = import_workbook(o["file"], None, cutoff=cutoff, warehouse=wh, dry_run=o["dry_run"])
        if not o["dry_run"] and cutoff:
            co = CompanySetting.get()
            co.receipt_stock_cutoff = cutoff
            co.save(update_fields=["receipt_stock_cutoff"])
        self.stdout.write(f"Order baru: {st['po_new']} · baris order baru: {st['lines_new']} (sudah ada {st['lines_existing']}, "
                          f"batal {st['lines_cancelled']})")
        self.stdout.write(f"Kedatangan menambah stok: {st['stock_lines']} {st['stock_qty']} · riwayat: {st['history_lines']} · "
                          f"sudah ada: {st['receipts_existing']}")
        for w in st["warnings"]:
            self.stdout.write("  ! " + w)
        if o["dry_run"]:
            self.stdout.write("(dry-run, tidak ada yang disimpan)")
