from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    full_name = models.CharField("Nama lengkap", max_length=150, blank=True)
    sales_code = models.CharField("Kode sales", max_length=5, blank=True,
                                  help_text="Akhiran nomor penawaran, mis. C → 1577/QTT/X/26/C")
    signature_title = models.CharField("Jabatan di surat", max_length=60, blank=True,
                                       help_text="Mis. Automation Division.")
    # Disimpan sebagai data URI PNG di database (tidak bisa diakses publik, ikut backup DB)
    signature_data = models.TextField("Tanda tangan", blank=True)
    # Up default milik sales (v1.10.87) — diisi sendiri di Profil saya; kosong = ikut Up perusahaan
    default_price_up = models.DecimalField("Up default saya (%)", max_digits=6, decimal_places=2, null=True, blank=True)
    branch = models.ForeignKey("core.Branch", null=True, blank=True, on_delete=models.SET_NULL, related_name="users",
                               verbose_name="Cabang", help_text="Cabang marketing; dipakai menandai penawaran/penjualan.")
    super_sales = models.BooleanField("Super sales", default=False,
                                      help_text="Boleh menghapus penjualan & invoice.")
    super_finance = models.BooleanField("Super finance", default=False,
                                        help_text="Finance yang boleh melihat semua cabang.")
    # Komisi sales (diatur Owner di Laporan → Komisi): persen dari laba kotor atau omzet (DPP) yang sudah dibayar
    commission_rate = models.DecimalField("Tarif komisi (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    commission_basis = models.CharField("Dasar komisi", max_length=10, default="profit",
                                        choices=[("profit", "Laba kotor"), ("revenue", "Omzet (DPP)")])
    # Susunan dashboard pribadi (v1.10.23, core/dashlayout.py): urutan, ukuran, kartu tersembunyi
    dashboard_layout = models.JSONField("Susunan dashboard", default=dict, blank=True)

    class Meta:
        ordering = ["username"]
        verbose_name = "Pengguna"

    def get_full_name(self):
        return self.full_name or self.username

    @property
    def display_name(self):
        return self.full_name or self.username

    def __str__(self):
        return self.display_name
