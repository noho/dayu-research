"""Coordinate one verified event without storing form data in the ledger."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from schemas.file_transactions import locked, write_json
from .artifacts import strict_json_loads

ROOT = Path(__file__).resolve().parents[2]
FIELDS = frozenset(('salutation', 'first_name', 'last_name', 'email', 'organization', 'role', 'country'))


def _source(root, platform, event_id):
    identity = [platform.strip().lower(), event_id.strip()]
    if not all(identity):
        raise ValueError('需核实登记平台与场次')
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return root / 'records/source_manifest/registrations' / f'{key}.json', identity


def claim_registration(platform, event_id, owner, *, root=ROOT):
    """Use canonical non-secret IDs. Only a new claim permits one submission."""
    path, identity = _source(root, platform, event_id)
    if not owner.strip():
        raise ValueError('缺少登记执行身份')
    with locked(path):
        if path.exists():
            prior = json.loads(path.read_bytes())
            if prior['source'] != identity or prior['status'] != 'not_submitted':
                return None
        claim = uuid4().hex
        write_json(path, dict(source=identity, owner=owner, claim=claim, status='pending',
                              updated_at=datetime.now(timezone.utc).isoformat()))
        return claim


def registration_fields(platform, event_id, claim, required, *, overrides=None, root=ROOT):
    """Return only the requested form fields for a live claim. Never log the result."""
    from .capture import ensure_settings

    if not isinstance(required, (list, tuple)) or not required or not FIELDS.issuperset(required):
        raise ValueError('需明确指定登记必填字段')
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, dict) or not FIELDS.issuperset(overrides):
        raise ValueError('无效登记覆盖字段')
    path, identity = _source(root, platform, event_id)
    with locked(path):
        row = json.loads(path.read_bytes())
        if not claim or row['source'] != identity or row['claim'] != claim or row['status'] != 'pending':
            raise ValueError('无有效登记占用')
        try:
            settings = strict_json_loads(ensure_settings(root=root).read_bytes())
            profile = settings['WEBCAST_REGISTRATION']
        except (OSError, KeyError, TypeError, ValueError):
            raise ValueError('无法读取登记配置') from None
        if not isinstance(profile, dict):
            raise ValueError('无效登记配置')
        values = {k: overrides.get(k, profile.get(k)) for k in required}
        missing = [k for k, v in values.items() if not isinstance(v, str) or not v.strip()]
        if missing:
            raise ValueError('缺少有效登记字段：' + ', '.join(missing))
        return {k: v.strip() for k, v in values.items()}


def record_registration(platform, event_id, claim, status, *, root=ROOT):
    """Only the current claimant can resolve an uncertain result, based on evidence."""
    if status not in ('submitted', 'unknown', 'not_submitted'):
        raise ValueError('未知登记结果')
    path, identity = _source(root, platform, event_id)
    with locked(path):
        row = json.loads(path.read_bytes())
        if not claim or row['source'] != identity or row['claim'] != claim:
            raise ValueError('登记占用不符')
        if row['status'] == status:
            return
        if row['status'] not in ('pending', 'unknown'):
            raise ValueError('已核定登记结果')
        row.update(status=status, updated_at=datetime.now(timezone.utc).isoformat())
        write_json(path, row)
