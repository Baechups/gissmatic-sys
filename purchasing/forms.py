import datetime as dt
from decimal import Decimal

from django import forms
from django.forms import BaseFormSet, formset_factory
from django.utils import timezone

from core.forms import DateInput, StyledForm
from core.models import Warehouse


class POHeaderForm(StyledForm):
    supplier = forms.CharField(label="Supplier / jalur order", max_length=60,
                               widget=forms.TextInput(attrs={"list": "supplier-list"}))
    reference = forms.CharField(label="No. PO / referensi", max_length=100, required=False)
    title = forms.CharField(label="Judul order", max_length=200, required=False,
                            help_text="Mis. DRAFT INDENT FA - 27 OKT 2025")
    order_date = forms.DateField(label="Tanggal order", widget=DateInput(), required=False)
    notes = forms.CharField(label="Catatan", required=False, widget=forms.Textarea(attrs={"rows": 2}))


class POLineForm(StyledForm):
    type_code = forms.CharField(label="Tipe", max_length=60)
    qty = forms.DecimalField(label="Qty", max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
    booking = forms.CharField(label="Booking", max_length=255, required=False)
    notes = forms.CharField(label="Catatan", max_length=255, required=False)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["type_code"].widget.attrs.update({"class": "input js-type", "autocomplete": "off", "spellcheck": "false"})
        self.fields["qty"].widget.attrs.update({"class": "input num", "step": "1"})


class _AtLeastOne(BaseFormSet):
    def clean(self):
        if any(self.errors):
            return
        if not any(f.cleaned_data and not f.cleaned_data.get("DELETE") for f in self.forms):
            raise forms.ValidationError("Minimal satu barang harus diisi.")


POLineFormSet = formset_factory(POLineForm, formset=_AtLeastOne, extra=0, can_delete=True)


class ReceiptHeaderForm(StyledForm):
    token = forms.CharField(widget=forms.HiddenInput, required=False)
    date = forms.DateField(label="Tanggal datang", widget=DateInput())
    supplier = forms.CharField(label="Supplier", max_length=60, required=False,
                               widget=forms.TextInput(attrs={"list": "supplier-list"}))
    supplier_doc = forms.CharField(label="No. surat jalan supplier", max_length=100, required=False)
    warehouse = forms.ModelChoiceField(label="Gudang penerima", queryset=Warehouse.objects.filter(is_active=True),
                                       empty_label=None)
    notes = forms.CharField(label="Catatan", required=False, widget=forms.Textarea(attrs={"rows": 2}))
    booking_until = forms.DateField(label="Booking berlaku s/d", widget=DateInput(), required=False,
                                    help_text="Untuk semua booking customer di form ini.")

    def clean_date(self):
        d = self.cleaned_data["date"]
        if d > timezone.localdate():
            raise forms.ValidationError("Tanggal datang tidak boleh di masa depan.")
        return d


class ReceiptLineForm(StyledForm):
    po_line = forms.IntegerField(required=False, widget=forms.HiddenInput)
    type_code = forms.CharField(label="Tipe", max_length=60)
    qty = forms.DecimalField(label="Qty", max_digits=14, decimal_places=2, min_value=Decimal("0"), required=False)
    # teks booking dari order (PO) — dibawa sebagai catatan bila tidak ada booking customer
    booking = forms.CharField(max_length=255, required=False, widget=forms.HiddenInput)
    # v1.10.78: booking customer sungguhan, JSON [{"c": customer, "q": qty}] (diisi lewat tombol di form)
    book = forms.CharField(max_length=4000, required=False, widget=forms.HiddenInput(attrs={"class": "js-book"}))
    notes = forms.CharField(label="Catatan", max_length=255, required=False)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["type_code"].widget.attrs.update({"class": "input js-type", "autocomplete": "off", "spellcheck": "false"})
        self.fields["qty"].widget.attrs.update({"class": "input num", "step": "1"})

    @staticmethod
    def _bookings(raw):
        """JSON booking -> [(customer, qty)]; baris kosong diabaikan."""
        import json
        from decimal import InvalidOperation
        if not (raw or "").strip():
            return []
        try:
            rows = json.loads(raw)
            assert isinstance(rows, list)
        except (ValueError, AssertionError):
            raise forms.ValidationError("Isian booking tidak terbaca — ulangi.")
        out = []
        for r in rows:
            r = r if isinstance(r, dict) else {}
            name = " ".join(str(r.get("c") or "").split())[:200]
            q = str(r.get("q") or "").strip().replace(",", ".")
            if not name and not q:
                continue
            if not name:
                raise forms.ValidationError("Isi nama customer untuk setiap booking.")
            try:
                qty = Decimal(q)
            except InvalidOperation:
                qty = Decimal("0")
            if not qty.is_finite() or qty <= 0:
                raise forms.ValidationError(f"Qty booking {name} harus lebih dari 0.")
            out.append((name, qty))
        return out

    def clean(self):
        d = super().clean()
        if d.get("DELETE"):
            return d
        got = d.get("qty") or Decimal("0")
        if not got > 0:
            raise forms.ValidationError("Isi qty barang masuk.")
        books = self._bookings(d.get("book"))
        total = sum((q for _, q in books), Decimal("0"))
        if total > got:
            raise forms.ValidationError(f"Total booking ({total.normalize()}) melebihi qty masuk ({got.normalize()}).")
        d["book"] = books
        return d


ReceiptLineFormSet = formset_factory(ReceiptLineForm, formset=_AtLeastOne, extra=0, can_delete=True)


class ReceiptUploadForm(StyledForm):
    FULL, ARRIVAL = "full", "arrival"
    # v1.10.100: "arrival" = file pendek berisi barang datang saja (tidak membuat order, dicocokkan ke order terbuka)
    mode = forms.ChoiceField(label="Isi file", required=False, initial=FULL, widget=forms.RadioSelect,
                             choices=[(FULL, "DEL ORDER lengkap"), (ARRIVAL, "Khusus barang datang")])
    file = forms.FileField(label="File Excel (format DEL ORDER)",
                           help_text="Sheet ORDER / MJ. Sheet lain diabaikan.")
    default_sj = forms.CharField(label="No. surat jalan / packing list", max_length=100, required=False,
                                 help_text="Khusus barang datang: dipakai untuk baris yang kolom SURAT JALAN-nya kosong.")
    cutoff = forms.DateField(label="Kedatangan sampai tanggal ini = riwayat saja (stok tidak bertambah)",
                             widget=DateInput(), required=False,
                             help_text="Isi dengan tanggal stok awal/opname terakhir agar stok tidak dobel.")
    warehouse = forms.ModelChoiceField(label="Gudang penerima", queryset=Warehouse.objects.filter(is_active=True),
                                       empty_label=None, help_text="Semua barang datang di file ini masuk ke gudang ini.")

    def clean_mode(self):
        return self.cleaned_data.get("mode") or self.FULL

    def clean_file(self):
        f = self.cleaned_data["file"]
        if not f.name.lower().endswith((".xlsx", ".xlsm")):
            raise forms.ValidationError("Gunakan file Excel .xlsx (simpan ulang file .xls sebagai .xlsx).")
        if f.size > 25 * 1024 * 1024:
            raise forms.ValidationError("Maksimal 25 MB.")
        return f


DEFAULT_CUTOFF = dt.date(2026, 10, 21)  # tanggal impor stok awal (STOCK MARKETING 21 Okt 2026)
