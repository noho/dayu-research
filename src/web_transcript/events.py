"""Match verified catalogs to local reports."""
from pathlib import Path
import re

from src.tasks.company_statements import catalog as statements
from src.tasks.financial_reports import meeting_catalog
from src.tasks.ir_public_events import catalog as public_catalog
from src.tasks.material_catalog import digest

CATALOGS = {"public": public_catalog, "meetings": meeting_catalog, "statements": statements}
CATALOG_FILES = {path for c in CATALOGS.values() for path in (c.CATALOG, c.VIEW)}


def files(source, checks):
    catalog = CATALOGS[source]
    return {catalog.CATALOG.as_posix(): checks["json_sha256"],
            catalog.VIEW.as_posix(): checks["markdown_sha256"]}


def available(root):
    # One file of a pair still counts, so an incomplete publication is reported.
    return [key for key, module in CATALOGS.items()
            if any((root / name).exists() for name in (module.CATALOG, module.VIEW))]


def verify_snapshot(root, checks):
    # A transfer between locked reads can otherwise hide or duplicate a row.
    for key in list(checks)[:-1]:
        for path, sha in files(key, checks[key]).items():
            if digest(root / path) != sha:
                raise ValueError("跨清单读取期间版本变化，请重新核对")


def select(root, event_ids=None, *, source="public"):
    """Keep each edition's own hashes. An event ID survives a transfer."""
    if source != "all" and source not in CATALOGS:
        raise ValueError(f"未知清单 {source}")
    checks, entries = {}, {}
    sources = available(root) if source == "all" else (source,)
    if not sources:
        raise FileNotFoundError("累计清单缺失")
    for key in sources:
        data, checks[key] = CATALOGS[key].read_catalog(root, event_ids=event_ids)
        for event in data["events"]:
            category = "公司重大声明" if key == "statements" else event.get("meeting_kind", "公开活动")
            entries[event["event_id"]] = dict(event, source=key, category=category,
                                              catalog_sha256=checks[key]["json_sha256"])
    if source == "all":
        if sources != available(root):
            raise ValueError("跨清单读取期间新增或移除清单，请重新核对")
        verify_snapshot(root, checks)
    if event_ids is None:
        event_ids = entries.keys()
    unknown = set(event_ids) - entries.keys()
    if unknown:
        raise ValueError(f"清单中没有活动 {sorted(unknown)}")
    return (checks if source == "all" else checks[source]), [entries[key] for key in dict.fromkeys(event_ids)]


def reading(event, sha256=None):
    """Only a single preferred edition, sole non-secondary text or explicit selection."""
    texts = [m for m in event["materials"] if m["kind"] == "reading"]
    if not texts:
        raise ValueError("清单无可用阅读稿")
    if sha256 is not None:
        texts = [m for m in texts if m["sha256"] == sha256]
    else:
        texts = [m for m in texts if m["preferred"] or (len(texts) == 1 and m["preferred"] is None)]
    if len(texts) != 1:
        raise ValueError("须核定同场唯一阅读稿版本")
    text = texts[0]
    if not text.get("audio_sha256") and any(m["kind"] == "audio" for m in event["materials"]):
        raise ValueError("阅读稿与录音配对待核")
    return text


def attachment(event, sha256):
    """A reviewed Chinese document may be the only available text."""
    items = event["materials"]
    matches = [m for m in items if m["kind"] == "attachment" and m["sha256"] == sha256]
    if len(matches) != 1 or any(m["kind"] != "attachment" for m in items):
        raise ValueError("须核实仅有附件的场次及指定的中文原件版本")
    return matches[0]


def candidates(event, reports, previous):
    """Match bound IDs first. Legacy path, recording and label hints are review-only."""
    bound = [r for r in reports if r.get("publicEvent", {}).get("event_id") == event["event_id"]]
    if bound:
        return bound
    paths = {Path(m["path"]) for m in event["materials"] if m["kind"] != "attachment"}
    audio = {m["sha256"] for m in event["materials"] if m["kind"] == "audio"}
    direct, possible = [], []
    for rep in reports:
        if "publicEvent" in rep:
            continue
        page = previous[rep["id"]]
        src = Path(rep.get("sourceMd", ""))
        if ("statementIssuer" in page) != (event.get("source") == "statements"):
            continue
        if src in paths or Path(rep.get("audio", "")) in paths or page.get("audioHash") in audio:
            direct.append(rep)
        elif page["date"] == event["event_date"]:
            if any(p.parent == src.parent or p.name == page.get("audioLabel") for p in paths):
                direct.append(rep)
                continue
            labels = " ".join(page.get(k, "") for k in ("localId", "title", "audioLabel"))
            names = (event["company"], event["display_name"], event["ticker"])
            if (any(p.parts[:2] == src.parts[:2] for p in paths)
                    or (event["source_url"] and event["source_url"] == page.get("sourceUrl"))
                    or any(key and re.search(r"(?<![a-z0-9])" + re.escape(key) + r"(?![a-z0-9])", labels, re.I)
                           for key in names)):
                possible.append(rep)
    return direct or possible


def bind(event, checks, text, rep, data, inputs):
    if event["source"] == "statements":
        if (data.get("statementIssuer") != event["company"] or text["preferred"] is not True
                or data["sourceUrl"] != event["source_url"]):
            raise ValueError("请核对声明发布公司、首选全文和官方入口")
    elif "statementIssuer" in data:
        raise ValueError("公司声明不能关联到活动或股东大会")
    chinese = data.get("language") == "zh"
    if text["kind"] == "attachment" and not chinese:
        raise ValueError("仅允许已核中文原文绑定附件")
    if not chinese and event["source_url"] and not data["sourceUrl"]:
        raise ValueError("清单已有公开入口，请核对双语稿来源链接")
    if data["date"] != event["event_date"] or (
            Path(rep["sourceMd"]).parts[:2] != Path(text["path"]).parts[:2]):
        raise ValueError("对照稿与清单公司目录或活动日期不符")
    if (data.get("audioHash") or None) != text.get("audio_sha256"):
        raise ValueError("对照稿录音与清单阅读稿配对不符")
    inputs.update(files(event["source"], checks))
    inputs[text["path"]] = text["sha256"]
    binding = dict(event_id=event["event_id"], catalog_sha256=checks["json_sha256"],
                   audio_sha256=text.get("audio_sha256"))
    binding[text["kind"] + "_sha256"] = text["sha256"]
    binding["chinese_sha256" if chinese else "bilingual_sha256"] = inputs[rep["sourceMd"]]
    rep["publicEvent"] = binding


def _edition(event, rep, page, text, digest):
    """Check the version of one bound page, not the whole event."""
    old = rep["publicEvent"]
    if event.get("source") == "statements" and page.get("statementIssuer") != event["company"]:
        return dict(status="待核", reason="声明发布公司与关联不一致")
    if (page["date"] != event["event_date"]
            or (page.get("audioHash") or None) != old.get("playback_sha256", old["audio_sha256"])):
        return dict(status="待核", reason="旧篇日期或录音与关联不一致")
    if event.get("source") == "statements" and page.get("sourceUrl") != event["source_url"]:
        return dict(status="旧版")
    if (not text or old.get(text["kind"] + "_sha256") != text["sha256"]
            or old["audio_sha256"] != text.get("audio_sha256")):
        return dict(status="旧版")
    draft_key = "chinese_sha256" if page.get("language") == "zh" else "bilingual_sha256"
    current = digest(rep.get("sourceMd", ""))
    if not current or draft_key not in old or (text["kind"] == "attachment" and current != old[draft_key]):
        return dict(status="待核", reason="网页底稿待核")
    return dict(status="同版" if current == old[draft_key] else "旧版")


def inspect(event, reports, previous, digest):
    """An event may have several separately reviewed, complementary readings."""
    matches = candidates(event, reports, previous)
    result = dict(event, status="待核", candidates=[
        dict(id=r["id"], html=r["html"], localId=previous[r["id"]].get("localId"))
        for r in matches])
    if len(matches) > 1 and all("reading_sha256" in r.get("publicEvent", {}) for r in matches):
        texts = [m for m in event["materials"] if m["kind"] == "reading"]
        known = {m["sha256"] for m in texts}
        covered = set()
        for candidate, rep in zip(result["candidates"], matches):
            page = previous[rep["id"]]
            sha = rep["publicEvent"]["reading_sha256"]
            candidate.update(title=page["title"], reading_sha256=sha)
            try:
                text = reading(event, sha) if sha in known else None
            except ValueError as exc:
                candidate.update(status="待核", reason=str(exc))
                continue
            candidate.update(_edition(event, rep, page, text, digest))
            if candidate["status"] == "同版":
                covered.add(sha)
        if len(covered) == len(matches) and all(m["sha256"] in covered or m["preferred"] is False for m in texts):
            return dict(result, status="同版")
        return dict(result, reason="同场多篇，请按底本和原篇标识逐篇核对")
    bound = matches[0].get("publicEvent", {}) if len(matches) == 1 else {}
    try:
        # A secondary listing of the bound Chinese draft is not a new edition.
        # Keep the full catalog for normal reading selection and new bindings.
        if "attachment_sha256" in bound and all(
                m["kind"] == "attachment" or (m["kind"] == "reading" and m["preferred"] is False
                and m["sha256"] == bound["chinese_sha256"]) for m in event["materials"]):
            originals = [m for m in event["materials"] if m["kind"] == "attachment"]
            text = attachment(dict(event, materials=originals), bound["attachment_sha256"])
        else:
            text = reading(event)
    except ValueError as exc:
        return dict(result, reason=str(exc))
    key = text["kind"] + "_sha256"
    result[key] = text["sha256"]
    result["audio_sha256"] = text.get("audio_sha256")
    if not event["event_date"]:
        return dict(result, reason="活动日期待核")
    if not matches:
        return dict(result, status="缺篇")
    if len(matches) != 1 or "publicEvent" not in matches[0]:
        return dict(result, reason="旧篇身份或底本版本待核")
    rep = matches[0]
    return dict(result, **_edition(event, rep, previous[rep["id"]], text, digest))
