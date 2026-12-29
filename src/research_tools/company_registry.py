"""Read and validate current company registrations without writing defaults."""
import argparse
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from src.research_tools.artifacts import strict_json_loads


SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schemas/company-registry/v0.1.0/schema.json"
SCHEMA = strict_json_loads(SCHEMA_PATH.read_bytes())
Draft202012Validator.check_schema(SCHEMA)
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())


def parse_registry(content):
    """Validate the stored form, preserving omitted operations for updates."""
    try:
        value = strict_json_loads(content)
    except (ValueError, UnicodeError):
        raise ValueError("登记不是有效的严格 JSON") from None
    errors = list(VALIDATOR.iter_errors(value))
    if errors:
        rules = sorted({error.validator for error in errors})
        raise ValueError("登记不符合 schema：" + ", ".join(rules))
    return value


def read_registry(path: Path) -> dict:
    """Return all operation states for queries, including unstarted operations."""
    value = parse_registry(path.read_bytes())
    if path.stem != value["company"]["name"]:
        raise ValueError("文件名与公司登记名不一致")
    operations = value["operations"]
    for name in SCHEMA["properties"]["operations"]["properties"]:
        if name not in operations:
            operations[name] = SCHEMA["$defs"]["operation"]["default"].copy()
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    failed = False
    for path in args.files:
        try:
            read_registry(path)
        except (OSError, ValueError) as exc:
            failed = True
            print(f"校验失败：{path}；{exc}")
        else:
            print(f"校验通过：{path}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
