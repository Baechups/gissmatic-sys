"""Impor data barang + stok awal dari CSV.

Kolom CSV (baris pertama = judul): sku, nama, kategori, satuan, stok  (kolom lain diabaikan)

    python manage.py import_stok stok.csv --gudang GSBY --dry-run   # cek dulu tanpa menyimpan
    python manage.py import_stok stok.csv --gudang GSBY            # simpan
    docker compose exec -T web python manage.py import_stok - --gudang GSBY < stok.csv

Aturan:
- Barang baru dibuat; barang yang SKU-nya sudah ada TIDAK diubah datanya.
- Stok > 0 dicatat sebagai pergerakan "Stok awal" (tercatat di riwayat & audit log).
- Bila barang sudah punya riwayat stok di gudang tsb, stok TIDAK ditimpa (dilaporkan) —
  gunakan Stok Opname untuk koreksi. Jadi menjalankan ulang impor tidak menggandakan stok.
- Semua atau tidak sama sekali: bila ada baris tidak valid, tidak ada yang disimpan.
"""
import csv
import io
import sys
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import User
from core import audit
from core.models import Warehouse
from inventory.models import Category, Product, StockMovement
from inventory.services import ensure_levels, record_opening


class _DryRun(Exception):
    pass


class Command(BaseCommand):
    help = "Impor barang & stok awal dari CSV (sku, nama, kategori, satuan, stok)."

    def add_arguments(self, parser):
        parser.add_argument("path", help="File CSV, atau - untuk membaca dari stdin")
        parser.add_argument("--gudang", default="GSBY", help="Kode gudang tujuan (default GSBY)")
        parser.add_argument("--user", help="Username pencatat (default: Owner aktif pertama)")
        parser.add_argument("--keterangan", default="Impor stok awal")
        parser.add_argument("--dry-run", action="store_true", help="Simulasi tanpa menyimpan")

    def _read(self, path):
        if path == "-":
            text = sys.stdin.buffer.read().decode("utf-8-sig")
        else:
            with open(path, encoding="utf-8-sig") as f:
                text = f.read()
        sample = text[:2000]
        delim = ";" if sample.count(";") > sample.count(",") else ","
        return list(csv.DictReader(io.StringIO(text), delimiter=delim))

    def handle(self, *args, **o):
        try:
            wh = Warehouse.objects.get(code=o["gudang"].upper())
        except Warehouse.DoesNotExist:
            raise CommandError(f"Gudang {o['gudang']} tidak ditemukan. Pilihan: "
                               + ", ".join(Warehouse.objects.values_list("code", flat=True)))
        if o["user"]:
            user = User.objects.filter(username=o["user"]).first()
            if not user:
                raise CommandError(f"User {o['user']} tidak ditemukan.")
        else:
            user = User.objects.filter(groups__name="owner", is_active=True).order_by("id").first()

        rows = self._read(o["path"])
        if not rows:
            raise CommandError("File kosong.")
        missing = {"sku", "nama", "stok"} - set(k.strip().lower() for k in rows[0].keys())
        if missing:
            raise CommandError(f"Kolom wajib tidak ada: {', '.join(sorted(missing))}")

        # Validasi seluruh baris dulu
        clean, errors, seen = [], [], set()
        for i, raw in enumerate(rows, start=2):
            r = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}
            sku = r.get("sku", "").upper()
            if not sku:
                continue
            if len(sku) > 60:
                errors.append(f"baris {i}: SKU terlalu panjang ({sku})")
            if sku in seen:
                errors.append(f"baris {i}: SKU ganda di file ({sku})")
            seen.add(sku)
            try:
                qty = Decimal(r.get("stok") or "0").quantize(Decimal("0.01"))
            except InvalidOperation:
                errors.append(f"baris {i}: stok bukan angka ({r.get('stok')})")
                continue
            if qty < 0:
                errors.append(f"baris {i}: stok minus ({sku} = {qty})")
            clean.append({"sku": sku, "nama": (r.get("nama") or sku)[:500], "kategori": r.get("kategori", "")[:100],
                          "satuan": (r.get("satuan") or "pcs").lower()[:20], "stok": qty})
        if errors:
            raise CommandError("Tidak ada yang disimpan. Perbaiki dulu:\n" + "\n".join(errors[:50]))

        stats = {"baru": 0, "sudah_ada": 0, "stok_dicatat": 0, "stok_dilewati": 0, "total_qty": Decimal("0")}
        skipped = []
        try:
            with transaction.atomic():
                cats = {}
                for r in clean:
                    cat = None
                    if r["kategori"]:
                        cat = cats.get(r["kategori"])
                        if cat is None:
                            cat, _ = Category.objects.get_or_create(name=r["kategori"])
                            cats[r["kategori"]] = cat
                    p = Product.objects.filter(sku__iexact=r["sku"]).first()
                    if p is None:
                        p = Product.objects.create(sku=r["sku"], name=r["nama"], category=cat,
                                                   unit=r["satuan"])
                        stats["baru"] += 1
                    else:
                        stats["sudah_ada"] += 1
                    ensure_levels(p)
                    if r["stok"] > 0:
                        if StockMovement.objects.filter(product=p, warehouse=wh).exists():
                            stats["stok_dilewati"] += 1
                            skipped.append(r["sku"])
                        else:
                            record_opening(p, wh, r["stok"], user, o["keterangan"])
                            stats["stok_dicatat"] += 1
                            stats["total_qty"] += r["stok"]
                audit.log(user, "stok.impor", None, object_type="inventory.import",
                          data={"gudang": wh.code, **{k: str(v) for k, v in stats.items()}},
                          reason=o["keterangan"])
                if o["dry_run"]:
                    raise _DryRun()
        except _DryRun:
            self.stdout.write(self.style.WARNING("SIMULASI (dry-run): tidak ada yang disimpan."))

        self.stdout.write(
            f"Gudang: {wh.name}\n"
            f"Baris dibaca      : {len(clean)}\n"
            f"Barang baru       : {stats['baru']}\n"
            f"Barang sudah ada  : {stats['sudah_ada']} (data tidak diubah)\n"
            f"Stok awal dicatat : {stats['stok_dicatat']} barang, total {stats['total_qty'].normalize():f}\n"
            f"Stok dilewati     : {stats['stok_dilewati']} (sudah punya riwayat stok; koreksi lewat Stok Opname)"
        )
        if skipped:
            self.stdout.write("  Contoh dilewati: " + ", ".join(skipped[:20]))
        if not o["dry_run"]:
            self.stdout.write(self.style.SUCCESS("Impor selesai."))
