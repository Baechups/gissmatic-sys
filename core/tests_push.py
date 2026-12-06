"""v1.10.97: aplikasi HP — service worker, pengenal aplikasi Android, langganan & pengiriman notifikasi push."""
import json
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from core import notify, push
from core.models import Branch, PushKey, PushSubscription
from core.tests_base import PASSWORD, Fixtures

FCM = "https://fcm.googleapis.com/fcm/send/abc-123"


class PushTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def sub(self, endpoint=FCM, client=None, **keys):
        body = {"endpoint": endpoint, "keys": {"p256dh": "P" * 87, "auth": "A" * 22, **keys}}
        return (client or self.client).post(reverse("push_subscribe"), json.dumps(body), content_type="application/json")

    def test_app_files_are_public_and_page_links_them(self):
        r = self.client.get("/sw.js")
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/javascript; charset=utf-8"))
        self.assertIn("showNotification", r.content.decode())
        self.assertEqual(self.client.get("/.well-known/assetlinks.json").json(), [])       # APK belum dibuat
        with override_settings(ANDROID_APP={"package": "com.gissmatic.erp", "sha256": ["AA:BB"]}):
            j = self.client.get("/.well-known/assetlinks.json").json()
        self.assertEqual((j[0]["target"]["package_name"], j[0]["target"]["sha256_cert_fingerprints"]),
                         ("com.gissmatic.erp", ["AA:BB"]))
        self.assertContains(self.client.get(reverse("login")), "manifest.webmanifest")
        self.client.login(username="sales", password=PASSWORD)
        page = self.client.get(reverse("profile"))
        self.assertContains(page, 'id="push-box"')
        self.assertContains(page, f'data-key="{PushKey.objects.get().public_key}"')
        self.assertContains(page, "js/push.js")
        self.client.get(reverse("profile"))
        self.assertEqual(PushKey.objects.count(), 1)                                          # kunci dibuat sekali saja

    def test_subscribe_only_real_push_services_and_per_phone(self):
        self.assertEqual(self.sub().status_code, 302)                                         # belum login
        self.client.login(username="sales", password=PASSWORD)
        for bad in ("http://fcm.googleapis.com/x", "https://jahat.example/x", "https://127.0.0.1/x",
                    "https://fcm.googleapis.com.jahat.example/x", "", "https://evilpush.services.mozilla.com.x/"):
            self.assertEqual(self.sub(bad).status_code, 400, bad)
        self.assertEqual(self.sub(p256dh="").status_code, 400)
        self.assertEqual(PushSubscription.objects.count(), 0)
        self.assertEqual(self.sub().status_code, 200)
        self.assertEqual(self.sub("https://updates.push.services.mozilla.com/wpush/v2/x").status_code, 200)
        self.assertEqual(self.sub().status_code, 200)                                         # HP yang sama: tidak dobel
        s = PushSubscription.objects.get(endpoint=FCM)
        self.assertEqual((s.user, PushSubscription.objects.count()), (self.users["sales"], 2))
        self.assertEqual(s.session_key, self.client.session.session_key)
        # user lain login di HP yang sama → langganan HP itu pindah ke dia
        other = self.client_class()
        other.login(username="gudang", password=PASSWORD)
        self.sub(client=other)
        self.assertEqual(PushSubscription.objects.get(endpoint=FCM).user, self.users["gudang"])
        # mematikan: hanya langganan milik sendiri
        self.client.post(reverse("push_unsubscribe"), json.dumps({"endpoint": FCM}), content_type="application/json")
        self.assertTrue(PushSubscription.objects.filter(endpoint=FCM).exists())
        other.post(reverse("push_unsubscribe"), json.dumps({"endpoint": FCM}), content_type="application/json")
        self.assertFalse(PushSubscription.objects.filter(endpoint=FCM).exists())
        self.assertEqual(self.client.post(reverse("push_subscribe"), "bukan json", content_type="application/json").status_code, 400)

    def test_phone_limit_per_user_and_logout_forgets_phone(self):
        u = self.users["sales"]
        for i in range(push.MAX_PER_USER + 3):
            push.subscribe(u, f"{FCM}-{i}", "P", "A")
        self.assertEqual(PushSubscription.objects.filter(user=u).count(), push.MAX_PER_USER)
        self.assertFalse(PushSubscription.objects.filter(endpoint=f"{FCM}-0").exists())       # yang paling lama dibuang
        self.client.login(username="sales", password=PASSWORD)
        self.sub()
        self.client.post(reverse("logout"))
        self.assertFalse(PushSubscription.objects.filter(endpoint=FCM).exists())
        self.assertEqual(PushSubscription.objects.filter(user=u).count(), push.MAX_PER_USER - 1)   # HP lain tetap

    def test_bell_notification_also_goes_to_phones(self):
        sales, gudang, owner = self.users["sales"], self.users["gudang"], self.users["owner"]
        push.subscribe(sales, FCM + "s", "P", "A")
        push.subscribe(gudang, FCM + "g", "P", "A")
        push.subscribe(owner, FCM + "o", "P", "A")
        with mock.patch("core.push.threading.Thread") as th, self.captureOnCommitCallbacks(execute=True):
            notify.send([sales, gudang], sales, "Permintaan KB-1", "/kirim-barang/1/", meta="Gudang Jakarta", note="2 barang")
        ids, payload = th.call_args.kwargs["args"]
        self.assertEqual(th.call_count, 1)
        self.assertEqual(list(PushSubscription.objects.filter(pk__in=ids).values_list("user__username", flat=True)), ["gudang"])
        self.assertEqual(payload, {"title": "Permintaan KB-1", "body": "Gudang Jakarta · 2 barang", "url": "/kirim-barang/1/",
                                   "tag": "transfer"})
        with mock.patch("core.push.threading.Thread") as th, self.captureOnCommitCallbacks(execute=True):
            notify.send([sales], sales, "Tidak ada penerima", "/")                            # pelaku sendiri: tidak dikirim
        th.assert_not_called()

    def test_delivery_drops_dead_phones_and_never_raises(self):
        from pywebpush import WebPushException
        u = self.users["sales"]
        ok, dead, err = (push.subscribe(u, FCM + x, "P", "A") for x in "123")
        gone = mock.Mock(status_code=410)

        def fake(info, data, **kw):
            self.assertEqual(json.loads(data)["title"], "Halo")
            self.assertEqual(kw["vapid_claims"], {"sub": push.SUBJECT})
            if info["endpoint"] == dead.endpoint:
                raise WebPushException("gone", response=gone)
            if info["endpoint"] == err.endpoint:
                raise OSError("jaringan putus")
            return mock.Mock(status_code=201)
        with mock.patch("pywebpush.webpush", side_effect=fake) as wp, self.assertLogs("core.push", "WARNING"):
            sent = push.deliver([ok.pk, dead.pk, err.pk], {"title": "Halo", "body": "", "url": "/", "tag": ""})
        self.assertEqual((sent, wp.call_count), (1, 3))
        self.assertEqual(set(PushSubscription.objects.values_list("pk", flat=True)), {ok.pk, err.pk})
        u.is_active = False
        u.save()
        with mock.patch("pywebpush.webpush") as wp:
            self.assertEqual(push.deliver([ok.pk], {"title": "Halo"}), 0)                     # user nonaktif: tidak dikirim
        wp.assert_not_called()

    def test_chat_message_goes_to_room_members_only(self):
        jkt = Branch.objects.get(code="JKT")
        sales, gudang, owner = self.users["sales"], self.users["gudang"], self.users["owner"]
        gudang.branch = jkt
        gudang.save()
        for u in (sales, gudang, owner):
            push.subscribe(u, FCM + u.username, "P", "A")
        self.client.login(username="sales", password=PASSWORD)

        def sent_to(room):
            with mock.patch("core.push.threading.Thread") as th, self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.client.post(reverse("chat_send"), {"room": room, "text": "Halo\nsemua"}).status_code, 200)
            ids, payload = th.call_args.kwargs["args"]
            return sorted(PushSubscription.objects.filter(pk__in=ids).values_list("user__username", flat=True)), payload
        who, payload = sent_to("all")
        self.assertEqual(who, ["gudang", "owner"])                                            # pengirim tidak ikut
        self.assertEqual((payload["title"], payload["body"], payload["url"], payload["tag"]),
                         ("Chat · Sales (Semua)", "Halo semua", "/?chat=all", "chat-all"))
        who, payload = sent_to(str(self.sby.pk))
        self.assertEqual(who, ["owner"])                                                      # gudang JKT tidak melihat ruang SBY
