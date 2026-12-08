"""
Scoring for the foreclosure-PDF extraction eval.

Pure functions only (no AWS, no I/O) so they can be unit tested and run in CI.

A case is scored by matching predicted records to expected records on
caseNumber, then comparing every scored field on the matched pairs:

- recall          = matched / expected      (did we find every sale?)
- precision       = matched / predicted     (did we invent or duplicate any?)
- field_accuracy  = correct fields / (matched * len(SCORED_FIELDS))
"""

import re

SCORED_FIELDS = [
    "plaintiff",
    "defendant",
    "tms",
    "address",
    "city",
    "county",
    "state",
    "auctionDate",
]

# Default bar a run must clear; evals/thresholds.json overrides these.
DEFAULT_THRESHOLDS = {
    "min_recall": 1.0,
    "min_precision": 1.0,
    "min_field_accuracy": 1.0,
}


def normalize(value):
    """Compare values ignoring case and whitespace runs; None counts as empty."""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip().casefold()


def normalize_key(value):
    """Case numbers and TMS ids compare with all whitespace removed."""
    return re.sub(r"\s+", "", normalize(value))


def _field_equal(field, expected, predicted):
    if field == "tms":
        return normalize_key(expected) == normalize_key(predicted)
    return normalize(expected) == normalize(predicted)


def score_case(expected_records, predicted_records):
    """
    Score one PDF's extraction.

    predicted_records is None when the model output was not valid JSON; that
    case scores zero on everything rather than crashing the run.
    """
    expected_count = len(expected_records)

    if predicted_records is None:
        return {
            "valid_json": False,
            "expected": expected_count,
            "predicted": 0,
            "matched": 0,
            "correct_fields": 0,
            "total_fields": expected_count * len(SCORED_FIELDS),
            "recall": 0.0,
            "precision": 0.0,
            "field_accuracy": 0.0,
            "per_field": {f: {"correct": 0, "total": expected_count} for f in SCORED_FIELDS},
            "missing": [r.get("caseNumber") for r in expected_records],
            "unexpected": [],
            "mismatches": [],
        }

    if not isinstance(predicted_records, list):
        predicted_records = [predicted_records]

    # Pool predictions by case number so a duplicated row counts as unexpected
    # instead of silently matching twice.
    pool = {}
    for rec in predicted_records:
        key = normalize_key(rec.get("caseNumber")) if isinstance(rec, dict) else ""
        pool.setdefault(key, []).append(rec)

    matched_pairs = []
    missing = []
    for exp in expected_records:
        key = normalize_key(exp.get("caseNumber"))
        if pool.get(key):
            matched_pairs.append((exp, pool[key].pop(0)))
        else:
            missing.append(exp.get("caseNumber"))

    unexpected = [
        (rec.get("caseNumber") if isinstance(rec, dict) else repr(rec))
        for leftovers in pool.values()
        for rec in leftovers
    ]

    per_field = {f: {"correct": 0, "total": 0} for f in SCORED_FIELDS}
    mismatches = []
    for exp, pred in matched_pairs:
        for field in SCORED_FIELDS:
            per_field[field]["total"] += 1
            if _field_equal(field, exp.get(field), pred.get(field)):
                per_field[field]["correct"] += 1
            else:
                mismatches.append({
                    "caseNumber": exp.get("caseNumber"),
                    "field": field,
                    "expected": exp.get(field),
                    "predicted": pred.get(field),
                })

    matched = len(matched_pairs)
    correct = sum(v["correct"] for v in per_field.values())
    total = sum(v["total"] for v in per_field.values())

    return {
        "valid_json": True,
        "expected": expected_count,
        "predicted": len(predicted_records),
        "matched": matched,
        "correct_fields": correct,
        "total_fields": total,
        "recall": matched / expected_count if expected_count else 1.0,
        "precision": matched / len(predicted_records) if predicted_records else (1.0 if not expected_count else 0.0),
        "field_accuracy": correct / total if total else (1.0 if not expected_count else 0.0),
        "per_field": per_field,
        "missing": missing,
        "unexpected": unexpected,
        "mismatches": mismatches,
    }


def aggregate(case_results):
    """Micro-average across cases, so a 30-row PDF weighs more than a 3-row one."""
    expected = sum(r["expected"] for r in case_results)
    predicted = sum(r["predicted"] for r in case_results)
    matched = sum(r["matched"] for r in case_results)
    correct = sum(r["correct_fields"] for r in case_results)
    total = sum(r["total_fields"] for r in case_results)

    per_field = {f: {"correct": 0, "total": 0} for f in SCORED_FIELDS}
    for r in case_results:
        for f in SCORED_FIELDS:
            per_field[f]["correct"] += r["per_field"][f]["correct"]
            per_field[f]["total"] += r["per_field"][f]["total"]

    return {
        "cases": len(case_results),
        "invalid_json_cases": sum(1 for r in case_results if not r["valid_json"]),
        "expected": expected,
        "predicted": predicted,
        "matched": matched,
        "recall": matched / expected if expected else 1.0,
        "precision": matched / predicted if predicted else 0.0,
        "field_accuracy": correct / total if total else 0.0,
        "per_field_accuracy": {
            f: (v["correct"] / v["total"] if v["total"] else None) for f, v in per_field.items()
        },
    }


def check_thresholds(summary, thresholds):
    """Return a list of human-readable failures; empty means the run passes."""
    failures = []
    if summary["invalid_json_cases"]:
        failures.append(f"{summary['invalid_json_cases']} case(s) returned invalid JSON")
    for metric in ("recall", "precision", "field_accuracy"):
        floor = thresholds.get(f"min_{metric}")
        if floor is not None and summary[metric] < floor:
            failures.append(f"{metric} {summary[metric]:.3f} is below the {floor:.3f} threshold")
    return failures
