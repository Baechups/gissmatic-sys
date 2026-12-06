"""v1.10.88: paket keamanan — export tanpa rumus dari data, error 500 dicatat + lonceng Owner."""
import io

from django.test import Client, TestCase, override_settings
from django.urls import path, reverse
from openpyxl import load_workbook

from config import urls as real_urls
from core.export import export_table
from core.models import AuditLog, Notification
from core.tests_base import PASSWORD, Fixtures


def boom(request):
    raise RuntimeError("rusak untuk tes")


urlpatterns = [path("tes-rusak/", boom)] + real_urls.urlpatterns
handler403, handler404 = real_urls.handler403, real_urls.handler404


class ExportFormulaTests(TestCase):
    ROWS = [["=HYPERLINK(\"http://x\")", "+62811", "-5 pcs", "@SUM(A1)", "biasa", -5]]

    def test_xlsx_text_never_becomes_formula(self):
        r = export_table("x", ["A", "B", "C", "D", "E", "F"], self.ROWS, "xlsx")
        ws = load_workbook(io.BytesIO(r.content)).active
        cells = list(ws[2])
        self.assertEqual([c.data_type for c in cells[:5]], ["s"] * 5)
        self.assertEqual(cells[0].value, "=HYPERLINK(\"http://x\")")
        self.assertEqual(cells[5].value, -5)

    def test_csv_text_gets_quote_numbers_untouched(self):
        body = export_table("x", ["A", "B", "C", "D", "E", "F"], self.ROWS, "csv").content.decode("utf-8")
        line = body.splitlines()[1]
        self.assertIn("'=HYPERLINK", line)
        self.assertIn("'+62811;'-5 pcs;'@SUM(A1);biasa;-5", line)


@override_settings(ROOT_URLCONF="core.tests_security88")
class ErrorReportTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_500_logged_and_owner_notified_once_per_hour(self):
        c = Client(raise_request_exception=False)
        c.login(username="sales", password=PASSWORD)
        r = c.get("/tes-rusak/")
        self.assertEqual(r.status_code, 500)
        self.assertContains(r, "Terjadi kesalahan di sistem", status_code=500)
        log = AuditLog.objects.get(action="sistem.error")
        self.assertEqual((log.username, log.data["halaman"]), ("sales", "/tes-rusak/"))
        self.assertIn("RuntimeError: rusak untuk tes", log.data["error"])
        n = Notification.objects.get(kind="error")
        self.assertEqual(n.user, self.users["owner"])
        self.assertIn("/tes-rusak/", n.title)
        c.get("/tes-rusak/")                                    # berulang: Audit Log bertambah, lonceng tidak
        self.assertEqual(AuditLog.objects.filter(action="sistem.error").count(), 2)
        self.assertEqual(Notification.objects.filter(kind="error").count(), 1)
        # 404 & 403 bukan error sistem
        c.get("/tidak-ada/")
        c.get(reverse("audit_list"))
        self.assertEqual(AuditLog.objects.filter(action="sistem.error").count(), 2)
