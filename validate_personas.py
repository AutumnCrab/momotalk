"""Validate all registered students without GUI, network or private config."""
import argparse
import json
from pathlib import Path
from momotalk.paths import get_base_dir
from momotalk.student_registry import registered_keys
from momotalk.student_validation import validate_persona


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(get_base_dir()))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    keys = registered_keys(args.project)
    places = json.loads((args.project / "data/places.json").read_text(encoding="utf-8"))
    results = {}
    for key in keys:
        path = args.project / "prompts" / (key+".json")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            results[key] = validate_persona(data, keys, places)
        except (OSError, ValueError) as exc:
            results[key] = {"ok": False, "errors": [str(exc)], "warnings": []}
    report = {"students": len(keys), "ok": all(x["ok"] for x in results.values()),
              "errors": sum(len(x["errors"]) for x in results.values()),
              "warnings": sum(len(x["warnings"]) for x in results.values()), "results": results}
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "results"}, ensure_ascii=False))
    if not report["ok"]:
        for key, value in results.items():
            for message in value["errors"]: print(key+": "+message)
    return 0 if report["ok"] else 1

if __name__ == "__main__":
    raise SystemExit(main())
