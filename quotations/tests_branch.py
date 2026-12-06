"""Penawaran & penawaran project per cabang: Sales JKT tidak bisa melihat SBY dan sebaliknya; Owner/Admin semua."""
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from core.models import Branch
from core.tests_base import PASSWORD, Fixtures

from . import services
from . import tests_project as tp
from .models import Quotation, QuotationAttachment


class QuotationBranchTests(Fixtures, TestCase):
    header = tp.ProjectQuotationTests.header
    lines = tp.ProjectQuotationTests.lines
    make = tp.ProjectQuotationTests.make

    @classmethod
    def setUpTestData(cls):
        tp.ProjectQuotationTests.setUpTestData.__func__(cls)
        cls.jkt = Branch.objects.get(code="JKT")
        cls.sales_jkt = User.objects.create_user(username="salesjkt", password=PASSWORD, branch=cls.jkt, sales_code="J")
        cls.sales_jkt.groups.add(Group.objects.get(name="sales"))

    def item(self, user, code):
        h = {"date": self.header()["date"], "customer": self.customer, "customer_name": "PT X", "subject": "Quotation",
             "brand": "SIEMENS", "intro": "x", "city": "Surabaya", "signer_name": "X"}
        return services.save_quotation(user, h, [{"product": None, "type_code": "X1", "qty": 1, "unit_price": 100}],
                                       sales_code=code)[0]

    def get(self, user, name, args=None, **params):
        self.client.force_login(user)
        return self.client.get(reverse(name, args=args), params)

    def test_branch_lock(self):
        q_sby, q_jkt = self.item(self.users["sales"], "P"), self.item(self.sales_jkt, "J")
        p_sby, p_jkt = self.make(), self.make(user=self.sales_jkt)
        self.assertEqual((q_sby.branch, q_jkt.branch), (self.sby, self.jkt))
        att = QuotationAttachment.objects.create(quotation=p_sby, name="a.pdf", data=b"x", size=1)

        # daftar: hanya cabang sendiri, ?branch= cabang lain diabaikan; pembuat dari cabang lain tidak muncul
        r = self.get(self.sales_jkt, "quotation_list", branch=self.sby.pk)
        self.assertEqual([q.pk for q in r.context["page"]], [q_jkt.pk])
        self.assertNotIn(self.users["sales"].pk, [m.pk for m in r.context["makers"]])
        r = self.get(self.sales_jkt, "project_list")
        self.assertEqual([q.pk for q in r.context["page"]], [p_jkt.pk])

        # buka/ubah/PDF/Excel/lampiran cabang lain → 403
        for name, pk in [("quotation_detail", q_sby.pk), ("quotation_form", q_sby.pk), ("quotation_pdf", q_sby.pk),
                         ("project_detail", p_sby.pk), ("project_form", p_sby.pk), ("project_pdf", p_sby.pk),
                         ("project_xlsx", p_sby.pk)]:
            self.assertEqual(self.get(self.sales_jkt, name, [pk]).status_code, 403, name)
        self.assertEqual(self.get(self.sales_jkt, "project_attach_download", [p_sby.pk, att.pk]).status_code, 403)
        self.assertEqual(self.get(self.sales_jkt, "quotation_detail", [q_jkt.pk]).status_code, 200)

        # aksi cabang lain → 403, tidak ada yang berubah
        self.client.force_login(self.sales_jkt)
        for name, pk, data in [("quotation_status", q_sby.pk, {"status": "sent"}), ("quotation_revise", q_sby.pk, {}),
                               ("quotation_convert", q_sby.pk, {"warehouse": self.gjkt.pk}),
                               ("project_status", p_sby.pk, {"status": "sent"}), ("project_revise", p_sby.pk, {}),
                               ("project_attach_upload", p_sby.pk,
                                {"files": SimpleUploadedFile("b.pdf", b"%PDF", content_type="application/pdf")}),
                               ("project_attach_delete", (p_sby.pk, att.pk), {})]:
            args = pk if isinstance(pk, tuple) else [pk]
            self.assertEqual(self.client.post(reverse(name, args=args), data).status_code, 403, name)
        self.client.post(reverse("quotation_bulk_delete"), {"ids": [q_sby.pk, q_jkt.pk], "next": "/penawaran/"})
        self.assertTrue(Quotation.objects.filter(pk=q_sby.pk).exists())
        self.assertFalse(Quotation.objects.filter(pk=q_jkt.pk).exists())   # miliknya sendiri boleh dihapus
        self.assertTrue(QuotationAttachment.objects.filter(pk=att.pk).exists())
        self.assertEqual(QuotationAttachment.objects.filter(quotation=p_sby).count(), 1)
        q_sby.refresh_from_db()
        self.assertIsNone(q_sby.sale_id)   # tidak jadi penjualan

        # Owner melihat semua & bisa membuka
        r = self.get(self.users["owner"], "quotation_list")
        self.assertEqual({q.pk for q in r.context["page"]}, {q_sby.pk})
        r = self.get(self.users["owner"], "project_list")
        self.assertEqual({q.pk for q in r.context["page"]}, {p_sby.pk, p_jkt.pk})
        self.assertEqual(self.get(self.users["owner"], "project_detail", [p_jkt.pk]).status_code, 200)
