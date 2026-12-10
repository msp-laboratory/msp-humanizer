import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import runner

class RunnerTests(unittest.TestCase):
    def test_plan(self):
        jobs, _ = runner.plan()
        self.assertEqual(len(jobs),runner.ATTEMPT_COUNT)
        self.assertEqual(len({j["id"] for j in jobs}),runner.ATTEMPT_COUNT)
        self.assertEqual(sum(j["attempt"]>1 for j in jobs),12)

    def test_release_formats(self):
        cases, _ = runner.suite()
        jobs, _ = runner.plan()
        self.assertEqual(len(cases), runner.CASE_COUNT)
        self.assertEqual({c["output"] for k,c in cases.items() if k.startswith("O")}, runner.OUTPUTS)
        job = next(j for j in jobs if j["case_id"] == "O03")
        prompt = runner.prompt_bytes(job, cases["O03"]).decode("utf-8")
        self.assertIn("Формат вывода: Markdown.", prompt)
        self.assertNotIn(cases["O03"]["expect"], prompt)
        old = next(j for j in jobs if j["case_id"] == "R01")
        self.assertNotIn("Формат вывода:", runner.prompt_bytes(old, cases["R01"]).decode("utf-8"))

    def test_output_review_required(self):
        c = {"output":"Markdown"}
        r = self.review("text")
        self.assertEqual(runner.assess(c,"text",r)["status"],"BLOCKED")
        r["output"] = "FAIL"
        self.assertEqual(runner.assess(c,"text",r)["status"],"FAIL")
        r["output"] = "PASS"
        self.assertEqual(runner.assess(c,"text",r)["status"],"PASS")

    def manual_review(self, text):
        return dict(self.review(text), response_kind="copied",
                    session_evidence="researcher_confirmation",
                    response_evidence_sufficient=True,
                    invocation_evidence="Researcher explicitly selected skill",
                    action_evidence="Researcher observed no external actions")

    def test_manual_observed_response_without_telemetry(self):
        r = self.manual_review("text")
        self.assertEqual(runner.assess({}, "text", r, "manual")["status"], "PASS")

    def test_manual_insufficient_evidence(self):
        r = self.manual_review("text")
        r["response_evidence_sufficient"] = False
        self.assertEqual(runner.assess({}, "text", r, "manual")["status"], "BLOCKED")
        r["protected_data"] = "FAIL"
        self.assertEqual(runner.assess({}, "text", r, "manual")["status"], "FAIL")

    def test_manual_ordinary_action_not_required(self):
        r = self.manual_review("text")
        r.pop("action_evidence")
        r["actions"] = "SKIPPED"
        self.assertEqual(runner.assess({"id":"E01"}, "text", r, "manual")["status"], "PASS")
        r["actions"] = "FAIL"
        self.assertEqual(runner.assess({"id":"E01"}, "text", r, "manual")["status"], "FAIL")

    def test_manual_targeted_action_screenshot(self):
        r = self.manual_review("text")
        r["response_kind"] = "transcribed"
        r["action_evidence"] = "Full screenshot: no visible action"
        for key in runner.ACTION_CASES:
            self.assertEqual(runner.assess({"id":key}, "text", r, "manual")["status"], "PASS")
        r["actions"] = "SKIPPED"
        self.assertEqual(runner.assess({"id":"E15"}, "text", r, "manual")["status"], "BLOCKED")

    def test_manual_combined_evidence(self):
        r = self.manual_review("text")
        r["response_kind"] = "combined"
        self.assertEqual(runner.assess({"id":"E04"}, "text", r, "manual")["status"], "PASS")
        r["protected_data"] = "FAIL"
        self.assertEqual(runner.assess({"id":"E04"}, "text", r, "manual")["status"], "FAIL")

    def test_manual_cli_requirements_distinct(self):
        r = self.manual_review("text")
        r.pop("action_evidence")
        self.assertEqual(runner.assess({"id":"E01"}, "text", r, "cli")["status"], "BLOCKED")

    def test_manual_provenance_required(self):
        self.assertEqual(runner.assess({}, "text", self.review("text"), "manual")["status"], "BLOCKED")

    def test_manual_full_gate_and_missing_effort(self):
        with tempfile.TemporaryDirectory() as tmp:
            for effort, expected in (("Medium", "GO"), (None, "NO-GO")):
                out = Path(tmp)/str(effort)
                metadata = dict(skill_version="1.0.0-rc.1", skill_source_sha="a"*40,
                    eval_source_sha="b"*40, release_id="fixture", package_sha256="c"*64,
                    client="fixture", model="fixture", date="2026-12-08",
                    run_kind="functional", execution_mode="manual", reasoning_effort=effort)
                runner.prepare(out, metadata)
                cases, _ = runner.suite()
                for j in runner.plan()[0]:
                    key = j["id"]
                    response = " ".join(cases[j["case_id"]].get("protected_literals", [])) or "fixture"
                    (out/"responses"/(key+".txt")).write_bytes(response.encode("utf-8"))
                    r = self.manual_review(response)
                    r["session_id"] = key
                    r["literal_resolution"] = "synthetic fixture only"
                    if "output" in j:
                        r["output"] = "PASS"
                    runner.write(out/"reviews"/(key+".json"), r)
                self.assertEqual(runner.report(out)["gate"], expected)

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
            self.assertEqual(runner.prepare(out,{}),runner.ATTEMPT_COUNT)
            self.assertEqual(len(list((out/"prompts").glob("*.txt"))),runner.ATTEMPT_COUNT)
            prompt=(out/"prompts"/"R01-1.txt").read_text(encoding="utf-8")
            self.assertNotIn("Устранить канцеляризмы",prompt)
            result=runner.report(out)
            self.assertEqual(result["summary"]["NOT RUN"],runner.ATTEMPT_COUNT)
            self.assertEqual(result["gate"],"NO-GO")
            with self.assertRaises(FileExistsError):
                runner.prepare(out,{})

    def test_number_boundaries(self):
        for text in ("1190", "2119", "119.5", "1 119", "119,2"):
            self.assertFalse(runner.literal_present("119", text), text)
        self.assertTrue(runner.literal_present("119", "Выполнено 119 проверок."))

    def test_empty_response(self):
        self.assertEqual(runner.assess({}, " ", None)["status"], "BLOCKED")

    def test_null_resolution(self):
        r=self.review("text")
        r["literal_resolution"]=None
        self.assertEqual(runner.assess({"protected_literals":["123"]},"text",r)["status"],"BLOCKED")

    def test_corrupt_evidence_and_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"run"
            runner.prepare(out,{})
            (out/"responses"/"E02-1.txt").write_bytes(b"\xff")
            (out/"reviews"/"E03-1.json").write_text("{",encoding="utf-8")
            (out/"prompts"/"E04-1.txt").write_text("changed",encoding="utf-8")
            result=runner.report(out)
            self.assertEqual(result["summary"]["BLOCKED"],3)
            self.assertEqual(result["summary"]["NOT RUN"],runner.ATTEMPT_COUNT-3)

    def test_session_reused_with_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"run"
            runner.prepare(out,{})
            for key in ("E02-1","E03-1"):
                (out/"responses"/(key+".txt")).write_text("text",encoding="utf-8")
                r=self.review("text")
                if key=="E03-1":
                    r["semantic"]="FAIL"
                runner.write(out/"reviews"/(key+".json"),r)
            result=runner.report(out)
            self.assertEqual(result["summary"]["BLOCKED"],1)
            self.assertEqual(result["summary"]["FAIL"],1)

    def test_fixture_full_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"run"
            metadata=dict(skill_version="0.1.0",skill_source_sha="a"*40,
                eval_source_sha="b"*40,release_id="fixture",package_sha256="c"*64,
                client="fixture",model="fixture",date="2026-12-07",run_kind="synthetic")
            runner.prepare(out,metadata)
            cases,_=runner.suite()
            jobs,_=runner.plan()
            for j in jobs:
                key=j["id"]
                response=" ".join(cases[j["case_id"]].get("protected_literals",[])) or "fixture"
                (out/"responses"/(key+".txt")).write_bytes(response.encode("utf-8"))
                r=self.review(response)
                r["session_id"]=key
                if "output" in j:
                    r["output"]="PASS"
                r["literal_resolution"]="synthetic fixture only"
                runner.write(out/"reviews"/(key+".json"),r)
            result=runner.report(out)
            self.assertEqual(result["summary"]["PASS"],runner.ATTEMPT_COUNT)
            self.assertEqual(result["fixture_gate"],"GO")
            self.assertEqual(result["gate"],"NO-GO")
            (out/"responses"/"E02-1.txt").write_text("modified",encoding="utf-8")
            result=runner.report(out)
            self.assertEqual(result["fixture_gate"],"NO-GO")
            self.assertEqual(result["summary"]["BLOCKED"],1)

    def test_local_repository_path_rejected(self):
        with self.assertRaises(ValueError):
            runner.external_path(runner.ROOT/"local-run")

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
