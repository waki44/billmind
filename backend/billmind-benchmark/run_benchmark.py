"""BillMind benchmark runner — measured field accuracy, never claimed.

Runs the real extraction pipeline (app.pipeline.extract.extract_fields) over
every invoice in invoices/ and compares each field against labels.json
(hand-labelled ground truth). Prints per-field accuracy and writes
results.json next to this script.

Run inside the backend environment (Docker on PC, or the venv):
    python run_benchmark.py
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = Path.home() / "workspace" / "billmind" / "backend"  # VM layout
if (BACKEND / "app").exists():
    sys.path.insert(0, str(BACKEND))
else:
    # PC/Docker layouts: next to backend/, inside backend/, or /code in Docker
    for cand in (HERE / "backend", HERE.parent / "backend", HERE.parent, Path("/code")):
        if (cand / "app").exists():
            sys.path.insert(0, str(cand))
            break

from app.pipeline.extract import extract_fields  # noqa: E402


def norm(v):
    return " ".join(str(v or "").strip().lower().split())


def num(v):
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return None


def main():
    labels = json.loads((HERE / "labels.json").read_text())
    fields = ["vendor", "invoice_number", "invoice_date", "due_date",
              "subtotal", "tax", "total", "line_item_count", "line_items_amount"]
    hits = {f: 0 for f in fields}
    rows = []

    for lab in labels:
        got = extract_fields(str(HERE / "invoices" / lab["file"]))
        checks = {
            "vendor": norm(got.get("vendor_text")) == norm(lab["vendor"]),
            "invoice_number": norm(got.get("invoice_number")) == norm(lab["invoice_number"]),
            "invoice_date": str(got.get("invoice_date") or "")[:10] == lab["invoice_date"],
            "due_date": str(got.get("due_date") or "")[:10] == lab["due_date"],
            "subtotal": num(got.get("subtotal")) == num(lab["subtotal"]),
            "tax": num(got.get("tax")) == num(lab["tax"]),
            "total": num(got.get("total")) == num(lab["total"]),
            "line_item_count": len(got.get("line_items") or []) == len(lab["line_items"]),
            "line_items_amount": (
                round(sum(num(i.get("amount")) or 0 for i in (got.get("line_items") or [])), 2)
                == num(lab["subtotal"])
            ),
        }
        for f, ok in checks.items():
            hits[f] += int(ok)
        rows.append({"file": lab["file"], "checks": checks,
                     "stage_used": got.get("stage_used")})

    n = len(labels)
    accuracy = {f: round(hits[f] / n, 4) for f in fields}
    overall = round(sum(hits.values()) / (n * len(fields)), 4)
    report = {"invoices": n, "field_accuracy": accuracy, "overall": overall, "rows": rows}
    # The Docker mount can be read-only — fall back to /tmp so the run never crashes.
    try:
        (HERE / "results.json").write_text(json.dumps(report, indent=2))
        report_path = HERE / "results.json"
    except OSError:
        report_path = Path("/tmp/results.json")
        report_path.write_text(json.dumps(report, indent=2))

    print(f"Benchmark over {n} invoices (measured, not claimed):")
    for f in fields:
        print(f"  {f:20s} {accuracy[f] * 100:6.2f}%  ({hits[f]}/{n})")
    print(f"  {'OVERALL':20s} {overall * 100:6.2f}%")
    print(f"\nFull report: {report_path}")


if __name__ == "__main__":
    main()
