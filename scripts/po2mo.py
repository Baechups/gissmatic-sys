"""Kompilasi locale/*/LC_MESSAGES/django.po → django.mo tanpa gettext terpasang (v1.10.112).

    python scripts/po2mo.py            # tulis ulang semua .mo
    python scripts/po2mo.py --check    # keluar 1 bila ada .mo yang tertinggal dari .po-nya

Mendukung msgid/msgstr biasa (boleh bersambung beberapa baris) dan msgctxt; tanpa bentuk jamak.
"""
import ast
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "locale"


def parse(text):
    entries, cur, field = {}, {}, None

    def flush():
        if "msgid" in cur and cur.get("msgstr"):
            key = cur["msgid"] if "msgctxt" not in cur else cur["msgctxt"] + "\x04" + cur["msgid"]
            entries[key] = cur["msgstr"]
        elif cur.get("msgid") == "" and "msgstr" in cur:
            entries[""] = cur["msgstr"]

    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            if not line:
                flush()
                cur, field = {}, None
            continue
        if line.startswith('"'):
            cur[field] += ast.literal_eval(line)
            continue
        field, _, rest = line.partition(" ")
        if field == "msgid" and "msgid" in cur:      # entri baru tanpa baris kosong pemisah
            flush()
            cur = {}
        cur[field] = ast.literal_eval(rest)
    flush()
    return entries


def build(entries):
    keys = sorted(entries)
    ids = b"".join(k.encode("utf-8") + b"\0" for k in keys)
    strs = b"".join(entries[k].encode("utf-8") + b"\0" for k in keys)
    n = len(keys)
    koff, voff = 7 * 4, 7 * 4 + n * 8
    start = voff + n * 8
    ktab, vtab, pos, vpos = [], [], start, start + len(ids)
    for k in keys:
        size = len(k.encode("utf-8"))
        ktab += [size, pos]
        pos += size + 1
        size = len(entries[k].encode("utf-8"))
        vtab += [size, vpos]
        vpos += size + 1
    return struct.pack("Iiiiiii", 0x950412DE, 0, n, koff, voff, 0, 0) + struct.pack(f"{2 * n}i", *ktab) \
        + struct.pack(f"{2 * n}i", *vtab) + ids + strs


def main(check=False):
    stale = []
    for po in sorted(ROOT.glob("*/LC_MESSAGES/*.po")):
        data = build(parse(po.read_text(encoding="utf-8")))
        mo = po.with_suffix(".mo")
        if check:
            if not mo.exists() or mo.read_bytes() != data:
                stale.append(str(mo))
        else:
            mo.write_bytes(data)
            print("ditulis", mo)
    if stale:
        print("tertinggal:", *stale)
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main("--check" in sys.argv))
