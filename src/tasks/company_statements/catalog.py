"""Publish and verify explicitly selected company statements and their references."""
from urllib.parse import urlsplit

from src.tasks.material_catalog import ROOT, STATEMENT_CATALOG, Catalog

CATALOG = STATEMENT_CATALOG
SCHEMA = ROOT / 'schemas/company-statements/v1.0.0/schema.json'
TABLE = """## 声明与参考资料

按最近新增资料的北京时间日期倒序排列。发布日期采用公司当地日期。

| 最近新增 | 公司 | 发布日期与声明 | 全文与附件 | 来源和限制 |
| --- | --- | --- | --- | --- |"""


def _check_event(root, event, tracked, existing_ids):
    source = urlsplit(event['source_url'])
    if not source.hostname or source.username is not None:
        raise ValueError('需可公开且无身份凭据的声明来源')
    readings = [m['sha256'] for m in event['materials'] if m['kind'] == 'reading']
    if len(set(readings)) != len(readings):
        raise ValueError(f"声明全文版本重复 {event['event_id']}")


_catalog = Catalog(CATALOG, SCHEMA, TABLE, '份声明', _check_event)
VIEW = _catalog.view
render = _catalog.render
validate = _catalog.validate
read_catalog = _catalog.read_catalog
publish = _catalog.publish
main = _catalog.main


if __name__ == '__main__':
    main()
