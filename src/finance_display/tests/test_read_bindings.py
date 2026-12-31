"""Exercise approved input metadata from a published fixture through Generation."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from .. import configuration as config
from ..audit import inspect
from ..fixed_table import Table
from ..generate import Generation
from ..reader import publication
from .fixtures import dump, publish_fixture, uid


class ReadBindingTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        data = self.root / 'data'
        packet = config.loads((config.ROOT / 'schemas/reading-notes/v0.1.0/examples/comparison.json').read_bytes())
        packet['source']['title'] = '虚构公司时点余额及列报单位'
        sid = packet['source']['id']
        row = packet['records'][0]
        period = dict(label='测试余额', instant='2024-12-31T20:00:00Z')
        row['label'] = '测试余额'
        row['context']['period'] = period
        tx = publication.begin(data, 'TEST', {}, '合成测试', initialize=True)
        dump(data/'TEST/raw.json', packet)
        raw_hash = publication.snapshot(data, 'TEST')['TEST/raw.json']
        dump(data/'reading_notes/TEST.json', dict(schema_version='0.1.0', kind='reading_notes',
            subject=packet['subject'], covered_sources=[dict(source_id=sid, content_sha256=raw_hash)],
            notes=[], source_availability=[]))
        judgment = dict(id=uid('adjustment', 7), item='合成已核余额', adjust=False, fact_status='complete',
            amount=None, direction=None, target_record_id=row['id'], note='合成保留', review_ref='合成证据',
            sources=[dict(source_id=sid, name='合成来源', locator='测试表', quote='101')],
            period=dict(basis='instant', label=period['label'], instant='2025-01-01'))
        dump(data/'normalize/TEST.json', dict(schema_version='0.2.0', kind='normalize',
            subject=packet['subject'], records=[judgment]))
        pub = publish_fixture(data, 'TEST', tx['transaction_id'], publication.snapshot(data, 'TEST'),
                              dict(forward='合成', reverse='合成', data_only='合成'))
        self.meta = dict(label=row['label'], unit='USD', scale='millions', currency='USD',
            column_role='reported', measure_role='reported_measure', locator='测试表', sign_meaning='正值')
        candidate = dict(record_id=row['id'], source_id=sid, record_sha256=config.digest(row),
                         basis='合成测试', metadata=self.meta)
        self.mapping = config.loads((config.CONTRACT/'examples/mapping.json').read_bytes())
        self.mapping['publication']['transaction_id'] = pub['transaction_id']
        self.mapping['sources'] = {sid: dict(path='TEST/raw.json', sha256=raw_hash,
            identity_sha256=config.digest(dict(subject=packet['subject'], source=packet['source'])))}
        self.mapping['metrics'] = dict(balance=dict(definition_id='company.balance', kind='stock',
            label=row['label'], meaning='合成余额', unit='money', currency='USD', measurement='余额',
            scope='合并', attribution='合并'))
        self.mapping['bindings'] = dict(balance=dict(metric='balance', state='bound_numeric',
            period=dict(period, kind='instant'), selected_record_id=row['id'], candidates=[candidate],
            basis='合成测试', variant='original'))
        self.normal = config.loads((config.CONTRACT/'examples/normalization.json').read_bytes())
        self.normal.update(publication=self.mapping['publication'], timezone='America/New_York')
        self.normal['formal_normalize']['sha256'] = pub['files']['normalize/TEST.json']
        self.target = dict(layer='balance', state='ready', coverage='all_target_judgments',
            target_period_timezone='Asia/Shanghai', scope='合并', basis='合成原核定日按上海时间',
            judgments=[dict(id=judgment['id'], target_record_id=row['id'], judgment_sha256=config.digest(judgment),
                            use='selected', basis='合成保留')])
        self.normal['targets'] = dict(balance=self.target)
        self.conversion = dict(reported_scale='millions', factor='1000000', basis=row['context']['source_notes'][0])

    def generate(self):
        self.target['mapping'] = dict(binding_id='balance', identity_sha256=config.binding_identity(self.mapping, 'balance'))
        dump(self.root/'config/finance_display/TEST.mapping.json', self.mapping)
        dump(self.root/'config/finance_display/TEST.normalization.json', self.normal)
        generation = Generation(self.root, 'TEST', '2025-02-01', 'America/New_York')
        generation.event = Mock()
        return generation.verify().read().normalize()

    def test_original_scale_and_reviewed_day_are_preserved(self):
        self.assertEqual(self.generate().cell('balance').reason, 'incomparable')
        self.meta['scale_conversion'] = self.conversion
        generation = self.generate()
        cell = generation.own['balance']
        self.assertEqual(cell.value, 101000000)
        self.assertIn(dict(kind='scale_conversion', record_id=cell.sources[0]['record_id'], **self.conversion), cell.notes)
        self.assertEqual(cell.period['instant'], '2024-12-31')
        self.assertEqual(cell.normalization_reads[0]['decisions'][0]['treatment'], 'retained')
        table = Table('USD')
        for ref, result in generation.cells.items():
            table.source(ref, result)
        audit = inspect(generation, table, {})
        self.assertFalse(audit['arithmetic_failures'])
        self.assertEqual(audit['checks']['scale_conversion'], 1)
        self.target['target_period_timezone'] = 'No/Such_Zone'
        with self.assertRaisesRegex(ValueError, '有效核定时区'):
            self.generate()
        del self.target['target_period_timezone']
        with self.assertRaisesRegex(ValueError, '实际期间不同'):
            self.generate()

    def test_scale_evidence_and_factor_match_the_candidate(self):
        for override in (dict(factor='0'), dict(basis=' '), dict(reported_scale=None)):
            self.meta['scale_conversion'] = dict(self.conversion, **override)
            with self.subTest(override=override), self.assertRaises(ValueError):
                config.validate_mapping(self.mapping)
        self.meta.update(scale='1000000', scale_conversion=dict(self.conversion, reported_scale='1000000'))
        with self.assertRaisesRegex(ValueError, '已是数值'):
            config.validate_mapping(self.mapping)

    def test_percent_scale_is_applied_once(self):
        from decimal import Decimal
        from ..reader import PublishedCompany
        reader = object.__new__(PublishedCompany)
        reader.reported = {'report'}
        reader.notes = {'notes': []}
        reader.notes_errors = []
        reader.paths = {'report': 'test.json'}
        reader.timezone, reader.as_of = 'Asia/Shanghai', '2026-12-01'
        period = dict(start='2025-01-01', end='2025-03-31')
        source = dict(id='report', published_at='2025-04-01')
        binding = dict(record_id='id', selection_basis='同列', comparability='合并')
        for scale, unit, literal in [('0.01', '%', '46.5'), ('0.010', '％', '46.5'),
                                     ('1', 'percent', '46.5'), ('1', 'ratio', '0.465'),
                                     (None, '%', '46.5')]:
            with self.subTest(scale=scale, unit=unit):
                context = dict(unit=unit, scale=scale, currency=None, period=period)
                record = dict(context=context, label='毛利率', id='id', origin='source',
                              value=dict(kind='decimal', decimal=literal, raw=literal))
                reader.records = {'id': (record, source)}
                def read(spec):
                    return reader.read(spec, period, unit='ratio', currency=None, kind='number')
                cell = read(binding)
                if scale is None:
                    self.assertEqual(cell.reason, 'incomparable')
                    cell = read(dict(binding, scale_conversion=dict(
                        reported_scale=None, factor='0.01', basis='原表按百分数列示')))
                self.assertEqual(cell.value, Decimal('0.465'))
                self.assertEqual(cell.sources[0]['context']['scale'], scale)
                if unit != 'ratio':
                    self.assertEqual(cell.origin, 'derived')
                    self.assertEqual(cell.calculation['factor'], '0.01')
                    self.assertEqual(Decimal(cell.calculation['operands'][0]['value']), Decimal('46.5'))
                    self.assertIn('100', cell.formula)
                else:
                    self.assertEqual(cell.origin, 'source')
                    self.assertIsNone(cell.calculation)


    def test_nested_percent_audit_requires_source_value_and_sign(self):
        from types import SimpleNamespace
        from ..reader import PublishedCompany
        reader = object.__new__(PublishedCompany)
        reader.reported = {'s'}
        reader.notes, reader.notes_errors, reader.paths = {'notes': []}, [], {'s': 'file.json'}
        reader.timezone, reader.as_of = 'Asia/Shanghai', '2026-12-01'
        period = dict(start='2025-01-01', end='2025-03-31')
        rid = 'data_test'
        record = dict(id=rid, origin='source', label='毛利率',
                      context=dict(unit='%', scale='0.01', currency=None, period=period),
                      value=dict(kind='decimal', decimal='46.5', raw='46.5%'))
        reader.records = {rid: (record, dict(id='s', published_at='2025-04-01'))}
        for sign in ['signed', 'decrease']:
            meta = dict(issuer_yoy=dict(comparison='同比', sign=sign), sign_meaning='按披露方向')
            binding = dict(meta, record_id=rid, selection_basis='原表', comparability='合并')
            result = reader.read(binding, period, unit='ratio', currency=None, kind='number', reported_growth=True)
            table = Table()
            table.source('ref', result)
            b = dict(selected_record_id=rid, candidates=[dict(record_id=rid, metadata=meta)])
            g = SimpleNamespace(reader=reader, links={'b': dict(reference='ref')}, own={},
                                growth_bindings={'b'}, mapping=dict(bindings={'b': b}))
            def audit():
                return [v['check'] for v in inspect(g, table, {})['arithmetic_failures']]
            self.assertEqual(audit(), [])
            ops = table.cells['ref']['calculation']['operands']
            leaf = ops[0] if sign == 'signed' else ops[0]['calculation']['operands'][0]
            leaf['source_ids'] = ['data_wrong']
            self.assertIn('reported_percent_conversion', audit())
            leaf['source_ids'] = [rid]
            ops[0]['value'] = '999'
            self.assertIn('reported_percent_conversion', audit())
            ops.clear()
            self.assertIn('reported_percent_conversion', audit())
