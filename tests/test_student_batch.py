"""Real four-student candidates are tested ONLY against isolated temporary projects."""
import copy
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from momotalk import student_batch as sb, student_pipeline as sp
from momotalk.student_registry import roster
from momotalk.paths import get_base_dir

ROOT = Path(get_base_dir())
KEYS = ('yuuka', 'noa', 'koyuki', 'rio')
SOURCE = ROOT / 'student_review/seminar_20260923'

class BatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'project'
        (self.root / 'data').mkdir(parents=True); (self.root / 'prompts').mkdir()
        for rel in ('data/dialogues.json', 'data/student_groups.json', 'data/places.json'):
            sp._dump(self.root / rel, sp._json(ROOT / rel))
        d = sp._json(self.root / 'data/dialogues.json')
        for key in KEYS: d['characters'].pop(key, None)
        sp._dump(self.root / 'data/dialogues.json', d)
        g = sp._json(self.root / 'data/student_groups.json')
        g['groups'] = {k: [x for x in v if x not in KEYS] for k,v in g['groups'].items()}
        sp._dump(self.root / 'data/student_groups.json', g)
        for key in d['characters']:
            shutil.copyfile(ROOT / ('prompts/' + key + '.json'), self.root / ('prompts/' + key + '.json'))
        self.out = Path(self.tmp.name) / 'review'
        shutil.copytree(SOURCE, self.out)
        self.manifest = self.out / 'batch_manifest.json'
        _, self.candidates, _, self.digest = sb._load_manifest(self.manifest)
        self.names = [c['request']['requested_name'] for c in self.candidates]
        self.before = {p.relative_to(self.root).as_posix(): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}

    def assert_production_unchanged(self):
        for rel, raw in self.before.items(): self.assertEqual(raw, (self.root / rel).read_bytes(), rel)
        for key in KEYS: self.assertFalse((self.root / ('prompts/' + key + '.json')).exists())

    def register(self):
        return sb.register_batch(self.manifest, self.root, self.names, self.digest)

    def test_pending_peers_validate_only_as_explicit_batch(self):
        self.assertTrue(sb.validate_batch(self.candidates, self.root)['ok'])
        result = sp.validate_candidate(self.candidates[0], self.root)
        self.assertFalse(result['ok'])
        self.assertTrue(any('unregistered companion' in x for x in result['errors']))
        self.assert_production_unchanged()

    def test_build_is_review_only(self):
        result = sb.build_batch(self.out / 'batch_spec.json', self.root)
        self.assertTrue(result['validation']['ok']); self.assertEqual([], result['registered'])
        self.assert_production_unchanged()

    def test_batch_registration_adds_exactly_four(self):
        result = self.register()
        self.assertEqual(list(KEYS), result['registered'])
        self.assertEqual(set(roster(ROOT)), set(roster(self.root)))
        for key in KEYS:
            self.assertEqual(sp._json(ROOT / ('prompts/' + key + '.json')), sp._json(self.root / ('prompts/' + key + '.json')))
        for rel, raw in self.before.items():
            if rel.startswith('prompts/'): self.assertEqual(raw, (self.root / rel).read_bytes())
        self.assertEqual(0, result['annual_events_activated'])
        self.assertEqual('committed', sp._json(Path(result['backup']) / 'journal.json')['state'])

    def test_wrong_manifest_hash_rejected(self):
        with self.assertRaises(sp.PipelineError): sb.register_batch(self.manifest, self.root, self.names, 'bad')
        self.assert_production_unchanged()

    def test_missing_name_rejected(self):
        with self.assertRaises(sp.PipelineError): sb.register_batch(self.manifest, self.root, self.names[:-1], self.digest)
        self.assert_production_unchanged()

    def test_extra_name_rejected(self):
        with self.assertRaises(sp.PipelineError): sb.register_batch(self.manifest, self.root, self.names + ['not_requested'], self.digest)
        self.assert_production_unchanged()

    def test_abbreviated_name_rejected(self):
        names = self.names[:]; names[0] = self.candidates[0]['student']['name']
        with self.assertRaises(sp.PipelineError): sb.register_batch(self.manifest, self.root, names, self.digest)
        self.assert_production_unchanged()

    def test_candidate_tamper_rejected(self):
        p = self.out / 'yuuka/candidate.json'; p.write_bytes(p.read_bytes() + b'\n')
        with self.assertRaises(sp.PipelineError): self.register()
        self.assert_production_unchanged()

    def test_duplicate_key_rejected(self):
        candidates = copy.deepcopy(self.candidates); candidates.append(copy.deepcopy(candidates[0]))
        self.assertFalse(sb.validate_batch(candidates, self.root)['ok'])

    def test_duplicate_name_rejected(self):
        candidates = copy.deepcopy(self.candidates)
        candidates[1]['student']['name'] = candidates[0]['student']['name']
        self.assertFalse(sb.validate_batch(candidates, self.root)['ok'])

    def test_unrequested_companion_rejected(self):
        c = copy.deepcopy(self.candidates)
        c[0]['student']['activity']['mon']['15:00']['with'].append('unrequested_student')
        self.assertFalse(sb.validate_batch(c, self.root)['ok'])

    def test_unrequested_remote_rejected(self):
        c = copy.deepcopy(self.candidates)
        c[0]['student']['activity']['wed']['17:00']['remote_with'].append('unrequested_student')
        self.assertFalse(sb.validate_batch(c, self.root)['ok'])

    def test_remote_and_physical_overlap_rejected(self):
        c = copy.deepcopy(self.candidates)
        c[0]['student']['activity']['wed']['17:00']['remote_with'].append('noa')
        self.assertFalse(sb.validate_batch(c, self.root)['ok'])

    def test_changed_requested_identity_rejected(self):
        c = copy.deepcopy(self.candidates); c[0]['request']['requested_name'] = 'not_requested'
        self.assertFalse(sb.validate_batch(c, self.root)['ok'])

    def test_missing_evidence_rejected(self):
        c = copy.deepcopy(self.candidates); c[0]['evidence'] = []
        self.assertFalse(sb.validate_batch(c, self.root)['ok'])

    def test_simulation_cannot_be_canon(self):
        c = copy.deepcopy(self.candidates)
        next(x for x in c[0]['evidence'] if x['field'] == 'activity')['basis'] = 'canon'
        self.assertFalse(sb.validate_batch(c, self.root)['ok'])

    def test_manifest_cannot_escape_review_directory(self):
        m = sp._json(self.manifest); m['students'][0]['candidate'] = '../outside.json'; sp._dump(self.manifest, m)
        with self.assertRaises(sp.PipelineError): sb._load_manifest(self.manifest)
        self.assert_production_unchanged()

    def test_duplicate_candidate_file_rejected(self):
        m = sp._json(self.manifest); m['students'].append(m['students'][0]); sp._dump(self.manifest, m)
        with self.assertRaises(sp.PipelineError): sb._load_manifest(self.manifest)

    def test_existing_student_cannot_be_overwritten(self):
        self.register()
        snapshot = {p.relative_to(self.root).as_posix(): p.read_bytes() for p in (self.root / 'prompts').glob('*.json')}
        with self.assertRaises(sp.PipelineError): self.register()
        for rel, raw in snapshot.items(): self.assertEqual(raw, (self.root / rel).read_bytes())

    def test_partial_write_rolls_back_entire_batch(self):
        original = sp._atomic_bytes; count = [0]
        def fail_once(path, raw):
            count[0] += 1
            if count[0] == 6: raise OSError('injected failure after prompts and roster')
            return original(path, raw)
        with patch.object(sp, '_atomic_bytes', side_effect=fail_once):
            with self.assertRaises(OSError): self.register()
        self.assert_production_unchanged()
        self.assertFalse((self.root / '.student-registration.lock').exists())
        journals = list((self.root / 'student_backups').glob('*/journal.json'))
        self.assertEqual('rolled_back', sp._json(journals[0])['state'])

    def test_concurrent_lock_rejected(self):
        lock = self.root / '.student-registration.lock'; lock.mkdir()
        with self.assertRaises(sp.PipelineError): self.register()
        self.assertTrue(lock.exists()); self.assert_production_unchanged()

    def test_malformed_candidate_rejected_without_writing(self):
        self.assertFalse(sb.validate_batch([{'student': []}], self.root)['ok'])
        self.assert_production_unchanged()
