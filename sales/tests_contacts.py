import io
import json
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import Workbook

from core.tests_base import PASSWORD, Fixtures

from . import customer_import as ci
from .contacts import add_contacts, split_attn, sync_from_quotation
from .models import Customer, CustomerContact, Sale


class SplitAttnTests(TestCase):
    def test_split(self):
        self.assertEqual(split_attn("Ibu Ida, Ibu Nita"), ["Ibu Ida", "Ibu Nita"])
        self.assertEqual(split_attn("Bpk. Romli ; Bpk. Fendy"), ["Bpk. Romli", "Bpk. Fendy"])
        self.assertEqual(split_attn("Bpk. Maghfur / Bpk Sonny"), ["Bpk. Maghfur", "Bpk Sonny"])
        self.assertEqual(split_attn("Bpk/ Ibu Ichiko"), ["Ibu Ichiko"])
        self.assertEqual(split_attn("Ibu Ida, ibu ida"), ["Ibu Ida"])
        self.assertEqual(split_attn(""), [])


class ContactTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_add_without_duplicates_and_primary(self):
        n = add_contacts(self.customer, [{"name": "Ibu Intan"}, {"name": "Bpk. Firman", "email": "firman@example.com"}])
        self.assertEqual(n, 2)
        # 'Bpk Firman' = 'Bpk. Firman' → tidak dobel, hanya melengkapi HP yang kosong
        self.assertEqual(add_contacts(self.customer, [{"name": "Bpk Firman", "phone": "0812", "email": "bukan"}]), 0)
        firman = self.customer.contacts.get(name="Bpk. Firman")
        self.assertEqual((firman.phone, firman.email), ("0812", "firman@example.com"))
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.contact_person, "Ibu Intan")
        self.assertEqual(self.customer.contacts.filter(is_primary=True).count(), 1)

    def test_sync_from_quotation(self):
        new = json.dumps([{"name": "Bpk. Hendra", "position": "Maintenance", "phone": "0812", "save": True},
                          {"name": "Bpk. Tamu", "save": False}])
        sync_from_quotation(self.customer, "Bpk. Hendra, Bpk. Tamu, Ibu Lia", new)
        names = set(self.customer.contacts.values_list("name", flat=True))
        self.assertEqual(names, {"Bpk. Hendra", "Ibu Lia"})   # 'Simpan' tidak dicentang → tidak disimpan
        self.assertEqual(self.customer.contacts.get(name="Bpk. Hendra").position, "Maintenance")
        sync_from_quotation(self.customer, "Ibu Lia", "not json")   # isian rusak diabaikan
        self.assertEqual(self.customer.contacts.count(), 2)

    def test_customer_form_contacts(self):
        self.client.login(username="sales", password=PASSWORD)
        data = {"name": "PT. KAYU LESTARI INDONESIA", "letter_name": "", "city": "PROBOLINGGO", "phone": "",
                "email": "", "address": "Probolinggo", "payment_terms_days": "60", "is_active": "on",
                "contacts-TOTAL_FORMS": "3", "contacts-INITIAL_FORMS": "0", "contacts-MIN_NUM_FORMS": "0",
                "contacts-MAX_NUM_FORMS": "1000",
                "contacts-0-name": "Ibu Intan", "contacts-0-position": "Purchasing", "contacts-0-phone": "0335-555105",
                "contacts-0-email": "",
                "contacts-1-name": "Bpk. Firman", "contacts-1-position": "", "contacts-1-phone": "",
                "contacts-1-email": "firman@example.com", "contacts-1-is_primary": "on",
                "contacts-2-name": "Bpk. Imron", "contacts-2-position": "", "contacts-2-phone": "", "contacts-2-email": "",
                "contacts-2-is_primary": "on"}
        r = self.client.post(reverse("customer_create"), data)
        c = Customer.objects.get(name="PT. KAYU LESTARI INDONESIA")
        self.assertRedirects(r, reverse("customer_detail", args=[c.pk]))
        self.assertEqual(c.contacts.count(), 3)
        self.assertEqual(list(c.contacts.filter(is_primary=True).values_list("name", flat=True)), ["Bpk. Firman"])
        self.assertEqual(c.contact_person, "Bpk. Firman")
        self.assertContains(self.client.get(reverse("customer_detail", args=[c.pk])), "Bpk. Imron")
        # hapus kontak utama → kontak lain jadi utama
        firman = c.contacts.get(name="Bpk. Firman")
        rows = list(c.contacts.order_by("id"))
        edit = {k: v for k, v in data.items() if not k.startswith("contacts-")}
        edit.update({"contacts-TOTAL_FORMS": "3", "contacts-INITIAL_FORMS": "3", "contacts-MIN_NUM_FORMS": "0",
                     "contacts-MAX_NUM_FORMS": "1000"})
        for i, k in enumerate(rows):
            edit.update({f"contacts-{i}-id": k.pk, f"contacts-{i}-name": k.name, f"contacts-{i}-position": k.position,
                         f"contacts-{i}-phone": k.phone, f"contacts-{i}-email": k.email})
            if k.pk == firman.pk:
                edit[f"contacts-{i}-DELETE"] = "on"
                edit[f"contacts-{i}-is_primary"] = "on"
        self.client.post(reverse("customer_edit", args=[c.pk]), edit)
        c.refresh_from_db()
        self.assertEqual(c.contacts.count(), 2)
        self.assertEqual(c.contacts.filter(is_primary=True).count(), 1)
        self.assertNotEqual(c.contact_person, "Bpk. Firman")

    def test_quotation_form_saves_new_contact(self):
        from quotations.views import _customer_info
        add_contacts(self.customer, [{"name": "Ibu Intan", "phone": "0335"}])
        info = _customer_info()[str(self.customer.pk)]
        self.assertEqual(info["contacts"][0]["name"], "Ibu Intan")
        self.client.login(username="sales", password=PASSWORD)
        data = {"number": "", "number_auto": "", "date": "2026-10-28", "customer": self.customer.pk,
                "customer_name": "", "attn": "Ibu Intan, Bpk. Hendra", "location": "", "phone": "", "email": "",
                "lamp": "-", "subject": "Quotation", "brand": "SIEMENS", "intro": "x", "price_term": "", "payment_term": "",
                "payment_note": "", "delivery_term": "", "extra_terms": "", "validity": "", "closing": "", "city": "Surabaya",
                "signer_name": "Sales", "signer_title": "", "sales_code": "", "token": "",
                "new_contacts": json.dumps([{"name": "Bpk. Hendra", "phone": "0812", "save": True}]),
                "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-type_code": "PLC-1", "lines-0-product": "", "lines-0-description": "PLC", "lines-0-qty": "1",
                "lines-0-uom": "PC", "lines-0-unit_price": "1000", "lines-0-stock_note": ""}
        r = self.client.post(reverse("quotation_create"), data)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.customer.contacts.get(name="Bpk. Hendra").phone, "0812")

    def test_import_contact_sheet_and_corrupt_file(self):
        wb = Workbook()
        ws = wb.active
        ws.title = "Pelanggan"
        ws.append(["Pelanggan", "Attn", "Kota pelanggan"])
        ws.append(["PT. KAYU LESTARI INDONESIA", "Ibu Intan", "PROBOLINGGO"])
        wk = wb.create_sheet("Kontak")
        wk.append(["Pelanggan", "Attn", "Bagian", "HP / Telp", "Email"])
        wk.append(["PT KAYU LESTARI INDONESIA", "Ibu Intan", "Purchasing", "0335", ""])
        wk.append(["PT KAYU LESTARI INDONESIA", "Bpk. Firman", "", "", "firman@example.com"])
        buf = io.BytesIO()
        wb.save(buf)
        rows = ci.read_rows(io.BytesIO(buf.getvalue()))
        self.assertEqual([x["name"] for x in rows[0]["contacts"]], ["Ibu Intan", "Bpk. Firman"])
        self.assertEqual(ci.apply(rows, self.users["admin"]), (1, 0, 2))
        c = Customer.objects.get(name="PT. KAYU LESTARI INDONESIA")
        self.assertEqual(c.contacts.get(is_primary=True).name, "Ibu Intan")
        self.assertEqual(c.contacts.get(name="Bpk. Firman").email, "firman@example.com")
        # file rusak → pesan, bukan error 500
        self.client.login(username="sales", password=PASSWORD)
        bad = buf.getvalue()[:len(buf.getvalue()) // 2] + b"\x00" * 100 + buf.getvalue()[len(buf.getvalue()) // 2 + 100:]
        r = self.client.post(reverse("customer_import"), {"file": SimpleUploadedFile("x.xlsx", bad)})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "File tidak bisa dibaca")
        self.assertEqual(CustomerContact.objects.filter(customer=c).count(), 2)


class CustomerListTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        for name in ["PT ZETA", "PT ALFA", "PT MAWAR"]:
            Customer.objects.create(name=name)
        add_contacts(cls.customer, [{"name": "Bpk. Budi"}, {"name": "Bpk. Bayu"}, {"name": "Ibu Ani"}])
        Sale.objects.create(number="S-1", date="2026-10-01", customer=cls.customer, warehouse=cls.gsby,
                            status=Sale.CONFIRMED, customer_name=cls.customer.name, total=Decimal("1000000"))

    def test_sorted_by_name(self):
        self.client.login(username="sales", password=PASSWORD)
        page = self.client.get(reverse("customer_list")).context["page"]
        self.assertTrue(page.paginator.object_list.ordered)
        self.assertEqual([c.name for c in page], ["PT ALFA", "PT MAWAR", "PT Pelanggan", "PT ZETA"])

    def test_search_by_contact_keeps_receivable(self):
        # 3 kontak tidak boleh membuat piutang terhitung 3x
        self.client.login(username="sales", password=PASSWORD)
        for q in ["Pelanggan", "Bpk", "Ani"]:
            page = self.client.get(reverse("customer_list"), {"q": q}).context["page"]
            self.assertEqual([(c.name, c.receivable) for c in page], [("PT Pelanggan", Decimal("1000000"))], q)
