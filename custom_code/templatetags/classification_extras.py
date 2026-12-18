from django import template
from django.shortcuts import get_object_or_404
import logging

from ..models import (
	HumanClassification, PipelineClassificationGlobal, PipelineClassificationSnid,
	PipelineClassificationSuperfit, TidesClass, TidesSpec, TidesTarget,
)
from ..forms import TidesTargetForm

register = template.Library()
logger = logging.getLogger(__name__)

# Classifiers the human form can be pre-filled from, in the order they are offered.
# The first one is the default.
PREFILL_SOURCES = [('ngsf', 'NGSF'), ('snid', 'SNID'), ('auto', 'Auto (combined)')]

# Raw classifier types whose TidesClass name isn't just the type or 'SN' + type.
# Mirrors tides_pipe's tom_combiner_config.yml, except SNID 'Gal' -> 'Galaxy'.
_RAW_CLASS_ALIASES = {
	'Gal': 'Galaxy', 'NotSN': 'Other', 'M-star': 'Other',
	'SL': 'SLSN-I', 'Non': 'Other', 'other': 'Other',
	'IIn': 'SNII', 'IIP': 'SNII', 'IIL': 'SNII', 'IIb': 'SNII',
}


def _class_name(sn_type, class_names):
	"""
	Map a raw classifier type onto a TidesClass name, '' if there's no match:
	'Ia' or 'SNIa' -> 'SNIa', SNID subtypes 'Ia-91bg' / 'Ic-broad' -> 'SNIa' / 'SNIc',
	'Gal' -> 'Galaxy' (or 'Other' if there's no Galaxy class).
	"""
	if not sn_type:
		return ''
	alias = _RAW_CLASS_ALIASES.get(sn_type)
	if alias:
		return alias if alias in class_names else ('Other' if 'Other' in class_names else '')
	base = sn_type.split('-')[0]
	for candidate in (sn_type, 'SN' + sn_type, base, 'SN' + base):
		if candidate in class_names:
			return candidate
	return ''


def _prefill_defaults(target, spectra):
	"""
	Pre-fill values for the classification form, per source and per spectrum:
	{'ngsf': {specid: {...}}, 'snid': {...}, 'auto': {...}}.

	Each source uses its best fit (by probability) for that spectrum. A spectrum
	without its own fit uses the target's best fit from the same source, marked
	'fallback'; with no fit at all the source is marked 'missing' and the redshift
	comes from the overall auto classification. NGSF has no phase.

	Host redshift is deliberately left blank: filling it in is what turns on
	the 'host z' tag.
	"""
	class_names = set(TidesClass.objects.values_list('name', flat=True))
	target_z = getattr(target, 'auto_tidesclass_z', None)

	def ngsf(fit):
		return {'tidesclass': _class_name(fit.sn_type, class_names), 'sn_z': fit.z, 'phase': None}

	def snid(fit):
		return {'tidesclass': _class_name(fit.sn_type, class_names), 'sn_z': fit.z, 'phase': fit.phase}

	def auto(fit):
		name = fit.tidesclass.name if fit.tidesclass_id else _class_name(fit.sn_type, class_names)
		return {'tidesclass': name, 'sn_z': fit.z, 'phase': fit.phase}

	sources = {
		'ngsf': (PipelineClassificationSuperfit.objects.filter(tides=target), ngsf),
		'snid': (PipelineClassificationSnid.objects.filter(tides=target), snid),
		'auto': (PipelineClassificationGlobal.objects.filter(tides=target).select_related('tidesclass'), auto),
	}
	out = {}
	for key, (qs, values) in sources.items():
		fits = list(qs.order_by('-probability'))
		best_per_spec = {}
		for fit in fits:
			best_per_spec.setdefault(fit.tides_specid, fit)
		if fits:
			fallback = dict(values(fits[0]), fallback=True)
		else:
			fallback = {'tidesclass': '', 'sn_z': target_z, 'phase': None, 'missing': True}
		per_spec = {}
		for spec in spectra:
			fit = best_per_spec.get(spec.tides_specid)
			per_spec[str(spec.pk)] = dict(values(fit) if fit else fallback, host_z=None)
		out[key] = per_spec
	return out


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
		auto_defaults = _prefill_defaults(target, spectra)
	except Exception:
		logger.exception("Failed to build classifier pre-fill values for target=%s", target.pk)
		auto_defaults = {}
	if form is None:
		# Pre-select the latest spectrum and fill in the default source's values
		# (the page script re-applies whichever source the user last chose)
		initial = {'host_z': None, 'phase': None, 'sn_z': getattr(target, 'auto_tidesclass_z', None)}
		if spectra:
			initial['spectrum'] = spectra[0].pk
			first = auto_defaults.get(PREFILL_SOURCES[0][0], {}).get(str(spectra[0].pk), {})
			initial.update({k: v for k, v in first.items()
			                if k in ('tidesclass', 'sn_z', 'phase', 'host_z') and v not in ('', None)})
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
		'prefill_sources': PREFILL_SOURCES,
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
