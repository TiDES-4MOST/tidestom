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


@register.filter
def human_redshift(classification):
	"""
	Format a human classification's redshift with its source.

	  only SN z               -> '0.0510 (SN)'
	  only host z             -> '0.0500 (host)'
	  SN z == host z (4 d.p.) -> '0.0500 (SN=host)'
	  SN z != host z          -> '0.0510 (SN), 0.0500 (host)'
	  neither                 -> 'None'

	Accepts a model instance or a dict with 'sn_z' / 'host_z'.
	"""
	if classification is None:
		return 'None'
	get = classification.get if isinstance(classification, dict) else (
		lambda k: getattr(classification, k, None))
	sn_z, host_z = get('sn_z'), get('host_z')
	fmt = lambda z: f"{float(z):.4f}"
	if sn_z is None and host_z is None:
		return 'None'
	if host_z is None:
		return f"{fmt(sn_z)} (SN)"
	if sn_z is None:
		return f"{fmt(host_z)} (host)"
	if fmt(sn_z) == fmt(host_z):
		return f"{fmt(host_z)} (SN=host)"
	return f"{fmt(sn_z)} (SN), {fmt(host_z)} (host)"
