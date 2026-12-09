"""Unit tests for the extraction eval harness (no AWS calls)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "evals"))

import run_eval  # noqa: E402
from scoring import aggregate, check_thresholds, score_case  # noqa: E402


def rec(case, **overrides):
    base = {
        "caseNumber": case, "plaintiff": "Bank", "defendant": "Doe", "tms": "01-0001-001-00-00",
        "address": "1 Main St", "city": "Georgetown", "county": "Georgetown",
        "auctionDate": "2026-03-02 00:00:00", "state": "SC",
    }
    base.update(overrides)
    return base


class TestScoring(unittest.TestCase):
    def test_perfect_extraction(self):
        expected = [rec("2026-1"), rec("2026-2")]
        s = score_case(expected, [rec("2026-2"), rec("2026-1")])  # order should not matter
        self.assertEqual((s["recall"], s["precision"], s["field_accuracy"]), (1.0, 1.0, 1.0))

    def test_normalizes_case_and_whitespace(self):
        s = score_case([rec("2026-1", address="1  Main St")],
                       [rec(" 2026-1 ", address="1 main st ", tms="01-0001-001-00-00 ")])
        self.assertEqual(s["field_accuracy"], 1.0)

    def test_missing_row_lowers_recall(self):
        s = score_case([rec("2026-1"), rec("2026-2")], [rec("2026-1")])
        self.assertEqual(s["recall"], 0.5)
        self.assertEqual(s["missing"], ["2026-2"])

    def test_duplicate_row_lowers_precision(self):
        s = score_case([rec("2026-1")], [rec("2026-1"), rec("2026-1")])
        self.assertEqual(s["precision"], 0.5)
        self.assertEqual(s["unexpected"], ["2026-1"])

    def test_wrong_field_is_reported(self):
        s = score_case([rec("2026-1", city="Andrews")], [rec("2026-1", city="Georgetown")])
        self.assertLess(s["field_accuracy"], 1.0)
        self.assertEqual(s["mismatches"][0]["field"], "city")

    def test_invalid_json_scores_zero(self):
        s = score_case([rec("2026-1")], None)
        self.assertFalse(s["valid_json"])
        self.assertEqual(s["recall"], 0.0)

    def test_thresholds(self):
        good = aggregate([score_case([rec("2026-1")], [rec("2026-1")])])
        self.assertEqual(check_thresholds(good, {"min_recall": 1.0, "min_field_accuracy": 0.95}), [])
        bad = aggregate([score_case([rec("2026-1"), rec("2026-2")], [rec("2026-1")])])
        self.assertTrue(check_thresholds(bad, {"min_recall": 1.0}))


class TestReplay(unittest.TestCase):
    """Runs recorded model output through the real process_pdf_with_bedrock() parsing."""

    def setUp(self):
        os.environ.setdefault("MODEL_ID", "replay")
        self.tmp = tempfile.TemporaryDirectory()
        self.recordings = Path(self.tmp.name)
        self.case = {
            "id": "unit-case",
            "meta": {"auction_date": "2026-03-02 00:00:00"},
            "expected": [rec("2026-1"), rec("2026-2")],
            "pdf": b"%PDF-1.4 not a real pdf",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def _current_fingerprint(self, case):
        """The fingerprint of the request the current code sends for this case."""
        sent = {}

        def create(**kwargs):
            sent.update(kwargs)
            return SimpleNamespace(content=[SimpleNamespace(type="text", text="[]")],
                                   stop_reason="end_turn", stop_details=None)

        fake = SimpleNamespace(messages=SimpleNamespace(create=create))
        with mock.patch.object(run_eval.lambda_function, "AnthropicBedrock", return_value=fake):
            run_eval.lambda_function.process_pdf_with_bedrock(case["pdf"], case["meta"]["auction_date"])
        return run_eval.request_fingerprint(sent)

    def _record(self, text, fingerprint=None):
        body = {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
                "request_fingerprint": fingerprint or self._current_fingerprint(self.case)}
        (self.recordings / "unit-case.json").write_text(json.dumps(body))

    def test_replay_parses_like_production(self):
        self._record("```json\n" + json.dumps(self.case["expected"]) + "\n```")
        with mock.patch.object(run_eval, "RECORDINGS_DIR", self.recordings):
            predicted, stop = run_eval.run_case(self.case, "replay", record=False)
        self.assertEqual(score_case(self.case["expected"], predicted)["field_accuracy"], 1.0)
        self.assertEqual(stop, "end_turn")

    def test_replay_invalid_json_scores_zero(self):
        self._record('[{"caseNumber": "2026-1", "plaintiff": ')  # truncated output
        with mock.patch.object(run_eval, "RECORDINGS_DIR", self.recordings):
            predicted, _ = run_eval.run_case(self.case, "replay", record=False)
        self.assertIsNone(predicted)

    def test_recording_from_an_older_prompt_is_stale(self):
        self._record(json.dumps(self.case["expected"]), fingerprint="made-with-an-older-prompt")
        with mock.patch.object(run_eval, "RECORDINGS_DIR", self.recordings):
            with self.assertRaises(run_eval.StaleRecordingError):
                run_eval.run_case(self.case, "replay", record=False)

    def test_changed_input_pdf_is_stale(self):
        self._record(json.dumps(self.case["expected"]))
        changed = dict(self.case, pdf=b"%PDF-1.4 a different pdf")
        with mock.patch.object(run_eval, "RECORDINGS_DIR", self.recordings):
            with self.assertRaises(run_eval.StaleRecordingError):
                run_eval.run_case(changed, "replay", record=False)

    def test_fingerprint_ignores_model_id(self):
        request = {"model": "a", "max_tokens": 10, "messages": [{"role": "user", "content": "hi"}]}
        self.assertEqual(run_eval.request_fingerprint(request),
                         run_eval.request_fingerprint(dict(request, model="b")))
        self.assertNotEqual(run_eval.request_fingerprint(request),
                            run_eval.request_fingerprint(dict(request, max_tokens=20)))

    def test_missing_recording_is_a_setup_error(self):
        with mock.patch.object(run_eval, "RECORDINGS_DIR", self.recordings):
            with self.assertRaises(run_eval.SetupError):
                run_eval.run_case(self.case, "replay", record=False)


if __name__ == "__main__":
    unittest.main()


class TestEndToEnd(unittest.TestCase):
    """Runs main() over a real case and its recording, then over a corrupted copy."""

    CASE = "synthetic-address-rules"

    def _run_main(self, mutate=None):
        src_recordings = Path(run_eval.RECORDINGS_DIR)
        with tempfile.TemporaryDirectory() as tmp:
            recordings = Path(tmp)
            body = json.loads((src_recordings / f"{self.CASE}.json").read_text())
            if mutate:
                body = mutate(body)
            (recordings / f"{self.CASE}.json").write_text(json.dumps(body))
            with mock.patch.object(run_eval, "RECORDINGS_DIR", recordings), \
                 mock.patch.object(run_eval, "RESULTS_DIR", recordings / "results"), \
                 mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}), \
                 mock.patch("sys.stdout"):
                return run_eval.main(["--case", self.CASE])

    def test_recorded_output_passes(self):
        self.assertEqual(self._run_main(), 0)

    def test_one_wrong_city_fails_the_gate(self):
        def wrong_city(body):
            records = json.loads(run_eval.lambda_function.strip_json_fence(body["content"][0]["text"]))
            records[0]["city"] = "Charleston"
            body["content"][0]["text"] = json.dumps(records)
            return body
        self.assertEqual(self._run_main(wrong_city), 1)

    def test_truncated_output_fails_the_gate(self):
        def truncated(body):
            body["stop_reason"] = "max_tokens"
            return body
        self.assertEqual(self._run_main(truncated), 1)
