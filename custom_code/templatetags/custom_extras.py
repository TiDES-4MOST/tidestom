import json
import logging
import numpy as np
from astropy.io import fits
from scipy.interpolate import interp1d
from django import template
from django.http import JsonResponse
from django.db.models import Count
from custom_code.models import PipelineClassificationGlobal, TidesSpec
from tom_dataproducts.models import ReducedDatum
from django.db.models.functions import TruncMonth

# initialization of the template library
register = template.Library()
logger = logging.getLogger(__name__)

@register.inclusion_tag('custom_code/partials/recent_photometry.html')
def recent_photometry(target, num_points=1, limit=None):
    photometry = ReducedDatum.objects.filter(data_type='photometry').order_by('-timestamp')[:num_points]
    return {'recent_photometry': [(datum.timestamp, json.loads(datum.value)['magnitude']) for datum in photometry]}

# JSON endpoints used by the home-page charts.
def classification_data(request):
    '''fetches the classification data (type and counts) for the pie chart'''
    data = (
        PipelineClassificationGlobal.objects
        .exclude(sn_type__isnull=True)
        .exclude(sn_type='')
        .values('sn_type')
        .annotate(count=Count('id'))
        .order_by('sn_type')
    )
    labels = [entry['sn_type'] for entry in data]
    counts = [entry['count'] for entry in data]
    return JsonResponse({'labels': labels, 'counts': counts})

@register.inclusion_tag('custom_code/partials/average_spectrum.html')
def average_spectrum_data():
    sn_types = (PipelineClassificationGlobal.objects
                .exclude(sn_type__isnull=True)
                .exclude(sn_type='')
                .values_list('sn_type', flat=True))
    unique_types = sorted(set(sn_types))

    return {'sn_types': unique_types}

def average_spectrum_by_type(request, sn_type):
    specids = PipelineClassificationGlobal.objects.filter(
        sn_type=sn_type
    ).values_list('tides_specid', flat=True)

    filepaths = (TidesSpec.objects
        .filter(tides_specid__in=specids)
        .filter(filepath__isnull=False)
        .values_list('filepath', flat=True))
    
    all_wavelengths = []
    all_fluxes = []

    for filepath in filepaths:
        try:
            if filepath.lower().endswith('.fits'):
                data = fits.getdata(filepath)
                wavelengths = np.asarray(data['WAVE'], dtype=float).flatten()
                fluxes = np.asarray(data['FLUX'], dtype=float).flatten()
            elif filepath.lower().endswith(('.txt', '.ascii', '.dat')):
                data = np.loadtxt(filepath, ndmin=2)
                wavelengths = data[:, 0]
                fluxes = data[:, 1]
            else:
                logger.warning("Unsupported spectrum file format: %s", filepath)
                continue
            valid = np.isfinite(wavelengths) & np.isfinite(fluxes)
            wavelengths, fluxes = wavelengths[valid], fluxes[valid]
            wavelengths, indices = np.unique(wavelengths, return_index=True)
            if len(wavelengths) < 2:
                continue
            all_wavelengths.append(wavelengths)
            all_fluxes.append(fluxes[indices])
        except Exception as e:
            logger.warning("Failed to read spectrum %s: %s", filepath, e)

    if not all_wavelengths:
        return JsonResponse({'wavelengths': [], 'flux': []})

    common_wavelengths = all_wavelengths[0]
    # Interpolate onto the first spectrum's grid without treating missing coverage as zero.
    interpolated_fluxes = []
    for wavelengths, fluxes in zip(all_wavelengths, all_fluxes):
        interpolator = interp1d(wavelengths, fluxes, bounds_error=False, fill_value=np.nan)
        interpolated_fluxes.append(interpolator(common_wavelengths))

    average_flux = np.nanmean(interpolated_fluxes, axis=0)

    return JsonResponse({
        'wavelengths': [float(w) for w in common_wavelengths],
        'flux': [float(f) for f in average_flux]
    })


def classification_timeline_data(request):
    data = (
        PipelineClassificationGlobal.objects
        .filter(created__isnull=False)
        .annotate(month=TruncMonth('created'))
        .values('month')
        .annotate(count=Count('id'))
        .order_by('month')
    )
    labels = [entry['month'].strftime('%Y-%m-%d') for entry in data]
    counts = [entry['count'] for entry in data]
    return JsonResponse({'labels': labels, 'counts': counts})

def redshift_plot_data(request):
    data = (
        PipelineClassificationGlobal.objects
        .exclude(z__isnull=True)
        .exclude(sn_type__isnull=True)
        .exclude(sn_type='')
        .values('sn_type', 'z')
    )
    sn_types = [entry['sn_type'] for entry in data]
    redshifts = [entry['z'] for entry in data]
    return JsonResponse({'sn_types': sn_types, 'redshifts': redshifts})


