"""Offline CI: unit tests, canonical suite and reproducible package checks.

No target CLI or provider calls. No functional acceptance claims.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals"))
import runner

SKILL = ("SKILL.md", "references/rules.md", "references/profiles.md")

def check(condition, message):
    if not condition:
        raise AssertionError(message)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def verify_zip(path, mapping):
    with zipfile.ZipFile(path) as archive:
        check(archive.testzip() is None, "ZIP CRC failure")
        check(sorted(archive.namelist()) == sorted(mapping), "Unexpected ZIP entries")
        for member, rel in mapping.items():
            check(archive.read(member) == (ROOT / rel).read_bytes(), "Member mismatch: " + member)

def build_twice():
    result = {}
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        for script, plugin in (("build_package.py", False), ("build_plugin.py", True)):
            output = [base / (script + str(i) + (".zip" if plugin else "")) for i in range(2)]
            for path in output:
                subprocess.run([sys.executable, str(ROOT / "scripts" / script), "--output", str(path)], cwd=ROOT, check=True, timeout=60)
            archives = output if plugin else [p / "msp-humanizer.zip" for p in output]
            check(archives[0].read_bytes() == archives[1].read_bytes(), "Nonreproducible archive")
            if plugin:
                mapping = {p: p for p in ("plugin.json", ".codex-plugin/plugin.json", "LICENSE")}
                mapping.update({"skills/msp-humanizer/" + p: p for p in SKILL})
            else:
                mapping = {"msp-humanizer/" + p: p for p in (*SKILL, "LICENSE")}
            for path in archives:
                verify_zip(path, mapping)
            # Existing output is deliberately refused by both builders.
            previous = archives[0].read_bytes()
            rejection = subprocess.run([sys.executable, str(ROOT / "scripts" / script), "--output", str(output[0])],
                                       cwd=ROOT, capture_output=True, timeout=60)
            check(rejection.returncode != 0, "Existing package overwrite accepted")
            check(archives[0].read_bytes() == previous, "Existing package changed")
            result[script] = {"status": "PASS", "sha256": sha(previous), "members": len(mapping)}
    return result

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = {"revision": os.getenv("GITHUB_SHA"), "os": platform.platform(),
              "python": platform.python_version(), "technical_status": "FAIL",
              "functional_status": "NOT RUN", "actual_model_calls": 0}
    try:
        cases, hashes = runner.suite()
        jobs, _ = runner.plan()
        check(len(cases) == runner.CASE_COUNT and len(jobs) == runner.ATTEMPT_COUNT, "Suite count mismatch")
        check(len({j["id"] for j in jobs}) == runner.ATTEMPT_COUNT, "Duplicate jobs")
        report["suite"] = {"cases": len(cases), "attempts": len(jobs), "sha256": hashes}
        # Compare checkout bytes with Git objects (not platform-normalized text).
        # When running from an unpacked source archive, Git provenance is absent.
        if (ROOT / ".git").exists():
            canonical = list(SKILL) + ["plugin.json", ".codex-plugin/plugin.json", "LICENSE"] + [
                "evals/" + name for name in runner.SETS]
            for rel in canonical:
                raw = subprocess.check_output(["git", "show", "HEAD:" + rel], cwd=ROOT, timeout=30)
                check((ROOT / rel).read_bytes() == raw, "Checkout byte mismatch: " + rel)
            report["checkout_bytes"] = {"status": "PASS", "files": len(canonical)}
        else:
            report["checkout_bytes"] = {"status": "NOT RUN", "reason": "Git checkout unavailable"}
        suite = unittest.defaultTestLoader.discover(str(ROOT / "evals" / "tests"))
        stream = io.StringIO()
        result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
        print(stream.getvalue())
        report["tests"] = {"run": result.testsRun,
                           "passed": result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped) - len(result.expectedFailures) - len(result.unexpectedSuccesses),
                           "failures": len(result.failures), "errors": len(result.errors),
                           "skipped": [{"test": str(test), "reason": reason} for test, reason in result.skipped],
                           "expected_failures": len(result.expectedFailures),
                           "unexpected_successes": len(result.unexpectedSuccesses)}
        check(result.wasSuccessful(), "Unit test failures")
        check(result.testsRun >= 48, "Unexpected test count")
        check(not result.expectedFailures and not result.unexpectedSuccesses, "Unexpected expected-failure results")
        check(not result.skipped, "Unexpected test skips on any OS")
        report["packages"] = build_twice()
        report["technical_status"] = "PASS"
    except Exception as exc:
        report["error"] = str(exc)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["technical_status"] == "PASS" else 1

if __name__ == "__main__":
    raise SystemExit(main())
