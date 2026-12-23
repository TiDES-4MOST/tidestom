from django.contrib.auth.views import login_required
from django.views.generic.edit import FormView
from django.views import View
from django.views.generic import TemplateView, ListView  # <-- add this
from django.http import JsonResponse, HttpResponseForbidden, HttpResponse
from django.shortcuts import get_object_or_404
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.decorators.http import require_POST
from custom_code.models import (
    TidesTarget,
    Tag,
    TargetTag,
    TidesSpec,
    TidesClassSubClass,
)
from workspaces.models import UserWorkspace
from .forms import SnidParamsForm, NGSFParamsForm, TidesTargetForm  # Ensure this is imported
from django.conf import settings
from datetime import datetime, timedelta
from django.utils.timezone import now
import requests
import shutil
import os
import numpy as np
import json
import logging
from workspaces import utils
from pathlib import Path
from custom_code.services import filter_by_tags, unreleased_queryset
import csv
from tom_targets.views import TargetUpdateView, TargetDeleteView
from .permissions import strict_targets_for_user
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from astropy.table import Table
from astropy.io.registry import IORegistryError
from specutils import Spectrum1D
from specutils.manipulation import FluxConservingResampler
import astropy.units as u
import matplotlib.pyplot as plt
import io

# 1. Add this at the very top level of the file to confirm the module loads
print("DEBUG: custom_code/views.py module loaded", flush=True)

logger = logging.getLogger(__name__)

def get_tides_class_choices():
    """
    Get classification choices by instantiating TidesTargetForm.
    This guarantees we get the exact same list as the form uses.
    """
    # Use print with flush=True to bypass logging config and force output to Docker logs
    print("DEBUG: Starting get_tides_class_choices", flush=True)
    try:
        # Instantiate the form to trigger its __init__ logic (which queries the DB)
        form = TidesTargetForm()
        print(f"DEBUG: Form instantiated. Fields: {list(form.fields.keys())}", flush=True)

        field = form.fields.get('tidesclass')

        if field:
            print("DEBUG: Found 'tidesclass' field.", flush=True)
            if hasattr(field, 'choices'):
                # Extract just the values (first element of tuple), filtering out empty ones
                raw_choices = list(field.choices)
                print(f"DEBUG: Raw choices sample (first 5): {raw_choices[:5]}", flush=True)

                choices = [c[0] for c in raw_choices if c[0]]
                if choices:
                    print(f"DEBUG: Returning {len(choices)} choices from form.", flush=True)
                    return choices
                else:
                    print("DEBUG: Choices list was empty after filtering blanks.", flush=True)
            else:
                print("DEBUG: 'tidesclass' field has no 'choices' attribute.", flush=True)
        else:
            print("DEBUG: 'tidesclass' field NOT found in form.", flush=True)

    except Exception as e:
        print(f"DEBUG: Error inspecting TidesTargetForm: {e}", flush=True)

    # Fallback: If form instantiation fails, try the hardcoded list from forms.py
    print("DEBUG: Falling back to USE_CHOICES from forms.py", flush=True)
    try:
        from .forms import USE_CHOICES
        choices = [c[0] for c in USE_CHOICES]
        print(f"DEBUG: Found USE_CHOICES. Count: {len(choices)}", flush=True)
        return choices
    except (ImportError, AttributeError) as e:
        print(f"DEBUG: Could not import USE_CHOICES: {e}", flush=True)
        return []

class SnidFormAjaxView(FormView):
    form_class = SnidParamsForm

    def form_invalid(self, form):
        return JsonResponse({"success": False, "errors": form.errors}, status=400)

    def form_valid(self, form):
        spectrum_id = form.cleaned_data.pop('spectrum', None)
        if not spectrum_id:
            return JsonResponse({"success": False, "error": "No spectrum selected"}, status=400)
        # Resolve by tides_specid (preferred); fallback to JSON additional_info
        spec = None
        try:
            spec = TidesSpec.objects.get(tides_specid=int(spectrum_id))
        except Exception:
            try:
                spec = (
                    TidesSpec.objects
                    .filter(additional_info__TIDES_SPECID=int(spectrum_id))
                    .first()
                )
            except Exception:
                spec = None
        if not spec:
            return JsonResponse({"success": False, "error": "Spectrum not found"}, status=404)
        p = Path(spec.filepath)
        if not p.exists():
            candidate = Path(settings.BASE_DIR) / 'data' / 'spectra' / 'test' / p.name
            if candidate.exists():
                p = candidate

        temp_file_path = '/snid_api_runs/target.fits'
        shutil.copy2(str(p), temp_file_path)
        form.cleaned_data["spectrum"] = temp_file_path

        workspace_obj, workspace_path = UserWorkspace.get_or_create_for_user(
                self.request.user,
                api_name='snid_api',
                )
        if not self.request.user.has_perm('workspaces.view_userworkspace',
                                          workspace_obj):
            logger.warning(f"Permission denied for user {self.request.user.id} on \
                    workspace {workspace_obj.id}")
            return HttpResponseForbidden("You do not have permission to access this\
                    workspace.")

        target_name = str(spec.tides_id)
        timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H-%M-%SZ")

        run_dir = Path(workspace_path) / target_name / f"run_{timestamp}"
        run_dir.mkdir(parents=True, exist_ok=True)
        os.chown(run_dir, 1000, 1000)

        form.cleaned_data['output_dir'] = str(run_dir)

        try:
            response = requests.post(
                f"{settings.SNID_API_URL}/snid_params/",
                json=form.cleaned_data,
                timeout=10
            )

            response.raise_for_status()

            metadata_path = run_dir / "metadata.json"
            metadata = {
                    "user": self.request.user.username,
                    "target": target_name,
                    "timestamp": timestamp,
                    "params": form.cleaned_data,
                }
            with open(metadata_path, "w") as f:
                json.dump(metadata, f, indent=2)

        except requests.exceptions.HTTPError as e:
            return JsonResponse({"success": False, "error": f"HTTP error: {e}"},
                                status=500)
        except Exception as e:
            return JsonResponse({"success": False, "error": str(e)}, status=500)
        finally:
            try:
                if os.path.exists(temp_file_path):
                    os.remove(temp_file_path)
            except Exception as e:
                logger.warning(f"Failed to remove temp file {temp_file_path}: {e}")
        if response.json()["success"] is False:
            if response.json()['data']['message'] == "SNID failed":
                return JsonResponse({"success": False, "error": "SNID failed, please \
                        try again with different settings. Note SNID will not succeed \
                        for all spectra."}, status=400)
            else:
                return JsonResponse({"success": False, "error": "An error occured"},
                                    status=400)
        else:
            return JsonResponse({"success": True, "data": response.json()})

class PreviousSNIDRunsView(View):
    def get(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"error": "Not Authenticated"}, status=403)

        target_id = request.GET.get("target_id")
        if not target_id:
            return JsonResponse({"error": "target_id missing"}, status=400)

        try:
            workspace_obj, workspace_path = UserWorkspace.get_or_create_for_user(
                    request.user, api_name='snid_api'
                    )

            results = utils.list_existing_results(workspace_path, target_id)
            return JsonResponse({"results": results, "count": len(results)}, safe=False)
        except Exception as e:
            logger.exception(f"Failed to list previous SNID Runs for target \
                    {target_id}: {e}")
            JsonResponse({"error": str(e)}, status=500)

class NGSFFormAJAXView(FormView):
    form_class = NGSFParamsForm

    def form_invalid(self, form):
        return JsonResponse({"success": False, "errors": form.errors}, status=400)

    def form_valid(self, form):
        spectrum_id = form.cleaned_data.pop('spectrum', None)
        if not spectrum_id:
            return JsonResponse({"success": False, "error": "No spectrum selected"}, status=400)
        # Resolve by tides_specid (preferred); fallback to JSON additional_info
        spec = None
        try:
            spec = TidesSpec.objects.get(tides_specid=int(spectrum_id))
        except Exception:
            try:
                spec = (
                    TidesSpec.objects
                    .filter(additional_info__TIDES_SPECID=int(spectrum_id))
                    .first()
                )
            except Exception:
                spec = None
        if not spec:
            return JsonResponse({"success": False, "error": "Spectrum not found"}, status=404)
        p = Path(spec.filepath)
        if not p.exists():
            candidate = Path(settings.BASE_DIR) / 'data' / 'spectra' / 'test' / p.name
            if candidate.exists():
                p = candidate

        temp_file_path = '/ngsf_api_runs/target.fits'
        shutil.copy2(str(p), temp_file_path)
        form.cleaned_data['spectrum'] = temp_file_path

        workspace_obj, workspace_path = UserWorkspace.get_or_create_for_user(
                self.request.user,
                api_name='ngsf_api',
                )
        if not self.request.user.has_perm('workspaces.view_userworkspace',
                                          workspace_obj):
            logger.warning(f"Permission denied for user {self.request.user.id} on \
                    workspace {workspace_obj.id}")
            return HttpResponseForbidden("You do not have permission to access this\
                    workspace.")

        target_name = str(spec.tides_id)
        timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H-%M-%SZ")

        run_dir = Path(workspace_path) / target_name / f"run_{timestamp}"
        run_dir.mkdir(parents=True, exist_ok=True)
        os.chown(run_dir, 1000, 1000)

        form.cleaned_data['output_dir'] = str(run_dir)

        try:
            response = requests.post(
                    f"{settings.NGSF_API_URL}/ngsf_params/",
                    json=form.cleaned_data,
                    timeout=100
                )

            response.raise_for_status()
            #os.remove('/ngsf_api_runs/target.fits')

            #return JsonResponse({"success": True, "data": response.json()})
        except Exception as e:
            return JsonResponse({"sucess": False, "errors": str(e)}, status=500)
        finally:
            try:
                if os.path.exists(temp_file_path):
                    os.remove(temp_file_path)
            except Exception as e:
                logger.warning(f"Failed to remove temp file {temp_file_path}: {e}")

        return JsonResponse({"success": True, "data": response.json()})

class ToggleTagView(LoginRequiredMixin, View):
    """
    POST to add/remove a tag for a target. Returns JSON:
    { "toggled": "added" | "removed", "tag": "<tag name>",
      "current_tags": [{"id": ..., "name": ...}, ...] }
    Mutually exclusive pairs are enforced: adding one removes the other.
    """
    MUTUALLY_EXCLUSIVE = {
        'auto classification ok': 'auto classification bad',
        'auto classification bad': 'auto classification ok',
        'human classification ok': 'human classification unsure',
        'human classification unsure': 'human classification ok',
    }

    def post(self, request, target_id, tag_id):
        target = get_object_or_404(TidesTarget, pk=target_id)
        tag = get_object_or_404(Tag, pk=tag_id, is_active=True)

        # Check if tag is clickable
        if not tag.is_clickable:
            return JsonResponse({
                'error': f'Tag "{tag.name}" cannot be manually toggled'
            }, status=403)

        # TargetTag.tides is a FK to tom_targets.BaseTarget, so pass target (subclass)
        tt, created = TargetTag.objects.get_or_create(
            tides=target,
            tag=tag,
            defaults={'user': request.user},
        )

        if created:
            toggled = 'added'
            logger.info("Tag '%s' added to target %s by %s", tag.name, target.id, request.user)
            # Remove mutually exclusive counterpart if present
            opposite_name = self.MUTUALLY_EXCLUSIVE.get(tag.name)
            if opposite_name:
                removed = TargetTag.objects.filter(
                    tides=target, tag__name=opposite_name
                ).delete()[0]
                if removed:
                    logger.info("Tag '%s' auto-removed (mutex) from target %s", opposite_name, target.id)
        else:
            toggled = 'removed'
            tt.delete()
            logger.info("Tag '%s' removed from target %s by %s", tag.name, target.id, request.user)

        # Return the full current tag list so the UI can update system tags
        # (e.g. needs-review / ready) that may have changed via signals.
        current_tags = [
            {'id': t.id, 'name': t.name}
            for t in target.tags.all()
        ]
        return JsonResponse({
            'toggled': toggled,
            'tag': tag.name,
            'current_tags': current_tags,
        })

class TagSearchView(View):
    def get(self, request):
        # Filter targets by exact tag or list tags by substring
        tag_name = request.GET.get('tag')
        q = request.GET.get('q')

        if tag_name:
            targets = (TidesTarget.objects
                       .filter(tags__name=tag_name)
                       .distinct()
                       .values('id', 'name'))
            return JsonResponse({'results': list(targets)})

        if q:
            tags = Tag.objects.filter(name__icontains=q, is_active=True).values('id', 'name')
            return JsonResponse({'results': list(tags)})

        return JsonResponse({'results': []})

class PublicClassificationsView(TemplateView):
    """Public, no-login list of released classifications."""
    template_name = 'custom_code/public_classifications.html'

    def get_context_data(self, **kwargs):
        from .models import PublicClassification
        ctx = super().get_context_data(**kwargs)
        qs = PublicClassification.objects.select_related(
            'tides', 'tidesclass', 'tidesclass_subclass'
        )

        z_min = self.request.GET.get('z_min')
        z_max = self.request.GET.get('z_max')
        ctype = self.request.GET.get('class')

        if z_min:
            try:
                ctx['z_min'] = float(z_min)
                qs = qs.filter(z__gte=ctx['z_min'])
            except ValueError:
                pass
        if z_max:
            try:
                ctx['z_max'] = float(z_max)
                qs = qs.filter(z__lte=ctx['z_max'])
            except ValueError:
                pass
        if ctype:
            qs = qs.filter(tidesclass__name=ctype)
            ctx['class'] = ctype

        ctx['classifications'] = qs[:1000]
        return ctx


class PublicClassificationsDownloadView(View):
    """Download released classifications as CSV or JSON."""
    def get(self, request):
        from .models import PublicClassification
        fmt = request.GET.get('format', 'csv').lower()

        qs = PublicClassification.objects.select_related(
            'tides', 'tidesclass', 'tidesclass_subclass'
        )

        rows = []
        for pc in qs:
            rows.append({
                'tides_id': pc.tides_id,
                'name': pc.tides.name if pc.tides_id else '',
                'source': pc.source,
                'tidesclass': pc.tidesclass.name if pc.tidesclass_id else '',
                'tidesclass_subclass': pc.tidesclass_subclass.sub_class if pc.tidesclass_subclass_id else '',
                'probability': pc.probability if pc.probability is not None else '',
                'z': pc.z if pc.z is not None else '',
                'zerr': pc.zerr if pc.zerr is not None else '',
                'phase': pc.phase if pc.phase is not None else '',
                'released_at': pc.released_at.isoformat() if pc.released_at else '',
            })

        if fmt == 'json':
            return HttpResponse(
                json.dumps(rows, default=str),
                content_type='application/json'
            )

        resp = HttpResponse(content_type='text/csv')
        resp['Content-Disposition'] = 'attachment; filename="classifications.csv"'
        fieldnames = ['tides_id', 'name', 'source', 'tidesclass', 'tidesclass_subclass',
                      'probability', 'z', 'zerr', 'phase', 'released_at']
        writer = csv.DictWriter(resp, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow(r)
        return resp


class LatestView(ListView):
    """
    Latest Spectra (TidesSpec), optionally filtered by the Target's tags
    or Pipeline Classifications.
    """
    template_name = 'latest.html'
    paginate_by = 200
    model = TidesSpec
    context_object_name = 'targets'

    def get_queryset(self):
        # 2. Add debug here to confirm the view is processing the request
        print("DEBUG: LatestView.get_queryset called", flush=True)

        # 1. Base: Spectra in the last N days
        try:
            days_range = int(self.request.GET.get('days_range', 60))
        except (ValueError, TypeError):
            days_range = 60
        date_threshold = now() - timedelta(days=days_range)

        qs = TidesSpec.objects.filter(obs_date__gte=date_threshold).select_related('tides')

        # 2. Tag Filter (on the related Target) - Handle multiple
        tags = self.request.GET.getlist('tag')
        if tags:
            qs = qs.filter(tides__target_tags__tag__name__in=tags)

        # 3. Class Filter (on the related PipelineClassificationGlobal) - Handle multiple
        classes = self.request.GET.getlist('class')
        if classes:
            qs = qs.filter(tides__pipeline_classifications_global__tidesclass__name__in=classes)

        # 3b. Subclass Filter
        subclasses = self.request.GET.getlist('subclass')
        if subclasses:
            qs = qs.filter(tides__pipeline_classifications_global__tidesclass_subclass__sub_class__in=subclasses)

        # 4. Redshift Filter (on the related PipelineClassificationGlobal)
        z_min = self.request.GET.get('z_min')
        z_max = self.request.GET.get('z_max')
        if z_min:
            try:
                qs = qs.filter(tides__pipeline_classifications_global__z__gte=float(z_min))
            except ValueError:
                pass
        if z_max:
            try:
                qs = qs.filter(tides__pipeline_classifications_global__z__lte=float(z_max))
            except ValueError:
                pass

        return qs.distinct().order_by('-obs_date')

    def get_context_data(self, **kwargs):
        # 3. Add debug here to confirm context preparation
        print("DEBUG: LatestView.get_context_data called", flush=True)

        context = super().get_context_data(**kwargs)

        context['default_days_range'] = self.request.GET.get('days_range', 60)
        context['filter_tags'] = self.request.GET.getlist('tag')
        context['filter_classes'] = self.request.GET.getlist('class')
        context['filter_subclasses'] = self.request.GET.getlist('subclass')
        context['filter_z_min'] = self.request.GET.get('z_min', '')
        context['filter_z_max'] = self.request.GET.get('z_max', '')

        context['all_tags'] = Tag.objects.filter(is_active=True).order_by('name')
        context['all_subclasses'] = TidesClassSubClass.objects.select_related('main_class').order_by('main_class__name', 'sub_class')

        # 4. Call the helper and print the result
        choices = get_tides_class_choices()
        print(f"DEBUG: get_tides_class_choices returned {len(choices)} items: {choices}", flush=True)
        context['all_classes'] = choices

        for spec in context['targets']:
            spec.target = spec.tides

        return context


# --- Release Queue Views ---

class ReleaseQueueView(LoginRequiredMixin, TemplateView):
    template_name = 'custom_code/release_queue.html'

    def get_context_data(self, **kwargs):
        from custom_code.services import update_staging_area

        ctx = super().get_context_data(**kwargs)

        # Auto-update staging area
        update_staging_area()

        # Start with unreleased targets (these are "staged")
        qs = unreleased_queryset().select_related()

        # Filters
        min_prob = self.request.GET.get('min_prob')
        include = self.request.GET.getlist('include_tag')
        exclude = self.request.GET.getlist('exclude_tag')

        if min_prob:
            try:
                qs = qs.filter(pipeline_classifications_global__probability__gte=float(min_prob))
                ctx['min_prob'] = float(min_prob)
            except ValueError:
                pass

        if include:
            qs = filter_by_tags(qs, include_tags=include)
        if exclude:
            qs = filter_by_tags(qs, exclude_tags=exclude)

        # Build enriched target data with classifications and tags
        QUEUE_LIMIT = 500
        qs_distinct = qs.distinct()
        total_unreleased = qs_distinct.count()
        target_data = []
        for target in qs_distinct[:QUEUE_LIMIT]:
            is_ready = target.sync_review_tag()

            auto_class = target.latest_auto_classification
            human_class = target.latest_human_classification

            # Get all tags for this target AFTER syncing them
            target_tags = list(
                target.target_tags
                .select_related('tag')
                .values_list('tag__name', flat=True)
            )

            if auto_class and auto_class.tidesclass_id:
                auto_class = (
                    target.pipeline_classifications_global
                    .select_related('tidesclass', 'tidesclass_subclass')
                    .order_by('-id')
                    .first()
                )
            target_data.append({
                'target': target,
                'auto_tidesclass': auto_class.tidesclass.name if auto_class and auto_class.tidesclass_id else None,
                'auto_class': auto_class.sn_type if auto_class else None,
                'auto_subclass': (
                    auto_class.tidesclass_subclass.sub_class
                    if auto_class and auto_class.tidesclass_subclass_id else None
                ),
                'auto_z': auto_class.z if auto_class else None,
                'auto_prob': auto_class.probability if auto_class else None,
                'human_class': human_class.sn_type if human_class else None,
                'human_subclass': human_class.sn_subtype if human_class else None,
                'human_z': human_class.sn_z if human_class else None,
                'tags': target_tags,
                'is_ready': is_ready,
            })

        # Sort by ready status first (needs review first), then by name
        target_data.sort(key=lambda x: (x['is_ready'], x['target'].name))

        from custom_code.services import ready_to_release_queryset
        ctx['ready_count'] = ready_to_release_queryset().count()
        ctx['can_release'] = self.request.user.is_staff

        ctx['target_data'] = target_data
        ctx['total_count'] = len(target_data)
        ctx['total_unreleased'] = total_unreleased
        ctx['has_more'] = total_unreleased > QUEUE_LIMIT
        ctx['queue_limit'] = QUEUE_LIMIT

        # Context for filter form
        ctx['all_tags'] = Tag.objects.filter(is_active=True).order_by('name')
        ctx['include_tags'] = include
        ctx['exclude_tags'] = exclude

        return ctx


class ReleaseQueueActionView(LoginRequiredMixin, View):
    def post(self, request):
        from custom_code.services import get_ready_tag, get_needs_review_tag
        from django.shortcuts import redirect
        from django.urls import reverse

        action = request.POST.get('action')
        ids = request.POST.getlist('target_id')
        next_url = request.POST.get('next') or request.META.get('HTTP_REFERER') or reverse('release_queue')

        if not ids:
            return redirect(next_url)

        targets = TidesTarget.objects.filter(pk__in=ids)
        ready_tag = get_ready_tag()
        needs_review_tag = get_needs_review_tag()

        if action == 'mark_ready':
            for target in targets:
                TargetTag.objects.get_or_create(tides=target, tag=ready_tag)
                TargetTag.objects.filter(tides=target, tag=needs_review_tag).delete()

        elif action == 'mark_not_ready':
            for target in targets:
                TargetTag.objects.filter(tides=target, tag=ready_tag).delete()
                TargetTag.objects.get_or_create(tides=target, tag=needs_review_tag)

        # Return JSON for AJAX requests, redirect otherwise
        if request.headers.get('Accept') == 'application/json':
            results = {}
            for target in targets:
                is_ready = ready_tag.name in set(
                    target.target_tags.values_list('tag__name', flat=True)
                )
                results[str(target.pk)] = {'is_ready': is_ready}
            return JsonResponse({'ok': True, 'results': results})

        return redirect(next_url)

class ReleaseNowView(LoginRequiredMixin, View):
    """
    POST: release every 'ready' target now (same code as
    `manage.py release_staged` / release_now.sh). Staff only.
    """

    def post(self, request):
        from django.contrib import messages
        from django.shortcuts import redirect
        from django.urls import reverse
        from custom_code.services import ReleaseInProgress, run_release

        if not request.user.is_staff:
            return HttpResponseForbidden("Only staff users can release targets.")

        try:
            result = run_release()
        except ReleaseInProgress:
            messages.warning(request, "A release is already running; try again shortly.")
            return redirect(reverse('release_queue'))
        except Exception as e:
            logger.exception("Release failed")
            messages.error(request, f"Release failed: {e}")
            return redirect(reverse('release_queue'))

        released = result['targets']
        logger.info("Release by %s: %d targets released", request.user, len(released))
        names = ', '.join(t.name for t in released[:20])
        more = f' and {len(released) - 20} more' if len(released) > 20 else ''
        messages.success(
            request,
            f"Released {len(released)} targets." + (f" ({names}{more})" if released else '')
        )
        tns = result.get('tns') or {}
        if tns.get('mode') not in (None, 'off'):
            skipped = sum(len(v) for v in (tns.get('skipped') or {}).values())
            text = (f"TNS ({tns.get('mode')}): {len(tns.get('sent') or [])} sent, "
                    f"{len(tns.get('dry_run') or [])} would send (dry run), "
                    f"{len(tns.get('already_sent') or [])} already sent, {skipped} skipped.")
            if tns.get('errors'):
                messages.error(request, text + ' Errors: ' + '; '.join(tns['errors']))
            else:
                messages.info(request, text + ' Details: manage.py tns_report --dry-run, or the TNS reports in admin.')
        return redirect(reverse('release_queue'))


class StrictTargetUpdateView(TargetUpdateView):
    """
    Target update view with strict object-level permissions.
    """

    def get_queryset(self, *args, **kwargs):
        qs = super(TargetUpdateView, self).get_queryset(*args, **kwargs)
        return strict_targets_for_user(
            self.request.user,
            qs,
            'change_target'
        )

class StrictTargetDeleteView(TargetDeleteView):

    def get_queryset(self, *args, **kwargs):
        qs = super(TargetDeleteView, self).get_queryset(*args, **kwargs)
        return strict_targets_for_user(
                self.request.user,
                qs,
                'delete_target'
        )

@login_required
@require_POST
def send_to_slack(request):

    data = json.loads(request.body)

    message = data.get("message", "")
    page_url = data.get("page_url", "")

    user = request.user

    sender = (
        user.get_full_name()
        or user.username
    )

    object_name = data.get("object_name", "Unknown object")
    ra = data.get("ra")
    dec = data.get("dec")
    spectrum_id = data.get("spectrum_id")

    try:
        spec = TidesSpec.objects.get(tides_specid=int(spectrum_id))
    except Exception:
        try:
            spec = (
                TidesSpec.objects
                .filter(additional_info__TIDES_SPECID=int(spectrum_id))
                .first()
            )
        except Exception:
            spec = None

    if spec:
        p = Path(spec.filepath)
        if not p.exists():
            candidate = Path(settings.BASE_DIR) / 'data' / 'spectra' / 'test' / p.name
            if candidate.exists():
                p = candidate
        try:
            spectrum = Table.read(p)
        except IORegistryError:
            spectrum= Table.read(p, format='ascii')

        remove = []
        n =0
        for row in spectrum.iterrows():
            if np.isnan(row[1]):
                remove.append(n)
            n+=1
        _ = spectrum.remove_rows(remove)

        try:
            wl = spectrum['WAVE'][0]
        except KeyError:
            wl = spectrum['Wavelength']
        try:
            fl = spectrum['FLUX'][0]
        except KeyError:
            fl = spectrum['Flux']

        spec = Spectrum1D(spectral_axis=wl* u.AA , flux=fl* u.Unit('erg cm-2 s-1 AA-1') )
        wl_smooth = np.arange(wl[0], wl[-1], 15) * u.AA

        fluxcon = FluxConservingResampler()
        fl_smooth = fluxcon(spec, wl_smooth)

        fig, ax = plt.subplots(figsize=(8,4))
        ax.plot(fl_smooth.spectral_axis.value, fl_smooth.flux.value, c='k')
        ax.set_xlabel('Observed Wavelength (A)')
        ax.set_ylabel("Flux (erg/s/cm2/A)")
        ax.set_ylim(
                np.nanpercentile(fl_smooth.flux.value, 0.1),
                np.nanpercentile(fl_smooth.flux.value, 99.9)
                    )

        buf = io.BytesIO()

        fig.savefig(
            buf,
            format="png",
            bbox_inches="tight",
            dpi=150
        )

        buf.seek(0)

    client = WebClient(token=settings.SLACK_BOT_TOKEN)

    try:

        client.chat_postMessage(
            channel=settings.SLACK_CHANNEL_ID,
            blocks=[
                {
                    "type": "header",
                    "text": {
                        "type": "plain_text",
                        "text": object_name
                    }
                },
                {
                    "type": "section",
                    "text": {
                        "type": "plain_text",
                        "text": f"{ra} {dec}"
                    }
                },
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": (
                            f"*Sent by:* {sender}"
                        )
                    }
                },
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"*Message:*\n{message}"
                    }
                },
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"<{page_url}|Open page>"
                    }
                }
            ]
        )

        client.files_upload_v2(
            channel=settings.SLACK_CHANNEL_ID,
            file=buf,
            filename=f"{object_name}.png",
            title=f"{object_name} Plot",
        )

        buf.close()
        plt.close()

        return JsonResponse({"success": True})

    except SlackApiError as e:

        return JsonResponse(
            {
                "success": False,
                "error": str(e)
            },
            status=500
        )
