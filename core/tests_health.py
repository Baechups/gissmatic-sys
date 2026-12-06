import os
import tempfile

from django.test import TestCase

from accounts.models import User
from core import health
from core.models import Notification
from core.tests_base import Fixtures

LOW = "MemTotal: 4004000 kB\nMemFree: 100000 kB\nMemAvailable: 241000 kB\nSwapTotal: 2096000 kB\nSwapFree: 0 kB\n"
OK = "MemTotal: 4004000 kB\nMemFree: 900000 kB\nMemAvailable: 2810000 kB\nSwapTotal: 2096000 kB\nSwapFree: 1974000 kB\n"


class MemoryWarningTests(Fixtures, TestCase):
    def meminfo(self, text):
        fd, path = tempfile.mkstemp()
        os.write(fd, text.encode())
        os.close(fd)
        self.addCleanup(os.remove, path)
        return path

    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def setUp(self):
        health._last_check = 0.0

    def test_read_and_low(self):
        mem = health.read(self.meminfo(LOW))
        self.assertEqual(mem, {"total": 3910, "available": 235, "swap_total": 2046, "swap_free": 0})
        self.assertTrue(health.low(mem))
        self.assertFalse(health.low(health.read(self.meminfo(OK))))
        self.assertIsNone(health.read(self.meminfo("bukan meminfo")))
        self.assertIsNone(health.read("/tidak/ada"))
        self.assertFalse(health.low(None))

    def test_warns_owner_once_per_hour(self):
        low, ok = self.meminfo(LOW), self.meminfo(OK)
        self.assertFalse(health.check(now=1000, path=ok))
        self.assertFalse(health.check(now=1010, path=low))               # belum 60 detik sejak cek terakhir
        self.assertEqual(Notification.objects.filter(kind=health.KIND).count(), 0)
        self.assertTrue(health.check(now=1100, path=low))
        n = Notification.objects.get(kind=health.KIND)
        self.assertEqual(n.user, self.users["owner"])
        self.assertIn("235 MB dari 3910 MB (6%)", n.meta)
        self.assertIn("Swap terpakai 2046 MB", n.note)
        self.assertFalse(health.check(now=1200, path=low))               # sudah ada peringatan dalam 1 jam
        self.assertEqual(Notification.objects.filter(kind=health.KIND).count(), 1)

    def test_count_endpoint_checks_and_never_fails(self):
        from unittest import mock
        self.client.force_login(self.users["sales"])
        with mock.patch.object(health, "MEMINFO", self.meminfo(LOW)):
            self.assertEqual(self.client.get("/notifikasi/jumlah/").status_code, 200)
        self.assertEqual(list(User.objects.filter(notifications__kind=health.KIND)), [self.users["owner"]])
        health._last_check = 0.0
        with mock.patch.object(health, "read", side_effect=RuntimeError("rusak")), self.assertLogs("core.health", "ERROR"):
            self.assertEqual(self.client.get("/notifikasi/jumlah/").status_code, 200)       # gagal baca ≠ halaman error
