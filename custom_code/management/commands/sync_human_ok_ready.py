"""
One-off backfill: unreleased targets tagged 'human classification ok' (with a
human classification on record) are moved from needs-review to ready.

Needed because, before the signal fix, the 'human classification ok' tag did
not update the release-queue status.

    python manage.py sync_human_ok_ready --dry-run
    python manage.py sync_human_ok_ready
"""
from django.core.management.base import BaseCommand

from custom_code.models import HumanClassification, TargetTag, TidesTarget
from custom_code.services import get_needs_review_tag, get_ready_tag


class Command(BaseCommand):
    help = "Mark unreleased 'human classification ok' targets as ready."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, dry_run=False, **options):
        ready_tag = get_ready_tag()
        needs_review_tag = get_needs_review_tag()

        with_human = HumanClassification.objects.values_list('tides_id', flat=True)
        targets = (
            TidesTarget.objects
            .filter(released=False,
                    target_tags__tag__name='human classification ok',
                    pk__in=with_human)
            .exclude(target_tags__tag=ready_tag)
            .distinct()
        )

        count = 0
        for target in targets:
            self.stdout.write(f"{'[dry-run] ' if dry_run else ''}ready: {target.name} ({target.pk})")
            if not dry_run:
                TargetTag.objects.get_or_create(tides=target, tag=ready_tag, defaults={'user': None})
                TargetTag.objects.filter(tides=target, tag=needs_review_tag).delete()
            count += 1

        self.stdout.write(self.style.SUCCESS(
            f"{count} target(s) {'would be ' if dry_run else ''}marked ready"
        ))
