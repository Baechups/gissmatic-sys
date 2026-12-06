from django.core.management.base import BaseCommand, CommandError

from pricing import services
from pricing.parsers import PriceListError, parse_file


class Command(BaseCommand):
    help = "Impor price list P1 dari PDF (PRICE FA / NET PRICE INOVANCE), Excel PL FA CP, atau CSV. Idempoten (upsert per SKU)."

    def add_arguments(self, parser):
        parser.add_argument("files", nargs="+")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **o):
        for f in o["files"]:
            try:
                rows = parse_file(f, f)
            except PriceListError as e:
                raise CommandError(f"{f}: {e}")
            res = services.import_rows(rows, None, dry_run=o["dry_run"])
            self.stdout.write(f"{f}: {len(rows)} baris · baru {res['created']} · diubah {res['updated']} · sama {res['unchanged']}"
                              + (" (dry-run)" if o["dry_run"] else ""))
