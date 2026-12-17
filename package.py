"""Export an approved source snapshot without Git metadata or experiment outputs."""
import argparse
import hashlib
import io
from pathlib import Path
import re
import stat
import subprocess
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from check import ROOT, SKILLS

# Digest of the reviewed synthetic inputs, templates and icons, including their paths.
ASSETS = "522cdfcb4f2c7d8f91d65a66bf37a1665fec41c24ff585cbce2f565b2f443b8f"
TOP = {".gitattributes", ".gitignore", "CHANGELOG.md", "LICENSE", "README.md", "check.py", "package.py"}
SOURCE = re.compile(
    r"SKILL\.md|agents/openai\.yaml|references/[\w-]+\.md|tests/test_\w+\.py|"
    r"scripts/\w+\.(?:py|c|cpp|h|hpp)|scripts/export_branchhist\.ps1|"
    r"scripts/report_assets/(?:report\.(?:js|css)|export\.cjs)"
)


def review(files):
    assets = hashlib.sha256()
    for path, data in sorted(files.items()):
        if path in TOP:
            continue
        skill, _, name = path.partition("/")
        if skill not in SKILLS or not name:
            raise ValueError(f"Unexpected path: {path}")
        if name.startswith("assets/"):
            assets.update(path.encode() + b"\0" + hashlib.sha256(data).digest())
        elif not SOURCE.fullmatch(name):
            raise ValueError(f"Unexpected file: {path}")
    if assets.hexdigest() != ASSETS:
        raise ValueError("Review any asset changes before updating the asset digest")
    if not (TOP | {f"{name}/SKILL.md" for name in SKILLS}) <= files.keys():
        raise ValueError("Missing package entry")


def snapshot():
    def git(*cmd):
        return subprocess.check_output(["git", *cmd], cwd=ROOT)

    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Commit tracked changes before packaging")
    files = {}
    with ZipFile(io.BytesIO(git("archive", "--format=zip", "HEAD"))) as src:
        for item in src.infolist():
            if item.is_dir():
                continue
            if stat.S_ISLNK(item.external_attr >> 16):
                raise ValueError("Symlinks are not distributed")
            files[item.filename] = src.read(item)
    review(files)
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    files = snapshot()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Re-create entries to exclude timestamps, commit IDs, author information and archive comments.
    with ZipFile(args.output, "x") as dest:
        for name, data in sorted(files.items()):
            item = ZipInfo("cpu-architecture-skills/" + name)
            item.create_system = 3
            item.external_attr = (stat.S_IFREG | 0o644) << 16
            dest.writestr(item, data, compress_type=ZIP_DEFLATED)
    print(f"{len(files)} files, SHA-256 {hashlib.sha256(args.output.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()
