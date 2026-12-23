"""
TNS classification reporting.

Run with every release (services.run_release) and on its own with
`manage.py tns_report`. Settings: settings.TNS (from the environment).

Which targets are reported
--------------------------
Released targets with a public classification, tagged 'human classification
ok' or 'auto classification ok', and not tagged 'human classification unsure'.
A target is sent once per classification: again only if its TNS type or
redshift changes (TNS keeps every report it receives).

Where the TNS name comes from, in order
---------------------------------------
1. A name already found for this TNS server (TnsName).
2. tides_cand.survey_identifiers['TNS'], copied by the pipeline from the
   ingest database (survey 9 = TNS).
3. A TNS cone search (SEARCH_RADIUS_ARCSEC) with the bot credentials. Exactly
   one match is used; none or several means the target is skipped.
Targets without a TNS name are skipped and listed, never reported as new.

Modes (TNS_MODE)
----------------
off      nothing at all.
dry_run  reports are built and logged in TnsReport (outcome 'dry_run'); nothing
         is sent. The read-only name search still runs if credentials are set.
live     reports are sent. Refused while any credential/ID is missing, and
         against the real TNS unless TNS_ALLOW_PRODUCTION=true.

Before going live, CHECK: the TiDES class -> TNS type ids below, and the report
field names, against TNS's own bulk-report documentation (try in the sandbox).
"""

import json
import logging
import os
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from custom_code.models import (
    DutyRota, HumanClassification, PipelineClassificationGlobal, TargetTag,
    TidesSpec, TidesTarget, TnsName, TnsReport,
)

log = logging.getLogger(__name__)

PRODUCTION_HOST = 'www.wis-tns.org'
TIMEOUT = 30
HUMAN_OK = 'human classification ok'
AUTO_OK = 'auto classification ok'
HUMAN_UNSURE = 'human classification unsure'

# DRAFT: TiDES class (TidesClass.name) -> TNS object type id.
# Every id must be checked against TNS's object-type list before going live.
# Classes left out (SNId, SNIe, KN, LRN, LBV, Other, ...) are skipped until a
# confirmed id is added here.
TIDESCLASS_TO_TNS_OBJTYPE = {
    'SN': 1,        # SN
    'SNI': 2,       # SN I
    'SNIa': 3,      # SN Ia
    'SNIb': 4,      # SN Ib
    'SNIc': 5,      # SN Ic
    'SNIbc': 6,     # SN Ib/c
    'SNII': 10,     # SN II
    'SLSN-I': 18,   # SLSN-I
    'SLSN-II': 19,  # SLSN-II
    'TDE': 120,     # TDE
    'AGN': 29,      # AGN
}

SPECTYPE_OBJECT = 1  # TNS spectrum type "Object"


class TnsConfigError(Exception):
    pass


def _cfg():
    return getattr(settings, 'TNS', {})


def _has_credentials(cfg):
    return all(cfg.get(k) for k in ('BOT_ID', 'BOT_NAME', 'API_KEY'))


def check_live_config(cfg):
    """Raise TnsConfigError unless everything live mode needs is set."""
    missing = [f'TNS_{k}' for k in ('BOT_ID', 'BOT_NAME', 'API_KEY', 'GROUP_ID', 'INSTRUMENT_ID')
               if not cfg.get(k)]
    if missing:
        raise TnsConfigError(f"TNS_MODE=live but not set: {', '.join(missing)}")
    if urlparse(cfg['URL']).hostname == PRODUCTION_HOST and not cfg.get('ALLOW_PRODUCTION'):
        raise TnsConfigError('Refusing to send to the real TNS: set TNS_ALLOW_PRODUCTION=true')


# ---------------------------------------------------------------------------
# TNS API
# ---------------------------------------------------------------------------

class TnsClient:
    def __init__(self, cfg):
        self.url = cfg['URL'].rstrip('/')
        self.api_key = cfg.get('API_KEY', '')
        marker = {'tns_id': int(cfg['BOT_ID']) if str(cfg.get('BOT_ID', '')).isdigit() else cfg.get('BOT_ID'),
                  'type': 'bot', 'name': cfg.get('BOT_NAME', '')}
        self.headers = {'User-Agent': 'tns_marker' + json.dumps(marker, separators=(',', ':'))}

    def _post(self, path, data, files=None):
        return requests.post(f'{self.url}{path}', headers=self.headers,
                             data={'api_key': self.api_key, **data}, files=files, timeout=TIMEOUT)

    def search(self, ra, dec, radius_arcsec):
        """TNS object names within radius of (ra, dec). Raises on HTTP errors."""
        resp = self._post('/api/get/search', {'data': json.dumps(
            {'ra': ra, 'dec': dec, 'radius': radius_arcsec, 'units': 'arcsec'})})
        resp.raise_for_status()
        reply = resp.json().get('data') or []
        if isinstance(reply, dict):  # some replies wrap the list
            reply = reply.get('reply') or []
        return [r.get('objname') for r in reply if r.get('objname')]

    def upload_file(self, path):
        with open(path, 'rb') as fh:
            resp = self._post('/api/file-upload', {}, files={'files[0]': (os.path.basename(path), fh)})
        resp.raise_for_status()
        data = resp.json().get('data')
        return data[0] if isinstance(data, list) and data else os.path.basename(path)

    def send_report(self, report):
        return self._post('/api/bulk-report', {'data': json.dumps(report)})


# ---------------------------------------------------------------------------
# Selection and report building
# ---------------------------------------------------------------------------

def eligible_targets():
    return (
        TidesTarget.objects
        .filter(released=True, public_classification__isnull=False,
                target_tags__tag__name__in=[HUMAN_OK, AUTO_OK])
        .exclude(target_tags__tag__name=HUMAN_UNSURE)
        .select_related('public_classification', 'public_classification__tidesclass')
        .distinct()
        .order_by('name')
    )


def _survey_identifier_tns(target):
    """tides_cand.survey_identifiers['TNS'], or None (also if the column is missing)."""
    try:
        with transaction.atomic():  # savepoint: a missing column must not poison the transaction
            with connection.cursor() as cur:
                cur.execute('SELECT survey_identifiers FROM tides_cand WHERE tides_id = %s', [target.pk])
                row = cur.fetchone()
    except Exception:
        return None
    ids = row[0] if row else None
    if isinstance(ids, str):
        try:
            ids = json.loads(ids)
        except ValueError:
            return None
    return (ids or {}).get('TNS') if isinstance(ids, dict) else None


def _bare_name(name):
    """'SN 2026abc' / 'AT2026abc' -> '2026abc' (TNS 'name' fields take no prefix)."""
    name = str(name).strip()
    for prefix in ('SN', 'AT'):
        if name.upper().startswith(prefix) and name[len(prefix):].strip()[:1].isdigit():
            return name[len(prefix):].strip()
    return name


def resolve_tns_name(target, cfg, client):
    """(name, None) or (None, reason)."""
    url = cfg['URL']
    cached = TnsName.objects.filter(tides=target, tns_url=url).first()
    if cached:
        return cached.tns_name, None

    from_ingest = _survey_identifier_tns(target)
    if from_ingest:
        TnsName.objects.get_or_create(tides=target, tns_url=url, defaults={
            'tns_name': _bare_name(from_ingest), 'source': TnsName.SOURCE_SURVEY_IDS})
        return _bare_name(from_ingest), None

    if client is None:
        return None, 'no TNS name (cone search needs TNS_BOT_ID/BOT_NAME/API_KEY)'
    if target.ra is None or target.dec is None:
        return None, 'no TNS name (no position)'
    names = client.search(target.ra, target.dec, cfg.get('SEARCH_RADIUS_ARCSEC', 2.0))
    if len(names) != 1:
        return None, f'not on TNS within {cfg.get("SEARCH_RADIUS_ARCSEC", 2.0)}"' if not names \
            else f'ambiguous TNS match ({", ".join(names)})'
    TnsName.objects.get_or_create(tides=target, tns_url=url, defaults={
        'tns_name': _bare_name(names[0]), 'source': TnsName.SOURCE_CONE_SEARCH})
    return _bare_name(names[0]), None


def _confirmation_tag(target, pc):
    name = HUMAN_OK if pc.source == pc.SOURCE_HUMAN else AUTO_OK
    return (TargetTag.objects.filter(tides=target, tag__name=name).first()
            or TargetTag.objects.filter(tides=target, tag__name__in=[HUMAN_OK, AUTO_OK]).first())


def _classifier(target, pc, cfg):
    """Names on the duty rota the day the classification was confirmed."""
    tag = _confirmation_tag(target, pc)
    day = timezone.localdate(tag.created) if tag and tag.created else timezone.localdate()
    names = DutyRota.names_on(day)
    return ', '.join(names) if names else cfg.get('DEFAULT_CLASSIFIER', 'TiDES collaboration')


def _report_spectrum(target, pc):
    """The spectrum the public classification is based on (latest as fallback)."""
    specid = None
    if pc.source == pc.SOURCE_HUMAN:
        human = HumanClassification.objects.filter(tides_id=target.pk).order_by('-created').first()
        specid = human.spectrum_id if human else None
    else:
        auto = PipelineClassificationGlobal.objects.filter(tides=target).order_by('-id').first()
        specid = getattr(auto, 'tides_specid', None) if auto else None
    spec = TidesSpec.objects.filter(pk=specid).first() if specid else None
    return spec or TidesSpec.objects.filter(tides=target).order_by('-obs_date', '-tides_specid').first()


def _exptime(spec):
    info = spec.additional_info or {}
    for key in ('EXPTIME', 'EXP_TIME', 'exptime', 'TEXPTIME'):
        if info.get(key) not in (None, ''):
            return str(info[key])
    return ''


def build_report(target, tns_name, cfg):
    """(report dict, details) or (None, reason)."""
    pc = target.public_classification
    class_name = pc.tidesclass.name if pc.tidesclass_id and pc.tidesclass else pc.sn_type
    objtypeid = TIDESCLASS_TO_TNS_OBJTYPE.get(class_name or '')
    if objtypeid is None:
        return None, f'no TNS type mapped for class {class_name!r}'
    spec = _report_spectrum(target, pc)
    if spec is None or not spec.filepath:
        return None, 'no spectrum file'

    redshift = f'{pc.z:.4f}' if pc.z is not None else ''
    classifier = _classifier(target, pc, cfg)
    placeholder = lambda k: str(cfg.get(k) or f'<TNS_{k} not set>')
    report = {'classification_report': {'0': {
        'name': tns_name,
        'classifier': classifier,
        'objtypeid': str(objtypeid),
        'redshift': redshift,
        'groupid': placeholder('GROUP_ID'),
        'remarks': f"TiDES/4MOST {'human' if pc.source == pc.SOURCE_HUMAN else 'pipeline'} classification"
                   + (f' ({pc.tidesclass_subclass.sub_class})' if pc.tidesclass_subclass_id and pc.tidesclass_subclass else ''),
        'spectra': {'spectra-group': {'0': {
            'obsdate': spec.obs_date.strftime('%Y-%m-%d %H:%M:%S') if spec.obs_date else '',
            'instrumentid': placeholder('INSTRUMENT_ID'),
            'exptime': _exptime(spec),
            'observer': cfg.get('OBSERVER', '4MOST'),
            'reducer': cfg.get('REDUCER', 'TiDES'),
            'spectypeid': str(SPECTYPE_OBJECT),
            'ascii_file': os.path.basename(spec.filepath),
            'fits_file': '',
            'remarks': '',
        }}},
    }}}
    return report, {'objtypeid': objtypeid, 'redshift': redshift, 'classifier': classifier, 'spec': spec}


def _already_sent(target, cfg, objtypeid, redshift):
    last = (TnsReport.objects.filter(tides=target, tns_url=cfg['URL'], outcome=TnsReport.OUTCOME_SENT)
            .order_by('-created').first())
    return bool(last and last.objtypeid == objtypeid and last.redshift == redshift)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run_tns_reporting(force_dry_run=False, record=True):
    """
    Report eligible released targets to TNS according to TNS_MODE.

    force_dry_run: build reports but never send, whatever TNS_MODE says.
    record:        log dry-run reports in TnsReport (False for previews).

    Returns a summary dict: mode, reported/dry_run/already_sent target names,
    skipped {reason: [names]}, errors [str].
    """
    cfg = _cfg()
    mode = (cfg.get('MODE') or 'off').lower()
    if mode not in ('off', 'dry_run', 'live'):
        return {'mode': mode, 'errors': [f'Unknown TNS_MODE {mode!r}; nothing done']}
    if force_dry_run and mode == 'live':
        mode = 'dry_run'
    summary = {'mode': mode, 'url': cfg.get('URL'), 'sent': [], 'dry_run': [],
               'already_sent': [], 'skipped': {}, 'errors': []}
    if mode == 'off':
        return summary
    if mode == 'live':
        check_live_config(cfg)  # raises TnsConfigError

    from custom_code.services import RELEASE_LOCK_ID
    with connection.cursor() as cur:  # same lock as releases (re-entrant in one session)
        cur.execute('SELECT pg_try_advisory_lock(%s)', [RELEASE_LOCK_ID])
        if not cur.fetchone()[0]:
            summary['errors'].append('A release or TNS run is already in progress')
            return summary
    try:
        client = TnsClient(cfg) if _has_credentials(cfg) else None
        for target in eligible_targets():
            _report_one(target, cfg, mode, client, summary, record)
            if any(e.startswith('stopped:') for e in summary['errors']):
                break
    finally:
        with connection.cursor() as cur:
            cur.execute('SELECT pg_advisory_unlock(%s)', [RELEASE_LOCK_ID])
    return summary


def _skip(summary, reason, target):
    summary['skipped'].setdefault(reason, []).append(target.name)


def _report_one(target, cfg, mode, client, summary, record):
    # Build first: an unmappable class or a missing spectrum needs no TNS lookup
    report, details = build_report(target, '', cfg)
    if report is None:
        return _skip(summary, details, target)

    try:
        tns_name, reason = resolve_tns_name(target, cfg, client)
    except requests.RequestException as e:
        summary['errors'].append(f'stopped: TNS search failed ({e})')
        return
    if reason:
        return _skip(summary, reason, target)
    report['classification_report']['0']['name'] = tns_name

    if _already_sent(target, cfg, details['objtypeid'], details['redshift']):
        summary['already_sent'].append(target.name)
        return

    log_kwargs = dict(tides=target, mode=mode, tns_url=cfg['URL'], tns_name=tns_name,
                      objtypeid=details['objtypeid'], redshift=details['redshift'],
                      classifier=details['classifier'], spectrum_id=details['spec'].pk)

    if mode == 'dry_run':
        last = (TnsReport.objects.filter(tides=target, tns_url=cfg['URL'], outcome=TnsReport.OUTCOME_DRY_RUN)
                .order_by('-created').first())
        if record and not (last and last.payload == report):  # log only new or changed reports
            TnsReport.objects.create(payload=report, outcome=TnsReport.OUTCOME_DRY_RUN, **log_kwargs)
        summary['dry_run'].append(f'{target.name} → {tns_name}')
        return

    # live
    try:
        uploaded = client.upload_file(details['spec'].filepath)
        report['classification_report']['0']['spectra']['spectra-group']['0']['ascii_file'] = uploaded
        resp = client.send_report(report)
    except (requests.RequestException, OSError) as e:
        TnsReport.objects.create(payload=report, outcome=TnsReport.OUTCOME_ERROR,
                                 response_text=str(e)[:4000], **log_kwargs)
        summary['errors'].append(f'stopped: {target.name}: {e}')
        return

    try:
        body = resp.json()
    except ValueError:
        body = {}
    report_id = str(((body.get('data') or {}) if isinstance(body.get('data'), dict) else {}).get('report_id') or '')
    if resp.ok and report_id:
        outcome = TnsReport.OUTCOME_SENT
        summary['sent'].append(f'{target.name} → {tns_name} (report {report_id})')
    else:
        outcome = TnsReport.OUTCOME_REJECTED
        summary['errors'].append(f'{target.name}: TNS answered {resp.status_code}')
    TnsReport.objects.create(payload=report, outcome=outcome, status_code=resp.status_code,
                             response_text=resp.text[:4000], report_id=report_id, **log_kwargs)
    if resp.status_code == 429:
        summary['errors'].append('stopped: TNS rate limit (429)')


def format_summary(summary):
    """Human-readable lines for command output and messages."""
    if not summary:
        return []
    mode = summary.get('mode')
    lines = [f"TNS ({mode}, {summary.get('url', '')}):"]
    if mode == 'off':
        return [f'TNS reporting is off (TNS_MODE=off)']
    for key, label in (('sent', 'sent'), ('dry_run', 'would send (dry run)'),
                       ('already_sent', 'already sent, unchanged')):
        items = summary.get(key) or []
        if items:
            lines.append(f'  {label}: {len(items)}')
            lines += [f'    {i}' for i in items]
    for reason, names in (summary.get('skipped') or {}).items():
        lines.append(f'  skipped, {reason}: {len(names)}')
        lines += [f'    {n}' for n in names]
    for e in summary.get('errors') or []:
        lines.append(f'  ERROR: {e}')
    if len(lines) == 1:
        lines.append('  nothing to report')
    return lines
