from urllib.parse import quote

from django.shortcuts import redirect

from . import audit

# v1.10.95: batasi halaman HTML — tanpa plugin/objek, <base> & tujuan form hanya situs ini, tidak boleh dibingkai situs lain.
# Skrip & gaya tidak dibatasi di sini (halaman memakai skrip sebaris); PDF/unduhan tidak diberi header ini.
CSP = "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"

PUBLIC_PREFIXES = ("/masuk/", "/static/", "/media/", "/healthz", "/robots.txt", "/favicon.ico", "/sw.js",
                   "/.well-known/assetlinks.json")     # v1.10.97: service worker & pengenal aplikasi Android


class LoginRequiredMiddleware:
    """Semua halaman wajib login, kecuali halaman masuk & aset statis.
    v1.10.26: setiap respons diberi X-Robots-Tag noindex — ERP internal, jangan muncul di mesin pencari."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        audit.set_request(request)
        try:
            if not request.user.is_authenticated and not request.path.startswith(PUBLIC_PREFIXES):
                response = redirect(f"/masuk/?next={quote(request.get_full_path())}")
            else:
                response = self.get_response(request)
            response["X-Robots-Tag"] = "noindex, nofollow"
            if response.get("Content-Type", "").startswith("text/html"):
                response.setdefault("Content-Security-Policy", CSP)
            return response
        finally:
            audit.clear_request()

    def process_exception(self, request, exception):
        """Error tak terduga: catat + beri tahu Owner (v1.10.88); respons 500 tetap dibuat Django (templates/500.html)."""
        from . import errors
        errors.report(request, exception)
        return None
