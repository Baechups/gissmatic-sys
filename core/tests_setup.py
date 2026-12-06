"""Data awal instalasi (init_setup): Gissmatic hanya punya satu cabang dan satu gudang."""
from django.core.management import call_command
from django.test import TestCase

from core.models import Branch, Warehouse


class InitSetupTests(TestCase):
    def test_one_branch_one_warehouse_and_rerun_is_safe(self):
        call_command("init_setup", verbosity=0)
        call_command("init_setup", verbosity=0)
        self.assertEqual(list(Branch.objects.values_list("code", flat=True)), ["SG"])
        self.assertEqual(list(Warehouse.objects.values_list("code", "branch__code")), [("MAIN", "SG")])
