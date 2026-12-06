from decimal import Decimal

from django import forms

from core.forms import StyledForm, StyledModelForm
from core.models import Warehouse

from .models import Category, Product


class ProductForm(StyledModelForm):
    class Meta:
        model = Product
        fields = ["sku", "name", "category", "unit", "min_stock", "description", "stock_note", "track_stock", "is_active"]
        widgets = {"description": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.nonstock_dup = None        # SKU yang diketik sudah ada sebagai barang non-stok (Tambah barang)
        # Centang "Barang stok" hanya untuk barang non-stok yang sedang diubah (non-stok → stok, tidak sebaliknya)
        if self.instance.pk and not self.instance.track_stock:
            self.fields["track_stock"].help_text = ("Centang untuk menjadikan barang stok: tampil di Barang & Stok, "
                                                    "stoknya dicatat, dan dikirim dengan surat jalan.")
        else:
            del self.fields["track_stock"]
        self.fields["category"].queryset = Category.objects.order_by("name")

    def clean_sku(self):
        sku = self.cleaned_data["sku"].strip().upper()
        if not sku:
            raise forms.ValidationError("SKU wajib diisi.")
        qs = Product.objects.filter(sku__iexact=sku)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        dup = qs.first()
        if dup and not self.instance.pk and not dup.track_stock:
            self.nonstock_dup = dup
            raise forms.ValidationError("SKU ini sudah ada sebagai barang non-stok (dibuat dari penjualan/penawaran).")
        if dup:
            raise forms.ValidationError("SKU sudah dipakai barang lain.")
        return sku

    def clean_unit(self):
        return self.cleaned_data["unit"].strip().lower()


class CategoryForm(StyledModelForm):
    class Meta:
        model = Category
        fields = ["name"]

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if Category.objects.filter(name__iexact=name).exists():
            raise forms.ValidationError("Kategori dengan nama ini sudah ada.")
        return name


MOVEMENT_KINDS = {
    "opening": "Stok awal",
    "in": "Stok masuk",
    "out": "Stok keluar",
    "adjust": "Stok opname (penyesuaian)",
    "transfer": "Transfer antar-gudang",
}


class MovementForm(StyledForm):
    token = forms.CharField(widget=forms.HiddenInput)
    product = forms.ModelChoiceField(label="Barang", queryset=Product.objects.filter(is_active=True).order_by("sku"),
                                     widget=forms.Select(attrs={"data-search": "Ketik SKU atau nama barang…"}))
    warehouse = forms.ModelChoiceField(label="Gudang", queryset=Warehouse.objects.filter(is_active=True))
    to_warehouse = forms.ModelChoiceField(label="Gudang tujuan", queryset=Warehouse.objects.filter(is_active=True), required=False)
    qty = forms.DecimalField(label="Jumlah", max_digits=14, decimal_places=2, min_value=Decimal("0"))
    reference = forms.CharField(label="Referensi (No. PO / surat jalan / dokumen)", max_length=100, required=False)
    reason = forms.CharField(label="Alasan / keterangan", widget=forms.Textarea(attrs={"rows": 2}), required=False)

    def __init__(self, *args, kind="in", **kwargs):
        self.kind = kind
        super().__init__(*args, **kwargs)
        if self.fields["warehouse"].queryset.count() == 1:
            self.fields["warehouse"].initial = self.fields["warehouse"].queryset.first().pk
        if kind == "transfer":
            self.fields["warehouse"].label = "Gudang asal"
            self.fields["to_warehouse"].required = True
        else:
            del self.fields["to_warehouse"]
        if kind == "adjust":
            self.fields["qty"].label = "Jumlah hasil hitung fisik"
        if kind in ("out", "adjust", "transfer"):
            self.fields["reason"].required = True
        if kind == "in":
            self.fields["reason"].help_text = "Isi referensi atau keterangan (misalnya: pembelian dari supplier X)."
        self._style()

    def clean(self):
        d = super().clean()
        q = d.get("qty")
        if q is not None and self.kind != "adjust" and self.kind != "opening" and q <= 0:
            self.add_error("qty", "Jumlah harus lebih dari 0.")
        if self.kind == "in" and not (d.get("reason") or d.get("reference")):
            self.add_error("reason", "Isi referensi atau keterangan.")
        if self.kind == "transfer" and d.get("warehouse") and d.get("to_warehouse") and d["warehouse"] == d["to_warehouse"]:
            self.add_error("to_warehouse", "Gudang tujuan harus berbeda dari gudang asal.")
        return d
