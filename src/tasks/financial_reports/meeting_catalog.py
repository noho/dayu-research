"""Publish reviewed shareholder meeting materials, independently of fiscal selection."""
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

from schemas.file_transactions import locked, write_bytes, write_json
from src.research_tools.artifacts import sha256_bytes, strict_json_loads
from src.tasks.company_scope import encoded
from src.tasks.financial_reports import meetings
from src.tasks.ir_public_events import catalog as public
from src.tasks.material_catalog import MEETING_CATALOG, ROOT, TRANSFER, Catalog, _local, digest

SCHEMA = ROOT / 'schemas/shareholder-meeting-catalog/v1.0.0/schema.json'
FOLLOWUP = meetings.FOLLOWUP.relative_to(ROOT)
CATALOG = MEETING_CATALOG
TABLE = """## 会议资料

按资料最近新增日（北京时间）倒序排列。召开日采用会议当地日期。

| 最近新增 | 公司 | 召开日与场次 | 已归档资料 | 来源与限制 |
| --- | --- | --- | --- | --- |"""


def _load_events(root):
    state = strict_json_loads((root / FOLLOWUP).read_bytes())
    meetings.validate(state)
    events = state['events']
    # A transferred catalog entry keeps its public ID. Both spellings must
    # resolve to the same validated record, never to two independent events.
    return {**events, **{row['ir_event_id']: row for row in events.values() if 'ir_event_id' in row}}


def _check_event(root, event, tracked, existing_ids):
    key = event['event_id']
    receipt = event.get('history_receipt')
    if tracked is None and receipt:
        if receipt not in event['review_paths']:
            raise ValueError(f'历史接续缺少核验入口 {key}')
        tracked = strict_json_loads(_local(root, receipt).read_bytes())['historical_meetings'].get(key)
        if not tracked or tracked['files'] != {m['path']: m['sha256'] for m in event['materials']}:
            raise ValueError(f'历史接续版本不符 {key}')
    elif receipt:
        raise ValueError(f'已有跟进的场次不能使用历史接续 {key}')
    if not tracked or (event['company'], event['meeting_kind'], event['event_date'], event['title']) != (
            tracked['company'], tracked['kind'], tracked['meeting_date'], tracked['title']):
        raise ValueError(f'股东大会身份或日期与跟进不符 {key}')
    if receipt:
        return
    if tracked['status'] not in ('待补', '已结'):
        raise ValueError(f'不属于已召开且有资料的场次 {key}')
    if tracked['status'] == '待补' and not event['limitations']:
        raise ValueError(f'待补场次须注明缺口 {key}')
    prefix = f"{event['event_date']}_{event['meeting_kind']}"
    archives = {Path(item['path']).parts[:4] for item in event['materials']}
    if len(archives) != 1:
        raise ValueError(f'同场资料归档目录不一致 {key}')
    folder = archives.pop()[-1]
    if folder != prefix and not folder.startswith(prefix + '_'):
        raise ValueError(f'归档目录与会议日期或性质不符 {key}')


_catalog = Catalog(CATALOG, SCHEMA, TABLE, '场股东大会', _check_event, _load_events)
VIEW = _catalog.view
render = _catalog.render
validate = _catalog.validate
read_catalog = _catalog.read_catalog
publish = _catalog.publish


def _versions(event):
    # The meeting catalog lists source materials. Prior bilingual editions stay in the handoff record.
    return Counter((m['kind'], m['sha256'], m.get('audio_sha256'))
                   for m in event['materials'] if m['kind'] != 'bilingual')


def _candidates(root, decision, evidence, source, target):
    old, new = decision['public_event'], decision['meeting_event']
    key = old['event_id']
    if (new['event_id'] != key or new['company'] != old['company']
            or old['event_date'] not in (None, new['event_date'])
            or old['latest_added_date'] != new['latest_added_date']
            or _versions(old) != _versions(new) or evidence not in new['review_paths']):
        raise ValueError('移交须保留原场次、主体、日期、资料版本、录音配对和交接依据')
    lead = public._load_events(root).get(key)
    records = _load_events(root)
    record = records.get(key)
    public._check_event(root, old, lead, None)
    if (lead.get('meeting_kind') != new['meeting_kind'] or not record
            or record.get('ir_event_id', key) != key):
        raise ValueError('两份跟进记录尚未确认同一场股东大会')
    if any(e['event_id'] != key and records.get(e['event_id']) is record for e in target['events']):
        raise ValueError('同一场股东大会已用另一 ID 收录')
    if decision['updated_on'] < max(source['updated_on'], target['updated_on']):
        raise ValueError('禁止回退清单日期')
    rows = [e for e in source['events'] if e['event_id'] != key]
    meetings_rows = [e for e in target['events'] if e['event_id'] != key] + [new]
    meetings_rows.sort(key=lambda e: e['latest_added_date'] or '', reverse=True)
    result = []
    for name, data, events in [('public', source, rows), ('meetings', target, meetings_rows)]:
        text = decision.get(name, {})
        result.append(dict(data, events=events, updated_on=decision['updated_on'],
                           summary_md=text.get('summary_md', data['summary_md']),
                           notes_md=text.get('notes_md', data['notes_md'])))
    return result


def transfer(decision_path, *, root=ROOT):
    """Move one explicitly authorized, already published meeting. Retry only with the same record."""
    root = Path(root).resolve()
    evidence = Path(decision_path).as_posix()
    if not evidence.startswith('records/reviews/') or not evidence.endswith('.json'):
        raise ValueError('须指定任务审核记录中的移交依据 JSON')
    pending = root / TRANSFER
    with ExitStack() as locks:
        paths = (public.VIEW, public.CATALOG, VIEW, CATALOG)
        for path in paths:
            locks.enter_context(locked(root / path))
        raw = _local(root, evidence).read_bytes()
        decision = strict_json_loads(raw)
        instruction = decision.get('user_instruction')
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError('缺少用户明确指定移交的原始指令')
        key = decision['public_event']['event_id']
        current = {str(p): digest(root / p) if (root / p).exists() else 'new' for p in paths}
        identity = dict(event_id=key, evidence=evidence, sha256=sha256_bytes(raw))
        if pending.exists():
            saved = strict_json_loads(pending.read_bytes())
            if saved['decision'] != identity:
                raise ValueError('移交中断，请核对原移交依据及版本')
            for name, version in current.items():
                if version not in (saved['before'][name], saved['after'][name]):
                    raise ValueError(f'移交期间清单已另行变更 {name}')
        else:
            if (current[str(public.CATALOG)] != decision['public_sha256']
                    or current[str(CATALOG)] != decision['meetings_sha256']):
                raise ValueError('清单版本已变化，请重读并核实移交')
            prior, _ = public._catalog._read_pair(root, root / public.CATALOG, root / public.VIEW)
            if decision['public_event'] not in prior['events']:
                raise ValueError('原场次不在已核公开活动清单')
            if (root / CATALOG).exists() or (root / VIEW).exists():
                _catalog._read_pair(root, root / CATALOG, root / VIEW)
        source = strict_json_loads((root / public.CATALOG).read_bytes())
        target = (strict_json_loads((root / CATALOG).read_bytes()) if (root / CATALOG).exists() else
                  dict(schema_version='1.0.0', updated_on='', summary_md='', notes_md='', events=[]))
        source, target = _candidates(root, decision, evidence, source, target)
        # Validate both complete candidates before touching either view.
        outputs = {public.VIEW: public.validate(source, root)[0], public.CATALOG: encoded(source),
                   VIEW: validate(target, root)[0], CATALOG: encoded(target)}
        after = {str(p): sha256_bytes(content) for p, content in outputs.items()}
        if pending.exists():
            if saved['after'] != after:
                raise ValueError('须沿原已核候选版本恢复移交')
        else:
            write_json(pending, dict(decision=identity, before=current, after=after))
        for path, content in outputs.items():
            if current[str(path)] != after[str(path)]:
                write_bytes(root / path, content)
        _, first = public._catalog._read_pair(root, root / public.CATALOG, root / public.VIEW)
        _, second = _catalog._read_pair(root, root / CATALOG, root / VIEW)
        pending.unlink()
        return dict(decision=identity, public=first, meetings=second)


if __name__ == '__main__':
    _catalog.main()
