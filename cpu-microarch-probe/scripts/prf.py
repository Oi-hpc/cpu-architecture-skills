#!/usr/bin/env python3
"""Measure register rename capacity with two independent loads on native Linux."""
import argparse
import ctypes
import hashlib
import json
import os
import platform
import random
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from platform_info import inventory, read
from probe import csv_numbers, positive, spacing
from prf_score import score

HERE = Path(__file__).resolve().parent


def target(alternate):
    isa = platform.machine()
    if sys.platform != "linux" or isa not in ("aarch64", "x86_64"):
        raise ValueError("prf.py needs a native AArch64 or x86-64 Linux target")
    if isa == "aarch64":
        libc = ctypes.CDLL(None)
        caps = libc.getauxval(16)  # AT_HWCAP
        if caps & 3 != 3:
            raise ValueError("scalar FP and Advanced SIMD are required on AArch64")
        vl = libc.prctl(51, 0, 0, 0, 0) if caps & (1 << 22) else -1  # PR_SVE_GET_VL
        ops = {"nop": "nop", "gpr": "add x5, x3, #1", "flags": "cmp x3, x4",
               "fp": "fadd d0, d1, d2", "vec": "add v0.4s, v1.4s, v2.4s"}
        if vl > 0:
            ops.update(sve="add z0.s, z1.s, z2.s", pred="eor p0.b, p1/z, p2.b, p3.b")
        if alternate:
            ops.update(gpr="eor x5, x3, x4", flags="tst x3, x4", fp="fmul d0, d1, d2",
                       vec="eor v0.16b, v1.16b, v2.16b")
            if vl > 0:
                ops.update(sve="eor z0.d, z1.d, z2.d", pred="orr p0.b, p1/z, p2.b, p3.b")
        return isa, ops, (vl & 0xffff) if vl > 0 else None
    cpuinfo = Path("/proc/cpuinfo").read_text()
    flags = next((s.split(":", 1)[1].split() for s in cpuinfo.splitlines() if s.startswith("flags")), [])
    ops = {"nop": "nop", "gpr": "lea 1(%rcx), %rax", "flags": "cmp %r8, %rcx",
           "vec": "pshufd $27, %xmm1, %xmm0"}
    if "avx" in flags:
        ops.update(fp="vaddsd %xmm2, %xmm1, %xmm0", vec="vaddps %xmm2, %xmm1, %xmm0")
    if alternate:
        ops.update(gpr="lea (%rcx,%r8), %rax", flags="test %r8, %rcx", vec="pshufd $57, %xmm1, %xmm0")
        if "avx" in flags:
            ops.update(fp="vmulsd %xmm2, %xmm1, %xmm0", vec="vxorps %xmm2, %xmm1, %xmm0")
    return isa, ops, None


def patterns(ops):
    names = {v: (v,) for v in ops}
    for v in ops:
        if v != "nop":
            names[v + "_half"] = (v, "nop")
    for a, b in [("gpr", "vec"), ("fp", "vec"), ("vec", "sve"), ("sve", "pred")]:
        if a in ops and b in ops:
            names[a + "_" + b] = (a, b)
            if (a, b) in (("fp", "vec"), ("vec", "sve")):
                names[a + "_" + b + "_split"] = (a, b)
    return names


def assembly(isa, ops, pattern, gap, name, split=False):
    body = [ops[v] for v in pattern]
    if split:
        # d0/v0/z0 alias on Arm; the second writer gets register 4.
        body[1] = body[1].replace("v0.", "v4.").replace("z0.", "z4.").replace("%xmm0", "%xmm4")
    fill = [".rept %d" % (gap // len(body)), *body, ".endr", *body[:gap % len(body)]]
    head = [".p2align 6", ".global " + name, ".type " + name + ", %function", name + ":"]
    if isa == "aarch64":
        init = ["mov x3, #9", "mov x4, #11", "fmov d1, #1.0", "fmov d2, #2.0"]
        if any(v in pattern for v in ("sve", "pred")):
            init += ["ptrue p1.b", "ptrue p2.s", "ptrue p3.d", "dup z1.s, #1", "dup z2.s, #2"]
        loop = ["ldr x0, [x0]", *fill, "ldr x1, [x1]", *fill, "sub x2, x2, #1", "cbnz x2, 1b", "ret"]
    else:
        init = ["mov $9, %ecx", "mov $11, %r8d", "mov $0x3ff00000, %eax",
                "movd %eax, %xmm1", "pshufd $225, %xmm1, %xmm1", "movapd %xmm1, %xmm2"]
        loop = ["mov (%rdi), %rdi", *fill, "mov (%rsi), %rsi", *fill,
                "sub $1, %rdx", "jne 1b", "mov %rdi, %rax", "mov %rsi, %rdx", "ret"]
    return "\n".join([*head, *init, ".p2align 6", "1:", *loop, ".size " + name + ", .-" + name]) + "\n"


def build(out, isa, ops, names, gaps, cxx):
    cases, src, decl = [], [".text"], []
    if isa == "aarch64" and "sve" in ops:
        src += [".arch armv8-a+sve"]
    for variant, sequence in names.items():
        for gap in gaps:
            symbol = "sweep_%s_%d" % (variant, gap)
            src.append(assembly(isa, ops, sequence, gap, symbol, variant.endswith("_split")))
            decl.append('extern "C" Pair %s(Node *, Node *, std::size_t);' % symbol)
            cases.append(dict(variant=variant, gap=gap, symbol=symbol))
    src.append('.section .note.GNU-stack,"",%progbits')
    (out / "fillers.S").write_text("\n".join(src) + "\n")
    decl += ["static Pair (*const prf_functions[])(Node *,Node *,std::size_t) = {",
             *(c["symbol"] + "," for c in cases), "};"]
    (out / "prf_table.hpp").write_text("\n".join(decl) + "\n")
    (out / "gaps.inc").write_text("GAP(0)\n")
    (out / "depths.inc").write_text("DEPTH(1)\n")
    cmd = [cxx, "-std=c++17", "-O2", "-pthread", "-DPRF_SWEEP", "-I", str(out),
           str(HERE / "kernels.cpp"), str(out / "fillers.S"), "-o", str(out / "native")]
    subprocess.run(cmd, check=True)
    return cases, cmd


def siblings_busy(cpu):
    base = Path("/sys/devices/system/cpu/cpu%d" % cpu)
    siblings = list((base / "topology/thread_siblings_list").read_text().strip().split(","))
    ids = set()
    for part in siblings:
        edge = list(map(int, part.split("-")))
        ids.update(range(edge[0], edge[-1] + 1))
    info = {}
    for line in Path("/proc/stat").read_text().splitlines():
        words = line.split()
        if words and words[0] in {"cpu%d" % i for i in ids}:
            vals = [int(v) for v in words[1:9]]
            info[words[0]] = sum(vals) - sum(vals[3:5])
    return {"busy_ticks": info, "khz": read(base / "cpufreq/scaling_cur_freq")}


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=True, allow_nan=False) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True, help="new evidence directory")
    p.add_argument("--cpu", type=int)
    p.add_argument("--gaps", type=csv_numbers, default=list(range(0, 449, 16)))
    p.add_argument("--variants", help="comma-separated subset; include nop, pure and half for inference")
    p.add_argument("--alt-ops", action="store_true", help="use different operations writing the same classes")
    p.add_argument("--sizes-kib", type=csv_numbers, default=[8, 65536], help="hot,slow sizes per ring")
    p.add_argument("--steps", type=positive, default=8192, help="two-load iterations per sample")
    p.add_argument("--trials", type=positive, default=5)
    p.add_argument("--seed", type=int, default=17)
    p.add_argument("--cxx", default=os.environ.get("CXX", "g++"))
    a = p.parse_args()
    rows, meta = collect(a)
    result = score(rows, meta["sizes_kib"])
    save(a.out / "score.json", result)
    print(json.dumps(result["inference"], indent=2))


def collect(a, pattern_factory=None, extra_sources=()):
    """Build and measure one balanced two-stream sweep, preserving its raw evidence."""
    if sys.platform != "linux":
        raise ValueError("prf.py requires native Linux")
    allowed = os.sched_getaffinity(0)
    cpu = min(allowed) if a.cpu is None else a.cpu
    if cpu not in allowed:
        raise ValueError("CPU outside affinity mask")
    facts = inventory()
    os.sched_setaffinity(0, {cpu})
    isa, ops, vl = target(a.alt_ops)
    names = patterns(ops) if pattern_factory is None else pattern_factory(isa, ops)
    if a.variants:
        selected = a.variants.split(",")
        if set(selected) - names.keys():
            raise ValueError("available variants: " + ",".join(names))
        names = {k: names[k] for k in selected}
    line, source = spacing(facts, cpu, None)
    sizes = sorted(a.sizes_kib)
    if (len(sizes) != 2 or not sizes[0] or sizes[-1] > 1048576 or
            any(k * 1024 % line or k * 1024 // line < 2 for k in sizes) or
            a.steps > 1000000000 or max(a.gaps) > 4096 or 0 not in a.gaps or "nop" not in names):
        raise ValueError("use two distinct ring sizes, nop, gap 0 and gaps <= 4096")
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    cases, build_cmd = build(out, isa, ops, names, sorted(a.gaps), a.cxx)
    artifacts = [out / "native", out / "prf_table.hpp", out / "fillers.S", out / "gaps.inc", out / "depths.inc",
                 HERE / "kernels.cpp", HERE / "isa_kernels.hpp", HERE / "prf_driver.hpp", Path(__file__),
                 HERE / "prf_score.py", HERE / "probe.py", HERE / "platform_info.py",
                 HERE / "forward_kernels.hpp", HERE / "fma_kernels.hpp", *extra_sources]
    meta = dict(start_utc=datetime.now(timezone.utc).isoformat(), inventory=facts, host=platform.node(),
                cpu=cpu, sve_vl_bytes=vl, sizes_kib=sizes, steps=a.steps, trials=a.trials, seed=a.seed,
                line=line, line_source=source, cases=cases, patterns=names, opcodes=ops, build_command=build_cmd,
                compiler=subprocess.check_output([a.cxx, "--version"], text=True).splitlines()[0],
                sha256={f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in artifacts})
    save(out / "manifest.json", meta)
    seedgen = random.Random(a.seed)
    rows = []
    with (out / "samples.jsonl").open("x", buffering=1) as raw:
        for trial in range(a.trials):
            trial_seed = (a.seed + trial) & 0xffffffff
            run_sizes = sizes[:]
            seedgen.shuffle(run_sizes)
            order = list(range(len(cases)))
            seedgen.shuffle(order)
            for kib in run_sizes:
                before = siblings_busy(cpu)
                cmd = [str(out / "native"), *map(str, (cpu, a.steps, trial_seed, kib, line))]
                proc = subprocess.run(cmd, input="\n".join(map(str, order)) + "\n", capture_output=True, text=True)
                if proc.returncode:
                    raise ValueError(proc.stderr.strip() or "native sweep failed")
                after = siblings_busy(cpu)
                lines = proc.stdout.splitlines()
                if len(lines) != len(order):
                    raise ValueError("incomplete native block")
                for idx, data in zip(order, lines):
                    row = json.loads(data)
                    if row["cpu_before"] != cpu or row["cpu_after"] != cpu or row["units"] != 2 * a.steps:
                        raise ValueError("ROI affinity or work mismatch")
                    row.update(case=idx, trial=trial, kib=kib, seed=trial_seed, **cases[idx])
                    rows.append(row)
                    raw.write(json.dumps(row) + "\n")
                with (out / "blocks.jsonl").open("a") as blocks:
                    print(json.dumps(dict(trial=trial, kib=kib, before=before, after=after)), file=blocks)
    return rows, meta


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as err:
        sys.exit(str(err))
