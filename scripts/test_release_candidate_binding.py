#!/usr/bin/env python3
"""Exercise the actual candidate bundle binding step with typed receipt IDs."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


def binding_program() -> str:
    workflow = (ROOT / ".github/workflows/candidate.yml").read_text(encoding="utf-8")
    step = workflow.split("      - name: Bind the assembled bundle to the successful CI run\n", 1)[1]
    step = step.split("\n      - ", 1)[0]
    program = step.split("          python - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
    return textwrap.dedent(program)


def publication_recheck_program() -> str:
    workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    step = workflow.split("          rm -rf target/publication-recheck\n", 1)[1]
    step = step.split("      - name: Check immutable registry versions", 1)[0]
    return "rm -rf target/publication-recheck\n" + textwrap.dedent(step)


def publisher_dispatch_program() -> str:
    workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    job = workflow.split("  dispatch-publisher:\n", 1)[1].split("\n  prepare:", 1)[0]
    return textwrap.dedent(job.split("        run: |\n", 1)[1])


class CandidateBindingTests(unittest.TestCase):
    def run_binding(self, run_id: int, attempt: int, artifact_id: int, coverage_source: str):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "target/release-candidate"
            coverage = root / "evidence/coverage"
            coverage.mkdir(parents=True)
            (root / "performance-acceptance.json").write_text(json.dumps({
                "status": "verified", "workflow_run_id": run_id,
                "workflow_run_attempt": attempt, "artifact_id": artifact_id,
                "decision": "scope_revised", "review_sha256": "a" * 64,
                "artifact_tree_sha256": "b" * 64,
            }))
            (coverage / "coverage-evidence.json").write_text(json.dumps({
                "schema": "uvicorn-rs-coverage-evidence@5", "status": "passed",
                "source_commit": coverage_source,
                "ci_run": {"id": 123, "attempt": 2, "branch": "main", "event": "push"},
                "raw_inventory_sha256": "c" * 64, "artifact": {}, "report": {},
                "coverage": {metric: {"covered": 10, "total": 10} for metric in ("regions", "lines")},
                "matrix": {},
            }))
            env = dict(os.environ, RELEASE_COMMIT="d" * 40, RELEASE_VERSION="0.3.7",
                       RELEASE_TAG_OBJECT="e" * 40, RELEASE_CI_RUN="123", RELEASE_CI_ATTEMPT="2",
                       PERFORMANCE_RUN_ID="456", PERFORMANCE_RUN_ATTEMPT="3",
                       PERFORMANCE_ARTIFACT_ID="789", GITHUB_REF_NAME="v0.3.7")
            result = subprocess.run([sys.executable, "-c", binding_program()], cwd=directory,
                                    env=env, capture_output=True, text=True, check=False)
            record = json.loads((root / "candidate.json").read_text()) if result.returncode == 0 else None
            return result, record

    def test_matching_numeric_ids_are_bound(self):
        result, record = self.run_binding(456, 3, 789, "d" * 40)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(record["performance"]["workflow_run_id"], 456)
        self.assertEqual(record["performance"]["artifact_id"], 789)

    def test_mismatched_ids_and_source_are_rejected(self):
        for values in ((457, 3, 789, "d" * 40), (456, 4, 789, "d" * 40),
                       (456, 3, 790, "d" * 40), (456, 3, 789, "f" * 40)):
            with self.subTest(values=values):
                result, _ = self.run_binding(*values)
                self.assertNotEqual(result.returncode, 0)

    def test_publication_reproduces_and_compares_all_candidate_receipts(self):
        # Run the actual workflow shell fragment with a deterministic verifier
        # stand-in. The verifier itself runs against real artifacts in CI.
        verifier = """
python() {
  test "$(find target/publication-recheck/packages -maxdepth 1 -type f | wc -l | tr -d ' ')" = 1
  for receipt in SHA256SUMS candidate.txt candidate-verification.json; do
    printf '%s' "$receipt" > "target/publication-recheck/packages/$receipt"
  done
}
"""
        for corrupted in (None, "SHA256SUMS", "candidate.txt", "candidate-verification.json"):
            with self.subTest(corrupted=corrupted), tempfile.TemporaryDirectory() as directory:
                packages = Path(directory) / "target/release-candidate/packages"
                packages.mkdir(parents=True)
                (packages / "package.crate").write_bytes(b"package")
                (packages.parent / "evidence").mkdir()
                for receipt in ("SHA256SUMS", "candidate.txt", "candidate-verification.json"):
                    (packages / receipt).write_text("corrupt" if receipt == corrupted else receipt)
                result = subprocess.run(
                    ["bash", "-euo", "pipefail", "-c", verifier + publication_recheck_program()],
                    cwd=directory, env=dict(os.environ, RELEASE_VERSION="0.3.7", RELEASE_COMMIT="a" * 40),
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode == 0, corrupted is None, result.stderr)

    def test_dispatch_requires_exact_release_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            gh = Path(directory) / "gh"
            gh.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$CAPTURE"\n')
            gh.chmod(0o755)
            capture = Path(directory) / "arguments"
            env = dict(os.environ, PATH=directory + os.pathsep + os.environ["PATH"],
                       CAPTURE=str(capture), GITHUB_REPOSITORY="appunni-m/uvicorn-rs",
                       CANDIDATE_RUN="123", CANDIDATE_ATTEMPT="2",
                       RELEASE_TAG="v0.3.7", RELEASE_COMMIT="a" * 40)
            for field, value in ((None, None), ("CANDIDATE_RUN", "0"),
                                 ("CANDIDATE_ATTEMPT", "bad"), ("RELEASE_TAG", "v1"),
                                 ("RELEASE_COMMIT", "main")):
                with self.subTest(field=field):
                    capture.unlink(missing_ok=True)
                    current = env if field is None else dict(env, **{field: value})
                    result = subprocess.run(["bash", "-euo", "pipefail", "-c",
                                             publisher_dispatch_program()], env=current,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode == 0, field is None, result.stderr)
                    self.assertEqual(capture.exists(), field is None)
                    if field is None:
                        arguments = capture.read_text().splitlines()
                        self.assertEqual(arguments[:3], ["workflow", "run", "release.yml"])
                        self.assertIn("--ref", arguments)
                        self.assertIn("main", arguments)
                        self.assertIn("candidate_run_id=123", arguments)
                        self.assertIn("release_commit=" + "a" * 40, arguments)


if __name__ == "__main__":
    unittest.main()
