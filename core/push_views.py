"""Aplikasi HP & notifikasi push (v1.10.97): service worker, pengenal aplikasi Android, simpan/hapus langganan HP."""
import json

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.template.loader import render_to_string
from django.views.decorators.http import require_GET, require_POST

from . import push


@require_GET
def service_worker(request):
    """Harus dilayani dari akar situs supaya berlaku untuk semua halaman. Tanpa cache halaman: data ERP selalu dari server."""
    r = HttpResponse(render_to_string("core/sw.js"), content_type="application/javascript; charset=utf-8")
    r["Cache-Control"] = "no-cache"
    return r


@require_GET
def assetlinks(request):
    """Digital Asset Links: membuktikan aplikasi Android (paket + sidik jari kunci tanda tangan) milik situs ini,
    sehingga aplikasi tampil layar penuh tanpa bilah alamat. Isinya bukan rahasia."""
    app = settings.ANDROID_APP
    data = [{"relation": ["delegate_permission/common.handle_all_urls"],
             "target": {"namespace": "android_app", "package_name": app["package"],
                        "sha256_cert_fingerprints": app["sha256"]}}] if app["sha256"] else []
    return JsonResponse(data, safe=False)


def _body(request):
    try:
        d = json.loads(request.body.decode("utf-8") or "{}")
        return d if isinstance(d, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


@require_POST
def push_subscribe(request):
    d = _body(request)
    keys = d.get("keys") if isinstance(d.get("keys"), dict) else {}
    sub = push.subscribe(request.user, str(d.get("endpoint") or ""), str(keys.get("p256dh") or ""), str(keys.get("auth") or ""),
                         session_key=request.session.session_key or "", user_agent=request.META.get("HTTP_USER_AGENT", ""))
    if sub is None:
        return JsonResponse({"error": "Langganan notifikasi tidak dikenali."}, status=400)
    return JsonResponse({"ok": True})


@require_POST
def push_unsubscribe(request):
    push.unsubscribe(request.user, str(_body(request).get("endpoint") or ""))
    return JsonResponse({"ok": True})
