"""Build the OpenAI plugin from the canonical Humanizer sources."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
NAME = "msp-humanizer"
MANIFESTS = ("plugin.json", ".codex-plugin/plugin.json")
SKILL_FILES = ("SKILL.md", "references/rules.md", "references/profiles.md")

def build(output):
    files = {path: (ROOT / path).read_bytes() for path in MANIFESTS}
    license_path = ROOT / "LICENSE"
    if license_path.is_symlink():
        raise ValueError("Symlink in source: LICENSE")
    files["LICENSE"] = license_path.read_bytes()
    manifests = [json.loads(files[path]) for path in MANIFESTS]
    for key in ("name", "version", "description", "author", "repository"):
        if manifests[0][key] != manifests[1][key]:
            raise ValueError("Manifest mismatch: " + key)
    if manifests[0]["name"] != NAME:
        raise ValueError("Unexpected plugin name")
    if manifests[0]["extensions"]["com.openai"]["interface"] != manifests[1]["interface"]:
        raise ValueError("Interface mismatch")
    for rel in SKILL_FILES:
        path = ROOT / rel
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError("Symlink in source: " + rel)
        files["skills/" + NAME + "/" + rel] = path.read_bytes()
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "x") as archive:
        for path, content in sorted(files.items()):
            entry = zipfile.ZipInfo(path, (1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, content)
    with zipfile.ZipFile(output) as archive:
        if archive.testzip() is not None or set(archive.namelist()) != set(files):
            raise RuntimeError("Archive verification failed")
        if any(archive.read(path) != content for path, content in files.items()):
            raise RuntimeError("File mismatch")
    print(hashlib.sha256(output.read_bytes()).hexdigest())

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    build(parser.parse_args().output)
