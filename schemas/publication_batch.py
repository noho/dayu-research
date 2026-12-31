"""Bounded corrections of a verified company publication.

The caller verifies user authority and financial evidence. This module checks
that the actual differences are exactly the independently reviewed changes.
"""
import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

if __package__:
    from . import frozen_records, raw_admission, normalize_admission, publication_changes
else:
    import frozen_records
    import raw_admission
    import normalize_admission
    import publication_changes

digest = raw_admission.digest
raw_digest = raw_admission.raw_digest
CONTEXT = {'period', 'table', 'statement', 'dimensions', 'row_headers', 'column_headers',
           'source_notes', 'source_labels', 'unit', 'currency', 'scale', 'unknowns'}
SHARES = raw_admission.common.load_contract(
    '_publication_shares', raw_admission.HERE / 'reading-notes/v0.1.0/share_basis.py')
RAW_ID = re.compile(r'data_[0-9a-f-]{36}')


def _value_boundary(before, after):
    """Do not substitute a different numeric fact under an existing ID."""
    if before['kind'] == after['kind'] == 'verbatim':
        return
    if before['kind'] == 'decimal':
        number = before['decimal']
        if after['kind'] == 'decimal' and after['decimal'] == number:
            return
        if after['kind'] == 'range' and set(after) == {'kind', 'raw', 'lower'}:
            if after['lower']['decimal'] == number:
                return
        if (after['kind'] == 'verbatim' and
                number in re.findall(r'-?\d+(?:\.\d+)?', after['raw'].replace(',', ''))):
            return
    raise ValueError('披露边界更正不得替换原数值')


def _documentation(value):
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return any(_documentation(v) for v in (value.values() if isinstance(value, dict) else value))
    return False


def _append_share_bindings(share, note, extra):
    if not isinstance(note.get('share_basis'), dict):
        raise ValueError('必须保留原股份关系')
    bindings = list(share['bindings'])
    additions = note['share_basis']['bindings'][len(bindings):]
    if [b['record_id'] for b in additions] != extra:
        raise ValueError('须按相同次序追加逐项股份绑定')
    templates = {(b['measure'], tuple(b['reflected_event_ids'])) for b in bindings
                 if b['reflected_event_ids'] is not None}
    if not share['events']:
        templates.add(('shares', ()))
    for b in additions:
        events = b['reflected_event_ids']
        if events is None or (b['measure'], tuple(events)) not in templates:
            raise ValueError('股份绑定须沿用已核事件反映口径')
    return dict(share, bindings=bindings + additions)


class Remediation:
    """Require a separately hashed before/after ledger for corrections beyond ordinary batches."""
    def __init__(self, proof, review, nr, company, approval, read_candidate):
        self.evidence = [proof.get('ledger'), proof.get('judgments')]
        self.ledger, self.decisions = [raw_admission.loads_json(read_candidate(s)) for s in self.evidence]
        folder = Path(approval).parent / '交审包' / company
        if (review['review_ref'] != str(folder / '逐项依据.json')
                or proof['ledger']['path'] != review['review_ref']
                or proof['judgments']['path'] != str(folder / '判断核对.json')
                or (nr and nr['review_ref'] != proof['judgments']['path'])):
            raise ValueError('须绑定本次批准对应的公司核查底稿')
        if 'indirect' in proof:
            self.evidence.append(proof['indirect'])
        self.detached = set()
        self.raw_ids = set()
        self.originals = {}
        self.pairs = self.decisions.get('duplicates', {})
        self.approval = approval
        self.synced = set()
        self.periods = set()
        self.resolved_bindings = set()
        self.case_ids = {i for c in self.ledger['cases'].values()
                         if _documentation(c.get('basis')) and _documentation(c.get('why'))
                         for i in c['ids']}

    def raw(self, name, packet, candidate, file_hash):
        rows = {r['id']: r for r in candidate['records']}
        old = packet['records']
        original_ids = {r['id'] for r in old}
        if self.pairs:
            self.originals.update({r['id']: (packet['source']['id'], r) for r in old if r['id'] in self.case_ids})
        for i, item in self.ledger['affected'].items():
            if item['file'] != name:
                continue
            self.raw_ids.add(i)
            index = item['index']
            if index is None and i in original_ids:
                raise ValueError('现有披露不得以空写前记录冒充补录')
            if index is not None and (type(index) is not int or not 0 <= index < len(old)):
                raise ValueError('原披露底稿下标无效')
            a, b = old[index] if index is not None else None, rows.get(i)
            if ((a or b or {}).get('id') != i or digest(a) != digest(item['before'])
                    or digest(b) != digest(item['after'])
                    or (raw_digest(packet, a) if a else None) != item['before_sha256']
                    or (raw_digest(candidate, b) if b else None) != item['after_sha256']
                    or not _documentation(item['why']) or not _documentation(item['basis'])
                    or not any(i in self.ledger['cases'][j]['ids'] for j in item['cases'])
                    or self.ledger['sources'][name] != dict(source=packet['source'], sha256=file_hash)):
                raise ValueError('原披露逐项前后版本、来源或依据不符')

    def value(self, old, new):
        item = self.ledger['affected'][old['id']]
        a, b = old['value'], new['value']
        if old['id'] not in self.case_ids:
            raise ValueError('值更正须逐项核实问题和依据')
        if (a['kind'] == 'verbatim' and b['kind'] == 'decimal'
                and a['raw'] == b['raw'] + ',' and b['raw'].replace(',', '') == b['decimal']):
            return
        if (a['kind'] == b['kind'] == 'missing' and a['raw'] == b['raw'] == '-'
                and a['reason'] == 'not_disclosed' and b['reason'] == 'unknown' and _documentation(b.get('note'))):
            return
        if a['kind'] == b['kind'] == 'decimal' and old['label'] != new['label']:
            text = json.dumps([item['why'], item['basis']], ensure_ascii=False).replace(',', '')
            numbers = re.findall(r'-?\d+(?:\.\d+)?', text)
            if (b['decimal'] in numbers and all(re.fullmatch(re.escape(v['decimal']) + r'(?:\s*億元)?',
                                                             v['raw'].replace(',', '')) for v in (a, b))):
                return
        raise ValueError('原披露值更正超出逐项核实范围')

    def check_percentage_unbinding(self, ids, share):
        bindings = {b['record_id']: b for b in share['bindings']}
        for i in ids:
            if bindings[i].get('measure') != 'per_share':
                raise ValueError('非每股绑定不得解除')
            row = self.ledger['affected'].get(i, {})
            a, b = row.get('before'), row.get('after')
            if (not a or not b or i not in self.case_ids
                    or a['context']['unit'] != '元/股' or b['context']['unit'] not in ('%', '％')
                    or b['context']['currency'] is not None or digest(a['value']) != digest(b['value'])):
                raise ValueError('只可解除原数不变且确认为百分比的每股误绑')
            for ctx in (a['context'], b['context']):
                headers = ctx.get('column_headers', [])
                comparisons = [*headers, *(d['value'] for d in ctx.get('dimensions', []))]
                if (not any(re.search('同比|上年同期|去年同期', h) for h in headers)
                        or any(re.search('环比|環比|qoq|quarter-over-quarter', h, re.I) for h in comparisons)):
                    raise ValueError('须明确原表同比列，且不得混用环比')

    def resolve_events(self, kept, share, note):
        """Resolve an unknown binding only to the complete, previously checked event template."""
        proposed = note['share_basis']['bindings']
        if len(proposed) != len(kept):
            raise ValueError('不得增减股份事件绑定')
        events = [e['id'] for e in share['events']]
        resolved = set()
        for a, b in zip(kept, proposed):
            if digest(a) == digest(b):
                continue
            i = a['record_id']
            if (not events or a.get('reflected_event_ids', False) is not None
                    or digest(dict(a, reflected_event_ids=events)) != digest(b)
                    or i not in self.case_ids or not any(
                        t.get('measure') == a['measure'] and t.get('reflected_event_ids') == events
                        for t in kept)):
                raise ValueError('仅可将逐项核实的未知绑定补为已验证的同类全事件口径')
            resolved.add(i)
        if resolved:
            self.resolved_bindings.update(resolved)
        return resolved

    def earlier_basis(self, before, note, documents):
        """Move a supported fiscal-quarter boundary back one quarter within the year."""
        previous = before.get('basis_change', {})
        old = previous.get('effective_period') or ''
        current = note.get('basis_change', {}).get('effective_period')
        match = re.fullmatch(r'(FY[0-9]{4}Q)([234])', old)
        if (not match or current != match[1] + str(int(match[2]) - 1)
                or note['summary'] == before['summary']
                or len(note['basis']) != len(before['basis']) + 1
                or note['basis'][:-1] != before['basis']
                or not set(before['record_ids']) <= self.case_ids):
            raise ValueError('口径起始季仅准按新原文前移一季并重核全部记录')
        evidence = note['basis'][-1]
        if not isinstance(evidence, dict) or not isinstance(evidence.get('reference'), str):
            raise ValueError('新生效季须有具体原件定位')
        identifier, _, locator = evidence['reference'].partition(' / ')
        matches = [src for src in documents if src['id'] in before['source_ids']
                   and any(ident['scheme'] in ('SEC accession/file', 'document_id', 'Local IR document_id')
                           and ident['value'] == identifier for ident in src.get('identifiers', []))]
        if (evidence.get('kind') != 'company_disclosure' or not _documentation(evidence.get('text'))
                or not identifier.strip() or not locator.strip() or len(matches) != 1
                or re.findall(r'(?<![A-Za-z0-9])FY[0-9]{4}Q[1-4](?![A-Za-z0-9])',
                              matches[0]['title']) != [current]):
            raise ValueError('须引用原绑定内新起始季度的披露编号及原文')
        return dict(before, summary=note['summary'], basis=note['basis'],
                    basis_change=dict(previous, effective_period=current))

    def check_section_removal(self, note, touched, removed, sources):
        """Retain an audited pair when only a stray cash flow section header is removed."""
        ids = set(note['record_ids'])
        choice = note['selection']
        if (choice.get('kind') != 'reconciliation' or len(ids) != 2 or ids & removed
                or len(touched) != 1 or set(choice['preferred_record_ids']) != touched
                or not ids <= sources.keys() or len({sources[i] for i in ids}) != 1
                or not any(ids <= set(case['ids']) and _documentation(case.get('why'))
                           and _documentation(case.get('basis')) for case in self.ledger['cases'].values())):
            raise ValueError('原勾稽两方须同源、共同复核且只涉及所选行')
        row = self.ledger['affected'][next(iter(touched))]
        a = row['before']
        headers = a['context'].get('column_headers', [])
        if (len(headers) < 2 or not re.fullmatch(
                r'(?:(?:condensed|consolidated|unaudited) )*statements? of cash flows',
                a['context'].get('statement', ''), re.I)
                or not re.fullmatch(r'Cash flows from (operating|investing|financing) activities:', headers[-1])
                or digest(dict(a, context=dict(a['context'], column_headers=headers[:-1]))) != digest(row['after'])):
            raise ValueError('已有勾稽只可移除误继承的末级现金流分区标题')
        return ids

    def selection_heading(self, before, note, touched, removed):
        """Mirror exactly one corrected parent heading without changing a prior user choice."""
        ids = set(before['record_ids'])
        if (before['selection'].get('kind', 'user_selection') != 'user_selection' or not touched or ids & removed
                or not ids <= self.case_ids or before.get('source_ids') or 'share_basis' in before
                or not any(x['kind'] == 'user_instruction' for x in before['basis'])):
            raise ValueError('受影响的原选值须保留用户依据并逐条重核')
        for i in touched:
            row = self.ledger['affected'][i]
            a, b = row['before'], row['after']
            old = a['context'].get('dimensions', [])
            new = b['context'].get('dimensions', [])
            delta = [(x, y) for x, y in zip(old, new, strict=True) if x != y]
            if (len(delta) != 1 or delta[0][0]['name'] != '分项或上级行'
                    or digest(dict(a, context=dict(a['context'], dimensions=new))) != digest(b)):
                raise ValueError('已选值记录只允许同步一项原表上级行')
            x, y = delta[0]
            source = x['value']
            target = y['value']
            if (not source.strip() or not target.strip() or dict(x, value=target) != y
                    or before['scope'].count(source) != 1 or target in before['scope']
                    or not re.search(r'(?<!\S)' + re.escape(source) + r'(?!\S)', before['scope'])
                    or digest(dict(before, scope=before['scope'].replace(source, target))) != digest(note)):
                raise ValueError('附注仅准原样替换同一个上级行，保留原选值及其余说明')
        return ids

    def note(self, before, note, removed, sources=None, documents=()):
        if (before['category'] not in raw_admission.LIMITATIONS
                or 'selection' in before or not before['record_ids']):
            raise ValueError('仅准修订记录级事实限制')
        prior, current = before['record_ids'], note['record_ids']
        old, new = set(prior), set(current)
        expected = dict(before)
        resolved = set()
        if before['source_ids']:
            if before.get('basis_change') != note.get('basis_change'):
                expected = self.earlier_basis(before, note, documents)
            else:
                expected = dict(before, scope=note['scope'], summary=note['summary'], basis=note['basis'])
            if (not sources or 'share_basis' in before or old & removed
                    or {sources.get(i) for i in prior} != set(before['source_ids'])
                    or digest(expected) != digest(note)):
                raise ValueError('已有来源的记录限制须保留绑定、类别及完整来源')
            return old
        if 'share_basis' in before and new - old:
            extra = current[len(prior):]
            if (current[:len(prior)] != prior or len(new) != len(current)
                    or new & removed or not set(extra) <= self.case_ids):
                raise ValueError('仅可在原股份关系后追加本批逐项核实的记录')
            expected['record_ids'] = current
            share = before['share_basis']
            expected['share_basis'] = _append_share_bindings(share, note, extra)
            end = note['share_basis'].get('coverage_end')
            if end != share.get('coverage_end'):
                evidence = self.ledger.get('extensions', {}).get(note['id'], {})
                known = note['share_basis']['known_by']
                events = {e['id'] for e in share['events']}
                links = expected['share_basis']['bindings'][len(share['bindings']):]
                if (not share['coverage_end'] < end <= known or known < share['known_by']
                        or evidence.get('no_new_events') is not True
                        or not all(_documentation(evidence.get(k)) for k in ('basis', 'why'))
                        or any(b['measure'] != 'shares' or set(b['reflected_event_ids']) != events for b in links)):
                    raise ValueError('股份区间延长仅适用于逐项核定无新拆并的新增股数')
                if old.intersection(self.ledger['affected']):
                    raise ValueError('延长覆盖时不得同时改动原绑定披露')
                for i in extra:
                    item = self.ledger['affected'].get(i)
                    if not item or item['before'] is not None or not item['after']:
                        raise ValueError('延长覆盖仅可补录股数')
                    period = item['after']['context']['period']
                    first_day = SHARES.public_day(period.get('instant') or period['start'])
                    published = self.ledger['sources'][item['file']]['source'].get('published_at')
                    if (first_day <= date.fromisoformat(share['coverage_end']) or not published
                            or SHARES.public_day(published) > date.fromisoformat(known)):
                        raise ValueError('新增股数须晚于原区间且来源不晚于核定日')
                expected['share_basis'].update(coverage_end=end, known_by=known)
        elif 'share_basis' in before:
            share = before['share_basis']
            split = old - new - removed
            if split:
                if old & removed:
                    raise ValueError('撤出股份记录与解除误绑须分别核定')
                self.check_percentage_unbinding(split, share)
            kept = [b for b in share['bindings'] if b['record_id'] not in removed | split]
            if split or old & removed:
                expected['share_basis'] = dict(share, bindings=kept)
            else:
                resolved = self.resolve_events(kept, share, note)
                expected['share_basis'] = dict(share, bindings=note['share_basis']['bindings'])
            expected['record_ids'] = [i for i in prior if i not in removed | split]
        else:
            for k in ('summary', 'scope', 'basis', 'record_ids', 'category'):
                expected[k] = note[k]
        if (digest(expected) != digest(note) or [i for i in prior if i in new] != [i for i in current if i in old]):
            raise ValueError('不得改变选值、股份事件、未撤出股份绑定或其他附注字段')
        affected = ((old ^ new) - removed) | resolved
        self.detached.update(old - new - removed)
        if (not note['summary'].startswith(before['summary']) or note['category'] != before['category']
                or digest(note['basis']) != digest(before['basis'])):
            affected |= new
        if note['scope'] != before['scope'] and not new <= affected:
            raise ValueError('更改限制适用范围须重新核定全部绑定')
        if before['summary'] != note['summary'] and not (affected or new.intersection(self.raw_ids)):
            raise ValueError('附注说明须对应本批核定披露')
        return affected

    def check_decision(self, b, previous):
        decision = self.decisions['review'].get(b['id'], {})
        expected = dict(target=b['target_record_id'], item=b['item'], prior=previous['period'], current=b['period'],
                        basis=b['note'], sources=b['sources'], amount=b['amount'], direction=b['direction'],
                        review=b['review_ref'], category=('adjust_' if b['adjust'] else 'retain_') + b['fact_status'])
        if any(k not in decision or digest(decision[k]) != digest(v) for k, v in expected.items()):
            raise ValueError('判断核对与变动明细不一致')

    def correct_locator(self, a, b):
        target = a['target_record_id']
        item = self.ledger.get('affected', {}).get(target)
        if not item or len(a['sources']) != 1 or not item['before'] or not item['after']:
            return False
        original = a['sources'][0]
        old = item['before']['context'].get('statement')
        new = item['after']['context'].get('statement')
        if (not old or not new or old == new or not original['locator'].startswith(old + ' / ')
                or self.ledger['sources'][item['file']]['source']['id'] != original['source_id']
                or not any({target, a['id']} <= set(self.ledger['cases'][x]['ids']) for x in item['cases'])):
            return False
        loc = new + original['locator'][len(old):]
        return digest(dict(a, sources=[dict(original, locator=loc)])) == digest(b)

    def judgment(self, a, b, dependencies):
        i = a['id']
        if digest(self.ledger['normalize'].get(i)) != digest(dict(before=a, after=b)):
            raise ValueError('判断前后明细不符')
        self.check_decision(b, a)
        self.synced.add(i)
        if digest(dict(a, period=b['period'])) == digest(b):
            self.periods.add(i)
            return False  # Retain the ordinary period-only controls.
        refs = set(RAW_ID.findall(json.dumps(b, ensure_ascii=False)))
        if i not in self.case_ids or not refs <= dependencies:
            raise ValueError('判断修订缺少逐项核实或实际依赖')
        if a['sources'] != b['sources']:
            if self.correct_locator(a, b):
                return True
            kept = [s for s in a['sources'] if not self.detached.intersection(RAW_ID.findall(json.dumps(s)))]
            removed = set(RAW_ID.findall(json.dumps(a['sources']))) - refs
            if (kept and removed and removed <= self.detached and not removed & dependencies
                    and digest(dict(a, sources=kept)) == digest(b)):
                return True
        execution = b.get('execution') or {}
        if (a['adjust'] is True and a['fact_status'] == 'complete' and a['amount'] and a['direction']
                and not a.get('execution') and execution.get('status') == 'unavailable'
                and execution.get('reason') == 'unallocated' and _documentation(execution.get('detail'))
                and digest(dict(a, amount=None, direction=None, fact_status='gap', execution=execution,
                                note=a['note'] + ' ' + execution['detail'])) == digest(b)):
            return True
        raise ValueError('判断仅允许解除误引或标记未分摊执行缺口')

    def finish(self, actual, scoped, docs, nr):
        affected = self.ledger['affected']
        paired = self.ledger['unchanged_limitations']
        changed = actual['fields'].keys() | actual['additions'].keys()
        if (self.raw_ids != affected.keys() or affected.keys() != changed | actual['withdrawals'].keys()
                or paired.keys() != scoped - changed or self.ledger['notes'].keys() != actual['notes'].keys()
                or self.ledger['normalize'].keys() != self.synced
                or sorted(self.synced) != self.decisions['synchronized']
                or sorted(self.periods) != sorted(self.decisions['changed_periods'])
                or not {r['id'] for r in (nr or {}).get('records', [])} <= self.decisions['review'].keys()):
            raise ValueError('逐项依据范围与实际差分不符')
        if paired:
            files = {t['file'] for t in paired.values()}
            for name in files:
                packet = docs[name]
                rows = {r['id']: r for r in packet['records']}
                for i, t in paired.items():
                    if t['file'] == name and (i not in rows or digest(t['before']) != digest(rows[i])
                                              or t['after_sha256'] != raw_digest(packet, rows[i])):
                        raise ValueError('重新核定的附注关联记录与底稿不符')
        for item in self.ledger['notes'].values():
            note = item['after']
            if 'share_basis' not in note:
                continue
            share = note['share_basis']
            linked = set(note['record_ids'])
            for i in linked - set(item['before']['record_ids']) | (linked & self.resolved_bindings):
                row = affected[i]['after'] if i in affected else paired[i]['before']
                SHARES.check_record_period(row, date.fromisoformat(share['coverage_start']),
                                           date.fromisoformat(share['coverage_end']),
                                           date.fromisoformat(share['known_by']))


def _fields(old, new, remedy=None):
    if digest({**old, 'context': new['context'], 'value': new['value'],
               'label': new['label']}) != digest(new):
        raise ValueError('更正不得改变记录身份、来源性质或冻结状态')
    a, b = old['context'], new['context']
    delta = {k for k in a.keys() | b.keys()
             if k not in a or k not in b or digest(a[k]) != digest(b[k])}
    if not delta <= CONTEXT:
        raise ValueError('超出已支持披露字段')
    fields = ['context.' + k for k in delta]
    if old['label'] != new['label']:
        fields.append('label')
    if digest(old['value']) != digest(new['value']):
        if remedy:
            remedy.value(old, new)
        else:
            _value_boundary(old['value'], new['value'])
        fields.append('value')
    return sorted(fields)


def _published_day(old, new, public_by):
    """Only complete a missing day. All record identities depend on the source."""
    day = new['source']['published_at']
    if (old['source']['published_at'] is not None or not isinstance(day, str)
            or not public_by or date.fromisoformat(day).isoformat() != day
            or date.fromisoformat(day) > date.fromisoformat(public_by)
            or not old['records']
            or digest(dict(old, source=dict(old['source'], published_at=day))) != digest(new)):
        raise ValueError('发布日期仅准凭证据补空，不得晚于原公开上界或同时改写本包其他内容')


def _raw_delta(old, new, actual, remedy=None, public_by=None):
    frozen_records.check_update(old, new)
    if digest(dict(old, records=[])) != digest(dict(new, records=[])):
        if not remedy:
            raise ValueError('不得更换主体、来源或包元数据')
        _published_day(old, new, public_by)
        for row in old['records']:
            actual['fields'][row['id']] = ['source.published_at']
        return
    before = {r['id']: r for r in old['records']}
    after = {r['id']: r for r in new['records']}
    remaining = [i for i in before if i in after]
    if list(after)[:len(remaining)] != remaining:
        raise ValueError('保留记录须维持原顺序，补录仅准追加')
    for i in before.keys() - after.keys():
        if before[i]['origin'] != 'source':
            raise ValueError('仅允许撤出误提的原披露')
        actual['withdrawals'][i] = raw_digest(old, before[i])
    for i in after.keys() - before.keys():
        actual['additions'][i] = raw_digest(new, after[i])
    changes = 0
    for i in remaining:
        if digest(before[i]) != digest(after[i]):
            actual['fields'][i] = _fields(before[i], after[i], remedy)
            changes += 1
    if not changes and before.keys() == after.keys():
        raise ValueError('不得重写无变化的原披露文件')


def _comparable_pair(ledger, ids, preferred, explanation):
    # Date-only rechecks are verified by raw(), the other rows by finish().
    rows = {}
    for i in ids:
        entry = ledger['unchanged_limitations'].get(i) or ledger.get('affected', {}).get(i)
        if not entry or not entry.get('before'):
            return False
        rows[i] = entry['before']
    a, b = rows[preferred], rows[next(iter(ids - {preferred}))]
    x, y = a['context'], b['context']
    if any(x.get(key) != y.get(key) for key in ('unit', 'currency')):
        return False
    p, q = x['period'], y['period']
    if ((p.get('instant') and p['instant'] == q.get('instant'))
            or (p.get('start') and p.get('end') and p['start'] == q.get('start') and p['end'] == q.get('end'))):
        return True
    # An earlier instant tag can contradict a dated initial recognition row.
    # Preserve both tags. Require a single closing day, equal amounts, the
    # explicit date on both original passages and both dates in the decision.
    day = p.get('instant') or (p.get('start') if p.get('start') == p.get('end') else None)
    other = q.get('instant')
    if (not day or not other or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', day)
            or not other < day or day not in explanation or other not in explanation
            or x.get('scale') != y.get('scale') or a['value'].get('kind') != 'decimal'
            or a['value'].get('decimal') != b['value'].get('decimal')):
        return False
    d = date.fromisoformat(day)
    stamp = f'{d:%B} {d.day}, {d.year}'
    return (any(stamp in text for text in x.get('source_notes', []))
            and any(f'initial recognition ({stamp})' in text for text in y.get('source_notes', [])))


def _reconciliation(note, sources, remedy, protected):
    ids = set(note['record_ids'])
    decision = note['selection']
    preferred = decision.get('preferred_record_ids', [])
    if (not remedy or decision.get('kind') != 'reconciliation'
            or len(ids) != 2 or len(preferred) != 1 or preferred[0] not in ids
            or ids & protected or not ids <= remedy.case_ids
            or not ids <= sources.keys() or len({sources[i] for i in ids}) != 1
            or not {'company_disclosure', 'review_conclusion'} <= {b['kind'] for b in note['basis']}
            or not any(ids <= set(case['ids']) and _documentation(case.get('why'))
                       and _documentation(case.get('basis')) for case in remedy.ledger['cases'].values())):
        raise ValueError('仅可新增同一来源、同一勾稽事项的两条竞争记录选值，须保留原值及已有决定')
    if not _comparable_pair(remedy.ledger, ids, preferred[0], decision.get('explanation', '')):
        raise ValueError('不得将独立期间或不同单位的披露作为同一事项勾稽选值')
    protected.update(ids)


def _notes_delta(old, new, actual, sources, remedy=None, documents=()):
    frozen_records.check_update(old, new)
    prior, notes = old['notes'], new['notes']
    if len(notes) < len(prior) or digest(dict(old, notes=notes)) != digest(new):
        raise ValueError('不得删除附注、改动覆盖以外的附注包信息')
    affected = set()
    removed = set(actual['withdrawals'])
    # Rechecking the source day changes the Raw digest but leaves the row intact.
    modified = {i for i, fields in actual['fields'].items() if fields != ['source.published_at']}
    protected = modified | set(actual.get('additions', {}))
    protected.update(i for n in prior if 'selection' in n for i in n['record_ids'])
    for index, note in enumerate(notes):
        before = prior[index] if index < len(prior) else None
        ids = note['record_ids']
        if before and 'selection' in before and modified.intersection(before['record_ids']):
            touched = modified.intersection(before['record_ids'])
            if remedy and digest(before) == digest(note):
                affected.update(remedy.check_section_removal(note, touched, removed, sources))
                continue
            if (not remedy or digest(remedy.ledger['notes'].get(note['id']))
                    != digest(dict(before=before, after=note))):
                raise ValueError('本次更正涉及有效选值，须另行审核')
            affected.update(remedy.selection_heading(
                before, note, touched, removed))
            actual['notes'][note['id']] = digest(note)
            continue
        if before and digest(before) == digest(note):
            continue
        if 'selection' in note:
            if before:
                raise ValueError('不得更改已有选值')
            _reconciliation(note, sources, remedy, protected)
        if note['category'] not in raw_admission.LIMITATIONS or not ids:
            raise ValueError('仅允许逐记录事实限制及其绑定')
        if remedy and digest(remedy.ledger['notes'].get(note['id'])) != digest(dict(before=before, after=note)):
            raise ValueError('附注前后明细不符')
        if remedy and before:
            extra = remedy.note(before, note, removed, sources, documents)
        elif before:
            retained = [i for i in before['record_ids'] if i not in removed]
            extra = ids[len(retained):]
            expected = dict(before, record_ids=retained + extra)
            if not before['record_ids']:
                raise ValueError('不得改变来源级限制的适用范围')
            if before['summary'] != note['summary']:
                if not (note['summary'].startswith(before['summary']) and
                        (modified.intersection(ids) or extra)):
                    raise ValueError('附注说明只准针对本次更正追加')
                expected['summary'] = note['summary']
            if before['source_ids'] and any(sources.get(i) not in before['source_ids'] for i in extra):
                raise ValueError('绑定超出原附注适用来源')
            if 'share_basis' in before:
                share = before['share_basis']
                if removed.intersection(before['record_ids']):
                    raise ValueError('不得移除既有股份绑定')
                expected['share_basis'] = _append_share_bindings(share, note, extra)
            if digest(expected) != digest(note):
                raise ValueError('超出逐记录限制及绑定更正范围')
        else:
            if note['source_ids'] or set(note) - {
                    'id', 'category', 'record_ids', 'source_ids', 'summary', 'scope',
                    'basis', 'review_ref', 'basis_change', 'selection'}:
                raise ValueError('新增附注仅准记录级事实限制')
            extra = ids
        affected.update(extra)
        actual['notes'][note['id']] = digest(note)
    if removed and removed.intersection(RAW_ID.findall(json.dumps(new, ensure_ascii=False))):
        raise ValueError('读取附注仍引用撤出的原披露')
    return affected


def check_reference(root, plan, read_candidate):
    """Recheck the two path bases and the same approval bytes through publish."""
    project = Path(root).resolve().parent
    ledger, auth = plan['reference_ledger'], plan['reference_approval']
    old = project / ledger['path']
    new = Path(root) / 'reading_notes' / '../../' / ledger['path']
    if old.resolve(strict=True) != old or new.resolve(strict=True) != old:
        raise ValueError('更正前后底稿必须指向同一实际文件')
    for spec, path in ((ledger, old), (ledger, new), (auth, project / auth['path'])):
        read_candidate(dict(spec, path=str(path)))


def _reference_delta(root, previous, approval, proof, prior, candidate, actual, read_file):
    """Only repair relative links of notes added by the last approved batch."""
    company = previous['company']
    base = previous.get('context_update', {})
    original = base.get('dependency_review', {})
    auth, ledger = proof.get('authorization'), proof.get('ledger')
    task = Path(approval).parent
    folder = task / '交审包' / company
    if (len(task.parts) != 3 or task.parts[:2] != ('records', 'reviews') or task.name == '..'
            or approval != str(task / '批准与范围.json') or approval != previous['authorization_ref']
            or not isinstance(auth, dict) or auth.get('path') != approval
            or not isinstance(ledger, dict) or ledger.get('path') != str(folder / '逐项依据.json')
            or original.get('path') != str(folder / '依赖核验.json') or not previous.get('change_log')):
        raise ValueError('须沿用上一批同一公司的原批准与底稿')
    project = Path(root).resolve().parent
    decision = read_file(project, approval, auth.get('sha256'))
    scope = decision.get('companies', {}).get(company, {})
    if (decision.get('approved') is not True or scope.get('preflight') != digest(base)
            or any(scope.get('review', {}).get(s['path']) != s.get('sha256') for s in (original, ledger))):
        raise ValueError('原批准未覆盖上批预验、依赖核验或底稿版本')
    prior_proof = read_file(project, original['path'], original['sha256'])
    if prior_proof.get('status') != 'batch_correction' or prior_proof.get('ledger') != ledger:
        raise ValueError('更正引用须与上一批核定底稿完全一致')
    changes = publication_changes.load(root, company, previous['change_log'], previous['transaction_id'],
                                       previous['files'], raw_admission.loads_json)['changes']
    added = changes.get(f'reading_notes/{company}.json', {}).get('collections', {}).get('notes', {}).get('added', [])
    frozen_records.check_update(prior, candidate)
    expected, affected = [], set()
    for note in prior['notes']:
        if note['id'] in added and note.get('review_ref') == ledger['path']:
            if (note['category'] not in raw_admission.LIMITATIONS or not note['record_ids']
                    or note['source_ids'] or 'selection' in note or 'share_basis' in note):
                raise ValueError('底稿更正仅限上批新增的逐记录事实限制')
            note = dict(note, review_ref='../../' + ledger['path'])
            actual['notes'][note['id']] = digest(note)
            affected.update(note['record_ids'])
        expected.append(note)
    if not affected or digest(dict(prior, notes=expected)) != digest(candidate):
        raise ValueError('仅允许更正上批新增附注的底稿相对路径')
    return affected


def _same_passage(raw, kept, corrected, passage, quote):
    # A truncated excerpt can inherit the preceding segment's name. Require
    # one amount, the same excerpt ending, and one newly identified segment.
    ctx, other = raw['context'], kept['context']
    title = corrected['context'].get('dimensions', [])
    common = other.get('dimensions', [])
    previous = ctx.get('dimensions', [])
    extra = [v for v in previous if v not in common]
    if raw['value']['kind'] != 'decimal':
        raise ValueError('重复摘录必须对应明确金额')
    amount = Decimal(raw['value']['decimal'])

    def occurrences(text):
        values = re.findall(r'(?<![.0-9])[-+]?\d+(?:,\d{3})*(?:\.\d+)?(?![.0-9])', text)
        return sum(Decimal(v.replace(',', '')) == amount for v in values)

    if (len(extra) != 1 or len(title) != len(common) + 1 or title[:-1] != common
            or [v for v in previous if v != extra[0]] != common
            or extra[0]['name'] != title[-1]['name'] or title[-1]['value'] == extra[0]['value']
            or title[-1]['value'] not in quote or extra[0]['value'] in quote
            or extra[0]['value'] not in passage or occurrences(passage) != 1 or occurrences(quote) != 1
            or ctx.get('source_notes') != [passage] or other.get('source_notes') != [quote]
            or digest(dict(ctx, dimensions=common, source_notes=[quote])) != digest(other)):
        raise ValueError('重复摘录须同一原句及金额，且仅纠正由上文误带的分部')


def _quarter_to_year(before, after):
    # Only a final fiscal quarter and a year ending on the same day.
    if not before.get('end') or before['end'] != after.get('end') or not all(
            p.get('start') for p in (before, after)):
        return False
    end = date.fromisoformat(before['end'])
    quarter, year = (1 + (end - date.fromisoformat(p['start'])).days for p in (before, after))
    return quarter in (89, 90, 91, 92, 98) and year in (364, 365, 366, 371)


def _paired_judgments(old, new, actual, remedy, entries):
    """Only drop a stale copy of a judgment still present on its verified peer."""
    pairs = remedy.decisions.get('duplicates', {}) if remedy else {}
    if not pairs:
        return set(), set()
    prior = {a['id']: a for a in old['records']}
    current = {a['id']: a for a in new['records']}
    dropped = set(pairs)
    if (not dropped <= prior.keys() or dropped & current.keys()
            or not dropped <= remedy.case_ids or not entries):
        raise ValueError('撤出判断须逐笔列明、实际移除并有保留判断审核')
    retained = set()
    for key, evidence in pairs.items():
        a = prior[key]
        survivor = evidence['retained']
        peer = prior.get(survivor)
        if (not peer or survivor not in entries or survivor not in remedy.case_ids
                or digest(current.get(survivor)) != digest(peer)
                or digest(evidence.get('before')) != digest(a)
                or evidence.get('retained_sha256') != digest(peer)
                or not _documentation(evidence.get('basis')) or not _documentation(evidence.get('why'))):
            raise ValueError('重复判断的原版本、保留版本或证据未核定')
        i, j = a['target_record_id'], peer['target_record_id']
        if (i == j or i not in remedy.originals or j not in remedy.originals
                or not {i, j} <= remedy.case_ids or j in actual['withdrawals']
                or j not in {r['record_id'] for r in entries[survivor]['raw_dependencies']}):
            raise ValueError('重复判断须对应同一已核原表的不同目标')
        entry = entries[survivor]
        refs = set(RAW_ID.findall(json.dumps(peer))) | {j}
        if (entry['approval_ref'] != remedy.approval or
                not refs <= {r['record_id'] for r in entry['raw_dependencies']}):
            raise ValueError('保留判断须使用本批批准并列明全部引用')
        remedy.check_decision(peer, peer)
        source, raw = remedy.originals[i]
        other, kept = remedy.originals[j]
        ctx = raw['context']
        if (other != source or raw['label'] != kept['label']
                or any(s['source_id'] != source for s in a['sources'])
                or not any({i, j, key, survivor} <= set(c['ids']) and _documentation(c.get('basis'))
                           and _documentation(c.get('why')) for c in remedy.ledger['cases'].values())):
            raise ValueError('须同源同项目且有共同逐项依据')
        expected = dict(a, id=survivor, target_record_id=j)
        if i in actual['withdrawals']:
            # A duplicated passage may have captured a longer prefix of the same quote.
            if (a['adjust'] is not False or a['amount'] is not None or a['direction'] is not None
                    or len(a['sources']) != 1 or len(peer['sources']) != 1
                    or digest(raw['value']) != digest(kept['value'])
                    or any(ctx.get(k) != kept['context'].get(k) for k in ('unit', 'currency', 'scale', 'period'))
                    or actual['fields'].get(j) != ['context.dimensions']):
                raise ValueError('仅允许同值同期间的重复保留项随误提撤出')
            quote = peer['sources'][0].get('quote')
            passage = a['sources'][0].get('quote')
            if not quote or not passage:
                raise ValueError('重复摘录缺少原始引句')
            _same_passage(raw, kept, remedy.ledger['affected'][j]['after'], passage, quote)
            if not quote.strip() or not passage.endswith(quote):
                raise ValueError('保留引句不匹配')
            expected['sources'] = [dict(a['sources'][0], quote=quote)]
        else:
            # A comparison column was mistaken for another column of the very same row.
            fields = set(actual['fields'].get(i, ()))
            if (a['period']['basis'] != 'single_quarter' or j in actual['fields']
                    or 'context.period' not in fields or fields - {'context.period', 'context.column_headers'}
                    or digest(ctx) != digest(kept['context']) or not ctx.get('table')
                    or any(ctx['period'].get(k) != a['period'].get(k) for k in ('instant', 'start', 'end'))
                    or not _quarter_to_year(ctx['period'], remedy.ledger['affected'][i]['after']['context']['period'])):
                raise ValueError('仅允许原列不变且误绑列实际改期的重复判断撤出')
        if not a['sources'] or digest(peer) != digest(expected):
            raise ValueError('判断内容或执行口径不同，不得撤出')
        retained.add(survivor)
    return dropped, retained


def _normalize_delta(old, new, actual, review, approval, remedy=None, dated=None):
    """All directly affected judgments are rechecked, including quoted Raw IDs."""
    changed = actual['fields'].keys()
    removed = set(actual['withdrawals'])
    entries = {e['id']: e for e in review['records']} if review is not None else {}
    if old is not new:
        frozen_records.check_update(old, new)
        if digest(dict(old, records=[])) != digest(dict(new, records=[])):
            raise ValueError('不得更换 Normalize 身份或元数据')
    dropped, affected = _paired_judgments(old, new, actual, remedy, entries)
    synced = 0
    survivors = (a for a in old['records'] if a['id'] not in dropped)
    for a, b in zip(survivors, new['records'], strict=True):
        if a['id'] != b['id']:
            raise ValueError('不得替换或重排判断')
        if dropped and dropped.intersection(re.findall(r'adjustment_[0-9a-f-]{36}', json.dumps(b))):
            raise ValueError('仍引用已撤出的重复判断')
        refs = set(RAW_ID.findall(json.dumps(a, ensure_ascii=False)))
        if refs & removed:
            raise ValueError('Normalize 仍引用撤出的原披露')
        touched = refs & changed
        modified = old is not new and digest(a) != digest(b)
        dates = {s['source_id'] for s in a['sources']} & dated.keys() if dated else set()
        if touched or dates or (modified and remedy):
            affected.add(a['id'])
            entry = entries.get(a['id'])
            dependencies = {d['record_id'] for d in entry['raw_dependencies']} if entry else set()
            if (not entry or entry['approval_ref'] != approval or not touched <= dependencies
                    or any(dependencies.isdisjoint(dated[sid]) for sid in dates)):
                raise ValueError('缺少与变更披露对应的 Normalize 依赖核验')
            if remedy and not modified:
                remedy.check_decision(b, a)
        if modified:
            if remedy and remedy.judgment(a, b, {d['record_id'] for d in entry['raw_dependencies']}):
                synced += 1
                continue
            fields = actual['fields'].get(a['target_record_id'], [])
            if ('context.period' not in fields or (a['fact_status'] != 'gap' and
                    (a['fact_status'] != 'complete' or a['adjust'] is not False)) or a['amount'] is not None
                    or a['direction'] is not None or digest(dict(a, period=b['period'])) != digest(b)):
                raise ValueError('仅允许无金额方向的保留或缺口判断同步改期')
            synced += 1
    if (entries.keys() != affected or bool(affected) != (review is not None)
            or (old is not new and not (synced or dropped))):
        raise ValueError('Normalize 审核范围、实际引用或改期集合不一致')
    return synced


def plan(root, previous, approval, update, read_candidate, read_file):
    required = {'base_transaction_id', 'replacements', 'raw_review', 'dependency_review', 'batch_review'}
    if 'normalize_review' in update:
        required.add('normalize_review')
    if (not previous or set(update) != required
            or update['base_transaction_id'] != previous['transaction_id']):
        raise ValueError('缺少本批更正对应的已发布基线或核查材料')
    company = previous['company']
    notes = f'reading_notes/{company}.json'
    norm = f'normalize/{company}.json'
    before = previous['files']
    hashes = dict(before)
    replacements = update['replacements']
    if (not isinstance(replacements, dict) or notes not in replacements
            or not replacements.keys() <= before.keys()
            or any(not k.startswith(company + '/') and k not in (notes, norm) for k in replacements)):
        raise ValueError('批量更正仅适用既有公司原披露文件及其附注、判断')
    review = update['raw_review']
    nr = update.get('normalize_review')
    br = update['batch_review']
    proof = raw_admission.loads_json(read_candidate(update['dependency_review']))
    if (not isinstance(proof, dict) or proof.get('status') not in ('batch_correction', 'batch_reference', 'batch_remediation')
            or not isinstance(proof.get('basis'), str) or not proof['basis'].strip()
            or proof.get('base_transaction_id') != previous['transaction_id']
            or proof.get('raw_review_sha256') != digest(review)
            or proof.get('batch_review_sha256') != digest(br)
            or proof.get('normalize_review_sha256') != (digest(nr) if nr is not None else None)
            or ('normalize_review' in update and (not isinstance(nr, dict) or norm not in before))):
        raise ValueError('批量更正须核定实际依赖及对应审核版本')
    remedy = None
    if proof['status'] == 'batch_remediation':
        remedy = Remediation(proof, review, nr, company, approval, read_candidate)
    reference = proof['status'] == 'batch_reference'
    if reference and (set(replacements) != {notes} or nr is not None):
        raise ValueError('底稿引用更正只准替换读取附注')
    docs = {k: read_file(root, k, h) for k, h in before.items()}
    prior = docs[notes]
    coverage = {e['source_id']: e for e in prior['covered_sources']}
    reported = previous['raw_admission']['reported_sources']
    actual = dict(fields={}, withdrawals={}, additions={}, notes={})
    old_norm = docs.get(norm)
    dated = {}
    for name, spec in replacements.items():
        candidate = raw_admission.loads_json(read_candidate(spec))
        if name.startswith(company + '/'):
            packet = docs[name]
            sid = packet['source']['id']
            if (sid not in reported or sid not in coverage
                    or coverage[sid]['content_sha256'] != before[name]):
                raise ValueError('仅允许已核原披露且原覆盖匹配的来源')
            if remedy:
                remedy.raw(name, packet, candidate, before[name])
            upper = next((s['public_by'] for s in prior['source_availability'] if s['source_id'] == sid), None)
            _raw_delta(packet, candidate, actual, remedy, upper)
            if packet['source']['published_at'] != candidate['source']['published_at']:
                dated[sid] = {r['id'] for r in packet['records']}
            coverage[sid]['content_sha256'] = spec['sha256']
        docs[name] = candidate
        hashes[name] = spec['sha256']
    changed = actual['fields'].keys() | actual['additions'].keys()
    if changed.intersection(actual['withdrawals']):
        raise ValueError('不得迁移或重用已撤出记录身份')
    if reference:
        scoped = _reference_delta(root, previous, approval, proof, prior, docs[notes], actual, read_file)
    else:
        sources = {r['id']: p['source']['id'] for k, p in docs.items() if k.startswith(company + '/')
                   for r in p['records']}
        documents = [p['source'] for k, p in docs.items()
                     if k.startswith(company + '/') and p['source']['id'] in reported]
        scoped = changed | _notes_delta(prior, docs[notes], actual, sources, remedy, documents)
    if (br != actual or not any(actual.values()) or review.get('subject_id') != prior['subject']['id']
            or {e['id'] for e in review['records']} != scoped
            or any(e['approval_ref'] != approval or e['disposition'] != 'save' for e in review['records'])):
        raise ValueError('本批实际变动、附注与逐条批准范围不符')
    synced = 0
    if norm in before:
        synced = _normalize_delta(old_norm, docs[norm], actual, nr, approval, remedy, dated)
    result = dict(base_transaction_id=previous['transaction_id'], base_files_sha256=digest(before),
                  base_raw=previous['raw_admission'], base_normalize=previous.get('normalize_admission'),
                  dependency_review=update['dependency_review'], review_sha256=digest(review),
                  files_sha256=digest(hashes), replacements=sorted(replacements),
                  batch_review_sha256=digest(br), count=len(actual['fields']), scoped_count=len(scoped),
                  added_count=len(actual['additions']), withdrawn_count=len(actual['withdrawals']))
    if remedy:
        remedy.finish(actual, scoped, docs, nr)
        if remedy.decisions.get('duplicates'):
            if nr is None:
                raise ValueError('重复判断须同时复核保留项')
            result['duplicate_judgment_count'] = len(remedy.decisions['duplicates'])
        result['remediation_evidence'] = remedy.evidence
    if reference:
        result.update(reference_ledger=proof['ledger'], reference_approval=proof['authorization'])
    if nr is not None:
        result.update(normalize_review_sha256=digest(nr), synchronized_count=synced)
    return result, docs, hashes


class PublishedStructure:
    """Carry forward only immutable packet metadata and identical old rows.

    The plan freezes every prospective byte. raw_admission.check validates the
    schema of all changed or added rows. Recheck cross-packet identity over the
    full collection for both coverage and admission.
    """
    validate_bundles = staticmethod(raw_admission.RAW._identity_errors)


def check_dependencies(package, bundles, review, reported):
    ids = {entry['id'] for entry in review['records']}
    records = [r for r in package['records'] if r['id'] in ids]
    if len(records) != len(ids):
        raise ValueError('依赖审核未匹配实际判断')
    raw_ids = {d['record_id'] for e in review['records'] for d in e['raw_dependencies']}
    inputs = []
    for name, packet in bundles:
        rows = [r for r in packet['records'] if r['id'] in raw_ids]
        if rows:
            inputs.append(dict(packet, records=rows))
    normalize_admission.check(dict(package, records=records), inputs, review,
                              reported_source_ids=reported)
