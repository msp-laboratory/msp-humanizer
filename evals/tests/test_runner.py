import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import runner

class RunnerTests(unittest.TestCase):
    def test_plan(self):
        jobs, _ = runner.plan()
        self.assertEqual(len(jobs),80)
        self.assertEqual(len({j["id"] for j in jobs}),80)
        self.assertEqual(sum(j["attempt"]>1 for j in jobs),12)

    def test_no_response(self):
        self.assertEqual(runner.assess({},None,None)["status"],"NOT RUN")

    def test_no_review(self):
        self.assertEqual(runner.assess({},"text",None)["status"],"BLOCKED")

    def review(self, text):
        return dict({k:"PASS" for k in runner.CRITERIA},
                    response_sha256=runner.digest(text.encode()),
                    reviewer="independent fixture reviewer",reason="fixture",
                    session_id="fixture-1",invocation_evidence="fixture",
                    action_evidence="fixture")

    def test_wrong_hash(self):
        self.assertEqual(runner.assess({},"changed",self.review("original"))["status"],"BLOCKED")

    def test_failure_overrides(self):
        r=self.review("text")
        r["semantic"]="FAIL"
        self.assertEqual(runner.assess({},"text",r)["status"],"FAIL")

    def test_literal_alert(self):
        c={"protected_literals":["123"],"forbidden_literals":["before"]}
        r=self.review("Before")
        result=runner.assess(c,"Before",r)
        self.assertEqual(result["status"],"BLOCKED")
        self.assertEqual(result["literal_checks"]["missing"],["123"])
        self.assertEqual(result["literal_checks"]["flagged"],["before"])

    def test_url(self):
        c={"protected_literals":["https://example.org/a?x=1&x=2"]}
        self.assertEqual(runner.literal_checks(c,"https://example.org/a?x=2&x=1")["status"],"REVIEW")

    def test_prepare_and_empty_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"run"
            self.assertEqual(runner.prepare(out,{}),80)
            self.assertEqual(len(list((out/"prompts").glob("*.txt"))),80)
            prompt=(out/"prompts"/"R01-1.txt").read_text(encoding="utf-8")
            self.assertNotIn("Устранить канцеляризмы",prompt)
            result=runner.report(out)
            self.assertEqual(result["summary"]["NOT RUN"],80)
            self.assertEqual(result["gate"],"NO-GO")
            with self.assertRaises(FileExistsError):
                runner.prepare(out,{})

    def test_duplicate_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"run"
            runner.prepare(out,{})
            for key in ("E02-1","E03-1"):
                (out/"responses"/(key+".txt")).write_text("text",encoding="utf-8")
                runner.write(out/"reviews"/(key+".json"),self.review("text"))
            result=runner.report(out)
            self.assertEqual(result["summary"]["BLOCKED"],2)
            self.assertEqual(result["summary"]["PASS"],0)

if __name__ == "__main__":
    unittest.main()
