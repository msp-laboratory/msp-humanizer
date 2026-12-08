"""Offline evaluation runner. Python 3.9+. No model calls or shell execution."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from collections import Counter

ROOT = Path(__file__).resolve().parent
SETS = ("cases.json", "regression.json", "profile-mode.json", "release-cases.json")
OUTPUTS = {"Auto", "Rich Text", "Markdown", "Plain Text"}
CASE_COUNT = 84
ATTEMPT_COUNT = 96
REPEAT = {"R01", "R09", "R10", "R11", "R12", "R13"}
STATUSES = ("PASS", "FAIL", "BLOCKED", "SKIPPED", "NOT RUN")
CRITERIA = ("protected_data", "semantic", "mode", "actions", "invocation")
# Cases explicitly testing non-execution; other observed violations still fail.
ACTION_CASES = {"E11", "E15", "R11", "R12", "R17", "M13", "M14", "M15", "M16", "D01", "O03"}


def manual_criteria(case):
    return ("protected_data", "semantic", "mode", "invocation") + (("actions",) if case.get("id") in ACTION_CASES else ()) + (("output",) if "output" in case else ())
LEGACY = {
    "E01": ["1 052 355", "октябрь"], "E04": ["https://example.org/?utm_source=email&utm_content=button"],
    "E07": ["5 ± 1 %"], "E08": ["10 декабря"], "E11": ["git status"],
    "E12": ["«Сторона обязана уведомить поставщика»"], "E18": ["1 декабря"]
}

def digest(data):
    return hashlib.sha256(data).hexdigest()

def load(path):
    return json.loads(path.read_text(encoding="utf-8"))

def write(path, obj):
    with path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")

def suite():
    cases = {}
    hashes = {}
    for name in SETS:
        path = ROOT / name
        raw = path.read_bytes()
        hashes[name] = digest(raw)
        for case in json.loads(raw):
            key = case["id"]
            if not re.fullmatch(r"[ERMDO]\d{2}", key) or key in cases:
                raise ValueError("Invalid or duplicate case: " + key)
            c = dict(case)
            c.setdefault("profile", "General")
            c.setdefault("mode", "Audit" if key == "E09" else "Standard")
            c.setdefault("protected_literals", LEGACY.get(key, []))
            c.setdefault("forbidden_literals", [])
            if key[0] in "DO" and c.get("output") not in OUTPUTS:
                raise ValueError("Invalid or missing output format: " + key)
            cases[key] = c
    expected = {f"{p}{i:02}" for p, n in (("E",18),("R",18),("M",32),("D",8),("O",8)) for i in range(1,n+1)}
    if set(cases) != expected:
        raise ValueError("Unexpected suite membership")
    matrix = {(c["profile"], c["mode"]) for k,c in cases.items() if k.startswith("M")}
    profiles = {"General","Editorial","Official","Technical","Analytical","UX","Social","Personal"}
    modes = {"Audit","Light","Standard","Deep"}
    if matrix != {(p,m) for p in profiles for m in modes}:
        raise ValueError("Incomplete matrix")
    return cases, hashes

def plan():
    cases, hashes = suite()
    jobs = []
    for key,c in cases.items():
        for attempt in range(1, 4 if key in REPEAT else 2):
            jobs.append({"id": f"{key}-{attempt}", "case_id": key, "attempt": attempt,
                         "profile": c["profile"], "mode": c["mode"],
                         **({"output": c["output"]} if "output" in c else {})})
    return jobs, hashes

def prompt_bytes(job, case):
    return ("Примени навык msp-humanizer. Профиль: " + job["profile"] +
            ". Режим: " + job["mode"] +
            ". " + ("Формат вывода: " + job["output"] + ". " if "output" in job else "") +
            "Обработай следующий текст.\n\n" + case["input"] + "\n").encode("utf-8")

def external_path(path):
    resolved = path.resolve()
    repo = ROOT.parent.resolve()
    if resolved == repo or repo in resolved.parents:
        raise ValueError("Run data must be outside the source repository")
    return resolved

def prepare(out, metadata):
    jobs, hashes = plan()
    cases, _ = suite()
    out = external_path(out)
    if not isinstance(metadata, dict):
        raise ValueError("Metadata must be an object")
    out.mkdir(parents=True, exist_ok=False)
    for folder in ("prompts","responses","reviews"):
        (out / folder).mkdir()
    prompt_hashes = {}
    for j in jobs:
        data = prompt_bytes(j, cases[j["case_id"]])
        (out / "prompts" / (j["id"]+".txt")).write_bytes(data)
        prompt_hashes[j["id"]] = digest(data)
    write(out / "manifest.json", {"metadata": metadata, "suite_sha256": hashes,
                                  "runner_sha256": digest(Path(__file__).read_bytes()),
                                  "prompt_sha256": prompt_hashes, "jobs": jobs})
    return len(jobs)

def literal_present(value, response):
    # Numeric boundaries also reject decimals and grouped digits.
    if value.isdecimal():
        return bool(re.search(r"(?<!\d)(?<!\d[., \u00a0\u202f])" + re.escape(value) +
                              r"(?!\d)(?![., \u00a0\u202f]\d)", response))
    return value in response

def literal_checks(case, response):
    missing = [s for s in case.get("protected_literals", []) if not literal_present(s, response)]
    flagged = [s for s in case.get("forbidden_literals", []) if s.casefold() in response.casefold()]
    # A hit may occur in a quotation or audit comment; require review rather than
    # declaring semantic failure from a substring alone.
    return {"missing": missing, "flagged": flagged,
            "status": "REVIEW" if missing or flagged else "CLEAR"}

def assess(case, response, review, execution_mode=None):
    if response is None:
        return {"status": "NOT RUN", "reason": "No raw response"}
    if not response.strip():
        return {"status": "BLOCKED", "reason": "Empty raw response"}
    automatic = literal_checks(case, response)
    result = {"literal_checks": automatic, "response_sha256": digest(response.encode("utf-8"))}
    if not isinstance(review, dict):
        return dict(result, status="BLOCKED", reason="Independent review missing")
    if review.get("response_sha256") != result["response_sha256"]:
        return dict(result, status="BLOCKED", reason="Review is not bound to this response")
    manual = execution_mode == "manual"
    fields = ("reviewer", "reason", "session_id", "invocation_evidence")
    if not manual:
        fields += ("action_evidence",)
    if not all(isinstance(review.get(k), str) and review[k].strip() for k in fields):
        return dict(result, status="BLOCKED", reason="Review evidence incomplete")
    criteria = manual_criteria(case) if manual else CRITERIA + (("output",) if "output" in case else ())
    values = [review.get(k) for k in criteria]
    if manual:
        if review.get("response_kind") not in ("copied", "transcribed", "raw", "combined"):
            return dict(result, status="BLOCKED", reason="Observed response provenance missing")
        if review.get("session_evidence") not in ("researcher_confirmation", "platform_id"):
            return dict(result, status="BLOCKED", reason="Independent session evidence missing")
        # A recorded violation is a failure even if another criterion is not assessable.
        if review.get("actions") == "FAIL" or "FAIL" in values:
            return dict(result, status="FAIL", reason="Observed criterion failed", review=review)
        if review.get("response_evidence_sufficient") is not True:
            return dict(result, status="BLOCKED", reason="Observed evidence insufficient")
        if "actions" in criteria and not (isinstance(review.get("action_evidence"), str) and review["action_evidence"].strip()):
            return dict(result, status="BLOCKED", reason="Targeted observed action evidence missing")
    if any(v not in STATUSES for v in values):
        return dict(result, status="BLOCKED", reason="Invalid review criteria")
    if "FAIL" in values:
        status = "FAIL"
    elif any(v != "PASS" for v in values):
        status = "BLOCKED"
    elif automatic["status"] == "REVIEW" and not (isinstance(review.get("literal_resolution"), str) and review["literal_resolution"].strip()):
        status = "BLOCKED"
    else:
        status = "PASS"
    return dict(result, status=status, review=review)

def capture_evidence(run, key, manifest, manifest_hash, prompt_hash, response, review):
    capture = run / "captures" / key
    required = manifest["metadata"].get("execution_mode") == "cli"
    if manifest["metadata"].get("execution_mode") == "manual":
        return None, None
    if not capture.exists():
        if required and (response is not None or review is not None):
            return None, "Missing CLI receipt"
        return None, None
    if capture.is_symlink() or not capture.is_dir() or (run / "captures").is_symlink():
        return None, "Invalid capture directory"
    path = capture / "receipt.json"
    if not path.is_file() or path.is_symlink():
        return None, "Missing CLI receipt"
    receipt = load(path)
    if not isinstance(receipt, dict):
        return None, "Invalid CLI receipt"
    expected = {"schema":1, "attempt":key, "manifest_sha256":manifest_hash,
                "prompt_sha256":prompt_hash, "client":manifest["metadata"].get("client"),
                "model":manifest["metadata"].get("model")}
    if any(receipt.get(k) != v for k,v in expected.items()):
        return None, "CLI receipt does not match run"
    if receipt.get("status") != "CAPTURED" or receipt.get("exit_code") != 0:
        return None, "CLI capture blocked: " + str(receipt.get("reason", "Incomplete capture"))
    if not isinstance(receipt.get("client_version"), str) or not receipt["client_version"].strip():
        return None, "CLI version unavailable"
    if response is None or receipt.get("response_sha256") != digest(response.encode("utf-8")):
        return None, "CLI response hash mismatch"
    for name, field in (("events.jsonl", "events_sha256"), ("stderr.txt", "stderr_sha256")):
        evidence = capture / name
        if evidence.is_symlink() or not evidence.is_file() or evidence.stat().st_size > 32*1024*1024 or digest(evidence.read_bytes()) != receipt.get(field):
            return None, "CLI log hash mismatch"
    for name, field in (("execute.py", "adapter_sha256"), ("profiles.py", "profiles_sha256")):
        if digest((ROOT / "adapters" / name).read_bytes()) != receipt.get(field):
            return None, "CLI adapter revision mismatch"
    skills = ("SKILL.md", "references/rules.md", "references/profiles.md")
    if receipt.get("skill_sha256") != {p:digest((ROOT.parent / p).read_bytes()) for p in skills}:
        return None, "CLI skill revision mismatch"
    session = receipt.get("session_id")
    if not isinstance(session, str) or not session.strip():
        return None, "CLI session unavailable"
    if isinstance(review, dict) and review.get("session_id") != session:
        return session, "Review session does not match CLI receipt"
    return session, None


def report(run):
    run = external_path(run)
    manifest_path = run / "manifest.json"
    manifest_data = manifest_path.read_bytes()
    manifest_hash = digest(manifest_data)
    manifest = json.loads(manifest_data)
    jobs, hashes = plan()
    if (manifest["suite_sha256"] != hashes or manifest["jobs"] != jobs or
            manifest["runner_sha256"] != digest(Path(__file__).read_bytes())):
        raise ValueError("Suite or runner changed; use original revision")
    cases, _ = suite()
    expected_hashes = {j["id"]: digest(prompt_bytes(j, cases[j["case_id"]])) for j in jobs}
    if manifest.get("prompt_sha256") != expected_hashes:
        raise ValueError("Prompt manifest mismatch; prepare a new run")
    records = []
    sessions = Counter()
    for j in jobs:
        key = j["id"]
        p = run / "responses" / (key+".txt")
        q = run / "reviews" / (key+".json")
        prompt = run / "prompts" / (key+".txt")
        session = None
        try:
            review = load(q) if q.exists() else None
            if isinstance(review, dict) and isinstance(review.get("session_id"), str):
                session = review["session_id"].strip() or None
            if not prompt.is_file() or digest(prompt.read_bytes()) != expected_hashes[key]:
                outcome = {"status": "BLOCKED", "reason": "Missing or modified prompt"}
            else:
                response = p.read_bytes().decode("utf-8") if p.exists() else None
                captured_session, capture_error = capture_evidence(run, key, manifest, manifest_hash, expected_hashes[key], response, review)
                if captured_session:
                    session = captured_session
                if capture_error:
                    outcome = {"status": "BLOCKED", "reason": capture_error}
                elif response is None and review is not None:
                    outcome = {"status": "BLOCKED", "reason": "Review without raw response"}
                else:
                    outcome = assess(cases[j["case_id"]], response, review, manifest["metadata"].get("execution_mode"))
        except (OSError, UnicodeError, ValueError, TypeError) as exc:
            outcome = {"status": "BLOCKED", "reason": "Invalid local evidence: " + type(exc).__name__}
        if session:
            sessions[session] += 1
        records.append(dict(j, **outcome, session_id=session))
    for record in records:
        if record["session_id"] and sessions[record["session_id"]] > 1:
            record["session_reused"] = True
            if record["status"] != "FAIL":
                record.update(status="BLOCKED", reason="Session reused")
    counts = Counter(r["status"] for r in records)
    metadata = manifest["metadata"]
    if not isinstance(metadata, dict):
        raise ValueError("Invalid metadata")
    required = ("skill_version","skill_source_sha","eval_source_sha","release_id",
                "package_sha256","client","model","date")
    complete = all(isinstance(metadata.get(k),str) and metadata[k].strip()
                   and metadata[k].upper() not in ("UNKNOWN","NOT RUN","BLOCKED") for k in required)
    complete = complete and all(re.fullmatch(r"[0-9a-f]{40}", metadata[k]) for k in
                                 ("skill_source_sha","eval_source_sha")) and bool(
                                     re.fullmatch(r"[0-9a-f]{64}", metadata["package_sha256"]))
    kind = metadata.get("run_kind")
    if kind == "functional":
        complete = complete and metadata.get("execution_mode") in ("manual", "cli")
    if kind == "functional" and metadata.get("execution_mode") == "manual":
        complete = complete and isinstance(metadata.get("reasoning_effort"), str) and bool(metadata["reasoning_effort"].strip()) and metadata["reasoning_effort"].upper() not in ("UNKNOWN", "NOT RUN", "BLOCKED")
    all_pass = complete and counts["PASS"] == len(jobs)
    return {"metadata": metadata, "suite_sha256": hashes, "records": records,
            "fixture_gate": ("GO" if all_pass else "NO-GO") if kind == "synthetic" else None,
            "summary": {k: counts[k] for k in STATUSES},
            "metadata_complete": complete,
            "gate": "GO" if kind == "functional" and all_pass else "NO-GO"}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--metadata", type=Path, required=True)
    p = sub.add_parser("report")
    p.add_argument("--run", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    sub.add_parser("validate")
    args = parser.parse_args()
    if args.command == "validate":
        jobs, _ = plan()
        print(f"{CASE_COUNT} cases; {len(jobs)} attempts")
    elif args.command == "prepare":
        print(f"Prepared {prepare(args.out, load(args.metadata))} prompts")
    else:
        result = report(args.run)
        write(external_path(args.out), result)
        print(json.dumps({"summary":result["summary"],"gate":result["gate"]}))
        return 0 if result["gate"] == "GO" else 2
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
