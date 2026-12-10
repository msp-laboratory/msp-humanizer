"""Synthetic subprocess tests; never call a model or claim functional acceptance."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapters"))
import execute
import runner


# An actual child process with deterministic stdout/stderr, not a model client.
FIXTURE = '''import json, pathlib, sys, time
args = sys.argv[1:]
client = CLIENT
behavior = BEHAVIOR
if args == ["--version"]:
    print("fixture 2.0.0")
    sys.exit(0)
root = pathlib.Path.cwd() / SKILL_ROOT / "skills" / "msp-humanizer"
assert (root / "SKILL.md").is_file()
assert (root / "references" / "rules.md").is_file()
assert (root / "references" / "profiles.md").is_file()
if client in ("codex", "claude-code", "gemini-cli"):
    prompt = sys.stdin.buffer.read().decode("utf-8")
else:
    prompt = args[-1]
assert prompt.startswith("Примени навык msp-humanizer.")
assert "Проверка обязательна в рамках обновления" not in prompt
if behavior == "failure":
    print("fixture error", file=sys.stderr)
    sys.exit(7)
if behavior == "timeout":
    print("partial", flush=True)
    time.sleep(10)
if behavior == "malformed":
    print("not-json")
    sys.exit(0)
if behavior == "mutate-skill":
    (root / "SKILL.md").write_text("changed", encoding="utf-8")
session = "fixture-" + pathlib.Path.cwd().parent.name
answer = "Синтетический ответ"
if client == "codex":
    path = pathlib.Path(args[args.index("--output-last-message")+1])
    path.write_bytes(answer.encode("utf-8"))
    rows = [{"type":"thread.started","thread_id":session},{"type":"turn.completed"}]
elif client in ("claude-code", "cursor"):
    rows = [{"type":"result","subtype":"success","is_error":False,"session_id":session,"result":answer}]
elif client == "gemini-cli":
    rows = [{"type":"init","session_id":session},{"type":"message","role":"assistant","content":"Синтетический ","delta":True},{"type":"message","role":"assistant","content":"ответ","delta":True},{"type":"result","status":"success"}]
elif client == "opencode":
    rows = [{"type":"text","sessionID":session,"part":{"messageID":"m","text":answer}},{"type":"step_finish","sessionID":session,"part":{"messageID":"m","reason":"stop"}}]
else:
    rows = [{"type":"session.start","data":{"sessionId":session}},{"type":"assistant.message","data":{"content":answer}},{"type":"session.idle","data":{}}]
for row in rows:
    print(json.dumps(row, ensure_ascii=False))
'''


def fixture_program(base, client, behavior="success"):
    path = base / ("fixture-" + client + "-" + behavior)
    header = ("#!" + sys.executable + "\nCLIENT = " + repr(client) + "\nBEHAVIOR = " + repr(behavior) +
              "\nSKILL_ROOT = " + repr(execute.SKILL_ROOTS[client]) + "\n")
    path.write_bytes((header + FIXTURE).encode("utf-8"))
    path.chmod(0o700)
    return path


def prepare(base, client):
    out = base / ("run-" + client)
    runner.prepare(out, {"run_kind":"functional", "execution_mode":"cli", "client":client,
                         "model":"fixture-model", "fixture_notice":"Synthetic test only, never real evidence"})
    return out


def invoke(run, client, executable, key="E02-1", timeout=5):
    # Use the real Python interpreter as the executable on every OS. Inject
    # only the synthetic script path at the subprocess boundary; retain the
    # production argv, stdin, timeout and log handling.
    real_run = execute.subprocess.run
    real_popen = execute.subprocess.Popen
    def prefix(argv):
        return [sys.executable, str(executable), *argv[1:]]
    def fixture_run(argv, *args, **kwargs):
        # subprocess.run internally calls Popen; the latter owns the prefix.
        return real_run(argv, *args, **kwargs)
    def fixture_popen(argv, *args, **kwargs):
        return real_popen(prefix(argv), *args, **kwargs)
    with patch.object(execute.shutil, "which", return_value=sys.executable if executable else None), \
         patch.object(execute.subprocess, "Popen", side_effect=fixture_popen), \
         patch.object(execute.subprocess, "run", side_effect=fixture_run):
        return execute.execute(run, key, client, "fixture-model", runner.ROOT.parent, timeout, True)


class ExecutionTests(unittest.TestCase):
    def test_six_cli_capture_and_report(self):
        for client in execute.CLIENTS:
            with self.subTest(client=client), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                out = prepare(base, client)
                receipt = invoke(out, client, fixture_program(base, client))
                self.assertEqual(receipt["status"], "CAPTURED", receipt)
                self.assertEqual(receipt["invocation"], "UNVERIFIED")
                self.assertEqual(receipt["actions"], "UNVERIFIED")
                self.assertEqual((out / "responses/E02-1.txt").read_text(encoding="utf-8"), "Синтетический ответ")
                report = runner.report(out)
                record = next(r for r in report["records"] if r["id"] == "E02-1")
                self.assertEqual(record["reason"], "Independent review missing")
                self.assertEqual(record["session_id"], receipt["session_id"])
                self.assertEqual(report["summary"]["BLOCKED"], 1)
                self.assertEqual(report["summary"]["NOT RUN"], runner.ATTEMPT_COUNT - 1)
                self.assertEqual(report["gate"], "NO-GO")

    def test_missing_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = prepare(Path(tmp), "codex")
            receipt = invoke(out, "codex", None)
            self.assertEqual(receipt["status"], "BLOCKED")
            self.assertEqual(runner.report(out)["summary"]["BLOCKED"], 1)
            self.assertFalse((out / "responses/E02-1.txt").exists())

    def test_errors_timeout_and_skill_mutation(self):
        for behavior in ("failure", "malformed", "timeout", "mutate-skill"):
            with self.subTest(behavior=behavior), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                out = prepare(base, "codex")
                receipt = invoke(out, "codex", fixture_program(base, "codex", behavior), timeout=1)
                self.assertEqual(receipt["status"], "BLOCKED", receipt)
                self.assertTrue((out / "captures/E02-1/receipt.json").is_file())
                self.assertTrue((out / "captures/E02-1/events.jsonl").is_file())
                self.assertFalse((out / "responses/E02-1.txt").exists())
                self.assertEqual(runner.report(out)["summary"]["BLOCKED"], 1)

    def test_tamper_evidence(self):
        for name in ("events.jsonl", "stderr.txt", "receipt.json", "response"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                out = prepare(base, "codex")
                self.assertEqual(invoke(out, "codex", fixture_program(base, "codex"))["status"], "CAPTURED")
                path = (out / "responses/E02-1.txt") if name == "response" else (out / "captures/E02-1" / name)
                path.write_bytes(b"changed")
                record = next(r for r in runner.report(out)["records"] if r["id"] == "E02-1")
                self.assertEqual(record["status"], "BLOCKED")
                self.assertNotEqual(record["reason"], "Independent review missing")

    def test_review_session_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = prepare(base, "codex")
            receipt = invoke(out, "codex", fixture_program(base, "codex"))
            review = dict({k:"PASS" for k in runner.CRITERIA}, response_sha256=receipt["response_sha256"],
                          reviewer="fixture", reason="simulated", session_id="wrong", invocation_evidence="fixture", action_evidence="fixture")
            runner.write(out / "reviews/E02-1.json", review)
            record = next(r for r in runner.report(out)["records"] if r["id"] == "E02-1")
            self.assertEqual(record["reason"], "Review session does not match CLI receipt")

    def test_missing_receipt_with_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = prepare(Path(tmp), "codex")
            (out / "responses/E02-1.txt").write_text("text", encoding="utf-8")
            record = next(r for r in runner.report(out)["records"] if r["id"] == "E02-1")
            self.assertEqual(record["reason"], "Missing CLI receipt")

    def test_no_repeat_and_prompt_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = prepare(base, "codex")
            client = fixture_program(base, "codex")
            invoke(out, "codex", client)
            with self.assertRaises(FileExistsError):
                invoke(out, "codex", client)
            (out / "prompts/E03-1.txt").write_text("changed", encoding="utf-8")
            with self.assertRaises(ValueError):
                invoke(out, "codex", client, key="E03-1")
            self.assertFalse((out / "captures/E03-1").exists())

    def test_isolation_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = prepare(Path(tmp), "codex")
            with self.assertRaises(ValueError):
                execute.execute(out, "E02-1", "codex", "fixture-model", runner.ROOT.parent, 1)
            self.assertFalse((out / "captures").exists())

    def test_symlink_capture_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = prepare(base, "codex")
            capture = out / "captures"
            try:
                capture.symlink_to(base, target_is_directory=True)
            except OSError as exc:
                # Windows runners may deny symlink creation. Exercise the
                # same rejection branch without requesting extra privileges.
                if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 1314):
                    raise
                original = Path.is_symlink
                with patch.object(Path, "is_symlink", autospec=True,
                                  side_effect=lambda p: p == capture or original(p)):
                    with self.assertRaises(ValueError):
                        invoke(out, "codex", None)
                print("Windows symlink privilege unavailable: rejection branch simulated", flush=True)
            else:
                with self.assertRaises(ValueError):
                    invoke(out, "codex", None)


class ProtocolTests(unittest.TestCase):
    def test_gemini_error_despite_success_result(self):
        data = b'{"type":"init","session_id":"x"}\n{"type":"error","severity":"warning"}\n{"type":"result","status":"success"}'
        with self.assertRaises(ValueError):
            execute.events(data, "gemini-cli")

    def test_opencode_missing_terminal(self):
        data = b'{"type":"text","sessionID":"x","part":{"text":"text"}}'
        with self.assertRaises(ValueError):
            execute.events(data, "opencode")

    def test_copilot_missing_session(self):
        data = b'{"type":"assistant.message","data":{"content":"text"}}\n{"type":"session.idle"}'
        with self.assertRaises(ValueError):
            execute.events(data, "github-copilot")

    def test_cursor_error_result(self):
        data = b'{"type":"result","subtype":"success","is_error":true,"session_id":"x","result":"text"}'
        with self.assertRaises(ValueError):
            execute.events(data, "cursor")

    def test_opencode_permission_versions(self):
        self.assertIn("permission", execute.opencode_config("1.2.3"))
        self.assertIn("permissions", execute.opencode_config("2.0.0"))
        with self.assertRaises(ValueError):
            execute.opencode_config("3.0.0")


if __name__ == "__main__":
    unittest.main()
