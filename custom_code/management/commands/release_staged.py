"""
Management command to release staged targets to public.

Usage:
    python manage.py release_staged            # release now
    python manage.py release_staged --dry-run  # list what would be released

From the host (outside Docker), use ./release_now.sh, which wraps this.

This command:
1. Updates the staging area with any new observations
2. Releases every unreleased target tagged 'ready' (public classification
   snapshot + released flag)
3. Lists the targets released

The Release Queue's "Release now" button runs the same code; a lock stops
the two (or a cron job) from releasing at the same time.
"""

from django.core.management.base import BaseCommand, CommandError

from custom_code.services import ReleaseInProgress, run_release


class Command(BaseCommand):
    help = 'Update staging area and release ready targets to public'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Show what would be released without actually releasing',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']

        try:
            result = run_release(dry_run=dry_run)
        except ReleaseInProgress as e:
            raise CommandError(f'{e}; try again shortly')

        self.stdout.write(f"Added {result['newly_staged']} new targets to the staging area")

        targets = result['targets']
        verb = 'Would release' if dry_run else 'Released'
        for t in targets:
            self.stdout.write(f'  {t.name} ({t.pk})')
        style = self.style.WARNING if dry_run else self.style.SUCCESS
        self.stdout.write(style(f"{'DRY RUN: ' if dry_run else ''}{verb} {len(targets)} targets"))

        from custom_code.tns import format_summary
        if dry_run:
            self.stdout.write('TNS preview (already-released targets only; no reports sent or logged):')
        for line in format_summary(result.get('tns')):
            self.stdout.write(line)
