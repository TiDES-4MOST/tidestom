"""
Report released classifications to TNS, outside a release.

    python manage.py tns_report --dry-run   # build and log reports, send nothing
    python manage.py tns_report             # follow TNS_MODE (off / dry_run / live)

Releases (release_now.sh, the Release Queue button) already do this; use this
to inspect what would be sent, or to retry after a TNS problem.
"""
from django.core.management.base import BaseCommand, CommandError

from custom_code.tns import TnsConfigError, format_summary, run_tns_reporting


class Command(BaseCommand):
    help = 'Report released classifications to TNS (see custom_code/tns.py)'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Never send, whatever TNS_MODE says (reports are still logged)')

    def handle(self, *args, **options):
        try:
            summary = run_tns_reporting(force_dry_run=options['dry_run'])
        except TnsConfigError as e:
            raise CommandError(str(e))
        for line in format_summary(summary):
            self.stdout.write(line)
        if summary.get('errors'):
            raise CommandError('TNS reporting finished with errors (see above)')
