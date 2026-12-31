"""Batch corrections against fictional, fully published temporary collections."""
import copy
import unittest
from unittest.mock import patch
import uuid

import publication as pub
import test_context_update as context
from test_raw_admission import review_for

digest = pub.raw_admission.digest
raw_digest = pub.raw_admission.raw_digest


class BatchCorrection(unittest.TestCase):
    company, raw, notes, norm = (context.ContextCorrection.company, context.ContextCorrection.raw,
                                 context.ContextCorrection.notes, context.ContextCorrection.norm)
    checks, approval = context.ContextCorrection.checks, context.ContextCorrection.approval
    write, begin, reject = (context.ContextCorrection.write, context.ContextCorrection.begin,
                            context.ContextCorrection.reject)
    setUp = context.ContextCorrection.setUp

    def correction(self, *, only_removal=False, mutate=None):
        packet, notes = copy.deepcopy((self.packet, self.note))
        package = pub.raw_admission.load_json(self.root / self.norm)
        _, _, nr = context.fictional_inputs()
        withdrawn = packet['records'].pop(-2)
        br = dict(fields={}, additions={}, withdrawals={withdrawn['id']: raw_digest(packet, withdrawn)},
                  notes={})
        scope = []
        if not only_removal:
            added = dict(copy.deepcopy(withdrawn), id='data_' + str(uuid.uuid4()))
            packet['records'].append(added)
            br['additions'][added['id']] = raw_digest(packet, added)
            row, target = packet['records'][0], packet['records'][3]
            row['label'] = '收入'
            row['context']['statement'] = '利润表'
            br['fields'][row['id']] = ['context.statement', 'label']
            target['context']['period'] = dict(label='2023FY', start='2023-01-01', end='2023-12-31')
            br['fields'][target['id']] = ['context.period']
            package['records'][3]['period'] = dict(target['context']['period'], basis='cumulative')
            note = notes['notes'][0]
            note['record_ids'].append(added['id'])
            note['summary'] += '。此项限制也适用于新增披露。'
            br['notes'][note['id']] = digest(note)
            scope = [row, target, added]
            for i in [0, 3]:
                entry = nr['records'][i]
                entry['record_sha256'] = digest(package['records'][i])
                entry['raw_dependencies'][0]['record_sha256'] = raw_digest(packet, packet['records'][i])
            nr['records'] = [nr['records'][0], nr['records'][3]]
        if mutate:
            mutate(packet, notes, package, br, nr)
        rr = review_for([dict(packet, records=scope)], notes)
        if not scope:
            rr['source_roles'].clear()
        raw = self.write(self.base / 'raw', packet)
        notes['covered_sources'][0]['content_sha256'] = raw['sha256']
        replacements = {self.raw: raw, self.notes: self.write(self.base / 'notes', notes)}
        update = dict(base_transaction_id=self.old['transaction_id'], replacements=replacements,
                      raw_review=rr, batch_review=br)
        proof = dict(status='batch_correction', basis='fictional', base_transaction_id=self.old['transaction_id'],
                     raw_review_sha256=digest(rr), batch_review_sha256=digest(br))
        if not only_removal:
            replacements[self.norm] = self.write(self.base / 'norm', package)
            update['normalize_review'] = nr
            proof['normalize_review_sha256'] = digest(nr)
        update['dependency_review'] = self.write(self.base / 'dependency', proof)
        return update

    def publish(self, update):
        tx = self.begin(update)
        reviews = dict(raw_review=update['raw_review'], normalize_review=update.get('normalize_review'))
        saved = pub.save(self.root, self.company, tx, self.files, update['replacements'], **reviews)
        result = pub.publish(self.root, self.company, tx, saved['files'], self.checks, **reviews)
        self.assertEqual(result, pub.verify(self.root, self.company))
        return result

    def test_verified_delta_and_receipts(self):
        result = self.publish(self.correction())
        plan = result['context_update']
        self.assertEqual((2, 1, 1, 1, 3), (plan['count'], plan['added_count'], plan['withdrawn_count'],
                                           plan['synchronized_count'], plan['scoped_count']))
        self.assertEqual(result['raw_admission']['admitted_count'], len(self.packet['records']))
        self.assertEqual(result['normalize_admission']['review_sha256'], digest(plan))

    def test_only_removal(self):
        result = self.publish(self.correction(only_removal=True))
        self.assertEqual(result['context_update']['scoped_count'], 0)
        self.assertEqual(result['raw_admission']['admitted_count'], len(self.packet['records']) - 1)
        self.assertEqual(result['files'][self.norm], self.files[self.norm])

    def test_protected_delta_and_exact_approval(self):
        for mutate in (
            lambda p, n, a, b, r: b['fields'].clear(),
            lambda p, n, a, b, r: b['additions'].clear(),
            lambda p, n, a, b, r: b['withdrawals'].clear(),
            lambda p, n, a, b, r: b['notes'].clear(),
            lambda p, n, a, b, r: p['source'].update(title='other'),
            lambda p, n, a, b, r: p['records'].reverse(),
            lambda p, n, a, b, r: p['records'][-2].update(label='other'),
            lambda p, n, a, b, r: p['records'][0].update(origin='derived'),
            lambda p, n, a, b, r: p['records'][0]['value'].update(decimal='5', raw='5'),
            lambda p, n, a, b, r: n['notes'][0].update(summary='replacement'),
            lambda p, n, a, b, r: a['records'][3].update(note='other'),
            lambda p, n, a, b, r: a['records'][0]['amount'].update(value='35'),
            lambda p, n, a, b, r: r['records'].pop(0),
            lambda p, n, a, b, r: r['records'][0].update(approval_ref='other'),
            lambda p, n, a, b, r: r['records'][0]['raw_dependencies'][0].update(record_sha256='0' * 64),
        ):
            with self.subTest(line=mutate.__code__.co_firstlineno):
                self.reject(self.correction(mutate=mutate))

    def test_period_and_schema_even_if_exactly_declared(self):
        def date(p, n, a, b, r):
            a['records'][3]['period']['end'] = '2023-12-30'
            r['records'][1]['record_sha256'] = digest(a['records'][3])

        def schema(p, n, a, b, r):
            p['records'][0]['context']['statement'] = {'bad': 'type'}
            r['records'][0]['raw_dependencies'][0]['record_sha256'] = raw_digest(p, p['records'][0])

        self.reject(self.correction(mutate=date))
        self.reject(self.correction(mutate=schema))

    def test_gap_period_only(self):
        package, raw, nr = context.fictional_inputs()
        row = package['records'][3]
        row.update(adjust=True, fact_status='gap',
                   execution=dict(status='unavailable', reason='unquantified', detail='虚构未量化'))
        nr['records'][3].update(category='adjust_gap', record_sha256=digest(row))
        with patch.object(context, 'fictional_inputs', return_value=(package, raw, nr)):
            self.setUp()
            update = self.correction()
        self.publish(update)
        actual = pub.raw_admission.load_json(self.root / self.norm)['records'][3]
        self.assertEqual(dict(actual, period=row['period']), row)

    def test_textual_reference_and_withdrawal(self):
        package, _, review = context.fictional_inputs()
        row = package['records'][1]
        other = package['records'][0]['target_record_id']
        row['sources'][0]['locator'] += ' ' + other
        delta = dict(fields={other: ['label']}, withdrawals={})
        nr = dict(review, records=review['records'][:2])
        check = pub.publication_batch._normalize_delta
        with self.assertRaisesRegex(ValueError, '依赖核验'):
            check(package, package, delta, nr, self.approval)
        nr['records'][1]['raw_dependencies'].append(nr['records'][0]['raw_dependencies'][0])
        self.assertEqual(check(package, package, delta, nr, self.approval), 0)
        delta['withdrawals'][other] = 'hash'
        with self.assertRaisesRegex(ValueError, '撤出'):
            check(package, package, delta, nr, self.approval)

    def test_share_event_template(self):
        old = copy.deepcopy(self.note)
        note = old['notes'][0]
        binding = dict(measure='per_share', reflected_event_ids=['E1'], record_id=note['record_ids'][0])
        note['share_basis'] = dict(bindings=[binding], events=[{'id': 'E1'}])
        new = copy.deepcopy(old)
        changed = new['notes'][0]
        new_id = self.packet['records'][1]['id']
        changed['record_ids'].append(new_id)
        added = dict(binding, record_id=new_id)
        changed['share_basis']['bindings'].append(added)
        delta = dict(fields={}, notes={}, withdrawals={})
        check = pub.publication_batch._notes_delta
        self.assertEqual(check(old, new, delta, {}), {new_id})
        for events in ([], ['E2'], None):
            added['reflected_event_ids'] = events
            with self.assertRaisesRegex(ValueError, '股份绑定'):
                check(old, new, delta, {})

    def test_numeric_boundary_and_verbatim(self):
        original = dict(kind='decimal', raw='1200', decimal='1200')
        check = pub.publication_batch._value_boundary
        check(original, dict(kind='range', raw='超过1200', lower=original))
        check(original, dict(kind='verbatim', raw='约1,200'))
        for altered in (dict(original, raw='5', decimal='5'), dict(kind='verbatim', raw='约12001'),
                        dict(kind='range', raw='超过1000', lower=dict(original, decimal='1000'))):
            with self.assertRaisesRegex(ValueError, '替换原数值'):
                check(original, altered)

    def test_note_selection_and_removed_reference(self):
        old = copy.deepcopy(self.note)
        note = old['notes'][0]
        first = note['record_ids'][0]
        removed = self.packet['records'][-2]['id']
        note['record_ids'].append(removed)
        new = copy.deepcopy(old)
        new['notes'][0]['record_ids'].remove(removed)
        delta = dict(fields={}, notes={}, withdrawals={removed: 'hash'})
        check = pub.publication_batch._notes_delta
        self.assertEqual(check(old, new, delta, {}), set())
        with self.assertRaisesRegex(ValueError, '撤出'):
            check(old, old, delta, {})
        note['selection'] = dict(preferred_record_ids=[first])
        delta['fields'][first] = ['label']
        with self.assertRaisesRegex(ValueError, '选值'):
            check(old, old, delta, {})

    def test_batch_digest_and_pending_after_candidate_swap(self):
        update = self.correction()
        update['batch_review']['fields'].clear()
        self.reject(update)
        update = self.correction()
        tx = self.begin(update)
        update['replacements'][self.norm] = self.write(
            self.base / 'original', pub.raw_admission.load_json(self.root / self.norm))
        with self.assertRaisesRegex(ValueError, '预验不符'):
            pub.save(self.root, self.company, tx, self.files, update['replacements'],
                     update['raw_review'], update['normalize_review'])
        self.assertEqual(self.files, pub.snapshot(self.root, self.company))
        self.assertEqual('pending', pub.load_record(self.control, self.company)['status'])

    def test_basis_change_only_on_new_record_limit(self):
        change = dict(before='不含处置款', after='包括处置款', effective_period='2024FY',
                      historical_recast='partial', comparability='仅当期比较栏采用新口径')

        def with_limit(*, invalid=False, existing=False, source_level=False):
            def mutate(packet, notes, package, br, nr):
                note = notes['notes'][0]
                if not existing:
                    note = dict(note, id='N2', record_ids=[packet['records'][3]['id']])
                    notes['notes'].append(note)
                note['basis_change'] = dict(change)
                if invalid:
                    del note['basis_change']['comparability']
                if source_level:
                    note['source_ids'] = [packet['source']['id']]
                br['notes'][note['id']] = digest(note)
            return self.correction(mutate=mutate)

        self.reject(with_limit(invalid=True))
        self.reject(with_limit(existing=True))
        self.reject(with_limit(source_level=True))
        self.publish(with_limit())
        notes = pub.raw_admission.load_json(self.root / self.notes)
        self.assertEqual(notes['notes'][-1]['basis_change'], change)

    def reference_plan(self, notes, *, first=False):
        note = notes['notes'][-1]
        raw = review_for([dict(self.packet, records=[self.packet['records'][-2]])], notes)
        raw['records'][0]['approval_ref'] = self.approval
        batch = dict(fields={}, additions={}, withdrawals={}, notes={note['id']: digest(note)})
        proof = dict(status='batch_correction' if first else 'batch_reference',
                     base_transaction_id=self.old['transaction_id'], basis='fictional', ledger=self.ledger,
                     raw_review_sha256=digest(raw), batch_review_sha256=digest(batch))
        if first:
            dep = self.write(self.folder / '依赖核验.json', proof)
            dep['path'] = str((self.folder / '依赖核验.json').relative_to(self.base))
        else:
            proof['authorization'] = self.auth
            dep = self.write(self.base / 'reference', proof)
        return dict(base_transaction_id=self.old['transaction_id'], raw_review=raw, batch_review=batch,
                    replacements={self.notes: self.write(self.base / 'notes', notes)}, dependency_review=dep)

    def reference_fixture(self):
        from pathlib import Path
        from contextlib import chdir
        self.enterContext(chdir(self.base))
        task = Path('records/reviews/fictional')
        self.folder = self.base / task / '交审包' / self.company
        self.ledger = self.write(self.folder / '逐项依据.json', {'fictional': True})
        self.ledger['path'] = str((self.folder / '逐项依据.json').relative_to(self.base))
        self.approval = str(task / '批准与范围.json')
        notes = copy.deepcopy(self.note)
        note = dict(notes['notes'][0], id='N2', review_ref=self.ledger['path'],
                    record_ids=[self.packet['records'][-2]['id']])
        notes['notes'].append(note)
        update = self.reference_plan(notes, first=True)
        self.old = self.publish(update)
        self.files = self.old['files']
        self.before = self.control.read_bytes()
        scope = dict(preflight=digest(self.old['context_update']),
                     review={s['path']: s['sha256'] for s in (self.ledger, update['dependency_review'])})
        self.auth = self.write(Path(self.approval), dict(approved=True, companies={self.company: scope}))
        note['review_ref'] = '../../' + self.ledger['path']
        return notes

    def test_reference_rebind(self):
        notes = self.reference_fixture()
        correct = notes['notes'][-1]
        for changes in (dict(summary='different'), dict(review_ref='../../records/reviews/other'),
                        dict(record_ids=[self.packet['records'][0]['id']])):
            self.reject(self.reference_plan(dict(notes, notes=[notes['notes'][0], dict(correct, **changes)])))
        update = self.reference_plan(notes)
        proof = pub.raw_admission.load_json(self.base / 'reference')
        update['raw_review'].update(records=[], source_roles={})
        proof.update(raw_review_sha256=digest(update['raw_review']))
        update['dependency_review'] = self.write(self.base / 'reference', proof)
        self.reject(update)
        result = self.publish(self.reference_plan(notes))
        self.assertEqual(result['context_update']['reference_ledger'], self.ledger)
        self.assertEqual(result['context_update']['scoped_count'], 1)
        self.assertEqual(pub.raw_admission.load_json(self.root / self.notes), notes)

    def test_reference_requires_approved_version_at_every_step(self):
        from pathlib import Path
        update = self.reference_plan(self.reference_fixture())
        ledger = Path(self.ledger['path'])
        original = ledger.read_bytes()
        ledger.write_bytes(original + b' ')
        self.reject(update)
        ledger.write_bytes(original)
        tx = self.begin(update)
        ledger.write_bytes(original + b' ')
        args = self.root, self.company, tx
        with self.assertRaises(ValueError):
            pub.save(*args, self.files, update['replacements'], update['raw_review'])
        self.assertEqual(self.files, pub.snapshot(self.root, self.company))
        ledger.write_bytes(original)
        files = pub.save(*args, self.files, update['replacements'], update['raw_review'])['files']
        Path(self.approval).write_bytes(b'{}')
        with self.assertRaises(ValueError):
            pub.publish(*args, files, self.checks, raw_review=update['raw_review'])
        self.assertEqual('pending', pub.load_record(self.control, self.company)['status'])


class RemediationTests(unittest.TestCase):
    company, raw, notes, norm = (BatchCorrection.company, BatchCorrection.raw,
                                 BatchCorrection.notes, BatchCorrection.norm)
    checks, approval = BatchCorrection.checks, BatchCorrection.approval
    setUp, write, begin = BatchCorrection.setUp, BatchCorrection.write, BatchCorrection.begin
    reject, publish = BatchCorrection.reject, BatchCorrection.publish

    def remedy(self, *, edit=None, alter=None, status='batch_remediation'):
        folder = self.base / '交审包' / self.company
        self.approval = str(self.base / '批准与范围.json')
        packet, notes = copy.deepcopy((self.packet, self.note))
        package, _, nr = context.fictional_inputs()
        old = self.packet['records'][-2]
        row, target = packet['records'][-2], packet['records'][0]
        i, linked = row['id'], target['id']
        row.update(label='虚构上年数', value=dict(kind='decimal', decimal='1000', raw='1,000'))
        note = notes['notes'][0]
        note.update(summary='核实后仅对虚构上年数适用', record_ids=[i])
        n = package['records'][0]
        original = copy.deepcopy(n)
        j = n['id']
        n.update(fact_status='gap', amount=None, direction=None, note=n['note'] + ' 未分摊',
                 execution=dict(status='unavailable', reason='unallocated', detail='未分摊'))
        if alter:
            alter(row, note, n)
        raw = self.write(self.base / 'raw', packet)
        notes['covered_sources'][0]['content_sha256'] = raw['sha256']
        replacements = {self.raw: raw, self.notes: self.write(self.base / 'notes', notes),
                        self.norm: self.write(self.base / 'norm', package)}
        rr = review_for([dict(packet, records=[row, target])], notes)
        for entry in rr['records']:
            entry['approval_ref'] = self.approval
        nr['records'] = [dict(nr['records'][0], category='adjust_gap', record_sha256=digest(n),
                              approval_ref=self.approval)]
        br = dict(fields={i: ['label', 'value']}, additions={}, withdrawals={}, notes={'N1': digest(note)})
        detail = dict(before=old, after=row, before_sha256=raw_digest(packet, old),
                      after_sha256=raw_digest(packet, row), file=self.raw, index=len(packet['records']) - 2,
                      cases=['1'], why='1200为本年，上年应为1000', basis='虚构年报第8页')
        pair = dict(file=self.raw, before=target, after_sha256=raw_digest(packet, target))
        ledger = dict(cases={'1': dict(ids=[i, j], why='虚构原因', basis='虚构核对')},
                      sources={self.raw: dict(source=packet['source'], sha256=self.files[self.raw])},
                      affected={i: detail}, unchanged_limitations={linked: pair},
                      notes={'N1': dict(before=self.note['notes'][0], after=note)},
                      normalize={j: dict(before=original, after=n)})
        decision = dict(target=n['target_record_id'], item=n['item'], prior=original['period'], current=n['period'],
                        basis=n['note'], sources=n['sources'], amount=n['amount'], direction=n['direction'],
                        review=n['review_ref'], category='adjust_gap')
        if edit:
            edit(detail, ledger, decision, rr)
        work = self.write(folder / '逐项依据.json', ledger)
        judgments = self.write(folder / '判断核对.json', dict(review={j: decision}, synchronized=[j], changed_periods=[]))
        rr['review_ref'], nr['review_ref'] = work['path'], judgments['path']
        proof = dict(status=status, basis='虚构核对', base_transaction_id=self.old['transaction_id'],
                     ledger=work, judgments=judgments, raw_review_sha256=digest(rr),
                     batch_review_sha256=digest(br), normalize_review_sha256=digest(nr))
        return dict(base_transaction_id=self.old['transaction_id'], raw_review=rr, normalize_review=nr,
                    replacements=replacements, batch_review=br,
                    dependency_review=self.write(self.base / 'proof', proof))

    def test_remediation_rebind_and_unallocated(self):
        self.reject(self.remedy(status='batch_correction'))
        plan = self.publish(self.remedy())['context_update']
        self.assertEqual((1, 2, 1), (plan['count'], plan['scoped_count'], plan['synchronized_count']))
        self.assertEqual(len(plan['remediation_evidence']), 2)

    def test_ledger_and_decision_are_required_even_with_new_digests(self):
        for edit in (
            lambda t, w, d, r: t.update(index=0),
            lambda t, w, d, r: t.update(index=None, before=None, before_sha256=None),
            lambda t, w, d, r: t.update(before_sha256='0' * 64),
            lambda t, w, d, r: t.update(basis=' '),
            lambda t, w, d, r: t.update(why='只含1200'),
            lambda t, w, d, r: w.update(unchanged_limitations={}),
            lambda t, w, d, r: w.update(notes={}),
            lambda t, w, d, r: w.update(normalize={}),
            lambda t, w, d, r: d.update(basis='另一份意见'),
            lambda t, w, d, r: r['records'].pop(),
        ):
            with self.subTest(line=edit.__code__.co_firstlineno):
                self.reject(self.remedy(edit=edit))

    def test_even_declared_edits_cannot_change_research_or_data_identity(self):
        for alter in (
            lambda r, nt, n: r['value'].update(raw='998', decimal='998'),
            lambda r, nt, n: nt.update(scope='范围', selection={}),
            lambda r, nt, n: nt.update(freeze=True),
            lambda r, nt, n: n.update(adjust=False),
            lambda r, nt, n: n.update(note='改写原有判断'),
            lambda r, nt, n: n.update(item='另一科目'),
            lambda r, nt, n: n['execution'].update(reason='unquantified'),
        ):
            with self.subTest(line=alter.__code__.co_firstlineno):
                self.reject(self.remedy(alter=alter))

    def test_remediation_requires_same_ledger_bytes_on_save(self):
        from pathlib import Path
        update = self.remedy()
        tx = self.begin(update)
        path = Path(update['raw_review']['review_ref'])
        path.write_bytes(path.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, '指定版本不符'):
            pub.save(self.root, self.company, tx, self.files, update['replacements'],
                     update['raw_review'], update['normalize_review'])
        self.assertEqual(self.files, pub.snapshot(self.root, self.company))

    def test_only_withdrawn_share_bindings(self):
        helper = pub.publication_batch.Remediation.__new__(pub.publication_batch.Remediation)
        helper.detached = set()
        a = copy.deepcopy(self.note['notes'][0])
        one, two = a['record_ids'][0], self.packet['records'][1]['id']
        a.update(record_ids=[one, two], share_basis=dict(bindings=[dict(record_id=i) for i in (one, two)],
                                                         events=[dict(id='E1')]))
        b = copy.deepcopy(a)
        b['record_ids'].pop()
        b['share_basis']['bindings'].pop()
        self.assertEqual(helper.note(a, b, {two}), set())
        with self.assertRaises(ValueError):
            helper.note(a, b, set())
        b['share_basis']['events'].clear()
        with self.assertRaises(ValueError):
            helper.note(a, b, {two})

    def test_remediation_append_only_verified_share_templates(self):
        helper = pub.publication_batch.Remediation.__new__(pub.publication_batch.Remediation)
        helper.detached = set()
        a = copy.deepcopy(self.note['notes'][0])
        one, two = a['record_ids'][0], self.packet['records'][1]['id']
        helper.case_ids = {two}
        template = dict(record_id=one, measure='per_share', reflected_event_ids=['E1'])
        a.update(record_ids=[one], share_basis=dict(bindings=[template], events=[dict(id='E1')]))
        b = copy.deepcopy(a)
        b['record_ids'].append(two)
        b['share_basis']['bindings'].append(dict(template, record_id=two))
        self.assertEqual(helper.note(a, b, set()), {two})
        self.assertEqual(helper.detached, set())
        for removed in ({one}, {two}):
            with self.assertRaises(ValueError):
                helper.note(a, b, removed)
        for edit in (
            lambda n: n['record_ids'].reverse(),
            lambda n: n['record_ids'].pop(0),
            lambda n: n['record_ids'].append(two),
            lambda n: n.update(summary='改写限制'),
            lambda n: n['share_basis']['events'].clear(),
            lambda n: n['share_basis']['bindings'][0].update(measure='shares'),
            lambda n: n['share_basis']['bindings'][-1].update(measure='shares'),
            lambda n: n['share_basis']['bindings'][-1].update(reflected_event_ids=None),
            lambda n: n['share_basis']['bindings'][-1].update(reflected_event_ids=[]),
            lambda n: n['share_basis']['bindings'].reverse(),
        ):
            bad = copy.deepcopy(b)
            edit(bad)
            with self.assertRaises(ValueError):
                helper.note(a, bad, set())
        helper.case_ids.clear()
        with self.assertRaises(ValueError):
            helper.note(a, b, set())

    def mixed_share_case(self, start, *, omit_evidence=False):
        build_notes = context.notes_for

        def with_shares(packet):
            notes = build_notes(packet)
            rid = packet['records'][2]['id']
            basis = dict(security_id='ordinary', coverage_start=start, coverage_end='2026-06-30',
                         known_by='2026-08-01', events=[],
                         bindings=[dict(record_id=rid, measure='shares', reflected_event_ids=[])])
            notes['notes'].append(dict(notes['notes'][0], id='N2', record_ids=[rid],
                                       category='其他使用限制', share_basis=basis))
            return notes

        with patch.object(context, 'notes_for', with_shares):
            self.setUp()
        folder = self.base / '交审包' / self.company
        self.approval = str(self.base / '批准与范围.json')
        packet = self.packet
        previous, extra = packet['records'][0], packet['records'][-2]
        i = extra['id']
        notes = copy.deepcopy(self.note)
        first, second = notes['notes']
        first.update(record_ids=[i], summary='核实后修正原错误关联')
        second['record_ids'].append(i)
        second['share_basis']['bindings'].append(dict(record_id=i, measure='shares', reflected_event_ids=[]))
        pairs = {r['id']: dict(file=self.raw, before=r, after_sha256=raw_digest(packet, r))
                 for r in (previous, extra)}
        ledger = dict(cases={'1': dict(ids=list(pairs), why='虚构更正', basis='虚构年报')},
                      affected={}, unchanged_limitations=pairs, normalize={},
                      notes={a['id']: dict(before=a, after=b)
                             for a, b in zip(self.note['notes'], notes['notes'], strict=True)})
        if omit_evidence:
            pairs.pop(i)
        work = self.write(folder / '逐项依据.json', ledger)
        judgments = self.write(folder / '判断核对.json', dict(review={}, synchronized=[], changed_periods=[]))
        rr = review_for([dict(packet, records=[previous, extra])], notes)
        rr['review_ref'] = work['path']
        for entry in rr['records']:
            entry['approval_ref'] = self.approval
        br = dict(fields={}, additions={}, withdrawals={}, notes={n['id']: digest(n) for n in notes['notes']})
        proof = dict(status='batch_remediation', basis='虚构核对', base_transaction_id=self.old['transaction_id'],
                     ledger=work, judgments=judgments, raw_review_sha256=digest(rr), batch_review_sha256=digest(br))
        return dict(base_transaction_id=self.old['transaction_id'], raw_review=rr, batch_review=br,
                    replacements={self.notes: self.write(self.base / 'notes', notes)},
                    dependency_review=self.write(self.base / 'proof', proof))

    def test_mixed_rebind_and_share_append_publication(self):
        result = self.publish(self.mixed_share_case('2024-01-01'))
        plan = result['context_update']
        self.assertEqual((plan['count'], plan['scoped_count']), (0, 2))
        for name in (self.raw, self.norm):
            self.assertEqual(result['files'][name], self.files[name])
        notes = pub.raw_admission.load_json(self.root / self.notes)['notes']
        self.assertEqual(notes[0]['record_ids'], [self.packet['records'][-2]['id']])
        self.assertEqual(notes[1]['record_ids'], [self.packet['records'][i]['id'] for i in (2, -2)])
        self.assertEqual(notes[1]['share_basis']['bindings'][:-1],
                         self.note['notes'][1]['share_basis']['bindings'])

    def test_mixed_rebind_requires_evidence_even_for_unchanged_raw(self):
        self.reject(self.mixed_share_case('2024-01-01', omit_evidence=True))

    def test_mixed_rebind_rejects_out_of_coverage_before_begin(self):
        plan = self.mixed_share_case('2024-01-02')
        with self.assertRaisesRegex(ValueError, '实际期间超出'):
            self.begin(plan)
        self.assertEqual(self.before, self.control.read_bytes())
        self.assertEqual(self.old, pub.verify(self.root, self.company))

    def test_only_sources_detached_from_note_may_be_pruned(self):
        helper = pub.publication_batch.Remediation.__new__(pub.publication_batch.Remediation)
        package, _, _ = context.fictional_inputs()
        a = package['records'][0]
        b = copy.deepcopy(a)
        target = a['target_record_id']
        other = package['records'][1]['target_record_id']
        a['sources'].append(dict(a['sources'][0], locator=other))
        helper.detached = {other}
        i = a['id']
        helper.ledger = dict(normalize={i: dict(before=a, after=b)})
        helper.case_ids, helper.synced, helper.periods = {i}, set(), set()
        decision = dict(target=target, item=b['item'], prior=a['period'], current=b['period'],
                        basis=b['note'], sources=b['sources'], amount=b['amount'], direction=b['direction'],
                        review=b['review_ref'], category='adjust_complete')
        helper.decisions = dict(review={i: decision})
        self.assertTrue(helper.judgment(a, b, {target}))
        with self.assertRaises(ValueError):
            helper.judgment(a, b, {target, other})
        helper.detached.clear()
        with self.assertRaises(ValueError):
            helper.judgment(a, b, {target})

    def test_punctuation_and_missing_reason_boundaries(self):
        helper = pub.publication_batch.Remediation.__new__(pub.publication_batch.Remediation)
        helper.case_ids, helper.ledger = {'R'}, dict(affected={'R': {}})
        before = dict(id='R', value=dict(kind='verbatim', raw='1,100,'))
        after = dict(id='R', value=dict(kind='decimal', raw='1,100', decimal='1100'))
        helper.value(before, after)
        after['value']['decimal'] = '1010'
        with self.assertRaises(ValueError):
            helper.value(before, after)
        before['value'] = dict(kind='missing', raw='-', reason='not_disclosed')
        after['value'] = dict(kind='missing', raw='-', reason='unknown', note='原文为横线')
        helper.value(before, after)
        after['value']['raw'] = '0'
        with self.assertRaises(ValueError):
            helper.value(before, after)


class DuplicateReviewTests(unittest.TestCase):
    def setUp(self):
        self.helper = pub.publication_batch.Remediation.__new__(pub.publication_batch.Remediation)
        self.helper.detached = set()
        period = dict(start='2024-10-01', end='2024-12-31')
        self.raw = dict(id='x', label='营业利润', value={'decimal': '10'},
                        context=dict(table='表一', period=period, unit='USD'))
        other = dict(self.raw, id='y', value={'decimal': '2'})
        self.helper.originals = {'x': ('s', self.raw), 'y': ('s', other)}
        self.helper.case_ids = set('xyab')
        self.helper.approval = 'batch'
        self.helper.ledger = dict(normalize={}, cases={'1': dict(ids=list('xyab'), why='核对', basis='表一')},
                                  affected={'x': dict(after=dict(context=dict(period=dict(period, start='2024-01-01'))))})
        self.decision = dict(id='a', target_record_id='x', period=dict(period,basis='single_quarter'), adjust=True, amount=dict(value='1'),
                             note='审核', item='金额', fact_status='complete', review_ref='依据',
                             direction='add', sources=[dict(source_id='s', locator='表一', quote='原文')])
        self.peer = dict(self.decision, id='b', target_record_id='y')
        self.old = dict(records=[self.decision, self.peer])
        self.new = dict(records=[copy.deepcopy(self.peer)])
        self.actual = dict(fields={'x': ['context.period']}, withdrawals={})
        self.entries = {'b': dict(approval_ref='batch', raw_dependencies=[dict(record_id='y')])}
        self.helper.decisions = dict(duplicates={'a': dict(before=copy.deepcopy(self.decision), retained='b',
                                                          retained_sha256=digest(self.peer), basis='原件', why='重复')})

        self.commit_peer()

    def commit_peer(self):
        b = self.peer
        self.helper.decisions['review'] = {'b': dict(target='y', item=b['item'], prior=b['period'],
                                                   current=b['period'], basis=b['note'], sources=b['sources'],
                                                   amount=b['amount'], direction=b['direction'], review=b['review_ref'],
                                                   category='adjust_complete' if b['adjust'] else 'retain_complete')}
        self.helper.decisions['duplicates']['a'].update(before=copy.deepcopy(self.decision),
                                                         retained_sha256=digest(b))
        self.new = dict(records=[copy.deepcopy(b)])

    def check(self):
        return pub.publication_batch._paired_judgments(self.old, self.new, self.actual, self.helper, self.entries)

    def test_same_quarter_copy_only(self):
        self.assertEqual(self.check(), ({'a'}, {'b'}))
        for change in (
                lambda: self.new['records'][0].update(direction='subtract'),
                lambda: self.actual['fields'].clear(),
                lambda: self.actual['fields'].update(y=['label']),
                lambda: self.helper.ledger['affected']['x']['after'].update(context=self.raw['context']),
                lambda: self.helper.ledger['cases']['1']['ids'].remove('b'),
                lambda: self.helper.originals.update(y=('another', self.helper.originals['y'][1])),
                lambda: self.entries.clear(),
                lambda: self.entries['b'].update(approval_ref='elsewhere'),
                lambda: self.helper.decisions['review']['b'].clear(),
                lambda: self.helper.decisions['duplicates']['a'].update(basis=''),
                lambda: self.helper.decisions['duplicates']['a']['before'].update(adjust=False),
                lambda: self.helper.decisions['duplicates']['a'].update(retained_sha256='0' * 64),
                lambda: self.new['records'].append(self.decision),
        ):
            self.setUp()
            change()
            with self.assertRaises(ValueError):
                self.check()

    def test_not_a_quarter_and_missing_dependency(self):
        self.decision['period']['basis'] = 'cumulative'
        self.commit_peer()
        with self.assertRaises(ValueError):
            self.check()
        self.setUp()
        for n in (self.decision, self.peer):
            n.update(note='data_00000000-0000-4000-8000-000000000000')
        self.commit_peer()
        with self.assertRaises(ValueError):
            self.check()

    def test_same_passage_has_no_effect_and_same_value(self):
        self.actual = dict(fields={'y': ['context.dimensions']}, withdrawals={'x': 'hash'})
        with self.assertRaises(ValueError):
            self.check()
        quote = '总部投2元。'
        passage = '化工投4元。' + quote
        self.raw['value'] = {'decimal': '2', 'raw': '2', 'kind': 'decimal'}
        segment = dict(name='分部', value='化工')
        kept = self.helper.originals['y'][1]
        kept.update(context=dict(self.raw['context'], dimensions=[], source_notes=[quote]), value=self.raw['value'])
        self.raw['context'].update(dimensions=[segment], source_notes=[passage])
        corrected = dict(kept['context'], dimensions=[dict(segment, value='总部')])
        self.helper.ledger['affected']['y'] = dict(after=dict(context=corrected))
        for a in (self.decision, self.peer):
            a.update(adjust=False, amount=None, direction=None)
        self.peer['sources'][0]['quote'] = quote
        self.decision['sources'] = [dict(self.peer['sources'][0], quote=passage)]
        self.commit_peer()
        self.assertEqual(self.check(), ({'a'}, {'b'}))
        self.raw['value'] = {'decimal': '3', 'raw': '3'}
        with self.assertRaises(ValueError):
            self.check()
        self.raw['value'] = kept['value']
        self.decision['sources'][0].update(quote='化工投2元。' + quote)
        self.raw['context']['source_notes'] = ['化工投2元。' + quote]
        self.commit_peer()
        with self.assertRaises(ValueError):
            self.check()

    def test_matching_locator_prefix_only(self):
        a = self.decision
        a['sources'][0]['locator'] = '表一 / 项目 / c-1'
        h = self.helper
        h.ledger['sources'] = {'doc': dict(source=dict(id='s'))}
        h.ledger['affected']['x'] = dict(before=dict(context=dict(statement='表一')),
                                           after=dict(context=dict(statement='表二')), file='doc', cases=['1'])
        b = dict(a, sources=[dict(a['sources'][0], locator='表二 / 项目 / c-1')])
        self.assertTrue(h.correct_locator(a, b))
        self.assertFalse(h.correct_locator(a, dict(b, amount=None)))
        b['sources'][0]['locator'] = '表二 / 项目 / c-2'
        self.assertFalse(h.correct_locator(a, b))

    def test_coverage_requires_new_shares_and_evidence(self):
        helper = self.helper
        share = dict(coverage_end='2021-12-31', known_by='2022-03-01', events=[dict(id='split')],
                     bindings=[dict(record_id='x', measure='shares', reflected_event_ids=['split'])])
        initial = dict(id='limit', record_ids=['x'], share_basis=share, source_ids=[], basis=[], scope='股数', summary='股数',
                       category='其他使用限制')
        new = copy.deepcopy(initial)
        new['record_ids'].append('y')
        new['share_basis'].update(coverage_end='2024-12-31', known_by='2025-03-01')
        new['share_basis']['bindings'].append(dict(share['bindings'][0], record_id='y'))
        helper.ledger['affected'] = {'y': dict(before=None, after=self.raw, file='doc')}
        helper.ledger['sources'] = {'doc': dict(source=dict(published_at='2025-01-05'))}
        with self.assertRaises(ValueError):
            helper.note(initial, new, set())
        helper.ledger['extensions'] = {'limit': dict(no_new_events=True, why='逐期核对', basis='权益表')}
        self.assertEqual(helper.note(initial, new, set()), {'y'})
        for field, change in [('coverage_end', '2020-12-31'), ('known_by', '2024-01-01'), ('events', [])]:
            bad = copy.deepcopy(new)
            bad['share_basis'][field] = change
            with self.assertRaises(ValueError):
                helper.note(initial, bad, set())
        source = helper.ledger['sources']['doc']['source']
        source.update(published_at='2025-04-05')
        with self.assertRaises(ValueError):
            helper.note(initial, new, set())
        source.update(published_at='2025-01-05')
        helper.ledger['affected']['x'] = dict(before=self.raw)
        with self.assertRaises(ValueError):
            helper.note(initial, new, set())
        del helper.ledger['affected']['x']
        self.raw['context']['period'] = dict(instant='2021-12-31T12:00:00+08:00')
        with self.assertRaises(ValueError):
            helper.note(initial, new, set())
        self.raw['context']['period'] = dict(instant='2023-12-31')
        helper.ledger['affected']['y']['before'] = self.raw
        with self.assertRaises(ValueError):
            helper.note(initial, new, set())

    def test_source_bound_note_requires_exact_coverage(self):
        original = dict(id='n', category='其他使用限制', source_ids=['s'], record_ids=['x', 'y'],
                        basis=[], scope='甲', summary='原说明')
        corrected = dict(original, scope='甲乙', summary='准确范围')
        sources = dict(x='s', y='s')
        self.assertEqual(self.helper.note(original, corrected, set(), sources), {'x', 'y'})
        for candidate, mapping in [(corrected, dict(x='s', y='t')), (dict(corrected, record_ids=['x']), sources),
                                   (dict(corrected, source_ids=[]), sources)]:
            with self.assertRaises(ValueError):
                self.helper.note(original, candidate, set(), mapping)

    def test_missing_passage_details_are_not_proof(self):
        raw = dict(context={}, value=dict(kind='decimal', raw='2', decimal='2'))
        with self.assertRaises(ValueError):
            pub.publication_batch._same_passage(raw, raw, raw, '甲乙2', '乙2')

    def test_no_partial_numeric_matches_or_reformatted_duplicate(self):
        segment = dict(name='分部', value='化工')
        common = dict(name='分部', value='总部')
        corrected = dict(context=dict(dimensions=[common]))
        for text in ('化工投1,200元。总部投1200元。', '化工投1,200元。总部投12000元。',
                     '化工投10元。总部投12000元。', '化工投1200.00元。总部投1,200元。'):
            tail = text[text.index('总部'):]
            raw = dict(context=dict(dimensions=[segment], source_notes=[text]),
                       value=dict(kind='decimal', raw='1200', decimal='1200'))
            kept = dict(context=dict(dimensions=[], source_notes=[tail]))
            with self.assertRaises(ValueError):
                pub.publication_batch._same_passage(raw, kept, corrected, text, tail)

    def test_require_real_quarter_and_year(self):
        quarter = dict(start='2024-10-01', end='2024-12-31')
        year = dict(quarter, start='2024-01-01')
        self.assertTrue(pub.publication_batch._quarter_to_year(quarter, year))
        self.assertFalse(pub.publication_batch._quarter_to_year(year, year))
        self.assertFalse(pub.publication_batch._quarter_to_year(quarter, dict(year, start='2024-07-01')))
        self.assertFalse(pub.publication_batch._quarter_to_year(quarter, dict(year, end='2024-12-30')))


class VerifiedSourceChanges(unittest.TestCase):
    def test_missing_publication_day_rebinds_all_records(self):
        packet = dict(source=dict(id='sid', published_at=None), records=[dict(id=i) for i in ('a', 'b')])
        fixed = dict(packet, source=dict(packet['source'], published_at='2025-07-24'))
        actual = dict(fields={})
        delta = pub.publication_batch._raw_delta
        delta(packet, fixed, actual, object(), '2025-07-25')
        self.assertEqual(actual['fields'], {i: ['source.published_at'] for i in ('a', 'b')})
        for old, new, upper in [(packet, fixed, None), (packet, fixed, '2025-07-23'),
                                (packet, dict(fixed, records=[]), '2026-01-01'),
                                (packet, dict(fixed, source=dict(fixed['source'], id='x')), '2026-01-01'),
                                (dict(packet, source=dict(id='sid', published_at='2025-07-21')),
                                 fixed, '2026-01-01')]:
            with self.assertRaises(ValueError):
                delta(old, new, actual, object(), upper)
        with self.assertRaises(ValueError):
            delta(packet, fixed, actual)

    def test_reconciliation_preserves_prior_decisions(self):
        reconcile = pub.publication_batch._reconciliation
        ledger = dict(cases={'x': dict(ids=['a', 'b'], why='相加相符', basis='附注')})
        helper = pub.publication_batch.Remediation.__new__(pub.publication_batch.Remediation)
        ledger['unchanged_limitations'] = {i: dict(before=dict(context=dict(
            period=dict(instant='2025-06-30'), unit='USD'))) for i in ('a', 'b')}
        helper.ledger, helper.case_ids = ledger, {'a', 'b'}
        note = dict(record_ids=['a','b'], basis=[dict(kind='review_conclusion'), dict(kind='company_disclosure')],
                    selection=dict(kind='reconciliation', preferred_record_ids=['a']))
        sources = dict(a='s', b='s')
        blocked = set()
        reconcile(note, sources, helper, blocked)
        other = ledger['unchanged_limitations']['b']['before']['context']
        other['period']['instant'] = '2024-06-30'
        with self.assertRaises(ValueError):
            reconcile(note, sources, helper, set())
        other['period']['instant'] = '2025-06-30'
        for n, links, guard in [(note, sources, blocked), (note, dict(sources, b='t'), set()),
                                (dict(note,basis=[]), sources, set()),
                                (dict(note,selection=dict(kind='user_selection',preferred_record_ids=['b'])),
                                 sources, set())]:
            with self.assertRaises(ValueError):
                reconcile(n, links, helper, guard)

    def test_unknown_share_template_cannot_replace_a_decided_event(self):
        h = pub.publication_batch.Remediation.__new__(pub.publication_batch.Remediation)
        h.case_ids, h.resolved_bindings = {'x'}, set()
        template = dict(record_id='t', measure='shares', reflected_event_ids=['E'])
        old = dict(template, record_id='x', reflected_event_ids=None)
        fixed = dict(template, record_id='x')
        current = dict(share_basis=dict(bindings=[template, fixed]))
        share = dict(events=[dict(id='E')])
        self.assertEqual(h.resolve_events([template, old], share, current), {'x'})
        for invalid in (dict(old, reflected_event_ids=[]), dict(old, measure='per_share')):
            with self.assertRaises(ValueError):
                h.resolve_events([template, invalid], share, current)

    def test_percentage_misclassification_requires_same_value(self):
        h = pub.publication_batch.Remediation.__new__(pub.publication_batch.Remediation)
        old = dict(value='8.8', context=dict(unit='元/股', column_headers=['同比']))
        new = dict(value='8.8', context=dict(unit='%', currency=None, column_headers=['比上年同期增减']))
        h.ledger = dict(affected=dict(x=dict(before=old, after=new)))
        h.case_ids = {'x'}
        share = dict(bindings=[dict(record_id='x', measure='per_share')])
        h.check_percentage_unbinding({'x'}, share)
        for headers in (['环比'], [], ['同比', 'QoQ']):
            old['context']['column_headers'] = headers
            with self.assertRaises(ValueError):
                h.check_percentage_unbinding({'x'}, share)
        old['context']['column_headers'] = ['同比']
        new['value'] = '8.7'
        with self.assertRaises(ValueError):
            h.check_percentage_unbinding({'x'}, share)


class ExistingNoteCorrections(unittest.TestCase):
    def setUp(self):
        self.batch = pub.publication_batch
        self.helper = self.batch.Remediation.__new__(self.batch.Remediation)
        self.helper.case_ids = {'a', 'b'}
        self.instruction = dict(kind='user_instruction', text='保留选择', reference='原批准')
        self.old = dict(id='n', source_ids=[], record_ids=['a', 'b'], scope='表内 旧标题 小计',
                        summary='原文', category=None, basis=[self.instruction],
                        selection=dict(kind='user_selection', preferred_record_ids=['b']))
        self.new = dict(self.old, scope='表内 新标题 小计')
        def row(title):
            return dict(label='小计', value={'decimal': '20'}, context=dict(
                dimensions=[dict(name='分项或上级行', value=title)]))
        self.helper.ledger = dict(affected={'a': dict(before=row('旧标题'), after=row('新标题'))})

    def delta(self, new, remedy=True):
        self.helper.ledger['notes'] = {'n': dict(before=self.old, after=new)}
        actual = dict(notes={}, fields={'a': ['context.dimensions']}, withdrawals={})
        with patch.object(self.batch.frozen_records, 'check_update'):
            ids = self.batch._notes_delta(dict(notes=[self.old]), dict(notes=[new]),
                                          actual, {}, self.helper if remedy else None)
        self.assertEqual(actual['notes'], {'n': digest(new)})
        return ids

    def test_heading_change_keeps_decision_and_requires_both_records(self):
        self.assertEqual(self.delta(self.new), {'a', 'b'})
        with self.assertRaises(ValueError):
            self.delta(self.new, False)
        for wrong in [self.old, dict(self.new, scope='另改范围'),
                      dict(self.new, selection=dict(self.old['selection'], preferred_record_ids=['a'])),
                      dict(self.new, basis=[]), dict(self.new, summary='另改结论')]:
            with self.assertRaises(ValueError):
                self.delta(wrong)
        self.helper.case_ids = {'a'}
        with self.assertRaises(ValueError):
            self.delta(self.new)
        self.helper.case_ids.add('b')
        self.helper.ledger['affected']['a']['after']['value']['decimal'] = '21'
        with self.assertRaises(ValueError):
            self.delta(self.new)

    def test_basis_start_requires_earlier_quarter_evidence(self):
        old = dict(self.old, source_ids=['s'], category='其他使用限制',
                   basis_change=dict(effective_period='FY2026Q2', historical_recast='no'))
        del old['selection']
        proof = dict(kind='company_disclosure', text='第一季度原文', reference='doc-1 / ARR')
        revised = dict(old, basis=[self.instruction, proof], summary='首季已适用',
                       basis_change=dict(old['basis_change'], effective_period='FY2026Q1'))
        src = dict(id='s', title='Issuer FY2026Q1 statement', identifiers=[dict(scheme='document_id', value='doc-1')])
        def check(note, document):
            return self.helper.note(old, note, set(), {'a': 's', 'b': 's'}, [document])
        self.assertEqual(check(revised, src), {'a', 'b'})
        for wrong in [dict(revised, basis=[proof]), dict(revised, basis=[self.instruction, self.instruction]),
                      dict(revised, basis_change=dict(revised['basis_change'], historical_recast='yes')),
                      dict(revised, scope='改变范围'), dict(revised, basis_change=dict(effective_period='FY2025Q1'))]:
            with self.assertRaises(ValueError):
                check(wrong, src)
        for unrelated in [dict(src, id='t'), dict(src, title='FY2026Q2'), dict(src, identifiers=[]),
                          dict(src, title='FY2026Q2 (比较 FY2026Q1)'),
                          dict(src, identifiers=[dict(scheme='ticker', value='doc-1')])]:
            with self.assertRaises(ValueError):
                check(revised, unrelated)

    def test_reconciled_header_removal_preserves_pair(self):
        self.helper.ledger['cases'] = {'1': dict(ids=['a', 'b'], basis='原表', why='逐项加总')}
        a = self.helper.ledger['affected']['a']
        ctx = a['before']['context']
        ctx.update(statement='Statements of Cash Flows',
                   column_headers=['2024', 'Cash flows from operating activities:'])
        a['after'] = dict(a['before'], context=dict(ctx, column_headers=['2024']))
        note = dict(self.old, selection=dict(kind='reconciliation', preferred_record_ids=['a']))
        def check(same='s', touched=frozenset({'a'}), removed=frozenset()):
            return self.helper.check_section_removal(note, touched, removed, {'a':'s', 'b':same})
        self.assertEqual(check(), {'a', 'b'})
        for kw in [dict(same='other'), dict(touched={'b'}), dict(removed={'b'})]:
            with self.assertRaises(ValueError):
                check(**kw)
        a['after']['context']['column_headers'] = ['2023']
        with self.assertRaises(ValueError):
            check()
        a['after']['context']['column_headers'] = ['2024']
        ctx['column_headers'][1] = '2025'
        with self.assertRaises(ValueError):
            check()


    def test_implicit_selection_and_heading_boundaries(self):
        self.old['selection'].pop('kind')
        self.assertEqual(self.delta(self.new), {'a', 'b'})
        self.old['scope'] = '表内 旧标题增长率'
        with self.assertRaises(ValueError):
            self.delta(dict(self.new, scope='表内 新标题增长率'))

    def test_publication_date_rechecks_cross_packet_sources(self):
        record = dict(id='j', target_record_id='other', sources=[dict(source_id='src')], note='原文',
                      adjust=False, fact_status='gap', item='a', direction=None, amount=None,
                      period={}, review_ref='p')
        package = dict(records=[record])
        actual = dict(fields={'one': ['source.published_at']}, withdrawals={})
        decision = dict(target='other', sources=record['sources'], basis='原文', category='retain_gap',
                        prior={}, current={}, item='a', amount=None, direction=None, review='p')
        self.helper.decisions = dict(review={'j': decision})
        def check(*ids):
            review = dict(records=[dict(id='j', approval_ref='u', raw_dependencies=[
                dict(record_id=i) for i in ids])]) if ids else None
            return self.batch._normalize_delta(package, package, actual, review, 'u', self.helper, {'src': {'one'}})
        for ids in ((), ('other',)):
            with self.assertRaises(ValueError):
                check(*ids)
        self.assertEqual(check('other', 'one'), 0)
        decision['category'] = 'adjust_complete'
        with self.assertRaises(ValueError):
            check('other', 'one')

    def test_same_closing_fact_with_conflicting_instant_tag(self):
        when, prior = '2025-12-18', '2025-06-30'
        def row(period, text):
            return dict(before=dict(value=dict(kind='decimal', decimal='58'),
                                    context=dict(period=period, source_notes=[text],
                                                 unit='USD', currency='USD', scale='1000000')))
        a = row(dict(start=when, end=when), 'On December 18, 2025, the transaction closed.')
        b = row(dict(instant=prior), 'Balance at initial recognition (December 18, 2025)')
        ledger = dict(unchanged_limitations=dict(a=a, b=b))
        def check(explanation=when + ' 交割，非 ' + prior):
            return self.batch._comparable_pair(ledger, {'a', 'b'}, 'a', explanation)
        self.assertTrue(check())
        self.assertFalse(check(when))
        b['before']['value']['decimal'] = '57'
        self.assertFalse(check())
        b['before']['value']['decimal'] = '58'
        b['before']['context']['source_notes'] = ['Comparative period closing balance']
        self.assertFalse(check())

    def test_reconciled_header_requires_cash_flow_statement(self):
        self.helper.ledger['cases'] = {'1': dict(ids=['a', 'b'], basis='原表', why='分项相加')}
        a = self.helper.ledger['affected']['a']
        ctx = a['before']['context']
        ctx.update(statement='Note 12: Discounted cash flows used for impairment',
                   column_headers=['2024', 'Cash flows from investing activities:'])
        a['after'] = dict(a['before'], context=dict(ctx, column_headers=['2024']))
        note = dict(self.old, selection=dict(kind='reconciliation', preferred_record_ids=['a']))
        with self.assertRaises(ValueError):
            self.helper.check_section_removal(note, {'a'}, set(), {'a': 's', 'b': 's'})


    def test_date_recheck_is_not_a_row_edit(self):
        old = dict(notes=[self.old])
        actual = dict(notes={}, fields={'a': ['source.published_at']}, withdrawals={})
        with patch.object(self.batch.frozen_records, 'check_update'):
            self.assertEqual(self.batch._notes_delta(old, old, actual, {}, self.helper), set())
            actual['fields']['b'] = ['source.published_at']
            actual['fields']['a'] = ['context.dimensions']
            self.helper.ledger['notes'] = {'n': dict(before=self.old, after=self.new)}
            self.assertEqual(self.batch._notes_delta(old, dict(notes=[self.new]),
                                                    actual, {}, self.helper), {'a', 'b'})

    def test_only_existing_records_can_be_reconciled_on_a_date_recheck(self):
        note = dict(self.old, category='其他使用限制',
                    basis=[dict(kind='review_conclusion'), dict(kind='company_disclosure')],
                    selection=dict(kind='reconciliation', preferred_record_ids=['a']))
        row = dict(context=dict(period=dict(instant='2025-06-30'), unit='USD'))
        self.helper.ledger = dict(unchanged_limitations={},
                                  affected={i: dict(before=row, after=row) for i in ('a', 'b')},
                                  notes={'n': dict(before=None, after=note)},
                                  cases={'c': dict(ids=['a', 'b'], basis='原披露', why='两表相符')})
        actual = dict(notes={}, fields={i: ['source.published_at'] for i in ('a', 'b')}, withdrawals={})
        def check():
            with patch.object(self.batch.frozen_records, 'check_update'):
                return self.batch._notes_delta(dict(notes=[]), dict(notes=[note]),
                                               actual, {'a': 's', 'b': 's'}, self.helper)
        self.assertEqual(check(), {'a', 'b'})
        actual['additions'] = {'b': 'new'}
        del actual['fields']['b']
        with self.assertRaises(ValueError):
            check()
        actual['additions'].clear()
        self.helper.ledger['affected'].pop('b')
        with self.assertRaises(ValueError):
            check()

    def test_missing_quarter_or_heading_rejected(self):
        with self.assertRaises(ValueError):
            self.helper.earlier_basis(dict(self.old, basis_change=dict(effective_period=None)), self.new, [])
        self.helper.ledger['affected']['a']['before']['context'].pop('dimensions')
        with self.assertRaises(ValueError):
            self.delta(self.new)
