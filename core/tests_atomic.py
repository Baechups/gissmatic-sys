"""Penjaga transaksi (v1.10.102): fungsi yang mengunci baris (select_for_update) wajib berjalan di dalam
transaction.atomic. Tanpa itu produksi error 500 (TransactionManagementError), sedangkan TestCase biasa tidak
menangkapnya karena setiap tes sudah dibungkus transaksi — itu sebabnya "Ubah surat jalan" rusak sejak v1.10.61
tanpa ada tes yang gagal."""
import ast
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

# Pembantu yang hanya dipanggil dari fungsi ber-atomic (bukan pintu masuk). Menambah nama di sini = sudah
# memastikan semua pemanggilnya ber-atomic.
HELPERS = {
    "core/models.py:lock", "delivery/services.py:check_available", "inventory/booking.py:consume",
    "inventory/services.py:_lock_level", "purchasing/services.py:refresh_received",
    "quotations/services.py:_next_seq", "quotations/services.py:_manual_number",
}
SKIP = {"migrations", "node_modules", "graphify-out", "staticfiles", "media", ".claude", ".git"}


def unlocked():
    base = Path(settings.BASE_DIR)
    found = set()
    for p in base.rglob("*.py"):
        rel = p.relative_to(base)
        if SKIP & set(rel.parts) or rel.name.startswith("tests"):
            continue
        src = p.read_text(encoding="utf-8")
        if "select_for_update" not in src:
            continue
        for fn in ast.walk(ast.parse(src)):
            if not isinstance(fn, ast.FunctionDef):
                continue
            body = ast.get_source_segment(src, fn) or ""
            if "select_for_update" not in body:
                continue
            deco = " ".join(ast.unparse(d) for d in fn.decorator_list)
            if "atomic" not in deco and "transaction.atomic" not in body:
                found.add(f"{rel.as_posix()}:{fn.name}")
    return found


class AtomicGuardTests(SimpleTestCase):
    def test_row_locks_run_inside_a_transaction(self):
        self.assertEqual(unlocked() - HELPERS, set(),
                         "select_for_update tanpa @transaction.atomic → error 500 di produksi")

    def test_update_delivery_is_atomic(self):
        from delivery import services
        self.assertTrue(hasattr(services.update_delivery, "__wrapped__"))
