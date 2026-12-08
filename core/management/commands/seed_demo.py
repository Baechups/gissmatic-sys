"""Memuat DATA CONTOH untuk pelatihan/uji coba.

HANYA berjalan bila ALLOW_DEMO_DATA=true, sehingga tidak bisa termuat ke
database operasional secara tidak sengaja. Semua data contoh memakai awalan DEMO.
"""
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import User
from core.models import CompanySetting, Warehouse
from inventory.models import Category, Product
from inventory.services import ensure_levels, record_opening
from sales.models import Customer

DEMO_PASSWORD = "DemoGissmatic2026"


class Command(BaseCommand):
    help = "Memuat data contoh (hanya untuk database demo; butuh ALLOW_DEMO_DATA=true)."

    @transaction.atomic
    def handle(self, *args, **opts):
        if not settings.ALLOW_DEMO_DATA:
            raise CommandError("Ditolak: ALLOW_DEMO_DATA tidak aktif. Data contoh tidak boleh masuk ke database operasional.")
        call_command("init_setup")
        co = CompanySetting.get()
        co.address = "1 Example Road, Singapore"
        co.phone = "031-0000000"
        co.email = "info@contoh.co.id"
        co.bank_info = "Bank Contoh · 000-000-0000 · a.n. Gissmatic Automatisierung Pte Ltd"
        co.payment_notes = "Payment is deemed received once the funds are credited to the company account."
        co.save()

        wh = Warehouse.objects.filter(is_active=True).order_by("code").first()

        users = [
            ("demo.owner", "DEMO Owner", ["owner"]),
            ("demo.admin", "DEMO Admin", ["admin"]),
            ("demo.sales", "DEMO Sales", ["sales"]),
            ("demo.gudang", "DEMO Staf Gudang", ["gudang"]),
        ]
        for username, name, roles in users:
            u, created = User.objects.get_or_create(username=username, defaults={"full_name": name})
            if created:
                u.set_password(DEMO_PASSWORD)
                u.save()
            u.groups.set(Group.objects.filter(name__in=roles))

        cats = {n: Category.objects.get_or_create(name=n)[0] for n in ["DEMO PLC", "DEMO Inverter", "DEMO HMI", "DEMO Kabel"]}
        items = [
            ("DEMO-S7-1200", "DEMO PLC S7-1200 CPU 1214C", "DEMO PLC", "unit", 5, 7500000, 20, 8),
            ("DEMO-M221", "DEMO PLC Modicon M221", "DEMO PLC", "unit", 3, 4200000, 10, 4),
            ("DEMO-MD200", "DEMO Inverter MD200 2.2kW", "DEMO Inverter", "unit", 4, 3800000, 12, 2),
            ("DEMO-KTP700", "DEMO HMI 7 inch", "DEMO HMI", "unit", 2, 9800000, 6, 3),
            ("DEMO-CBL-PROF", "DEMO Kabel Profibus", "DEMO Kabel", "meter", 50, 45000, 300, 120),
        ]
        for sku, name, cat, unit, mn, price, q_sby, q_jkt in items:
            p, created = Product.objects.get_or_create(sku=sku, defaults={
                "name": name, "category": cats[cat], "unit": unit,
                "min_stock": Decimal(mn), "sell_price": Decimal(price)})
            ensure_levels(p)
            if created:
                owner = User.objects.get(username="demo.gudang")
                record_opening(p, wh, q_sby + q_jkt, owner, "Stok awal demo")

        for name, phone, addr in [
            ("DEMO PT Maju Mesin", "031-1111111", "Kawasan Industri Contoh, Sidoarjo"),
            ("DEMO CV Teknik Presisi", "021-2222222", "Jl. Contoh No. 2, Bekasi"),
            ("DEMO PT Pangan Otomasi", "0343-333333", "Pasuruan"),
        ]:
            Customer.objects.get_or_create(name=name, defaults={"phone": phone, "address": addr})

        self.stdout.write(self.style.SUCCESS(
            f"Data contoh dimuat. Login: demo.owner / demo.admin / demo.sales / demo.gudang, sandi {DEMO_PASSWORD}"))
