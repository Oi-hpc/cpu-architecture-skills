"""Check the three independent skills offline, without running hardware probes."""
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
SKILLS = {
    "cpu-microarch-probe": ("uarch_report.py",),
    "sample-with-simpoint": ("simpoint_tools.py",),
    "sample-with-livesim": ("livesim_tools.py",),
}


def validate(directory):
    entry = directory / "SKILL.md"
    header = entry.read_text(encoding="utf-8").split("---", 2)
    if len(header) != 3 or f"name: {directory.name}" not in header[1].splitlines():
        raise ValueError(f"Wrong skill name in {entry}")
    for doc in [entry, *sorted((directory / "references").glob("*.md"))]:
        for link in re.findall(r"\]\(([^()\s]+)\)", doc.read_text(encoding="utf-8")):
            relative = link.split("#", 1)[0]
            if not relative or "://" in relative or relative.startswith("mailto:"):
                continue
            path = (doc.parent / relative).resolve()
            if not path.is_relative_to(directory) or not path.exists():
                raise ValueError(f"Missing or external file in {doc.name}: {link}")
    if not any((directory / "tests").glob("test_*.py")):
        raise ValueError(f"No tests in {directory}")


def main():
    for name, commands in SKILLS.items():
        print(f"\n{name}", flush=True)
        directory = ROOT / name
        validate(directory)
        for command in commands:
            subprocess.run(
                [sys.executable, "-B", "scripts/" + command, "--help"],
                cwd=directory, check=True, stdout=subprocess.DEVNULL,
            )
        # The sampling skills each have a test_sampling module. Isolate their imports.
        subprocess.run(
            [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"],
            cwd=directory, check=True,
        )


if __name__ == "__main__":
    main()
