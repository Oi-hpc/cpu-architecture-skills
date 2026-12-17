#!/usr/bin/env python3
"""Optional positive control for a compatible gem5 SE config with a known ROB size."""
import argparse
import configparser
import hashlib
import json
from pathlib import Path
import re
import subprocess

from prf import assembly, save
from rob import patterns


GUEST = """
typedef unsigned long Word;
struct Node { struct Node *next; char pad[64-sizeof(void *)]; };
typedef struct { struct Node *a, *b; } Pair;
extern Pair test_kernel(struct Node *, struct Node *, Word);
extern void m5_switch_cpu(void);
extern void m5_work_begin(Word,Word), m5_work_end(Word,Word), m5_exit(Word);
static struct Node ring_a[128] __attribute__((aligned(64)));
static struct Node ring_b[128] __attribute__((aligned(64)));
void _start(void) {
    for (Word i=0; i<128; ++i) {
        ring_a[i].next=&ring_a[(i+39)&127];
        ring_b[i].next=&ring_b[(i+67)&127];
    }
    m5_switch_cpu();
    Pair warm=test_kernel(ring_a, ring_b, 256);
    m5_work_begin(0,0);
    Pair out=test_kernel(warm.a,warm.b,257);
    m5_work_end(0,0);
    if (out.a!=&ring_a[39] || out.b!=&ring_b[67]) __builtin_trap();
    m5_exit(0);
    __builtin_unreachable();
}
"""


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as raw:
        for block in iter(lambda: raw.read(1024*1024), b""):
            h.update(block)
    return h.hexdigest()


def measure(folder, entries):
    ini = configparser.RawConfigParser(strict=False)
    ini.read(folder / "config.ini")
    if ini.getint("system.detailed", "numrobentries") != entries:
        raise ValueError("gem5 config.ini disagrees with requested ROB size")
    events = json.loads((folder / "roi-events.json").read_text())
    if [e["cause"] for e in events[:3]] != ["switchcpu", "workbegin", "workend"] or events[-1]["code"]:
        raise ValueError("guest failed or ROI markers are missing")
    text = (folder / "stats.txt").read_text()
    blocks = re.findall(r"Begin Simulation Statistics(.*?)End Simulation Statistics", text, flags=re.S)
    for block in blocks:
        stats = {f[0]:f[1] for line in block.splitlines() if len(f := line.split()) >= 2}
        if int(stats.get("finalTick", -1)) == events[2]["tick"]:
            def event(name):
                value = stats.get("system.detailed.rename." + name)
                return int(value) if value is not None else None
            return dict(cycles_per_load=int(stats["system.detailed.numCycles"])/514,
                        rob_full=event("ROBFullEvents"), iq_full=event("IQFullEvents"),
                        registers_full=event("fullRegistersEvents"))
    raise ValueError("no statistics block matches guest workend")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--gem5", type=Path, required=True)
    p.add_argument("--config", type=Path, required=True, help="gem5 SE configuration accepting --profile and a guest ELF")
    p.add_argument("--profile", type=Path, required=True, help="O3 JSON profile with cpu.numROBEntries and l1d_cycles")
    p.add_argument("--m5ops", type=Path, required=True, help="AArch64 m5ops object")
    p.add_argument("--cc", default="gcc", help="AArch64 GNU compiler")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    paths = [x.resolve(strict=True) for x in (a.gem5, a.config, a.profile, a.m5ops)]
    gem5, config, profile, m5ops = paths
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    src = out / "guest.c"
    src.write_text(GUEST)
    receipts = dict(inputs={str(f):sha(f) for f in paths}, windows=[])
    base = json.loads(profile.read_text())
    for entries in (64,192):
        base["cpu"]["numROBEntries"] = entries
        # A known, deliberately long L1 hit gives the two loads time to overlap.
        base["l1d_cycles"] = 128
        save(out / ("rob%d.json" % entries), base)
    ops = {"nop":"nop","gpr":"add x5, x3, #1"}
    seq = patterns("aarch64", ops)
    for variant in ("no_write_interleaved", "no_write_grouped"):
        for gap in (32,128):
            name = "%s_%d" % (variant,gap)
            source, elf = out / (name + ".S"), out / name
            source.write_text(".text\n" + assembly("aarch64", ops, seq[variant], gap, "test_kernel")
                              + '.section .note.GNU-stack,"",%progbits\n')
            subprocess.run([a.cc, "-static", "-nostdlib", "-no-pie", "-ffreestanding", "-fno-builtin",
                            "-fno-stack-protector", "-O2", "-Wl,-e,_start", "-o", elf, src, source, m5ops],
                           check=True)
            digest = sha(elf)
            for entries in (64,192):
                d = out / ("%s_rob%d" % (name,entries))
                d.mkdir()
                cmd = [gem5, "--listener-mode=off", "-d", d, config, "--profile",
                       out / ("rob%d.json" % entries), elf]
                with (d / "log.txt").open("w") as log:
                    subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=300)
                row = dict(variant=variant, gap=gap, entries=entries, elf_sha256=digest, **measure(d,entries))
                receipts["windows"].append(row)
                save(out / "comparison.json",receipts)
                print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
