"""
Run the extraction eval over the golden dataset in evals/cases/.

Each case is a folder:
    evals/cases/<case_id>/
        input.pdf       the PDF the Lambda would download
        expected.json   hand-verified records the extraction should produce
        meta.json       {"auction_date": "...", "source": "real|synthetic",
                         "verified": true|false, "notes": "..."}

Modes:
    replay (default)  Feeds recorded model responses from evals/recordings/
                      through the real parsing path. No AWS calls, no cost;
                      this is what runs on every PR in CI.
    live              Calls Bedrock for real through process_pdf_with_bedrock().
                      Needs AWS credentials and MODEL_ID. Add --record to save
                      the responses so replay mode reflects the current prompt
                      and model.

Exit codes: 0 = passed thresholds, 1 = below thresholds, 2 = setup error.

Examples:
    python evals/run_eval.py                         # replay, gate on thresholds
    MODEL_ID=... python evals/run_eval.py --mode live --record
    python evals/run_eval.py --case synthetic-address-rules -v
"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(EVAL_DIR))

import lambda_function  # noqa: E402
from scoring import DEFAULT_THRESHOLDS, aggregate, check_thresholds, score_case  # noqa: E402

CASES_DIR = EVAL_DIR / "cases"
RECORDINGS_DIR = EVAL_DIR / "recordings"
RESULTS_DIR = EVAL_DIR / "results"


class SetupError(Exception):
    pass


class StaleRecordingError(SetupError):
    """The code now sends Bedrock a different request than the recording was made with."""


# --- Bedrock client stand-ins -------------------------------------------------
#
# Production calls Bedrock through the anthropic SDK:
#     AnthropicBedrock().messages.create(...)
# Live mode wraps that client to capture the response; replay mode returns a
# recorded response with the same shape (content blocks + stop_reason).

def request_fingerprint(request):
    """Hash everything the code sends to Bedrock except the model id: the prompt
    text, max_tokens, effort and the PDF bytes. If any of it changes, recorded
    responses no longer reflect what the model would return.

    The model id is excluded because it lives in the Lambda's MODEL_ID setting,
    which CI never sees; re-run the live eval by hand after changing models."""
    def normalize(value):
        if isinstance(value, dict):
            if value.get("type") == "base64" and "data" in value:
                digest = hashlib.sha256(value["data"].encode("utf-8")).hexdigest()
                return {**value, "data": f"sha256:{digest}"}
            return {k: normalize(v) for k, v in value.items()}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    material = {k: normalize(v) for k, v in request.items() if k != "model"}
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode("utf-8")).hexdigest()


def _scrub(message):
    """Keep only what parsing and debugging need. Thinking blocks and the model
    id are dropped so neither lands in this public repo."""
    return {
        "content": [
            {"type": "text", "text": block.text}
            for block in message.content if block.type == "text"
        ],
        "stop_reason": message.stop_reason,
        "usage": {
            "input_tokens": message.usage.input_tokens,
            "output_tokens": message.usage.output_tokens,
        },
    }


class _Messages:
    def __init__(self, create):
        self.create = create


class RecordingClient:
    """Wraps the real AnthropicBedrock client and keeps a scrubbed copy of the response."""

    def __init__(self, real_client):
        self.body = None

        def create(**kwargs):
            message = real_client.messages.create(**kwargs)
            self.body = _scrub(message)
            self.body["request_fingerprint"] = request_fingerprint(kwargs)
            return message

        self.messages = _Messages(create)


class ReplayClient:
    """Returns a recorded response instead of calling Bedrock, but only if the
    current code sends the same request the recording was made with."""

    def __init__(self, body, case_id):
        self.body = body
        message = SimpleNamespace(
            content=[SimpleNamespace(**block) for block in body["content"]],
            stop_reason=body.get("stop_reason"),
            stop_details=None,
        )

        def create(**kwargs):
            if body.get("request_fingerprint") != request_fingerprint(kwargs):
                raise StaleRecordingError(
                    f"Recording for {case_id} is stale: the prompt, request settings or "
                    f"input PDF changed since it was recorded. Run "
                    f"`python evals/run_eval.py --mode live --record` and commit the new recordings."
                )
            return message

        self.messages = _Messages(create)


# --- Case loading -------------------------------------------------------------

def load_cases(case_filter=None):
    if not CASES_DIR.exists():
        raise SetupError(f"No cases directory at {CASES_DIR}")
    cases = []
    for case_dir in sorted(p for p in CASES_DIR.iterdir() if p.is_dir()):
        if case_filter and case_filter not in case_dir.name:
            continue
        meta_path = case_dir / "meta.json"
        expected_path = case_dir / "expected.json"
        pdf_path = case_dir / "input.pdf"
        for required in (meta_path, expected_path, pdf_path):
            if not required.exists():
                raise SetupError(f"Case {case_dir.name} is missing {required.name}")
        cases.append({
            "id": case_dir.name,
            "meta": json.loads(meta_path.read_text()),
            "expected": json.loads(expected_path.read_text()),
            "pdf": pdf_path.read_bytes(),
        })
    if not cases:
        raise SetupError("No eval cases matched")
    return cases


# --- Running ------------------------------------------------------------------

def run_case(case, mode, record):
    """Run one PDF through process_pdf_with_bedrock(); return (predicted, stop_reason)."""
    recording_path = RECORDINGS_DIR / f"{case['id']}.json"

    if mode == "replay":
        if not recording_path.exists():
            raise SetupError(
                f"No recording for {case['id']}. Run with --mode live --record first."
            )
        client = ReplayClient(json.loads(recording_path.read_text()), case["id"])
        factory = lambda *a, **k: client  # noqa: E731
    else:
        real_factory = lambda_function.AnthropicBedrock
        client = None

        def factory(*a, **k):
            nonlocal client
            client = RecordingClient(real_factory(*a, **k))
            return client

    with mock.patch.object(lambda_function, "AnthropicBedrock", side_effect=factory):
        try:
            predicted = lambda_function.process_pdf_with_bedrock(
                case["pdf"], case["meta"]["auction_date"]
            )
        except Exception as exc:  # invalid JSON from the model scores as a failure
            if "Failed to parse Bedrock response as JSON" not in str(exc):
                raise
            predicted = None

    body = client.body if client else None
    if mode == "live" and record and body is not None:
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        recording_path.write_text(json.dumps(body, indent=2) + "\n")

    stop_reason = body.get("stop_reason") if body else None
    return predicted, stop_reason


def format_report(results, summary, failures, mode, skipped):
    lines = [
        f"## Extraction eval ({mode})",
        "",
        "| Case | Source | Records (exp/pred/matched) | Recall | Precision | Field accuracy | Stop reason |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        s = r["score"]
        lines.append(
            f"| {r['id']} | {r['source']} | {s['expected']}/{s['predicted']}/{s['matched']} "
            f"| {s['recall']:.1%} | {s['precision']:.1%} | {s['field_accuracy']:.1%} "
            f"| {r['stop_reason'] or 'n/a'} |"
        )
    lines += [
        "",
        f"**Overall:** {summary['matched']}/{summary['expected']} records found, "
        f"recall {summary['recall']:.1%}, precision {summary['precision']:.1%}, "
        f"field accuracy {summary['field_accuracy']:.1%} across {summary['cases']} case(s).",
        "",
        "Per-field accuracy: " + ", ".join(
            f"{f} {v:.0%}" for f, v in summary["per_field_accuracy"].items() if v is not None
        ),
    ]
    if skipped:
        lines += ["", f"Skipped unverified cases (not gated): {', '.join(skipped)}"]
    mismatches = [(r["id"], m) for r in results for m in r["score"]["mismatches"]]
    if mismatches:
        lines += ["", "### Mismatches", ""]
        for case_id, m in mismatches[:50]:
            lines.append(
                f"- `{case_id}` {m['caseNumber']} **{m['field']}**: "
                f"expected `{m['expected']}`, got `{m['predicted']}`"
            )
    for r in results:
        s = r["score"]
        if s["missing"] or s["unexpected"]:
            lines.append(f"- `{r['id']}` missing: {s['missing']}, unexpected: {s['unexpected']}")
    lines += ["", "**Result: " + ("FAIL — " + "; ".join(failures) if failures else "PASS") + "**"]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["replay", "live"], default="replay")
    parser.add_argument("--record", action="store_true", help="live mode: save responses to evals/recordings/")
    parser.add_argument("--case", help="only run cases whose id contains this text")
    parser.add_argument("--include-unverified", action="store_true",
                        help="also gate on cases whose expected.json is not yet hand-verified")
    parser.add_argument("--thresholds", default=str(EVAL_DIR / "thresholds.json"))
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    if args.record and args.mode != "live":
        parser.error("--record only applies to --mode live")

    if args.mode == "replay":
        # process_pdf_with_bedrock() requires MODEL_ID even though replay never calls AWS.
        os.environ.setdefault("MODEL_ID", "replay")
    elif not os.environ.get("MODEL_ID"):
        print("MODEL_ID must be set for live mode", file=sys.stderr)
        return 2

    if not args.verbose:
        lambda_function.logger.setLevel("WARNING")

    try:
        cases = load_cases(args.case)
        thresholds = dict(DEFAULT_THRESHOLDS)
        if Path(args.thresholds).exists():
            thresholds.update(json.loads(Path(args.thresholds).read_text()))

        results, skipped = [], []
        for case in cases:
            gated = case["meta"].get("verified", False) or args.include_unverified
            predicted, stop_reason = run_case(case, args.mode, args.record)
            score = score_case(case["expected"], predicted)
            entry = {"id": case["id"], "source": case["meta"].get("source", "?"),
                     "stop_reason": stop_reason, "score": score}
            if gated:
                results.append(entry)
            else:
                skipped.append(case["id"])
                print(f"[unverified, not gated] {case['id']}: field accuracy {score['field_accuracy']:.1%}")
    except SetupError as exc:
        print(f"Setup error: {exc}", file=sys.stderr)
        return 2

    if not results:
        print("No verified cases to gate on. Verify expected.json files and set verified: true.", file=sys.stderr)
        return 2

    summary = aggregate([r["score"] for r in results])
    failures = check_thresholds(summary, thresholds)
    truncated = [r["id"] for r in results if r["stop_reason"] == "max_tokens"]
    if truncated:
        failures.append(f"output hit max_tokens (truncated) on: {', '.join(truncated)}")

    report = format_report(results, summary, failures, args.mode, skipped)
    print(report)

    RESULTS_DIR.mkdir(exist_ok=True)
    (RESULTS_DIR / f"latest-{args.mode}.json").write_text(
        json.dumps({"summary": summary, "failures": failures, "cases": results}, indent=2) + "\n"
    )
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a") as fh:
            fh.write(report + "\n")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
