import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

from custom_code.models import TargetTag, TidesSpec

logger = logging.getLogger(__name__)


REVIEW_TAGS = (
    'auto classification ok',
    'auto classification bad',
    'human classification ok',
    'human classification unsure',
)


@receiver(post_save, sender=TargetTag)
def sync_review_status_on_tag_add(sender, instance, created, **kwargs):
    """
    Keep the release-queue status (ready / needs-review) in step with the
    classification-quality tags:

      'auto classification ok'      → ready
      'human classification ok'     → ready (if a human classification exists,
                                      otherwise the release would fall back
                                      to the auto classification)
      'auto classification bad'     → needs-review, unless the human
                                      classification has already been OK'd
      'human classification unsure' → needs-review
    """
    if not created:
        return

    tag_name = instance.tag.name
    if tag_name not in REVIEW_TAGS:
        return

    try:
        from custom_code.models import HumanClassification
        from custom_code.services import get_needs_review_tag, get_ready_tag
        target = instance.tides
        needs_review_tag = get_needs_review_tag()
        ready_tag = get_ready_tag()

        def mark_ready():
            TargetTag.objects.get_or_create(tides=target, tag=ready_tag, defaults={'user': None})
            TargetTag.objects.filter(tides=target, tag=needs_review_tag).delete()

        def mark_needs_review():
            TargetTag.objects.get_or_create(tides=target, tag=needs_review_tag, defaults={'user': None})
            TargetTag.objects.filter(tides=target, tag=ready_tag).delete()

        def human_ok():
            return (
                TargetTag.objects.filter(tides=target, tag__name='human classification ok').exists()
                and HumanClassification.objects.filter(tides_id=target.pk).exists()
            )

        if tag_name == 'auto classification ok':
            mark_ready()
        elif tag_name == 'human classification ok':
            if human_ok():
                mark_ready()
            else:
                logger.info(
                    "Target %s tagged 'human classification ok' but has no human "
                    "classification; leaving it in needs-review", target.pk
                )
        elif tag_name == 'auto classification bad':
            if not human_ok():
                mark_needs_review()
        elif tag_name == 'human classification unsure':
            mark_needs_review()
    except Exception as e:
        logger.error(
            f"Failed to sync review status for target {instance.tides_id} on tag '{tag_name}': {e}"
        )


@receiver(post_save, sender=TidesSpec)
def auto_stage_new_spectrum(sender, instance, created, **kwargs):
    """
    When a new spectrum is created, automatically tag its target as 'needs-review'
    if it's not already released or in the queue.
    """
    if not created:
        return

    try:
        from custom_code.services import get_needs_review_tag, get_ready_tag

        target = instance.tides
        if not target:
            return

        # Check if already released
        if target.released:
            return

        # Check if already in queue (needs-review or ready)
        needs_review_tag = get_needs_review_tag()
        ready_tag = get_ready_tag()
        if target.target_tags.filter(tag__in=[needs_review_tag, ready_tag]).exists():
            return

        # Add needs-review tag
        TargetTag.objects.get_or_create(
            tides=target,
            tag=needs_review_tag,
            defaults={'user': None}
        )
    except Exception as e:
        # Don't let tagging errors break spectrum creation
        logger.error(f"Failed to auto-stage target for spectrum {instance.qmost_id}: {e}")
