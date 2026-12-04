import os
import hashlib
import random
import pandas as pd
from datetime import datetime, timedelta
from pathlib import Path

from django.core.management.base import BaseCommand
from django.conf import settings
from django.utils.timezone import now
from django.utils import timezone as dj_timezone

from astropy.io import fits
from astropy.time import Time

from custom_code.models import TidesTarget as Target
from custom_code.models import TidesClassSubClass
from custom_code.models import TidesSpec
from custom_code.models import (
    PipelineClassificationGlobal,
    PipelineClassificationSnid,
    PipelineClassificationSuperfit,
    PipelineClassificationDash,
    PipelineClassificationEd,
)

from tidestom.tides_utils.target_utils import (
    generate_spectrum_plot  # removed add_spectrum_to_database
)


class Command(BaseCommand):
    help = 'Add spectra details to tides_spec and update auto classifications (no DataProducts)'

    def add_arguments(self, parser):
        parser.add_argument(
            '--mock', action='store_true', 
            help=('Add spectra from mock database')
        )
        parser.add_argument(
            '--limit', type=int, default=10,
            help='Maximum observed mock targets to process (default: 10).'
        )

        parser.add_argument(
            '--pipeline', action='store_true',
            help=('Add spectra from pipeline results')
        )

        parser.add_argument(
            '--pipeline-results', type=str,
            help='Path to the pipeline results file'
        )

    def handle(self, *args, **kwargs):
        if kwargs['mock']:
            self.add_spectra_from_mock_db(kwargs['limit'])

        elif kwargs['pipeline']:
            pipeline_results_path = kwargs['pipeline_results']
            if not pipeline_results_path:
                print("ERROR: Pipeline results path must be provided when using --pipeline option")
                return
            self.add_spectra_from_pipeline(pipeline_results_path)

        else:
            print("ERROR: Either --mock or --pipeline option must be specified")

    # ---------------- helpers ----------------

    def _assign_specid_to_all_pipelines(self, target, tides_specid: int):
        """Ensure all pipeline tables (global, snid, superfit, dash, ed) have tides_specid set for this target."""
        PipelineClassificationGlobal.objects.filter(tides=target, tides_specid__isnull=True).update(tides_specid=tides_specid)
        PipelineClassificationSnid.objects.filter(tides=target, tides_specid__isnull=True).update(tides_specid=tides_specid)
        PipelineClassificationSuperfit.objects.filter(tides=target, tides_specid__isnull=True).update(tides_specid=tides_specid)
        PipelineClassificationDash.objects.filter(tides=target, tides_specid__isnull=True).update(tides_specid=tides_specid)
        PipelineClassificationEd.objects.filter(tides=target, tides_specid__isnull=True).update(tides_specid=tides_specid)

    def _compute_tides_specid(self, target_id: int, filepath: Path) -> int:
        """
        Stable 63-bit integer for tides_specid derived from (target_id|filename).
        Ties the ID to filenames consistently for mock data.
        """
        fname = filepath.name
        h = hashlib.sha1(f"{target_id}|{fname}".encode('utf-8')).hexdigest()
        return int(h[:15], 16)

    def _compute_tides_specid_variant(self, target_id: int, filepath: Path, suffix: str) -> int:
        """Deterministic variant to generate a different specid for mock duplicates."""
        fname = filepath.name
        h = hashlib.sha1(f"{target_id}|{fname}|{suffix}".encode('utf-8')).hexdigest()
        return int(h[:15], 16)

    def _extract_obs_times(self, file_path: Path):
        """
        Try to get obs_date (timezone-aware) and obs_mjd from FITS headers.
        Fallback to now()/None.
        """
        for ext in (1, 0, None):
            try:
                hdr = fits.getheader(str(file_path), ext=ext) if ext is not None else fits.getheader(str(file_path))
                break
            except Exception:
                hdr = None
        if hdr:
            mjd = hdr.get('MJD-OBS') or hdr.get('MJDOBS') or hdr.get('MJD')
            date_obs = hdr.get('DATE-OBS')
            if mjd is not None:
                try:
                    t = Time(float(mjd), format='mjd', scale='utc')
                    return t.to_datetime(timezone=dj_timezone.utc), float(mjd)
                except Exception:
                    pass
            if date_obs:
                try:
                    t = Time(date_obs, scale='utc')  # lets astropy guess format (isot/fits/iso)
                    return t.to_datetime(timezone=dj_timezone.utc), t.mjd
                except Exception:
                    pass
        return now(), None

    def _ensure_tides_spec(self, target, spectrum_file_path):
        """
        Ensure a tides_spec row exists for this target+file (no DataProducts).
        Deduplicate by (tides, filepath) considering original and symlinked paths.
        """
        original = Path(spectrum_file_path)
        symlinked = Path(settings.BASE_DIR) / 'data' / 'spectra' / 'test' / original.name

        # Decide which path to store (prefer original if it exists)
        store_path = original if original.exists() else (symlinked if symlinked.exists() else original)

        # Check for existing rows by either path
        existing_qs = TidesSpec.objects.filter(
            tides=target, filepath__in=[str(original), str(symlinked)]
        ).order_by('-obs_date', '-tides_specid')
        if existing_qs.exists():
            count = existing_qs.count()
            if count > 1:
                print(f"WARNING: Found {count} tides_spec rows for {target.name} and {original.name}. "
                      f"Skipping insert to avoid duplicates.")
            else:
                existing = existing_qs.first()
                # If tides_specid is missing, backfill it
                if not existing.tides_specid:
                    backfill_specid = self._compute_tides_specid(target.id, store_path)
                    existing.tides_specid = backfill_specid
                    existing.save(update_fields=['tides_specid'])
                    print(f"Backfilled tides_specid for {target.name} -> {store_path.name} (tides_specid={backfill_specid})")
                    return backfill_specid
                print(f"tides_spec already exists for target {target.name} and {original.name}; using existing specid.")
                return existing.tides_specid

        obs_date, obs_mjd = self._extract_obs_times(store_path)
        tides_specid = self._compute_tides_specid(target.id, store_path)
        
        # Use get_or_create to handle case where tides_specid already exists
        obj, created = TidesSpec.objects.get_or_create(
            tides_specid=tides_specid,
            defaults={
                'tides': target,
                'filepath': str(store_path),
                'obs_date': obs_date,
                'obs_mjd': obs_mjd,
            }
        )
        if created:
            print(f"Inserted tides_spec for target {target.name} -> {store_path.name} (tides_specid={tides_specid})")
        else:
            print(f"tides_spec already exists for tides_specid={tides_specid}, skipping insert.")
        return tides_specid

    def _upsert_auto_classification(self, target, tides_specid, sn_type, sn_subtype, probability, source_version):
        if not sn_type and probability is None:
            return
        
        # Upsert to Global table
        obj, created = PipelineClassificationGlobal.objects.update_or_create(
            tides=target,
            version=source_version,
            defaults={
                'tides_specid': tides_specid,
                'sn_type': sn_type,
                'probability': probability,
                'notes': sn_subtype or ''
            },
        )
        if created:
            print(f'Inserted auto classification [Global/{source_version}] for target {target.name}: '
                  f'{sn_type} (p={probability})')
        else:
            print(f'Updated auto classification [Global/{source_version}] for target {target.name}: '
                  f'{sn_type} (p={probability})')
        
        # Also upsert to SNID table (for mock data consistency)
        snid_obj, snid_created = PipelineClassificationSnid.objects.update_or_create(
            tides=target,
            tides_specid=tides_specid,
            defaults={
                'sn_type': sn_type,
                'probability': probability,
                'version': source_version,
            },
        )
        if snid_created:
            print(f'Inserted SNID classification for target {target.name}: {sn_type} (p={probability})')
        else:
            print(f'Updated SNID classification for target {target.name}: {sn_type} (p={probability})')

    # ---------------- main loaders ----------------

    def add_spectra_from_mock_db(self, limit=10):
        if limit < 1:
            self.stdout.write(self.style.ERROR('The target limit must be at least 1.'))
            return
        target_csv_path = os.path.join(settings.TEST_DIR, "mock_DB.csv")
        if not os.path.exists(target_csv_path):
            print(f"ERROR: Target CSV file not found at {target_csv_path}")
            return


        dbdf = pd.read_csv(target_csv_path, index_col=0)
        mock_names = [str(name) for name, row in dbdf.iterrows() if row['OBS_STATUS_4MOST']][:limit]
        targets = Target.objects.filter(name__in=mock_names)
        for target in targets:
            spectrum_file_path = os.path.join(settings.TEST_DIR, f'sims/l1_obs_joined_{target.name}.fits')

            if os.path.exists(spectrum_file_path):
                # Update plots (optional; keep this)
                generate_spectrum_plot(target, spectrum_file_path)
                print(f'Successfully updated plots for target {target.name}')
                # Ensure tides_spec exists and get tides_specid
                tides_specid = self._ensure_tides_spec(target, spectrum_file_path)
                if tides_specid is None:
                    tides_specid = self._compute_tides_specid(target.id, Path(spectrum_file_path))
                # Synthetic metadata is local-only and anchored to the spectrum date.
                if settings.LOCAL_MODE:
                    spec = TidesSpec.objects.filter(tides=target, tides_specid=tides_specid).first()
                    observation = spec.obs_date if spec and spec.obs_date else now()
                    detection = observation - timedelta(days=10)
                    Target.objects.filter(pk=target.pk).update(
                        survey_identifiers={
                            'ZTF': f'MOCK_ZTF_{target.name}',
                            'LSST': f'MOCK_LSST_{target.name}',
                        },
                        photometry_events={
                            'first_detection_mjd': float(Time(detection).mjd),
                            'first_selection_at': (detection + timedelta(days=2)).isoformat(),
                            'first_4most_post_at': (detection + timedelta(days=3)).isoformat(),
                        },
                    )
                # assign specid to any pre-existing pipeline rows for this target
                self._assign_specid_to_all_pipelines(target, tides_specid)

                # Auto classification from mock CSV
                int_name = int(target.name)
                if int_name in dbdf.index:
                    auto_class = dbdf.at[int_name, 'AutoClass']
                    auto_class_subclass = dbdf.at[
                        int_name, 'AutoClass_SubClass'
                    ]
                    auto_class_prob = dbdf.at[int_name, 'AutoClassProb']
                    if auto_class:
                        if auto_class_subclass:
                            exists = TidesClassSubClass.objects.filter(sub_class=auto_class_subclass).exists()
                            if not exists:
                                print(f"WARNING: Subclass '{auto_class_subclass}' not found for target {target.name}.")
                        self._upsert_auto_classification(
                            target, tides_specid, auto_class, auto_class_subclass, auto_class_prob, source_version='mock'
                        )
                    else:
                        print(f'WARNING: No auto classification found for target {target.name}.')
                else:
                    print(f'WARNING: {target.name} not found in mock catalogue index.')
                # Randomly add a second spectrum entry to some targets (mock-only)
                try:
                    if random.random() < 0.35:
                        dup_specid = self._compute_tides_specid_variant(target.id, Path(spectrum_file_path), 'dup')
                        # Offset observation date slightly to simulate a different epoch
                        dup_obs_date = now() + timedelta(hours=random.randint(-48, 48))
                        try:
                            dup_mjd = Time(dup_obs_date, scale='utc').mjd
                        except Exception:
                            dup_mjd = None
                        # Insert duplicate spectrum row (same filepath, different specid/obs_date)
                        TidesSpec.objects.create(
                            tides_specid=dup_specid,
                            tides=target,
                            filepath=str(spectrum_file_path),
                            obs_date=dup_obs_date,
                            obs_mjd=dup_mjd,
                        )
                        print(f"Inserted mock duplicate spectrum for target {target.name} (tides_specid={dup_specid})")
                except Exception as exc:
                    print(f"WARNING: Failed to add mock duplicate spectrum for target {target.name}: {exc}")
            else:
                print(f'WARNING: Spectrum file {spectrum_file_path} not found for target {target.name}')

    def add_spectra_from_pipeline(self, pipeline_results_path):
        pipeline_results = pd.read_csv(pipeline_results_path)
        for _, row in pipeline_results.iterrows():
            obj_name = row['obj_name']
            spectrum_file_path = row['spectrum_file']
            auto_class = row.get('auto_class_agg')
            auto_class_subclass = row.get('auto_class_subclass_agg')
            auto_class_prob = row.get('auto_class_prob_agg')

            target = Target.objects.filter(name=obj_name).first()
            if not target:
                print(f'WARNING: Target {obj_name} not found in the database')
                continue

            if not spectrum_file_path or not os.path.exists(spectrum_file_path):
                print(f'WARNING: Spectrum file {spectrum_file_path} not found for target {obj_name}.')
                continue

            # Update plot and ensure tides_spec
            generate_spectrum_plot(target, spectrum_file_path)
            print(f'Successfully updated plots for target {target.name}.')
            tides_specid = self._ensure_tides_spec(target, spectrum_file_path)
            if tides_specid is None:
                tides_specid = self._compute_tides_specid(target.id, Path(spectrum_file_path))
            self._assign_specid_to_all_pipelines(target, tides_specid)

            # Auto classification
            if auto_class:
                if auto_class_subclass:
                    exists = TidesClassSubClass.objects.filter(sub_class=auto_class_subclass).exists()
                    if not exists:
                        print(f"WARNING: Subclass '{auto_class_subclass}' not found in TidesClassSubClass "
                              f"for target {target.name}.")
                self._upsert_auto_classification(
                    target, tides_specid, auto_class, auto_class_subclass, auto_class_prob, source_version='pipeline'
                )
            else:
                print(f'WARNING: No auto classification found for target {target.name}')
