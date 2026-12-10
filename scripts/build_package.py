"""Build the portable MSP Humanizer package without installing it."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
NAME = "msp-humanizer"
FILES = ("SKILL.md", "references/rules.md", "references/profiles.md", "LICENSE")

def sha256(data):
    return hashlib.sha256(data).hexdigest()

def build(output):
    sources = {}
    for rel in FILES:
        path = ROOT / rel
        if any(p.is_symlink() for p in (path, *path.parents) if p != ROOT.parent):
            raise ValueError("Symlink in source path: " + rel)
        sources[rel] = path.read_bytes()
    text = sources["SKILL.md"].decode("utf-8").replace("\r\n", "\n")
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        raise ValueError("Missing YAML front matter")
    end = lines.index("---", 1)
    if "name: " + NAME not in lines[1:end]:
        raise ValueError("Unexpected skill name")
    if not any(line.startswith("description: ") for line in lines[1:end]):
        raise ValueError("Missing description")
    output.mkdir(parents=True, exist_ok=False)
    for rel, data in sources.items():
        dest = output / NAME / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        if dest.read_bytes() != data:
            raise RuntimeError("Readback mismatch: " + rel)
    archive = output / (NAME + ".zip")
    with zipfile.ZipFile(archive, "x") as z:
        for rel, data in sources.items():
            entry = zipfile.ZipInfo(NAME + "/" + rel, (1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o100644 << 16
            z.writestr(entry, data)
    with zipfile.ZipFile(archive) as z:
        if z.testzip() is not None or z.namelist() != [NAME + "/" + rel for rel in FILES]:
            raise RuntimeError("Invalid archive")
        for rel, data in sources.items():
            if z.read(NAME + "/" + rel) != data:
                raise RuntimeError("Archive content mismatch: " + rel)
    manifest = {"skill": NAME, "files": [
        {"path": NAME + "/" + rel, "sha256": sha256(data)}
        for rel, data in sources.items()],
        "archive": {"path": archive.name, "sha256": sha256(archive.read_bytes())}}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    build(parser.parse_args().output)
