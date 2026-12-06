"""Fixture bersama untuk pengujian."""
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import Group
from django.core.management import call_command

from accounts.models import User
from core.management.commands import init_setup
from core.models import Branch, Warehouse
from inventory.models import Product
from inventory.services import ensure_levels, record_opening
from sales.models import Customer

PASSWORD = "UjiCoba-Sandi-2026"
TEST_BRANCHES = [("SBY", "Cabang Surabaya", "GSBY", "Gudang Surabaya"), ("JKT", "Cabang Jakarta", "GJKT", "Gudang Jakarta")]


class Fixtures:
    @classmethod
    def make_world(cls):
        # Dunia uji memakai dua cabang + dua gudang (nama bebas) agar batas cabang & transfer antar-gudang teruji;
        # instalasi sungguhan hanya satu cabang, satu gudang (lihat init_setup.BRANCHES, core/tests_setup.py).
        with mock.patch.object(init_setup, "BRANCHES", TEST_BRANCHES):
            call_command("init_setup", verbosity=0)
        cls.sby = Branch.objects.get(code="SBY")
        cls.gsby = Warehouse.objects.get(code="GSBY")
        cls.gjkt = Warehouse.objects.get(code="GJKT")
        cls.users = {}
        for role in ["owner", "admin", "sales", "gudang", "karyawan"]:
            u = User.objects.create_user(username=role, password=PASSWORD, full_name=role.title(), branch=cls.sby)
            u.groups.add(Group.objects.get(name=role))
            cls.users[role] = u
        cls.product = Product.objects.create(sku="PLC-1", name="PLC Uji", unit="unit",
                                             min_stock=Decimal("2"), sell_price=Decimal("1000000"))
        cls.product2 = Product.objects.create(sku="KBL-1", name="Kabel Uji", unit="meter",
                                              min_stock=Decimal("0"), sell_price=Decimal("12500"))
        for p in (cls.product, cls.product2):
            ensure_levels(p)
        record_opening(cls.product, cls.gsby, Decimal("10"), cls.users["gudang"])
        record_opening(cls.product2, cls.gsby, Decimal("100"), cls.users["gudang"])
        cls.customer = Customer.objects.create(name="PT Pelanggan", phone="031-123456", address="Surabaya")
