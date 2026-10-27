"""Review-gated, all-or-rollback onboarding for explicitly named students.

Use the existing single-student prepare/draft stages, then build a batch.
A manifest binds every candidate's bytes; registration additionally requires
its SHA-256 and the complete, exact list of user-authorized full names.
No network calls. Never activates annual event candidates.
"""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path

from momotalk import student_pipeline as sp
from momotalk.student_registry import groups, valid_key


def _member_path(base, value):
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise sp.PipelineError('Batch members must use relative file paths.')
    path = (Path(base) / value).resolve()
    if not sp._inside(path, base):
        raise sp.PipelineError('Batch member escapes the review directory.')
    return path


def _load_manifest(path):
    path = Path(path).resolve()
    if path.stat().st_size > sp.MAX_SOURCE_BYTES:
        raise sp.PipelineError('Batch manifest is too large.')
    blob = path.read_bytes()
    data = json.loads(blob)
    if not isinstance(data, dict) or not isinstance(data.get('students'), list) or not data['students']:
        raise sp.PipelineError('A nonempty students list is required.')
    candidates, blobs, seen = [], [], set()
    for item in data['students']:
        if not isinstance(item, dict):
            raise sp.PipelineError('Invalid manifest member.')
        cp = _member_path(path.parent, item.get('candidate'))
        if cp in seen:
            raise sp.PipelineError('Duplicate candidate file.')
        seen.add(cp)
        if cp.stat().st_size > sp.MAX_SOURCE_BYTES:
            raise sp.PipelineError('Candidate is too large.')
        raw = cp.read_bytes()
        if hashlib.sha256(raw).hexdigest() != item.get('sha256'):
            raise sp.PipelineError('Candidate changed after batch review: ' + cp.name)
        candidate = json.loads(raw)
        if not isinstance(candidate, dict) or not isinstance(candidate.get('request'), dict):
            raise sp.PipelineError('Candidate and request must be objects.')
        request = candidate['request']
        if item.get('name') != request.get('requested_name') or item.get('key') != request.get('key'):
            raise sp.PipelineError('Manifest identity differs from candidate request.')
        candidates.append(candidate)
        blobs.append(raw)
    return data, candidates, blobs, hashlib.sha256(blob).hexdigest()


def validate_batch(candidates, project):
    """Pending references are limited to this explicitly enumerated batch."""
    if not isinstance(candidates, list) or not candidates:
        return {'ok': False, 'errors': ['Nonempty batch required.'], 'warnings': []}
    errors, warnings = [], []
    keys, names, short_names = [], [], []
    for c in candidates:
        if not isinstance(c, dict) or not isinstance(c.get('student'), dict) or not isinstance(c.get('request'), dict) or not isinstance(c.get('ui'), dict):
            errors.append('Malformed candidate.'); continue
        keys.append(c['student'].get('key'))
        names.append(c['request'].get('requested_name'))
        short_names.append(c['student'].get('name'))
    if errors:
        return {'ok': False, 'errors': errors, 'warnings': warnings}
    if any(not valid_key(k) for k in keys): errors.append('Invalid key in batch.')
    if any(not isinstance(n, str) or not n for n in names + short_names): errors.append('Missing names in batch.')
    if errors:
        return {'ok': False, 'errors': errors, 'warnings': warnings}
    for label, values in [('key', keys), ('full name', names), ('short name', short_names)]:
        if len(set(values)) != len(values): errors.append('Duplicate ' + label + ' in batch.')
    for c in candidates:
        result = sp.validate_candidate(c, project, pending_keys=keys)
        prefix = c['student']['key'] + ': '
        errors.extend(prefix + e for e in result['errors'])
        warnings.extend(prefix + w for w in result['warnings'])
    return {'ok': not errors, 'errors': errors, 'warnings': warnings}


def build_batch(spec_path, project):
    """spec: {students: [{request: 'key/request.json', draft: 'key/draft.json'}]}.

    All files stay inside one review directory. Builds review files only.
    """
    spec_path = Path(spec_path).resolve()
    sp._staging_allowed(spec_path.parent, project)
    spec = sp._json(spec_path)
    items = spec.get('students') if isinstance(spec, dict) else None
    if not isinstance(items, list) or not items:
        raise sp.PipelineError('A nonempty students list is required.')
    pairs = [(_member_path(spec_path.parent, item['request']),
              _member_path(spec_path.parent, item['draft'])) for item in items]
    keys = [sp._json(req).get('key') for req, _ in pairs]
    if any(not valid_key(k) for k in keys) or len(set(keys)) != len(keys):
        raise sp.PipelineError('Explicit, unique, valid request keys required.')
    parents = [r.parent for r, _ in pairs]
    if len(set(parents)) != len(parents):
        raise sp.PipelineError('Each student needs a separate review folder.')
    manifest = {'schema_version': 1, 'status': 'pending_review', 'students': []}
    candidates = []
    for req, draft in pairs:
        result = sp.build_candidate(req, draft, project, pending_keys=keys)
        cp = Path(result['candidate'])
        candidate = sp._json(cp)
        candidates.append(candidate)
        manifest['students'].append({'key': candidate['student']['key'],
            'name': candidate['request']['requested_name'],
            'candidate': cp.relative_to(spec_path.parent).as_posix(),
            'sha256': result['sha256']})
    report = validate_batch(candidates, project)
    manifest_path = spec_path.parent / 'batch_manifest.json'
    sp._dump(manifest_path, manifest)
    sp._dump(spec_path.parent / 'batch_validation.json', report)
    return {'manifest': str(manifest_path), 'sha256': sp.checksum(manifest_path),
            'validation': report, 'registered': []}


def register_batch(manifest_path, project, approve_names, review_sha256):
    project = Path(project).resolve()
    manifest, candidates, blobs, digest = _load_manifest(manifest_path)
    if not review_sha256 or digest != review_sha256:
        raise sp.PipelineError('Reviewed manifest SHA-256 does not match.')
    requested = [c['request']['requested_name'] for c in candidates]
    if not isinstance(approve_names, (list, tuple)) or len(approve_names) != len(requested) or set(approve_names) != set(requested):
        raise sp.PipelineError('Approve exactly every requested full name, without extras or omissions.')
    lock = project / '.student-registration.lock'
    try:
        lock.mkdir()
    except FileExistsError:
        raise sp.PipelineError('Another registration lock exists; inspect it first.') from None
    try:
        result = validate_batch(candidates, project)
        if not result['ok']:
            raise sp.PipelineError('Batch rejected: ' + '; '.join(result['errors']))
        dialogues = sp._json(project / 'data/dialogues.json')
        gp = project / 'data/student_groups.json'
        gs = sp._json(gp) if gp.exists() else {'schema_version': 1, 'groups': groups(project)}
        outputs = {}
        for c in candidates:
            key = c['student']['key']
            outputs['prompts/' + key + '.json'] = c['student']
            dialogues['characters'][key] = c['ui']
            gs['groups'].setdefault(c['group'], []).append(key)
        outputs.update({'data/dialogues.json': dialogues, 'data/student_groups.json': gs})
        if any(not sp._inside(project / rel, project) for rel in outputs):
            raise sp.PipelineError('Output path escapes project.')
        stamp = dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        backup = project / 'student_backups' / (stamp + '_batch')
        if not sp._inside(backup, project):
            raise sp.PipelineError('Backup path escapes project.')
        backup.mkdir(parents=True)
        previous = {}
        for rel in outputs:
            path = project / rel
            previous[rel] = path.read_bytes() if path.exists() else None
            if previous[rel] is not None:
                bp = backup / rel
                bp.parent.mkdir(parents=True, exist_ok=True)
                bp.write_bytes(previous[rel])
        sp._dump(backup / 'approved_manifest.json', manifest)
        for c, raw in zip(candidates, blobs):
            (backup / (c['student']['key'] + '_approved_candidate.json')).write_bytes(raw)
        journal = {'state': 'prepared', 'sha256': digest,
                   'names': requested, 'files': list(outputs),
                   'previously_absent': [k for k, v in previous.items() if v is None]}
        sp._dump(backup / 'journal.json', journal)
        try:
            for rel, value in outputs.items():
                sp._atomic_bytes(project / rel, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
            journal['state'] = 'committed'
            sp._dump(backup / 'journal.json', journal)
        except Exception:
            # Normal write failures are recoverable. If rollback also fails,
            # leave the backup and prepared journal for manual recovery.
            for rel, data in previous.items():
                if data is None: (project / rel).unlink(missing_ok=True)
                else: sp._atomic_bytes(project / rel, data)
            journal['state'] = 'rolled_back'
            sp._dump(backup / 'journal.json', journal)
            raise
        return {'registered': [c['student']['key'] for c in candidates],
                'backup': str(backup), 'restart_required': True,
                'annual_events_activated': 0}
    finally:
        lock.rmdir()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, default=Path(sp.get_base_dir()))
    sub = parser.add_subparsers(dest='action', required=True)
    p = sub.add_parser('build'); p.add_argument('spec', type=Path)
    p = sub.add_parser('validate'); p.add_argument('manifest', type=Path)
    p = sub.add_parser('register'); p.add_argument('manifest', type=Path)
    p.add_argument('--approve-name', action='append', required=True)
    p.add_argument('--review-sha256', required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == 'build': value = build_batch(args.spec, args.project)
        elif args.action == 'validate': value = validate_batch(_load_manifest(args.manifest)[1], args.project)
        else: value = register_batch(args.manifest, args.project, args.approve_name, args.review_sha256)
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0 if value.get('validation', value).get('ok', True) else 1
    except (sp.PipelineError, OSError, ValueError, TypeError, KeyError) as exc:
        print('ERROR: ' + str(exc)); return 2


if __name__ == '__main__':
    raise SystemExit(main())
