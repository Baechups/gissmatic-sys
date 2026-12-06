"""v1.10.90: chat antar pengguna — ruang Semua + per cabang, belum dibaca, tautan dokumen, hapus pesan."""
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from core import chat
from core.models import AuditLog, Branch, ChatMessage
from core.tests_base import PASSWORD, Fixtures


class ChatTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.jkt = Branch.objects.get(code="JKT")
        cls.sales_jkt = User.objects.create_user(username="salesjkt", password=PASSWORD, full_name="Sales Jkt", branch=cls.jkt)
        cls.sales_jkt.groups.add(Group.objects.get(name="sales"))

    def setUp(self):
        self.client.login(username="sales", password=PASSWORD)

    def send(self, text, room="all", client=None):
        return (client or self.client).post(reverse("chat_send"), {"room": room, "text": text})

    def test_rooms_follow_branch(self):
        keys = lambda u: [r["key"] for r in chat.rooms(u)]   # noqa: E731
        self.assertEqual(keys(self.users["sales"]), ["all", str(self.sby.pk)])
        self.assertEqual(keys(self.sales_jkt), ["all", str(self.jkt.pk)])
        self.assertEqual(keys(self.users["karyawan"]), ["all", str(self.sby.pk)])
        self.assertEqual(set(keys(self.users["owner"])), {"all", str(self.sby.pk), str(self.jkt.pk)})
        nobranch = User.objects.create_user(username="tanpa", password=PASSWORD)
        self.assertEqual(keys(nobranch), ["all"])

    def test_send_read_and_unread_badge(self):
        r = self.send("Halo semua")
        self.assertEqual(r.status_code, 200)
        j = r.json()
        self.assertIn("Halo semua", j["html"])
        self.assertEqual(j["badge"], 0)                       # pesan sendiri tidak dihitung belum dibaca
        self.assertEqual(chat.badge(self.sales_jkt), 1)
        self.send("Khusus Surabaya", room=str(self.sby.pk))
        self.assertEqual(chat.badge(self.sales_jkt), 1)        # ruang SBY tidak terlihat dari JKT
        self.assertEqual(chat.badge(self.users["owner"]), 2)
        self.client.logout()
        self.client.login(username="salesjkt", password=PASSWORD)
        self.assertContains(self.client.get(reverse("dashboard")), 'class="bell-badge">1<')
        self.assertEqual(self.client.get(reverse("chat_count")).json()["badge"], 1)
        j = self.client.get(reverse("chat_panel"), {"room": "all"}).json()
        self.assertIn("Halo semua", j["html"])
        self.assertIn("Sales Surabaya", j["html"])             # nama peran + cabang pengirim
        self.assertEqual(j["badge"], 0)                        # membuka ruang = dibaca
        self.assertEqual(self.client.get(reverse("chat_count")).json()["badge"], 0)

    def test_other_branch_room_is_closed(self):
        self.send("Rahasia SBY", room=str(self.sby.pk))
        self.client.logout()
        self.client.login(username="salesjkt", password=PASSWORD)
        self.assertEqual(self.send("masuk", room=str(self.sby.pk)).status_code, 403)
        j = self.client.get(reverse("chat_panel"), {"room": str(self.sby.pk)}).json()
        self.assertEqual(j["room"], "all")                     # diminta ruang orang lain → jatuh ke Semua
        self.assertNotIn("Rahasia SBY", j["html"])
        m = ChatMessage.objects.get(text="Rahasia SBY")
        self.assertEqual(self.client.post(reverse("chat_delete", args=[m.pk])).status_code, 403)

    def test_bad_messages_rejected(self):
        self.assertEqual(self.send("   ").status_code, 400)
        self.assertEqual(self.send("x" * 1001).status_code, 400)
        self.assertEqual(self.send("ok", room="999").status_code, 403)
        self.assertEqual(self.client.get(reverse("chat_send")).status_code, 405)
        for i in range(chat.PER_MINUTE):
            self.assertEqual(self.send(f"pesan {i}").status_code, 200)
        self.assertEqual(self.send("kebanyakan").status_code, 429)

    def test_text_is_escaped_and_document_numbers_linked(self):
        from sales.models import Sale
        s = Sale.objects.create(number="SO-209901-0001", date="2026-11-16", customer=self.customer, warehouse=self.gsby,
                                created_by=self.users["sales"], branch=self.sby)
        j = self.send("<script>alert(1)</script> lihat SO-209901-0001 dan SO-209901-9999\nbaris dua").json()
        self.assertNotIn("<script>", j["html"])
        self.assertIn("&lt;script&gt;", j["html"])
        self.assertIn(f'<a class="chat-doc" href="{reverse("sale_detail", args=[s.pk])}">SO-209901-0001</a>', j["html"])
        self.assertNotIn(">SO-209901-9999</a>", j["html"])     # nomor yang tidak ada tetap teks biasa
        self.assertIn("<br>baris dua", j["html"])

    def test_delete_own_and_moderator(self):
        self.send("salah ketik")
        m = ChatMessage.objects.get()
        self.client.logout()
        self.client.login(username="gudang", password=PASSWORD)
        self.assertEqual(self.client.post(reverse("chat_delete", args=[m.pk])).status_code, 403)   # bukan pengirim
        self.assertEqual(self.client.get(reverse("chat_delete", args=[m.pk])).status_code, 405)
        self.client.logout()
        self.client.login(username="sales", password=PASSWORD)
        j = self.client.post(reverse("chat_delete", args=[m.pk])).json()
        self.assertIn("Pesan dihapus", j["html"])
        self.assertNotIn("salah ketik", j["html"])
        m.refresh_from_db()
        self.assertEqual((m.text, m.deleted_by), ("", self.users["sales"]))
        self.assertFalse(AuditLog.objects.filter(action="chat.hapus").exists())    # hapus pesan sendiri tidak dicatat
        self.assertEqual(chat.badge(self.sales_jkt), 0)                             # pesan terhapus bukan "belum dibaca"
        self.send("pesan kedua")
        m2 = ChatMessage.objects.latest("id")
        self.client.logout()
        self.client.login(username="admin", password=PASSWORD)
        self.assertEqual(self.client.post(reverse("chat_delete", args=[m2.pk])).status_code, 200)
        log = AuditLog.objects.get(action="chat.hapus")
        self.assertEqual((log.username, log.data["pengirim"]), ("admin", "sales"))

    def test_login_required(self):
        self.client.logout()
        for name in ("chat_panel", "chat_count"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 302)
        self.assertEqual(self.send("x").status_code, 302)
        self.assertFalse(ChatMessage.objects.exists())
