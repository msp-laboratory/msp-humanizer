"""Full-volume synthetic transport tests. No provider or client invocation."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapters"))
import execute
import runner


ANSWER = "Синтетический ответ"


def simulated_launch(client, argv, work, prompt, capture, timeout):
    session = "fixture-" + client + "-" + capture.name
    cases, _ = runner.suite()
    job = next(j for j in runner.plan()[0] if j["id"] == capture.name)
    expected = runner.prompt_bytes(job, cases[job["case_id"]])
    actual = prompt if client in ("codex", "claude-code", "gemini-cli") else argv[-1].encode("utf-8")
    if actual != expected:
        raise AssertionError("Prompt differs from canonical bytes")
    if client == "codex":
        execute.save(capture / "last-message.txt", ANSWER.encode("utf-8"))
        rows = [{"type":"thread.started","thread_id":session},{"type":"turn.completed"}]
    elif client in ("claude-code", "cursor"):
        rows = [{"type":"result","subtype":"success","is_error":False,"session_id":session,"result":ANSWER}]
    elif client == "gemini-cli":
        rows = [{"type":"init","session_id":session},{"type":"message","role":"assistant","content":ANSWER,"delta":True},{"type":"result","status":"success"}]
    elif client == "opencode":
        rows = [{"type":"text","sessionID":session,"part":{"messageID":"m","text":ANSWER}},{"type":"step_finish","sessionID":session,"part":{"messageID":"m","reason":"stop"}}]
    elif client == "github-copilot":
        rows = [{"type":"session.start","data":{"sessionId":session}},{"type":"assistant.message","data":{"content":ANSWER}},{"type":"session.idle","data":{}}]
    else:
        raise AssertionError("Unexpected client")
    execute.save(capture / "events.jsonl", ("\n".join(json.dumps(r,ensure_ascii=False) for r in rows)+"\n").encode("utf-8"))
    execute.save(capture / "stderr.txt", b"")
    return 0


class VolumeTests(unittest.TestCase):
    def test_full_suite_synthetic_captures(self):
        jobs, _ = runner.plan()
        for client in execute.CLIENTS:
            with self.subTest(client=client), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "run"
                # Functional-shaped metadata is required to exercise the production
                # capture path. These fixtures never receive a review or a PASS.
                runner.prepare(out, {"run_kind":"functional","execution_mode":"cli","client":client,
                                     "model":"fixture-model","fixture_notice":"Synthetic transport only"})
                version = subprocess.CompletedProcess([],0,b"fixture 2.0.0\n",b"")
                with patch.object(execute.shutil,"which",return_value="fixture-executable"), \
                     patch.object(execute.subprocess,"run",return_value=version), \
                     patch.object(execute,"launch",side_effect=lambda *args:simulated_launch(client,*args)):
                    for job in jobs:
                        receipt = execute.execute(out,job["id"],client,"fixture-model",runner.ROOT.parent,10,True)
                        self.assertEqual(receipt["status"],"CAPTURED",receipt)
                report = runner.report(out)
                self.assertEqual(len(report["records"]),runner.ATTEMPT_COUNT)
                self.assertEqual(len({r["session_id"] for r in report["records"]}),runner.ATTEMPT_COUNT)
                self.assertEqual(report["summary"],{"PASS":0,"FAIL":0,"BLOCKED":runner.ATTEMPT_COUNT,"SKIPPED":0,"NOT RUN":0})
                self.assertTrue(all(r["reason"]=="Independent review missing" for r in report["records"]))
                self.assertEqual(report["gate"],"NO-GO")
                print(f"\n{client}: {runner.ATTEMPT_COUNT}/{runner.ATTEMPT_COUNT} synthetic captures; {runner.ATTEMPT_COUNT} BLOCKED without independent review; NO-GO",flush=True)


if __name__ == "__main__":
    unittest.main()
