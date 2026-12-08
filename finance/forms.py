from decimal import Decimal

from django import forms
from django.forms import BaseFormSet, formset_factory
from django.utils import timezone

from core.forms import DateInput, StyledForm
from core.models import Branch

from .models import Bill, CashEntry, SupplierPO


def _branch_field(**kw):
    return forms.ModelChoiceField(label="Cabang", queryset=Branch.objects.all(), empty_label=None, **kw)


class CashEntryForm(StyledForm):
    IN, OUT = "in", "out"
    direction = forms.ChoiceField(label="Jenis", choices=[(OUT, "Kas keluar"), (IN, "Kas masuk")])
    date = forms.DateField(label="Tanggal", widget=DateInput())
    amount = forms.DecimalField(label="Nominal (S$)", max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    description = forms.CharField(label="Keterangan", max_length=255)
    category = forms.ChoiceField(label="Kategori", choices=[c for c in CashEntry.CATEGORY_CHOICES if c[0] != "transfer"])
    reference = forms.CharField(label="No. bukti", max_length=100, required=False)
    file = forms.FileField(label="Lampiran bukti (PDF/JPG/PNG)", required=False)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["amount"].widget.attrs.update({"class": "input num", "step": "0.01"})

    def clean_date(self):
        d = self.cleaned_data["date"]
        if d > timezone.localdate():
            raise forms.ValidationError("Tanggal tidak boleh di masa depan.")
        return d


class TransferForm(StyledForm):
    date = forms.DateField(label="Tanggal", widget=DateInput())
    amount = forms.DecimalField(label="Nominal (S$)", max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    description = forms.CharField(label="Keterangan", max_length=255, required=False)


class POHeaderForm(StyledForm):
    """Format PO v1.10.32 : To/Attn/Phone/Fax, Franco, Delivery address, NOTE TERBARU."""
    EXCL, INCL, NONE = "excl", "incl", "none"
    branch = _branch_field()
    date = forms.DateField(label="Tanggal PO", widget=DateInput())
    number = forms.CharField(label="PO No", max_length=30, required=False,
                             help_text="Kosongkan → dibuat otomatis saat disimpan: GIS + tanggal + cabang + urutan "
                                       "per supplier hari itu (GIS30102026-SG-001, -002, …). Tidak berubah saat PO diubah.")
    subject = forms.CharField(label="Subject", max_length=120, initial="Purchase Order", required=False)
    supplier = forms.CharField(label="To (supplier)", max_length=120, widget=forms.TextInput(attrs={"list": "supplier-list"}),
                               help_text="Attn, telepon & fax terisi otomatis dari PO sebelumnya ke supplier ini.")
    supplier_attn = forms.CharField(label="Attn", max_length=120, required=False)
    supplier_phone = forms.CharField(label="Phone No", max_length=60, required=False)
    supplier_fax = forms.CharField(label="Fax No", max_length=60, required=False)
    franco = forms.CharField(label="Franco", max_length=60, required=False)
    delivery_term = forms.CharField(label="Ketersediaan", max_length=200, required=False,
                                    widget=forms.TextInput(attrs={"placeholder": "Mis. Barang Ready / Indent 4 minggu"}))
    payment_term = forms.CharField(label="Term of Payment", max_length=200, required=False,
                                   widget=forms.TextInput(attrs={"placeholder": "Mis. 1 month"}))
    price_mode = forms.ChoiceField(label="Harga", widget=forms.RadioSelect, initial=EXCL, required=False,
                                   choices=[(EXCL, "Belum termasuk GST (+GST)"), (INCL, "Sudah termasuk GST"),
                                            (NONE, "Tanpa GST")])
    tax_rate = forms.DecimalField(label="GST (%)", max_digits=5, decimal_places=2, min_value=0, max_value=100, required=False)
    delivery_to = forms.CharField(label="Delivery address", required=False, widget=forms.Textarea(attrs={"rows": 2}),
                                  help_text="Terisi alamat perusahaan (Pengaturan Perusahaan), masih bisa diedit.")
    note_box = forms.CharField(label="NOTE TERBARU (tercetak merah di PO)", required=False,
                               widget=forms.Textarea(attrs={"rows": 5, "class": "input po-note-box"}),
                               help_text="Teks tetap — otomatis terisi di setiap PO baru. Kalau diubah di sini, "
                                         "perubahan dipakai untuk PO berikutnya juga.")
    notes = forms.CharField(label="Catatan internal", required=False, widget=forms.Textarea(attrs={"rows": 2}),
                            help_text="Tidak dicetak di PO — hanya terlihat oleh Sales, Gudang, dan Finance di ERP.")

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["tax_rate"].widget.attrs.update({"class": "input num", "step": "0.01", "id": "id_tax_rate",
                                                     "style": "width:5rem"})

    def clean(self):
        d = super().clean()
        mode = d.get("price_mode") or self.EXCL
        d["subject"] = (d.get("subject") or "").strip() or "Purchase Order"
        d["tax_enabled"] = mode != self.NONE
        d["price_includes_tax"] = mode == self.INCL
        if d["tax_enabled"] and not d.get("tax_rate"):
            self.add_error("tax_rate", "Isi tarif GST, atau pilih Tanpa GST.")
        return d


class POLineForm(StyledForm):
    type_code = forms.CharField(label="Tipe", max_length=60)
    description = forms.CharField(label="Deskripsi", required=False, widget=forms.Textarea(attrs={"rows": 1}))
    qty = forms.DecimalField(label="Qty", max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
    uom = forms.CharField(label="Satuan", max_length=20, initial="PC")
    unit_price = forms.DecimalField(label="Harga (S$)", max_digits=18, decimal_places=2, min_value=0)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["type_code"].widget.attrs.update({"class": "input js-type", "autocomplete": "off", "spellcheck": "false"})
        self.fields["qty"].widget.attrs.update({"class": "input num js-qty", "step": "1"})
        self.fields["unit_price"].widget.attrs.update({"class": "input num js-price", "step": "0.01"})
        self.fields["uom"].widget.attrs.update({"class": "input", "style": "width:5rem"})


class _AtLeastOne(BaseFormSet):
    def clean(self):
        if any(self.errors):
            return
        if not any(f.cleaned_data and not f.cleaned_data.get("DELETE") for f in self.forms):
            raise forms.ValidationError("Minimal satu barang harus diisi.")


POLineFormSet = formset_factory(POLineForm, formset=_AtLeastOne, extra=0, can_delete=True)


class BillForm(StyledForm):
    kind = forms.ChoiceField(label="Jenis tagihan", choices=Bill.KIND_CHOICES)
    branch = _branch_field()
    vendor = forms.CharField(label="Dari (supplier / penagih)", max_length=120,
                             widget=forms.TextInput(attrs={"list": "vendor-list"}))
    category = forms.ChoiceField(label="Kategori (tagihan rutin)", choices=[("", "—")] + Bill.ROUTINE_CATEGORIES,
                                 required=False)
    number = forms.CharField(label="No. tagihan / periode", max_length=100, required=False)
    date = forms.DateField(label="Tanggal tagihan", widget=DateInput())
    due_date = forms.DateField(label="Jatuh tempo", widget=DateInput())
    amount = forms.DecimalField(label="Nominal (S$)", max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    po = forms.ModelChoiceField(label="PO supplier", help_text="Tagihan dari PO dicatat di cabang PO tersebut.",
                                queryset=SupplierPO.objects.filter(status=SupplierPO.OPEN, approval_status=SupplierPO.APPROVED),
                                required=False, empty_label="— tanpa PO —")
    notes = forms.CharField(label="Catatan", required=False, widget=forms.Textarea(attrs={"rows": 2}))
    file = forms.FileField(label="File tagihan (PDF/JPG/PNG)", required=False)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["amount"].widget.attrs.update({"class": "input num", "step": "0.01"})

    def clean(self):
        d = super().clean()
        if d.get("date") and d.get("due_date") and d["due_date"] < d["date"]:
            self.add_error("due_date", "Jatuh tempo tidak boleh sebelum tanggal tagihan.")
        if d.get("kind") != Bill.SUPPLIER:
            d["po"] = None
        return d


class BillPayForm(StyledForm):
    date = forms.DateField(label="Tanggal bayar", widget=DateInput())
    amount = forms.DecimalField(label="Nominal (S$)", max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    book = forms.ChoiceField(label="Dibayar dari", choices=CashEntry.BOOK_CHOICES)
    notes = forms.CharField(label="Catatan", max_length=255, required=False)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["amount"].widget.attrs.update({"class": "input num", "step": "0.01"})

    def clean_date(self):
        d = self.cleaned_data["date"]
        if d > timezone.localdate():
            raise forms.ValidationError("Tanggal bayar tidak boleh di masa depan.")
        return d
