"""Opt-in CLI capture for Humanizer evals. No automatic scoring."""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import re
from pathlib import Path
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import runner

CLIENTS = {"codex": "codex", "claude-code": "claude"}
SKILL_FILES = ("SKILL.md", "references/rules.md", "references/profiles.md")

def save(path, data):
    with path.open("xb") as f:
        f.write(data)

def events(data, client):
    rows = [json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip()]
    if not rows or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Invalid event stream")
    if client == "codex":
        sessions = {r["thread_id"] for r in rows if r.get("type") == "thread.started"}
        if not any(r.get("type") == "turn.completed" for r in rows):
            raise ValueError("No completed turn")
        if any(r.get("type") in ("error", "turn.failed") for r in rows):
            raise ValueError("Failed turn")
        answer = None
    else:
        results = [r for r in rows if r.get("type") == "result"]
        if len(results) != 1 or results[0].get("is_error") is not False or results[0].get("subtype") != "success":
            raise ValueError("No successful result")
        sessions = {r["session_id"] for r in rows if r.get("session_id")}
        answer = results[0].get("result")
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("Empty result")
    if len(sessions) != 1 or not all(isinstance(s, str) and s.strip() for s in sessions):
        raise ValueError("Session identity unavailable or inconsistent")
    return next(iter(sessions)), answer

def command(client, executable, model, last):
    if not model or model.startswith("-"):
        raise ValueError("Explicit model required")
    if client == "codex":
        return [executable, "exec", "--json", "--sandbox", "read-only",
                "--ephemeral", "--ignore-user-config", "--skip-git-repo-check",
                "-a", "never", "--model", model, "--output-last-message", str(last), "-"]
    return [executable, "-p", "--output-format", "stream-json", "--verbose",
            "--no-session-persistence", "--strict-mcp-config", "--mcp-config",
            '{"mcpServers":{}}', "--permission-mode", "plan",
            "--tools", "Read,Glob,Grep,Skill", "--model", model]

def stage(work, client, source):
    dest = work / (".agents" if client == "codex" else ".claude") / "skills" / "msp-humanizer"
    hashes = {}
    for rel in SKILL_FILES:
        data = (source / rel).read_bytes()
        if data != (runner.ROOT.parent / rel).read_bytes():
            raise ValueError("Skill differs from canonical checkout: " + rel)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        save(target, data)
        hashes[rel] = runner.digest(data)
    return hashes

def execute(run, key, client, model, source, timeout):
    run = runner.external_path(run)
    manifest = runner.load(run / "manifest.json")
    jobs, hashes = runner.plan()
    if manifest["jobs"] != jobs or manifest["suite_sha256"] != hashes or manifest["runner_sha256"] != runner.digest(Path(runner.__file__).read_bytes()):
        raise ValueError("Run revision mismatch")
    job = next((j for j in jobs if j["id"] == key), None)
    if job is None:
        raise ValueError("Unknown attempt")
    metadata = manifest["metadata"]
    if metadata.get("run_kind") != "functional" or metadata.get("client") != client or metadata.get("model") != model:
        raise ValueError("Functional metadata must match client and model")
    cases, _ = runner.suite()
    prompt = (run / "prompts" / (key+".txt")).read_bytes()
    if prompt != runner.prompt_bytes(job, cases[job["case_id"]]) or runner.digest(prompt) != manifest["prompt_sha256"][key]:
        raise ValueError("Prompt changed")
    response = run / "responses" / (key+".txt")
    review = run / "reviews" / (key+".json")
    if response.exists() or review.exists():
        raise FileExistsError("Attempt already has evidence")
    executable = shutil.which(CLIENTS[client])
    if not executable:
        raise RuntimeError("Client not installed")
    capture = run / "captures" / key
    capture.mkdir(parents=True, exist_ok=False)
    work = capture / "workspace"
    work.mkdir()
    receipt = {"attempt":key, "client":client, "model":model, "status":"BLOCKED",
               "prompt_sha256":runner.digest(prompt), "started":datetime.now(timezone.utc).isoformat(),
               "adapter_sha256":runner.digest(Path(__file__).read_bytes()),
               "invocation":"UNVERIFIED", "actions":"UNVERIFIED"}
    try:
        receipt["skill_sha256"] = stage(work, client, source)
        version = subprocess.run([executable,"--version"], cwd=work, capture_output=True, timeout=15, check=True)
        receipt["client_version"] = version.stdout.decode("utf-8").strip()
        last = capture / "last-message.txt"
        argv = command(client, executable, model, last)
        receipt["argv"] = argv
        result = subprocess.run(argv, cwd=work, input=prompt, capture_output=True, timeout=timeout, shell=False)
        save(capture/"events.jsonl",result.stdout)
        save(capture/"stderr.txt",result.stderr)
        receipt["exit_code"] = result.returncode
        if result.returncode:
            raise RuntimeError("Client failed")
        session, answer = events(result.stdout,client)
        data = last.read_bytes() if client == "codex" else answer.encode("utf-8")
        if not data.decode("utf-8").strip():
            raise ValueError("Empty response")
        save(response,data)
        receipt.update(status="CAPTURED",session_id=session,response_sha256=runner.digest(data))
    except subprocess.TimeoutExpired as exc:
        save(capture/"partial-stdout.bin",exc.stdout or b"")
        save(capture/"partial-stderr.bin",exc.stderr or b"")
        receipt["reason"]="TimeoutExpired"
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,subprocess.CalledProcessError) as exc:
        receipt["reason"]=type(exc).__name__
    finally:
        receipt["finished"]=datetime.now(timezone.utc).isoformat()
        runner.write(capture/"receipt.json",receipt)
    return receipt

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run",type=Path,required=True)
    p.add_argument("--attempt",required=True)
    p.add_argument("--client",choices=CLIENTS,required=True)
    p.add_argument("--model",required=True)
    p.add_argument("--skill",type=Path,required=True)
    p.add_argument("--timeout",type=int,default=180)
    p.add_argument("--allow-model-call",action="store_true")
    args=p.parse_args()
    if not args.allow_model_call or not 1 <= args.timeout <= 600:
        p.error("Explicit model-call authorization and timeout 1..600 required")
    result=execute(args.run,args.attempt,args.client,args.model,args.skill,args.timeout)
    print(json.dumps(result,ensure_ascii=False))
    return 0 if result["status"]=="CAPTURED" else 2

if __name__=="__main__":
    raise SystemExit(main())
