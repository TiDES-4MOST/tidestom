from django import template
from django.shortcuts import get_object_or_404
import logging

from ..models import (
	HumanClassification, PipelineClassificationSuperfit, TidesClass, TidesSpec, TidesTarget,
)
from ..forms import TidesTargetForm

register = template.Library()
logger = logging.getLogger(__name__)


def _ngsf_class_name(sn_type, class_names):
	"""Map an NGSF type onto a TidesClass name ('Ia' or 'SNIa' -> 'SNIa'); '' if no match."""
	if not sn_type:
		return ''
	for candidate in (sn_type, 'SN' + sn_type):
		if candidate in class_names:
			return candidate
	return ''


def _ngsf_defaults(target, spectra):
	"""
	Pre-fill values for the classification form, per spectrum, from the
	pipeline's NGSF fit (best by probability). A spectrum without its own NGSF
	fit uses the target's best NGSF fit; with no NGSF at all, the redshift
	falls back to the overall auto classification. NGSF has no phase, so the
	phase always comes from the overall auto classification.

	Host redshift is deliberately left blank: filling it in is what turns on
	the 'host z' tag.
	"""
	class_names = set(TidesClass.objects.values_list('name', flat=True))

	def values(fit):
		if fit is None:
			return {'tidesclass': '', 'sn_z': getattr(target, 'auto_tidesclass_z', None)}
		return {'tidesclass': _ngsf_class_name(fit.sn_type, class_names), 'sn_z': fit.z}

	fits = PipelineClassificationSuperfit.objects.filter(tides=target).order_by('-probability')
	best_per_spec = {}
	for fit in fits:
		best_per_spec.setdefault(fit.tides_specid, fit)
	fallback = values(fits.first())
	phase = getattr(target, 'auto_tidesclass_phase', None)

	per_spec = {}
	for spec in spectra:
		fit = best_per_spec.get(spec.tides_specid)
		per_spec[str(spec.pk)] = dict(values(fit) if fit else fallback, host_z=None, phase=phase)
	return per_spec


@register.inclusion_tag('custom_code/partials/classification_form.html', takes_context=True)

def classification_form(context, target_id):
	"""
    Renders the human classification submission form for a given target.
    pk == tides_id because TidesTarget uses parent_link to TOM's Target.
    """

	target = get_object_or_404(TidesTarget, id=target_id)
	form = context.get('classification_bound_form')
	spectra = list(TidesSpec.objects.filter(tides=target).order_by('-obs_date', '-tides_specid'))
	try:
		auto_defaults = _ngsf_defaults(target, spectra)
	except Exception:
		logger.exception("Failed to build NGSF defaults for target=%s", target.pk)
		auto_defaults = {}
	if form is None:
		# Pre-select the latest spectrum and fill in its NGSF values
		initial = {'host_z': None, 'phase': getattr(target, 'auto_tidesclass_phase', None),
		           'sn_z': getattr(target, 'auto_tidesclass_z', None)}
		if spectra:
			initial['spectrum'] = spectra[0].pk
			initial.update({k: v for k, v in auto_defaults.get(str(spectra[0].pk), {}).items() if v != ''})
		form = TidesTargetForm(target=target, initial=initial)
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
		'auto_defaults': auto_defaults,
		'form_is_bound': form.is_bound,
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
