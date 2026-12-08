"""Native Linux runner shared by the call/return and branch-history sweeps."""
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")


class NativeSweep:
    def __init__(self, out, asm, symbols, cpu, *, return_event=None, input_mode="random", m5ops=None):
        if sys.platform != "linux" or platform.machine() not in ("aarch64", "x86_64"):
            raise ValueError("requires native AArch64 or x86-64 Linux")
        if cpu not in os.sched_getaffinity(0):
            raise ValueError("CPU outside allowed affinity mask")
        if (
            not symbols
            or any(not re.fullmatch(r"[A-Za-z_]\w*", s) for s in symbols)
            or len(set(symbols)) != len(symbols)
        ):
            raise ValueError("expected distinct assembly symbols")
        self.out, self.cpu = Path(out).resolve(), cpu
        self.symbols, self.event, self.input_mode = symbols, return_event, input_mode
        self.out.mkdir(parents=True, exist_ok=True)
        source, table = self.out / "loops.S", self.out / "fe_table.h"
        self.elf = self.out / "probe"
        if self.elf.exists():
            raise ValueError("build directory already contains a probe")
        source.write_text(asm, encoding="ascii")
        decl = ["extern uint64_t %s(uint64_t,const uint8_t *);" % s for s in symbols]
        table.write_text(
            "\n".join(
                decl
                + [
                    "static uint64_t (*const fe_functions[])(uint64_t,const uint8_t*) = {",
                    ",".join(symbols),
                    "};",
                ]
            )
            + "\n"
        )
        cc = os.environ.get("CC", "cc")
        cmd = [cc, "-std=c11", "-O2", "-fno-pie", "-no-pie", "-Wl,--build-id=none", "-I", str(self.out)]
        if m5ops:
            cmd += ["-DFE_M5", "-static", str(Path(m5ops).resolve())]
        cmd += [str(HERE / "fe_measure.c"), str(source), "-o", str(self.elf)]
        subprocess.run(cmd, check=True)
        lines = subprocess.check_output(["nm", "-n", str(self.elf)], text=True).splitlines()
        selected = set(symbols)
        self.addresses = {
            w[2]: int(w[0], 16) for line in lines if len(w := line.split()) == 3 and w[2] in selected
        }
        if self.addresses.keys() != selected:
            raise ValueError("missing kernel symbol in linked ELF")
        subprocess.run(
            ["objcopy", "-O", "binary", "-j", ".text", str(self.elf), str(self.out / "text.bin")], check=True
        )
        self.manifest = dict(
            cpu=cpu,
            isa=platform.machine(),
            host=platform.node(),
            addresses=self.addresses,
            compiler=subprocess.check_output([cc, "--version"], text=True).splitlines()[0],
            command=cmd,
            return_event=return_event,
            elf_sha256=digest(self.elf),
            sources={
                f.name: digest(f) for f in [source, table, HERE / "fe_measure.c", HERE / "fe_common.py"]
            },
        )
        if m5ops:
            self.manifest["m5ops_sha256"] = digest(Path(m5ops))
        write_json(self.out / "manifest.json", self.manifest)

    def run(self, symbol, iterations, seed, input_mode=None):
        args = [
            str(self.elf),
            str(self.symbols.index(symbol)),
            str(iterations),
            str(seed),
            input_mode or self.input_mode,
            "-" if self.event is None else hex(self.event),
            "native",
        ]
        raw = subprocess.check_output(
            args, text=True, preexec_fn=lambda: os.sched_setaffinity(0, {self.cpu}), timeout=120
        )
        row = json.loads(raw)
        if row["cpu_before"] != self.cpu or row["cpu_after"] != self.cpu:
            raise ValueError("affinity mismatch")
        return row
