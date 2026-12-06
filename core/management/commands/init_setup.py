"""Inisialisasi data master wajib (aman dijalankan berulang).

Membuat peran, cabang & gudang (satu cabang, satu gudang), pengaturan default,
dan (opsional) akun Owner pertama.

    python manage.py init_setup --owner-username owner --owner-password "RahasiaKuat123"
atau lewat variabel lingkungan INIT_OWNER_USERNAME / INIT_OWNER_PASSWORD.
"""
import os

from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import User
from core.models import Branch, CompanySetting, Warehouse
from core.permissions import OWNER, ROLE_CHOICES
from inventory.models import Product

# (kode cabang, nama cabang, kode gudang, nama gudang) — Gissmatic: satu cabang, satu gudang
BRANCHES = [
    ("SG", "Singapore", "MAIN", "Main Warehouse"),
]


class Command(BaseCommand):
    help = "Membuat data master wajib (peran, cabang, gudang, pengaturan) dan akun Owner pertama."

    def add_arguments(self, parser):
        parser.add_argument("--owner-username", default=os.environ.get("INIT_OWNER_USERNAME"))
        parser.add_argument("--owner-password", default=os.environ.get("INIT_OWNER_PASSWORD"))
        parser.add_argument("--owner-name", default=os.environ.get("INIT_OWNER_NAME", "Owner"))

    @transaction.atomic
    def handle(self, *args, **opts):
        for code, _ in ROLE_CHOICES:
            Group.objects.get_or_create(name=code)
        for bcode, bname, wcode, wname in BRANCHES:
            b, _ = Branch.objects.get_or_create(code=bcode, defaults={"name": bname})
            Warehouse.objects.get_or_create(code=wcode, defaults={"name": wname, "branch": b})
        CompanySetting.get()
        # Lengkapi baris stok per gudang yang belum ada (sekali query, cepat walau ribuan barang)
        from inventory.models import StockLevel
        existing = set(StockLevel.objects.values_list("product_id", "warehouse_id"))
        wh_ids = list(Warehouse.objects.values_list("id", flat=True))
        missing = [StockLevel(product_id=pid, warehouse_id=wid)
                   for pid in Product.objects.values_list("id", flat=True) for wid in wh_ids
                   if (pid, wid) not in existing]
        StockLevel.objects.bulk_create(missing, batch_size=1000, ignore_conflicts=True)
        self.stdout.write(self.style.SUCCESS("Peran, cabang, gudang, dan pengaturan siap."))

        u, pw = opts["owner_username"], opts["owner_password"]
        if u:
            if User.objects.filter(groups__name=OWNER, is_active=True).exists():
                self.stdout.write("Akun Owner sudah ada; akun awal tidak dibuat.")
            elif User.objects.filter(username=u).exists():
                self.stdout.write(f"Akun {u} sudah ada; tidak diubah.")
            else:
                if not pw or len(pw) < 10:
                    raise CommandError("Kata sandi Owner minimal 10 karakter.")
                owner = User.objects.create_user(username=u, password=pw, full_name=opts["owner_name"],
                                                 branch=Branch.only())
                owner.groups.add(Group.objects.get(name=OWNER))
                self.stdout.write(self.style.SUCCESS(f"Akun Owner '{u}' dibuat. Segera ganti kata sandinya setelah masuk."))
