from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "rerun-runner-shortage.py"
SPEC = importlib.util.spec_from_file_location("rerun_runner_shortage", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
RERUN = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = RERUN
SPEC.loader.exec_module(RERUN)

NO_RUNNER = "The job was not acquired by Runner of type hosted even after multiple attempts"
CAPACITY_NOTICE = "Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times."


def job(job_id, name, conclusion, failed_step=None):
    steps = [{"name": "Set up job", "conclusion": "success"}]
    if failed_step:
        steps.append({"name": failed_step, "conclusion": "failure"})
    return {"id": job_id, "name": name, "conclusion": conclusion, "steps": steps}


class ClassifyTests(unittest.TestCase):
    def test_reruns_when_every_failure_never_got_a_runner(self):
        jobs = [job(1, "lint", "success"), job(2, "showcase (iOS)", "cancelled"), job(3, "ios-build", "cancelled")]
        annotations = {2: [NO_RUNNER, CAPACITY_NOTICE], 3: [NO_RUNNER]}
        decision, _ = RERUN.classify(jobs, annotations)
        self.assertEqual(decision, "rerun")

    def test_the_capacity_notice_alone_is_not_a_shortage(self):
        # GitHub attaches the notice to jobs that ran and failed for real.
        jobs = [job(1, "lint", "failure", "Install pinned SwiftLint and SwiftFormat")]
        decision, reasons = RERUN.classify(jobs, {1: ["Process completed with exit code 56.", CAPACITY_NOTICE]})
        self.assertEqual(decision, "leave")
        self.assertIn("not a runner shortage: lint (failure)", reasons)

    def test_a_real_failure_beside_a_shortage_is_left_for_a_person(self):
        jobs = [job(1, "showcase (iOS)", "cancelled"), job(2, "tvos-test", "failure", "Run tvOS tests")]
        decision, _ = RERUN.classify(jobs, {1: [NO_RUNNER], 2: ["Process completed with exit code 1."]})
        self.assertEqual(decision, "leave")

    def test_the_native_gate_follows_a_native_build_that_never_started(self):
        jobs = [job(1, "native-build", "cancelled"), job(2, "test", "failure", "Require native validation outcome")]
        decision, _ = RERUN.classify(jobs, {1: [NO_RUNNER], 2: ["Process completed with exit code 1."]})
        self.assertEqual(decision, "rerun")

    def test_the_native_gate_after_a_real_native_failure_is_left(self):
        jobs = [
            job(1, "native-build", "failure", "Test Swift behavior against the new engine"),
            job(2, "test", "failure", "Require native validation outcome"),
        ]
        decision, _ = RERUN.classify(jobs, {1: ["Process completed with exit code 1."], 2: []})
        self.assertEqual(decision, "leave")

    def test_a_gate_failing_alone_is_left(self):
        jobs = [job(1, "test", "failure", "Require native validation outcome")]
        decision, _ = RERUN.classify(jobs, {1: []})
        self.assertEqual(decision, "leave")

    def test_a_superseded_run_is_left(self):
        jobs = [job(1, "sanitize (thread)", "cancelled", "Run sanitized race, lifetime and ownership suites")]
        annotations = {1: ["Canceling since a higher priority waiting request for sanitize-refs/heads/main exists"]}
        decision, _ = RERUN.classify(jobs, annotations)
        self.assertEqual(decision, "leave")

    def test_a_timeout_is_left(self):
        jobs = [job(1, "test", "timed_out", "Run tests")]
        decision, _ = RERUN.classify(jobs, {1: ["The job has exceeded the maximum execution time"]})
        self.assertEqual(decision, "leave")

    def test_nothing_failed(self):
        decision, _ = RERUN.classify([job(1, "lint", "success"), job(2, "native-build", "skipped")], {})
        self.assertEqual(decision, "leave")


if __name__ == "__main__":
    unittest.main()
