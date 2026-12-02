from django import template
from django.shortcuts import get_object_or_404
from ..models import HumanClassification, TidesTarget
from ..forms import TidesTargetForm

register = template.Library()


@register.inclusion_tag('custom_code/partials/classification_form.html', takes_context=True)

def classification_form(context, target_id):
	"""
    Renders the human classification submission form for a given target.
    pk == tides_id because TidesTarget uses parent_link to TOM's Target.
    """

	target = get_object_or_404(TidesTarget, id=target_id)
	form = context.get('classification_bound_form')
	if form is None:
		form = TidesTargetForm(target=target, initial={
			'sn_z': getattr(target, 'auto_tidesclass_z', None),
			'host_z': getattr(target, 'auto_tidesclass_z', None),
			'phase': getattr(target, 'auto_tidesclass_phase', None),
		})
	classifications = {}
	if context['request'].user.is_authenticated:
		for item in HumanClassification.objects.filter(
			tides_id=target, user=context['request'].user, spectrum__isnull=False
		).order_by('-created', '-pk'):
			classifications.setdefault(str(item.spectrum_id), {
				'tidesclass': item.sn_type,
				'subclass': item.sn_subtype,
				'other': item.comments,
				'sn_z': item.sn_z,
				'host_z': item.host_z,
				'phase': item.phase,
			})
	return {
		'form': form,
		'target': target,
		'own_classifications': classifications,
		'request': context['request']
	}

@register.filter
def divide(value, arg):
	"""Divide value by arg, return float or None if arg=0"""
	try:
		return float(value) / float(arg)
	except (ValueError, ZeroDivisionError, TypeError):
		return None

