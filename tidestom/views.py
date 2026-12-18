from django.views.generic.detail import DetailView
from django_filters.views import FilterView
from django.utils import timezone
from django.views.generic.edit import FormView
from django.shortcuts import get_object_or_404, redirect, render
from tom_targets.models import Target
from tom_dataproducts.models import DataProduct
from datetime import timedelta
from collections import Counter
from custom_code.models import (
    TidesTarget,
    HumanClassification,
    PipelineClassificationGlobal,
    PipelineClassificationSuperfit,
    PipelineClassificationSnid,
    TidesSpec,
    TidesClass,
    TidesClassSubClass,
    Tag,
    TargetTag,
)
from django.db import models   
from custom_code.forms import TidesTargetForm
import psycopg2
from django.conf import settings
from django.db import transaction
from django.views.generic.list import ListView
from django.utils.timezone import now
import logging
from django.urls import reverse
from django.http import JsonResponse, HttpResponse, HttpResponseForbidden
from django.views.generic import TemplateView
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
import csv
import json
from custom_code.services import (
    filter_by_tags,
    unreleased_queryset,   # make sure these exist in services.py
    mark_released,
    unmark_released,
    get_host_z_tag,
    apply_human_confidence,
)
from django.views import View   # <-- IMPORTANT

logger = logging.getLogger(__name__)

class LatestView(ListView):
    template_name = 'latest.html'
    paginate_by = 200
    model = TidesSpec
    context_object_name = 'targets'

    def get_queryset(self):
        days_range = int(self.request.GET.get('days_range', 30))
        date_threshold = now() - timedelta(days=days_range)

        # Base queryset: recent spectra
        base_qs = (
            TidesSpec.objects
            .filter(obs_date__gte=date_threshold)
        )

        # Collect tides_ids and prefetch their TidesTarget objects
        tides_ids = list(base_qs.values_list('tides_id', flat=True))
        targets_qs = TidesTarget.objects.filter(pk__in=tides_ids)

        # Apply filters on the TidesTarget side, then restrict specs to those targets

        # --- Tag filter ---
        tag_name = self.request.GET.get('tag')  # ?tag=high-redshift
        if tag_name:
            targets_qs = filter_by_tags(targets_qs, include_tags=[tag_name])

        # --- Classification type filter ---
        ctype = self.request.GET.get('class')  # ?class=SN Ia, etc.
        if ctype:
            targets_qs = targets_qs.filter(auto_tidesclass=ctype)

        # --- Redshift filters ---
        z_min = self.request.GET.get('z_min')
        z_max = self.request.GET.get('z_max')
        if z_min:
            try:
                zmin_f = float(z_min)
                targets_qs = targets_qs.filter(auto_tidesclass_z__gte=zmin_f)
            except ValueError:
                pass
        if z_max:
            try:
                zmax_f = float(z_max)
                targets_qs = targets_qs.filter(auto_tidesclass_z__lte=zmax_f)
            except ValueError:
                pass

        # Restrict TidesSpec to the filtered targets
        filtered_ids = list(targets_qs.values_list('pk', flat=True))
        # Reduce to one spec per target (latest by obs_date)
        qs = (
            base_qs.filter(tides_id__in=filtered_ids)
            .order_by('tides_id', '-obs_date')
            .distinct('tides_id')
        )

        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # Keep existing days_range
        context['default_days_range'] = self.request.GET.get('days_range', 30)

        specs = context[self.context_object_name]

        # Attach the corresponding TidesTarget to each spec as .target
        tides_ids = [s.tides_id for s in specs if getattr(s, 'tides_id', None) is not None]
        target_map = {t.pk: t for t in TidesTarget.objects.filter(pk__in=tides_ids)}

        for s in specs:
            s.target = target_map.get(getattr(s, 'tides_id', None))

        # Expose filters back to template
        context['filter_tag'] = self.request.GET.get('tag', '')
        context['filter_class'] = self.request.GET.get('class', '')
        context['filter_z_min'] = self.request.GET.get('z_min', '')
        context['filter_z_max'] = self.request.GET.get('z_max', '')

        # Optional: all tags for a dropdown in latest.html
        context['all_tags'] = Tag.objects.filter(is_active=True).order_by('name')

        return context


class MyTargetDetailView(DetailView):
    model = TidesTarget
    template_name = 'target_detail.html'
    context_object_name = 'target'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        target = self.get_object()

        # Detect FK field name on HumanClassification: 'tides_id' (your FK) or legacy 'tides'
        hc_fields = {f.name for f in HumanClassification._meta.get_fields()}
        fk_name = 'tides_id' if 'tides_id' in hc_fields else 'tides'

        submissions = HumanClassification.objects.filter(**{fk_name: target})

        context['form'] = TidesTargetForm()

        # Aggregate the most common classification from sn_type
        if submissions.exists():
            aggregated = (
                submissions.values('sn_type')
                .annotate(count=models.Count('id'))
                .order_by('-count')
                .first()
            )
            # Redshift shown with the summary: from the most recent submission
            # of the most common class that gave a redshift
            representative = (
                submissions.filter(sn_type=aggregated['sn_type'])
                .filter(models.Q(sn_z__isnull=False) | models.Q(host_z__isnull=False))
                .order_by('-created')
                .first()
            )
            context['aggregated_human_class'] = {
                'most_common_class': aggregated['sn_type'],
                'count': aggregated['count'],
                'total_submissions': submissions.count(),
                'sn_z': representative.sn_z if representative else None,
                'host_z': representative.host_z if representative else None,
            }
        else:
            context['aggregated_human_class'] = None

        # Individual submissions (ordered by remote 'created' column)
        context['human_classifications'] = submissions.order_by('-created')
        context['tags'] = Tag.objects.filter(is_active=True).order_by('name')  # NEW

        # Include all spectra for this target (for multi-spectrum display)
        try:
            spectra_qs = (
                TidesSpec.objects
                .filter(tides_id=target.pk)
                .order_by('-obs_date')
            )
            context['spectra'] = spectra_qs
            # Aggregated pipeline classification summary (Global)
            agg = (
                PipelineClassificationGlobal.objects
                .filter(tides=target)
                .values('sn_type')
                .annotate(count=models.Count('id'))
                .order_by('-count')
                .first()
            )
            if agg:
                total = PipelineClassificationGlobal.objects.filter(tides=target).count()
                context['aggregated_pipeline_class'] = {
                    'most_common_class': agg['sn_type'],
                    'count': agg['count'],
                    'total_submissions': total,
                    'ratio': (agg['count'] / total) if total else None,
                }
            else:
                context['aggregated_pipeline_class'] = None

            # Per-spectrum pipeline classifications (Global + NGSF + SNID)
            spec_list = list(spectra_qs)
            per_spec = []
            for spec in spec_list:
                specid = getattr(spec, 'tides_specid', None)
                try:
                    g = (
                        PipelineClassificationGlobal.objects
                        .filter(tides=target, tides_specid=specid)
                        .select_related('tidesclass', 'tidesclass_subclass')
                        .order_by('-probability')
                        .first()
                    )
                except Exception as e:
                    logger.warning(f"Error loading global classification for target={target.pk} specid={specid}: {e}")
                    g = None
                try:
                    ngsf = (
                        PipelineClassificationSuperfit.objects
                        .filter(tides=target, tides_specid=specid)
                        .order_by('-probability')
                        .first()
                    )
                except Exception as e:
                    logger.warning(f"Error loading NGSF classification for target={target.pk} specid={specid}: {e}")
                    ngsf = None
                try:
                    sn = (
                        PipelineClassificationSnid.objects
                        .filter(tides=target, tides_specid=specid)
                        .order_by('-probability')
                        .first()
                    )
                    if not sn:
                        logger.info(f"No SNID classification found for target={target.pk} specid={specid}")
                except Exception as e:
                    logger.warning(f"Error loading SNID classification for target={target.pk} specid={specid}: {e}")
                    sn = None
                per_spec.append({
                    'specid': specid,
                    'obs_date': getattr(spec, 'obs_date', None),
                    'global': g,
                    'ngsf': ngsf,
                    'snid': sn,
                })
            context['pipeline_classifications'] = per_spec
            context['default_specid'] = per_spec[0]['specid'] if per_spec else None
        except Exception as e:
            logger.warning(f"Failed to load spectra for target {target.pk}: {e}")
            context['spectra'] = []
            context['pipeline_classifications'] = []
            context['aggregated_pipeline_class'] = None
            context['default_specid'] = None

        # Previous/next targets, ordered by latest spectrum obs_date (ties broken by id).
        # Targets without spectra are skipped.
        context['prev_target'] = None
        context['next_target'] = None
        try:
            ordered = (
                TidesTarget.objects
                .annotate(latest_obs=models.Max('spectra__obs_date'))
                .filter(latest_obs__isnull=False)
            )
            current_obs = ordered.filter(pk=target.pk).order_by('pk').values_list('latest_obs', flat=True).first()
            if current_obs is not None:
                context['prev_target'] = (
                    ordered
                    .filter(Q(latest_obs__lt=current_obs) | Q(latest_obs=current_obs, pk__lt=target.pk))
                    .order_by('-latest_obs', '-pk')
                    .first()
                )
                context['next_target'] = (
                    ordered
                    .filter(Q(latest_obs__gt=current_obs) | Q(latest_obs=current_obs, pk__gt=target.pk))
                    .order_by('latest_obs', 'pk')
                    .first()
                )
        except Exception as e:
            logger.warning(f"Failed to compute prev/next targets for target {target.pk}: {e}")
        return context


class SubmitClassificationView(LoginRequiredMixin, FormView):
    form_class = TidesTargetForm
    template_name = 'target_detail.html'
    http_method_names = ['post']

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['target'] = get_object_or_404(TidesTarget, pk=self.kwargs['target_id'])
        return kwargs

    def get_form(self):
        form = super().get_form()
        # Determine selected main class (string name)
        main_class_name = self.request.POST.get('tidesclass') or self.request.GET.get('tidesclass') or form.initial.get('tidesclass')
        posted_subclass = self.request.POST.get('tidesclass_subclass')
        logger.info(f"[get_form] main_class_name={main_class_name!r} posted_subclass={posted_subclass!r}")

        # For ModelChoiceField, set queryset that matches the selected main class
        try:
            if main_class_name:
                main_class = TidesClass.objects.get(name=main_class_name)
                form.fields['tidesclass_subclass'].queryset = TidesClassSubClass.objects.filter(main_class=main_class)
            else:
                form.fields['tidesclass_subclass'].queryset = TidesClassSubClass.objects.none()
        except TidesClass.DoesNotExist:
            logger.warning(f"[get_form] TidesClass with name={main_class_name!r} does not exist; empty queryset.")
            form.fields['tidesclass_subclass'].queryset = TidesClassSubClass.objects.none()
        except Exception as e:
            logger.exception(f"[get_form] Failed to set queryset for tidesclass_subclass: {e}")
            form.fields['tidesclass_subclass'].queryset = TidesClassSubClass.objects.none()

        return form

    def dispatch(self, request, *args, **kwargs):
        logger.info(f"[dispatch] method={request.method} path={request.path} kwargs={kwargs}")
        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        logger.info(f"[post] POST keys={list(request.POST.keys())}")
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        logger.warning(f"[form_invalid] errors={form.errors}")
        detail = MyTargetDetailView()
        detail.setup(self.request, pk=self.kwargs['target_id'])
        detail.object = detail.get_object()
        context = detail.get_context_data(classification_bound_form=form)
        return render(self.request, self.template_name, context, status=400)

    def get_success_url(self):
        return reverse('target_detail', kwargs={'pk': self.kwargs['target_id']})

    def form_valid(self, form):
        target = get_object_or_404(TidesTarget, pk=self.kwargs['target_id'])
        subclass_obj = form.cleaned_data.get('tidesclass_subclass')
        logger.info(f"[form_valid] cleaned tidesclass={form.cleaned_data.get('tidesclass')!r} subclass={subclass_obj!r}")
        # Support model instance (with .sub_class) or plain string from AJAX form
        sn_subtype = None
        if subclass_obj:
            sn_subtype = getattr(subclass_obj, 'sub_class', None) or str(subclass_obj)
        # Log raw POST payload
        try:
            logger.info(f"SubmitClassificationView POST data: {dict(self.request.POST)}")
        except Exception as e:
            logger.warning(f"Failed to log POST data: {e}")

        # Log cleaned_data
        logger.info(f"SubmitClassificationView cleaned_data: {form.cleaned_data}")


        defaults = {
            'sn_type': form.cleaned_data['tidesclass'],
            'sn_subtype': sn_subtype,
            'sn_z': form.cleaned_data.get('sn_z'),
            'host_z': form.cleaned_data.get('host_z'),
            'phase': form.cleaned_data.get('phase'),
            'comments': form.cleaned_data.get('tidesclass_other') or '',
            'created': now(),
        }
        try:
            obj, created = HumanClassification.objects.update_or_create(
                tides_id=target, user=self.request.user, spectrum=form.cleaned_data['spectrum'],
                defaults=defaults,
            )
            logger.info("HumanClassification %s id=%s target=%s spectrum=%s",
                        'created' if created else 'updated', obj.pk, target.pk,
                        form.cleaned_data['spectrum'].pk)
        except Exception as e:
            logger.exception(f"Failed to save HumanClassification for target={target.pk}: {e}")
            form.add_error(None, 'Unable to save the classification. Please try again.')
            return self.form_invalid(form)

        # A host redshift in a manual submission means the redshift comes from
        # host lines: switch on the 'host z' tag. A blank field never removes
        # it, since the tag may have been set by hand or by another classifier.
        if form.cleaned_data.get('host_z') is not None:
            try:
                tt, tag_created = TargetTag.objects.get_or_create(
                    tides=target, tag=get_host_z_tag(),
                    defaults={'user': self.request.user},
                )
                if tag_created:
                    logger.info("Tag 'host z' added to target %s by %s (host_z submitted)",
                                target.pk, self.request.user)
            except Exception as e:
                logger.exception(f"Failed to add 'host z' tag to target={target.pk}: {e}")

        # 'Confident?' -> 'human classification ok' / 'unsure' (after the save above,
        # so the review-status signal sees the human classification)
        try:
            tag_name = apply_human_confidence(target, form.cleaned_data.get('confident'), self.request.user)
            logger.info("Confidence tag '%s' set on target %s by %s", tag_name, target.pk, self.request.user)
        except Exception as e:
            logger.exception(f"Failed to set human confidence tag on target={target.pk}: {e}")

        return redirect(self.get_success_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        target = get_object_or_404(TidesTarget, pk=self.kwargs['target_id'])
        context['target'] = target
        context['object'] = target
        context['form'] = self.get_form()
        return context

def get_subclasses(request):
    main_class_name = request.GET.get('main_class') or ''
    logger.info(f"get_subclasses called with main_class={main_class_name!r}")
    out = []
    if not main_class_name:
        return JsonResponse(out, safe=False)
    try:
        main_class = TidesClass.objects.get(name=main_class_name)
        qs = TidesClassSubClass.objects.filter(main_class=main_class).order_by('sub_class')
        # Return pk and label so the browser posts the pk expected by ModelChoiceField
        out = [{'id': str(s.pk), 'sub_class': s.sub_class} for s in qs]
    except TidesClass.DoesNotExist:
        logger.warning(f"[get_subclasses] No TidesClass with name={main_class_name!r}")
    except Exception as e:
        logger.exception(f"[get_subclasses] Error fetching subclasses: {e}")
    return JsonResponse(out, safe=False)

class ToggleTagView(LoginRequiredMixin, View):
    def post(self, request, target_id, tag_id):
        target = get_object_or_404(TidesTarget, pk=target_id)
        tag = get_object_or_404(Tag, pk=tag_id, is_active=True)
        tt, created = TargetTag.objects.get_or_create(
            tides=target,
            tag=tag,
            defaults={'user': request.user},
        )
        if created:
            return JsonResponse({'toggled': 'added', 'tag': tag.name})
        tt.delete()
        return JsonResponse({'toggled': 'removed', 'tag': tag.name})




