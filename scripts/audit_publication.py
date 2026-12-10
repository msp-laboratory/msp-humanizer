"""Read-only prepublication audit. Reports identifiers and counts, never matched values."""
import hashlib
import io
import json
import os
import re
import subprocess
import urllib.request
import urllib.error
import urllib.parse
import zipfile
from pathlib import Path

PATTERNS = {
    "private_key": rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    "github_token": rb"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})",
    "openai_key": rb"sk-(?:proj-)?[A-Za-z0-9_-]{30,}",
    "aws_key": rb"(?:AKIA|ASIA)[A-Z0-9]{16}",
    "slack_token": rb"xox[baprs]-[A-Za-z0-9-]{15,}",
    "credential_assignment": rb"""(?:password|api[_-]?key|client[_-]?secret|access[_-]?token)\s*[:=]\s*["'][^"'\r\n]{8,}["']""",
    "email": rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
    "private_url": rb"https?://(?:[^/\s]+@|(?:localhost|127\.0\.0\.1|10\.[0-9.]+|192\.168\.[0-9.]+|172\.(?:1[6-9]|2[0-9]|3[01])\.[0-9.]+)(?::[0-9]+)?(?:/|\b))",
    "local_user_path": rb"(?:[A-Za-z]:\\+Users\\+[^\\\s\"']+|/(?:home|Users)/[A-Za-z0-9_.-]+/)",
}
REPORT = {"schema": 1, "scope": "all fetched refs and current API inventory", "objects": [], "logs": [], "artifacts": [], "errors": [], "refs": [], "discussions": []}

def git(*args):
    return subprocess.check_output(["git", *args], timeout=120)

def scan(data):
    return {name: len(re.findall(pattern, data, re.I)) for name, pattern in PATTERNS.items() if re.search(pattern, data, re.I)}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def api(path, binary=False):
    request = urllib.request.Request("https://api.github.com/repos/" + os.environ["GITHUB_REPOSITORY"] + "/" + path,
        headers={"Authorization": "Bearer " + os.environ["AUDIT_TOKEN"], "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    opener = urllib.request.build_opener(NoRedirect())
    try:
        response = opener.open(request, timeout=60)
    except urllib.error.HTTPError as exc:
        if not binary or exc.code not in (301, 302, 303, 307, 308):
            raise
        location = exc.headers.get('Location', '')
        target = urllib.parse.urlsplit(location)
        if target.scheme != 'https' or not target.hostname or target.username or target.password:
            raise ValueError('invalid archive redirect')
        # Signed download URL already authorizes access. Never forward the GitHub token.
        response = urllib.request.urlopen(urllib.request.Request(location), timeout=60)
    with response:
        data = response.read(64 * 1024 * 1024 + 1)
    if len(data) > 64 * 1024 * 1024:
        raise ValueError("response exceeds audit size limit")
    return data if binary else json.loads(data)

def pages(path, key=None):
    out = []
    for page in range(1, 101):
        sep = "&" if "?" in path else "?"
        result = api(path + sep + "per_page=100&page=" + str(page))
        items = result[key] if key else result
        out.extend(items)
        if len(items) < 100:
            if key and result.get("total_count") is not None and len(out) != result["total_count"]:
                raise ValueError("inventory changed during pagination")
            return out
    raise ValueError("pagination limit")

def entry(identity, data):
    return {"id": identity, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "hits": scan(data)}

def archive_entries(identity, data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        if sum(i.file_size for i in infos) > 64 * 1024 * 1024:
            raise ValueError("expanded ZIP exceeds audit limit")
        if archive.testzip() is not None:
            raise ValueError("ZIP CRC failure")
        return [entry(identity + ":" + str(index), archive.read(i)) | {"name_hits": scan(i.filename.encode())}
                for index, i in enumerate(infos) if not i.is_dir()]

def error(scope, identity, exc):
    REPORT["errors"].append({"scope": scope, "id": str(identity), "type": type(exc).__name__, "http_status": getattr(exc, "code", None)})

def history():
    refs = git("for-each-ref", "--format=%(objectname) %(refname)").decode().splitlines()
    REPORT["refs"] = refs
    REPORT["checkout"] = git("rev-parse", "HEAD").decode().strip()
    if git("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError("shallow checkout")
    objects = git("rev-list", "--objects", "--all", "HEAD").splitlines()
    for line in objects:
        sha, _, path = line.partition(b" ")
        ident = sha.decode()
        try:
            kind = git("cat-file", "-t", ident).decode().strip()
            if kind not in ("blob", "commit", "tag", "tree"):
                raise ValueError("unexpected object type")
            data = git("cat-file", kind, ident)
            row = entry(ident, data) | {"type": kind, "path_hits": scan(path)}
            if kind == "blob":
                row["lfs_pointer"] = data.startswith(b"version https://git-lfs.github.com/spec/v1")
                row["binary"] = b"\0" in data
            REPORT["objects"].append(row)
        except Exception as exc:
            error("object", ident, exc)

def actions():
    runs = pages("actions/runs", "workflow_runs")
    REPORT["run_inventory"] = [{"id": r["id"], "attempt": r["run_attempt"], "status": r["status"]} for r in runs]
    current = int(os.environ["GITHUB_RUN_ID"])
    for run in runs:
        rid = run["id"]
        if rid == current or run["status"] != "completed":
            REPORT.setdefault("deferred_runs", []).append(rid)
            continue
        for attempt in range(1, run["run_attempt"] + 1):
            try:
                data = api(f"actions/runs/{rid}/attempts/{attempt}/logs", True)
                REPORT["logs"].append({"run": rid, "attempt": attempt, "entries": archive_entries(str(rid), data)})
            except Exception as exc:
                error("logs", f"{rid}/{attempt}", exc)
    artifacts = pages("actions/artifacts", "artifacts")
    REPORT["artifact_inventory"] = [{"id": a["id"], "expired": a["expired"]} for a in artifacts]
    for a in artifacts:
        aid = a["id"]
        try:
            data = api(f"actions/artifacts/{aid}/zip", True)
            digest = a.get("digest")
            if digest and digest != "sha256:" + hashlib.sha256(data).hexdigest():
                raise ValueError("artifact digest mismatch")
            REPORT["artifacts"].append({"id": aid, "entries": archive_entries(str(aid), data), "digest_verified": bool(digest)})
        except Exception as exc:
            error("artifact", aid, exc)

def discussions():
    for path in ("issues?state=all", "issues/comments", "pulls/comments", "comments"):
        try:
            for item in pages(path):
                data = "\n".join(str(item.get(k) or "") for k in ("title", "body")).encode()
                REPORT["discussions"].append(entry(str(item.get("id")), data) | {"source": path, "attachments": len(re.findall(rb"github\.com/user-attachments/|user-images\.githubusercontent\.com|private-user-images\.githubusercontent\.com", data))})
        except Exception as exc:
            error("discussion", path, exc)
    try:
        for pr in pages("pulls?state=all"):
            for review in pages(f"pulls/{pr['number']}/reviews"):
                REPORT["discussions"].append(entry(str(review["id"]), (review.get("body") or "").encode()) | {"source": "review"})
    except Exception as exc:
        error("reviews", "all", exc)

if __name__ == "__main__":
    for phase in (history, actions, discussions):
        try:
            phase()
        except Exception as exc:
            error("phase", phase.__name__, exc)
    Path("prepublication-scan.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"objects": len(REPORT["objects"]), "logs": len(REPORT["logs"]), "artifacts": len(REPORT["artifacts"]), "discussions": len(REPORT["discussions"]), "errors": REPORT["errors"], "deferred_runs": REPORT.get("deferred_runs", []), "status": "REVIEW REQUIRED"}, ensure_ascii=False))

    if REPORT['errors']:
        raise SystemExit(1)
