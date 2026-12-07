"""Opt-in CLI capture. Technical evidence only; never assigns a functional PASS."""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import runner
from profiles import CLIENTS, SKILL_ROOTS, command, events, opencode_config

SKILL_FILES = ("SKILL.md", "references/rules.md", "references/profiles.md")
MAX_LOG = 32 * 1024 * 1024
MAX_RESPONSE = 2 * 1024 * 1024


def save(path, data):
    with path.open("xb") as f:
        f.write(data)


def bounded_read(path, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("Invalid or oversized evidence file")
    return path.read_bytes()


def stage(work, client, source):
    dest = work / SKILL_ROOTS[client] / "skills" / "msp-humanizer"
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


def launch(argv, work, prompt, capture, timeout):
    with (capture / "events.jsonl").open("xb") as stdout, (capture / "stderr.txt").open("xb") as stderr:
        with subprocess.Popen(argv, cwd=work, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                              shell=False, start_new_session=os.name == "posix") as process:
            try:
                process.communicate(prompt, timeout=timeout)
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
                process.communicate()
                raise
            return process.returncode


def execute(run, key, client, model, source, timeout, isolation_confirmed=False):
    if isolation_confirmed is not True or client not in CLIENTS or not 1 <= timeout <= 600:
        raise ValueError("Isolated environment, supported client and timeout 1..600 required")
    run = runner.external_path(run)
    for name in ("prompts", "responses", "reviews", "captures"):
        folder = run / name
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            raise ValueError("Invalid run directory: " + name)
    manifest_path = run / "manifest.json"
    manifest_data = bounded_read(manifest_path, MAX_LOG)
    manifest = json.loads(manifest_data)
    jobs, hashes = runner.plan()
    if manifest["jobs"] != jobs or manifest["suite_sha256"] != hashes or manifest["runner_sha256"] != runner.digest(Path(runner.__file__).read_bytes()):
        raise ValueError("Run revision mismatch")
    job = next((j for j in jobs if j["id"] == key), None)
    if job is None:
        raise ValueError("Unknown attempt")
    metadata = manifest["metadata"]
    if metadata.get("run_kind") != "functional" or metadata.get("execution_mode") != "cli" or metadata.get("client") != client or metadata.get("model") != model:
        raise ValueError("Functional CLI metadata must match client and model")
    cases, _ = runner.suite()
    prompt = bounded_read(run / "prompts" / (key+".txt"), MAX_RESPONSE)
    if prompt != runner.prompt_bytes(job, cases[job["case_id"]]) or runner.digest(prompt) != manifest["prompt_sha256"][key]:
        raise ValueError("Prompt changed")
    response = run / "responses" / (key+".txt")
    review = run / "reviews" / (key+".json")
    if response.exists() or response.is_symlink() or review.exists() or review.is_symlink():
        raise FileExistsError("Attempt already has evidence")
    capture = run / "captures" / key
    capture.mkdir(parents=True, exist_ok=False, mode=0o700)
    work = capture / "workspace"
    work.mkdir(mode=0o700)
    receipt = {"schema":1, "attempt":key, "client":client, "model":model, "status":"BLOCKED",
               "manifest_sha256":runner.digest(manifest_data), "prompt_sha256":runner.digest(prompt),
               "started":datetime.now(timezone.utc).isoformat(),
               "adapter_sha256":runner.digest(Path(__file__).read_bytes()),
               "profiles_sha256":runner.digest(Path(__file__).with_name("profiles.py").read_bytes()),
               "invocation":"UNVERIFIED", "actions":"UNVERIFIED"}
    try:
        executable = shutil.which(CLIENTS[client])
        if not executable:
            raise RuntimeError("Client not installed")
        if os.name == "nt" and Path(executable).suffix.lower() in (".cmd", ".bat"):
            raise RuntimeError("Use a native executable or an isolated WSL environment")
        receipt["skill_sha256"] = stage(work, client, source)
        version = subprocess.run([executable,"--version"], cwd=work, capture_output=True, timeout=15, check=True, shell=False)
        receipt["client_version"] = version.stdout.decode("utf-8").strip()
        if not receipt["client_version"]:
            raise ValueError("Client version unavailable")
        if client == "opencode":
            runner.write(work / "opencode.json", opencode_config(receipt["client_version"]))
        last = capture / "last-message.txt"
        text = prompt.decode("utf-8")
        argv = command(client, executable, model, last, text, receipt["client_version"])
        receipt["argv"] = ["<prompt>" if arg == text else arg for arg in argv]
        stdin = prompt if client in ("codex", "claude-code", "gemini-cli") else b""
        receipt["exit_code"] = launch(argv, work, stdin, capture, timeout)
        if receipt["exit_code"]:
            raise RuntimeError("Client failed")
        raw = bounded_read(capture / "events.jsonl", MAX_LOG)
        stderr = bounded_read(capture / "stderr.txt", MAX_LOG)
        session, answer = events(raw, client)
        data = bounded_read(last, MAX_RESPONSE) if client == "codex" else answer.encode("utf-8")
        if len(data) > MAX_RESPONSE or not data.decode("utf-8").strip():
            raise ValueError("Empty or oversized response")
        for rel, expected in receipt["skill_sha256"].items():
            staged = work / SKILL_ROOTS[client] / "skills" / "msp-humanizer" / rel
            if runner.digest(bounded_read(staged, MAX_RESPONSE)) != expected:
                raise ValueError("Staged skill changed")
        save(response,data)
        receipt.update(status="CAPTURED",session_id=session,response_sha256=runner.digest(data),
                       events_sha256=runner.digest(raw),stderr_sha256=runner.digest(stderr))
    except subprocess.TimeoutExpired:
        receipt["reason"]="TimeoutExpired"
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RuntimeError,subprocess.CalledProcessError) as exc:
        receipt["reason"]=str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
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
    p.add_argument("--isolated-environment",action="store_true")
    args=p.parse_args()
    if not args.allow_model_call or not args.isolated_environment or not 1 <= args.timeout <= 600:
        p.error("Model-call authorization, isolated environment and timeout 1..600 required")
    result=execute(args.run,args.attempt,args.client,args.model,args.skill,args.timeout,True)
    print(json.dumps(result,ensure_ascii=False))
    return 0 if result["status"]=="CAPTURED" else 2


if __name__=="__main__":
    raise SystemExit(main())
