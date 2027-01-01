from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import ValidationError

from src.tasks import material_catalog
from src.tasks.company_statements import catalog as c
from src.tasks.financial_reports import meeting_catalog as meetings
from src.tasks.ir_public_events import catalog as public


class StatementCatalogTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.reading = self.material('全文.pdf', 'reading')
        self.extra = self.material('附件.html', 'attachment')
        review = 'records/reviews/demo/check.md'
        self.put(review, '已核公司官方全文和关联附件')
        self.event = dict(event_id='issuer-1', company='甲', display_name='甲公司', ticker=None,
                          title='公司声明', event_date='2026-12-22', latest_added_date='2027-01-01',
                          source_url='https://example.com/statement.pdf', source_label='公司官网',
                          limitations=None, review_paths=[review], materials=[self.reading, self.extra])
        self.data = dict(schema_version='1.0.0', updated_on='2027-01-01', summary_md='已核全文',
                         events=[self.event], notes_md='附件仅供参考。')

    def put(self, name, text):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def material(self, filename, kind):
        name = f'1财报/甲/研究参考/{filename}'
        return dict(kind=kind, path=name, label=filename, source='提供方', version='原件',
                    sha256=material_catalog.digest(self.put(name, filename)), audio_sha256=None,
                    preferred=True if kind == 'reading' else None,
                    preference_basis='公司发布全文' if kind == 'reading' else None)

    def test_read_publication_and_scope(self):
        other = self.material('另一份.html', 'reading')
        self.data['events'].append(dict(self.event, event_id='issuer-2', materials=[other]))
        checks = c.publish(self.data, 'new', self.root)
        self.assertEqual(c.read_catalog(self.root), (self.data, checks))
        self.assertEqual((checks['events'], checks['materials'], checks['local_links']), (2, 3, 3))
        self.assertIn('2 份声明', (self.root / c.VIEW).read_text())
        self.assertFalse((self.root / public.CATALOG).exists())
        self.assertFalse((self.root / meetings.CATALOG).exists())
        (self.root / other['path']).write_text('变更')
        result, scoped = c.read_catalog(self.root, event_ids=['issuer-1', 'unknown'])
        self.assertEqual(result, dict(self.data, events=[self.event], summary_md='', notes_md=''))
        self.assertEqual(scoped['verified_event_ids'], ['issuer-1'])
        self.assertEqual(scoped['json_sha256'], checks['json_sha256'])
        with self.assertRaisesRegex(ValueError, '文件版本'):
            c.read_catalog(self.root)
        (self.root / self.event['review_paths'][0]).unlink()
        with self.assertRaisesRegex(ValueError, '资料缺失'):
            c.read_catalog(self.root, event_ids=['issuer-1'])

    def test_readings_and_attachments(self):
        other = self.material('旧版.html', 'reading')
        for materials in ([self.extra], [self.reading, other], [dict(self.reading, preferred=False)],
                          [dict(self.reading, preference_basis=None)],
                          [dict(self.reading, audio_sha256='a' * 64)],
                          [self.reading, dict(other, kind='audio')],
                          [self.reading, dict(self.extra, preferred=True, preference_basis='附件')]):
            with self.subTest(materials=materials), self.assertRaises(ValidationError):
                c.publish(dict(self.data, events=[dict(self.event, materials=materials)]), 'new', self.root)
        for changes in (dict(meeting_kind='年度股东大会'), dict(event_date=None),
                        dict(source_url='https://user:pwd@example.org/file')):
            with self.subTest(changes=changes), self.assertRaises((ValidationError, ValueError)):
                c.publish(dict(self.data, events=[dict(self.event, **changes)]), 'new', self.root)
        self.assertFalse((self.root / c.VIEW).exists())
        self.event['materials'].append(dict(other, preferred=False, preference_basis=None))
        c.publish(self.data, 'new', self.root)

    def test_all_writers_and_readers_reject_id_conflicts(self):
        for peer in (public, meetings):
            with self.subTest(peer=peer):
                p = self.put(peer.CATALOG, json.dumps(self.data))
                with self.assertRaisesRegex(ValueError, 'ID 冲突'):
                    c.publish(self.data, 'new', self.root)
                p.unlink()
        c.publish(self.data, 'new', self.root)
        self.put(public.FOLLOWUP, json.dumps({'events': {'issuer-1': self.event}}))
        with self.assertRaisesRegex(ValueError, 'ID 冲突'):
            public.publish(self.data, 'new', self.root)
        self.put(meetings.CATALOG, json.dumps(self.data))
        with self.assertRaisesRegex(ValueError, 'ID 冲突'):
            c.read_catalog(self.root, event_ids=[])

    def test_same_id_is_committed_only_once_across_catalogs(self):
        self.put(public.FOLLOWUP, json.dumps({'events': {'issuer-1': self.event}}))
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(module.publish, self.data, 'new', self.root) for module in (public, c)]
        errors = [job.exception() for job in jobs if job.exception()]
        self.assertEqual(len(errors), 1)
        self.assertRegex(str(errors[0]), 'ID 冲突')
        owner, = [module for module in (public, c) if (self.root / module.CATALOG).exists()]
        self.assertEqual(owner.read_catalog(self.root)[0], self.data)

    def test_statements_do_not_require_meeting_tracking(self):
        self.put(public.FOLLOWUP, json.dumps({'events': {'issuer-1': self.event}}))
        self.put(material_catalog.MEETING_TRACKING, 'unavailable')
        public.publish(self.data, 'new', self.root)
        statement = dict(self.data, events=[dict(self.event, event_id='issuer-2')])
        c.publish(statement, 'new', self.root)
        self.assertEqual(public.read_catalog(self.root)[0], self.data)
        self.assertEqual(c.read_catalog(self.root)[0], statement)

    def test_no_replay_on_partial_write_or_transfer(self):
        with patch.object(material_catalog, 'write_json', side_effect=OSError), self.assertRaises(OSError):
            c.publish(self.data, 'new', self.root)
        with self.assertRaises(FileNotFoundError):
            c.read_catalog(self.root)
        view_hash = material_catalog.digest(self.root / c.VIEW)
        with self.assertRaisesRegex(ValueError, '复现'):
            c.publish(dict(self.data, notes_md='另一个版本'), view_hash, self.root)
        saved = c.publish(self.data, view_hash, self.root)
        with self.assertRaisesRegex(ValueError, '重读'):
            c.publish(self.data, 'new', self.root)
        with patch.object(material_catalog, 'write_json', side_effect=AssertionError):
            self.assertEqual(c.publish(self.data, saved['json_sha256'], self.root), saved)
        self.put(material_catalog.TRANSFER, '{}')
        with self.assertRaisesRegex(ValueError, '移交未完成'):
            c.read_catalog(self.root)
        with self.assertRaisesRegex(ValueError, '移交未完成'):
            c.publish(self.data, saved['json_sha256'], self.root)
