#!/usr/bin/env python3
"""Re-run a workflow attempt whose only failures are GitHub runner shortages.

When the hosted macOS arm64 pool is short, GitHub queues a job for up to
about 50 minutes and then cancels it with "The job was not acquired by Runner
of type hosted even after multiple attempts". Such a job never ran a step, so
a red check says nothing about the change. This script, called from the
`Retry runner shortages` workflow when a CI run completes, re-runs the failed
jobs of that attempt only when every failure is explained by a shortage:

- a job carrying the "not acquired by Runner" annotation, or
- the `test` job failing at "Require native validation outcome" because the
  `native-build` job it depends on was itself never acquired.

Anything else (a real failure, a timeout, a run cancelled because a newer
push superseded it) leaves the run as it is. The re-run budget is bounded by
the run attempt number, so a pool that stays empty ends red, not in a loop.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

NO_RUNNER = "not acquired by Runner"
DEPENDENT_GATE = ("test", "Require native validation outcome")
FAILED = {"failure", "cancelled", "timed_out", "startup_failure"}
# Attempt 1 plus at most three re-runs.
MAX_ATTEMPT = 4


def classify(jobs, annotations):
    """Return (decision, reasons) for one run attempt.

    `jobs` are GitHub job objects for the attempt; `annotations` maps a job id
    to the list of its check-run annotation messages. The decision is
    "rerun" when every failed job is explained by a runner shortage and at
    least one job was never acquired, otherwise "leave".
    """
    failed = [job for job in jobs if job.get("conclusion") in FAILED]
    if not failed:
        return "leave", ["no failed jobs"]

    shortage = []
    gated = []
    other = []
    for job in failed:
        messages = annotations.get(job["id"], [])
        if any(NO_RUNNER in message for message in messages):
            shortage.append(job)
            continue
        failed_steps = [
            step["name"]
            for step in job.get("steps") or []
            if step.get("conclusion") == "failure"
        ]
        if (job["name"], failed_steps[:1]) == (DEPENDENT_GATE[0], [DEPENDENT_GATE[1]]):
            gated.append(job)
        else:
            other.append(job)

    reasons = [f"never acquired a runner: {job['name']}" for job in shortage]
    reasons += [f"failed at its native-build gate: {job['name']}" for job in gated]
    if other:
        reasons += [f"not a runner shortage: {job['name']} ({job.get('conclusion')})" for job in other]
        return "leave", reasons
    if not shortage:
        # A gate failing on its own means its dependency really failed.
        return "leave", reasons + ["no job was left without a runner"]
    return "rerun", reasons


def gh(*args):
    result = subprocess.run(["gh", "api", *args], check=True, capture_output=True, text=True)
    return json.loads(result.stdout) if result.stdout.strip() else None


def main():
    repository = os.environ["GITHUB_REPOSITORY"]
    run_id = os.environ["RUN_ID"]
    attempt = int(os.environ["RUN_ATTEMPT"])
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")

    jobs = []
    page = 1
    while True:
        batch = gh(f"repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100&page={page}")
        jobs += batch["jobs"]
        if len(batch["jobs"]) < 100:
            break
        page += 1
    annotations = {
        job["id"]: [item.get("message", "") for item in gh(f"repos/{repository}/check-runs/{job['id']}/annotations") or []]
        for job in jobs
        if job.get("conclusion") in FAILED
    }

    decision, reasons = classify(jobs, annotations)
    if decision == "rerun" and attempt >= MAX_ATTEMPT:
        decision = "leave"
        reasons.append(f"attempt {attempt} reached the re-run limit")

    lines = [f"Run {run_id} attempt {attempt}: {decision}", *(f"- {reason}" for reason in reasons)]
    print("\n".join(lines))
    if summary_path:
        with open(summary_path, "a") as summary:
            summary.write("\n".join(lines) + "\n")

    if decision == "rerun":
        gh("--method", "POST", f"repos/{repository}/actions/runs/{run_id}/rerun-failed-jobs")
        print(f"Re-requested the failed jobs of run {run_id}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
