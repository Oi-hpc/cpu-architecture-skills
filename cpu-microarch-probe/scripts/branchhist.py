"""Reproduce and distinguish branchhist timing, training and code placement (Linux/AArch64)."""
import argparse
import csv
import io
import json
import os
from pathlib import Path
import platform
import random
import re
from statistics import median
import subprocess
import time

SITES = [1 << i for i in range(10)]
# This is the exact upstream list, including 24567.
PERIODS = [
    2,
    4,
    8,
    12,
    16,
    24,
    32,
    48,
    64,
    96,
    128,
    192,
    256,
    512,
    600,
    768,
    1024,
    1536,
    2048,
    3072,
    4096,
    5120,
    6144,
    8192,
    10240,
    12288,
    16384,
    24567,
    32768,
    65536,
]
ASM_SHA = "b38d3d6fffea67bd3656ad0c8ce96e5f973e739673397cb5489a17bd0be3f79f"
HERE = Path(__file__).resolve().parent


def stock(text):
    """Check both redundant tables, preserving the sign of random minus all zero."""
    pairs = {}
    for n, p, k, x, y in re.findall(
        r"Testing branch count (\d+) history length (\d+)\s+(\d+), ([\d.]+), ([\d.]+)",
        text,
    ):
        key = int(n), int(p)
        if p != k or key in pairs or not (0 < float(x) < 500 and 0 < float(y) < 500):
            raise ValueError(f"invalid stock point {key}")
        pairs[key] = float(x), float(y)
    if list(pairs) != [(n, p) for n in SITES for p in PERIODS]:
        raise ValueError("incomplete or unexpected upstream grid")
    for i, tag in enumerate(("Random:", "Predictable:")):
        rows = list(csv.reader(io.StringIO(text.split(tag)[1].strip())))
        header = [int(t) for t in rows[0] if t.strip().isdigit()]
        if header[-len(PERIODS) :] != PERIODS:
            raise ValueError("wrong period header")
        for n, r in zip(SITES, rows[1:11], strict=True):
            if int(r[0]) != n or [float(t) for t in r[1:]] != [
                pairs[n, p][i] for p in PERIODS
            ]:
                raise ValueError("inconsistent output")
    return pairs


def hot_code(dis, name):
    """Exact (virtual PC, encoding) pairs through the first return."""
    body = dis.split(f"<{name}>:\n", 1)[1].split("\tret\n", 1)
    if len(body) != 2:
        raise ValueError(f"missing ret for {name}")
    words = re.findall(r"(?m)^\s*([0-9a-f]+):\s+([0-9a-f]{8})\b", body[0])
    if not words or words[-1][1] != "d65f03c0":
        raise ValueError(name)
    return [(int(addr, 16), word) for addr, word in words]


def generate(out, asm, counts, match=False):
    from strategy_asm import branch_body

    src = asm.read_text(encoding="utf8")
    # The first copy is unmodified apart from its link address. Other copies are controls.
    code = (
        [src.replace("\n.text\n", '\n.section .exact,"ax",%progbits\n'), ".text"]
        if match
        else [src]
    )
    names, sizes, flags = [], [], []
    for n in counts:
        name = f"branchhist{n}"
        body = src.split("\n" + name + ":", 1)[1].split("  ret", 1)[0]
        for layout, offset in (
            ("native", 0),
            ("base", 0),
            ("shift", 16),
            ("stride32", 0),
            ("compact", 0),
        ):
            if layout == "native":
                sym = name
            else:
                sym = f"ctl_{layout}_{n}"
                code.extend(
                    [
                        ".balign 4096",
                        f".space {offset}" if offset else "",
                        f".global {sym}",
                        sym + ":",
                    ]
                )
                if layout == "compact":
                    code += ["hint #34", "mov x2,#0", ".balign 64", sym + "_loop:"]
                    code += branch_body(True, n, 0, False)
                    code += [
                        f"add x1,x1,#{n}",
                        "subs x0,x0,#1",
                        "b.ne " + sym + "_loop",
                        "mov x0,x2",
                        "ret",
                    ]
                else:
                    b = body.replace(name, sym)
                    if layout == "stride32":
                        # Pad after the target, on both paths. First branch PC is unchanged modulo a page.
                        b = re.sub(r"(_zero\d+:)", r"\1\n  nop\n  nop\n  nop", b)
                    code.extend([b, "  ret"])
            names.append(sym)
            sizes.append(n)
            flags.append(int(layout == "compact"))
    (out / "loops.s").write_text("\n".join(code) + "\n")
    (out / "loops.h").write_text(
        "".join(f"extern uint64_t {s}(uint64_t,void*,uint32_t);\n" for s in names)
        + "static const loop loops[]={"
        + ",".join(names)
        + "};\n"
        + "static const unsigned sites[]={"
        + ",".join(map(str, sizes))
        + "};\n"
        + "static const unsigned compact[]={"
        + ",".join(map(str, flags))
        + "};\n"
    )
    return names


def plan(counts, totals, warmups):
    cells = []
    for n in counts:
        for total in totals:
            if total % n or (total // n) % 2:
                raise ValueError("choose even periods at each branch count")
            p = total // n
            # Keep exactly the same measured work for paired comparisons.
            laps = max(4, (262144 + total - 1) // total)
            for warm in sorted(set(warmups) | {2 * laps}):
                todo = [("native", "random"), ("native", "zero")]
                if warm in (2 * laps, max(warmups)):
                    todo += [("native", "balanced"), ("native", "blocks")]
                if warm == 2 * laps:
                    todo += [("compact", "balanced"), ("compact", "blocks")]
                if warm == max(warmups):
                    todo += [
                        (layout, "random") for layout in ("base", "shift", "stride32")
                    ]
                for layout, mode in todo:
                    cells.append(
                        dict(
                            sites=n,
                            period=p,
                            warm=warm,
                            laps=laps,
                            layout=layout,
                            mode=mode,
                        )
                    )
    return cells


def order_plan(cells, training):
    return [
        dict(c, mode=mode)
        for c in cells
        if c["layout"] == "native" and c["mode"] == "random" and c["warm"] in training
        for mode in ("random", "reverse")
    ]


def reject(r, c, cpu):
    from strategy import flags

    # The worker fails immediately if any counter is unavailable. Bound activity over
    # the entire training + timing envelope against the shorter measured interval.
    why = flags(dict(r, errno=[], sibling_ns=0), cpu, True)
    if r["sibling_ns"] is None or r["shared_ns"] is None:
        raise ValueError("scheduler data unavailable")
    if "final_sibling_ns" in r:
        if r["final_sibling_ns"] or r["sibling_ns"] > r["envelope_ns"] * 0.005:
            why.append("sibling_busy")
    elif r["sibling_ns"] > r["ns"] * 0.005:
        why.append("sibling_busy")
    if r["shared_ns"] > max(100000, r["envelope_ns"] * 0.02):
        why.append("shared_busy")
    rounds = c["period"] * c["laps"]
    work = rounds * c["sites"]
    compact = c["layout"] == "compact"
    per = 2 if compact else 4 + 3 * (c["layout"] == "stride32")
    expected = per * work + r["check"] + rounds * (3 if compact else 6)
    if not 0 <= r["events"]["br_retired"] - work - rounds <= 128:
        why.append("branch_count")
    if not 0 <= r["events"]["inst"] - expected <= 1024:
        why.append("instructions")
    return why


def collect(a):
    from strategy import changes, dump, events, sha, snapshot, topology

    topo = topology(a.cpu)
    if platform.machine() != "aarch64" or sha(a.asm) != ASM_SHA:
        raise ValueError("use AArch64 and the pinned AsmGen export")
    if a.control in [a.cpu] + topo["shared"] + topo["siblings"]:
        raise ValueError("use a controller on a different LLC")
    if not {a.cpu, a.control}.issubset(os.sched_getaffinity(0)):
        raise ValueError("both CPUs must be allowed")
    os.sched_setaffinity(0, {a.control})
    out = a.out.resolve()
    out.mkdir()
    counts, totals, training = (
        sorted(set(map(int, opt.split(",")))) for opt in (a.sites, a.totals, a.train)
    )
    if (
        not set(counts) <= set(SITES)
        or not 2 <= min(totals) <= max(totals) <= 131072
        or not 0 <= min(training) <= max(training) <= 2048
        or a.trials < 1
    ):
        raise ValueError("unsupported grid")
    cells = plan(counts, totals, training)
    if a.order_only:
        if 1 in counts:
            raise ValueError("order comparison requires at least two branches")
        cells = order_plan(cells, training)
    if a.native_only:
        cells = [c for c in cells if c["layout"] == "native"]
    syms = generate(out, a.asm, counts, bool(a.stock_elf))
    cc = [
        os.environ.get("CC", "gcc"),
        "-Wall",
        "-O2",
        "-no-pie",
        "-Wl,-z,noexecstack",
        "-I.",
        str(HERE / "branchhist_worker.c"),
        "loops.s",
        "-o",
        "worker",
    ]
    if a.stock_elf:
        orig = subprocess.check_output(["objdump", "-d", a.stock_elf], text=True)
        start = hot_code(orig, "branchhist1")[0][0]
        if start < 0x200000:
            raise ValueError("compile the stock ELF with -no-pie at its default base")
        cc.extend(
            ["-Wl,-Ttext-segment=0x100000", f"-Wl,--section-start=.exact={start:#x}"]
        )
    subprocess.run(cc, check=True, cwd=out)
    dis = subprocess.check_output(["objdump", "-d", "worker"], cwd=out, text=True)
    (out / "disasm.txt").write_text(dis)
    pcs = {}
    for sym in syms:
        fn = dis.split("<" + sym + ">:\n", 1)[1].split("\tret\n", 1)[0]
        ips = [
            int(k, 16)
            for k in re.findall(r"(?m)^\s*([0-9a-f]+):.*\bcbn?z\s+(?:x13|w3),", fn)
        ]
        n = int(re.search(r"\d+$", sym)[0])
        spacing = 12 if "compact" in sym else 32 if "stride32" in sym else 20
        if len(ips) != n or any(y - x != spacing for x, y in zip(ips, ips[1:])):
            raise ValueError(f"unexpected PCs {sym} {len(ips)}")
        pcs[sym] = ips
    for n in counts:
        if a.stock_elf and hot_code(orig, f"branchhist{n}") != hot_code(
            dis, f"branchhist{n}"
        ):
            raise ValueError(f"kernel PC or encoding mismatch for {n} branches")
        if (pcs[f"ctl_shift_{n}"][0] - pcs[f"ctl_base_{n}"][0]) % 4096 != 16:
            raise ValueError("wrong shift")
    all_events, source = events("aarch64", a.cpu, "direction")
    selected = {
        key: all_events[key]
        for key in ("cycles", "inst", "br_retired", "br_mis_pred_retired")
    }
    cmd = ["./worker", *(f"{t}:{code}" for t, code in selected.values())]
    files = [
        out / "worker",
        out / "loops.s",
        out / "loops.h",
        a.asm,
        HERE / "branchhist_worker.c",
        Path(__file__),
    ]
    env = os.environ.copy()
    env.pop("BRANCHHIST_PEER", None)
    if a.final_guard:
        if len(topo["siblings"]) != 1 or min(training) < 4:
            raise ValueError(
                "final guard requires one SMT sibling and at least four warmup laps"
            )
        env["BRANCHHIST_PEER"] = str(topo["siblings"][0])
    dump(
        out / "manifest.json",
        dict(
            topology=topo,
            control=a.control,
            events=selected,
            source=source,
            final_guard=a.final_guard,
            stock_sha256=sha(a.stock_elf) if a.stock_elf else None,
            native_only=a.native_only,
            order_only=a.order_only,
            stream_check=True,
            build=cc,
            cmd=cmd,
            pcs=pcs,
            sha256={f.name: sha(f) for f in files},
            cells=cells,
            seed=a.seed,
            trials=a.trials,
        ),
    )
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        cwd=out,
        env=env,
        preexec_fn=lambda: os.sched_setaffinity(0, {a.cpu}),
    )
    rng = random.Random(a.seed)
    keys = "start end ns zeros hash check switches faults enabled running cycles inst br_retired br_mis_pred_retired"
    if a.final_guard:
        keys += " final_sibling_ns"
    keys += " actual"
    try:
        with (out / "samples.jsonl").open("x") as f:
            for trial in range(a.trials):
                order = list(range(len(cells)))
                rng.shuffle(order)
                for idx in order:
                    c = cells[idx]
                    n, p, m = c["sites"], c["period"], c["layout"]
                    sym = f"branchhist{n}" if m == "native" else f"ctl_{m}_{n}"
                    seed = (a.seed + 104729 * trial + 100003 * n + p) % 2**32 or 1
                    req = [
                        syms.index(sym),
                        p,
                        seed,
                        c["warm"],
                        c["laps"],
                        ("random", "zero", "balanced", "blocks", "reverse").index(
                            c["mode"]
                        ),
                    ]
                    for attempt in range(a.retries + 1):
                        before, f1 = snapshot(topo)
                        start = time.monotonic_ns()
                        print(*req, file=proc.stdin, flush=True)
                        line = proc.stdout.readline()
                        elapsed = time.monotonic_ns() - start
                        after, f2 = snapshot(topo)
                        if not line:
                            raise RuntimeError(f"worker exited {proc.wait()} at {req}")
                        r = dict(zip(keys.split(), map(int, line.split()), strict=True))
                        r.update(
                            index=idx,
                            trial=trial,
                            attempt=attempt,
                            seed=seed,
                            khz=[f1, f2],
                            cpu=[r.pop("start"), r.pop("end")],
                            envelope_ns=elapsed,
                            events={k: r.pop(k) for k in selected},
                            sibling_ns=changes(topo["siblings"], before, after),
                            shared_ns=changes(topo["shared"], before, after),
                        )
                        r["rejected"] = reject(r, c, a.cpu)
                        print(json.dumps(r), file=f, flush=True)
                        if not r["rejected"]:
                            break
                        time.sleep(min(0.2, 0.01 * (attempt + 1)))
                    else:
                        raise RuntimeError(f"no clean window for {c}: {r['rejected']}")
                print("finished", trial + 1, len(cells), flush=True)
    finally:
        proc.stdin.close()
        proc.wait()
    if proc.returncode:
        raise RuntimeError("worker failed")


def analyze(manifest, samples):
    """Replay per-window integrity checks, then pair data by seed before taking medians."""
    from collections import Counter, defaultdict

    grid = manifest["cells"]
    cpu = manifest["topology"]["cpu"]
    trials = manifest["trials"]
    accepted = {}
    counts = Counter()
    patterns = {}
    for r in samples:
        idx, t = r["index"], r["trial"]
        if not (0 <= idx < len(grid) and 0 <= t < trials) or (idx, t) in accepted:
            raise ValueError("invalid or duplicate record")
        c = grid[idx]
        if ("final_sibling_ns" in r) != manifest.get("final_guard", False):
            raise ValueError("missing or inconsistent sibling guard")
        n, p, mode = c["sites"], c["period"], c["mode"]
        seed = (manifest["seed"] + 104729 * t + 100003 * n + p) % 2**32 or 1
        if (
            r["seed"] != seed
            or r["check"] != r["zeros"] * c["laps"]
            or not 0 <= r["zeros"] <= n * p
        ):
            raise ValueError("input or return value mismatch")
        if (mode == "zero" and r["zeros"] != n * p) or (
            mode in ("blocks", "balanced") and r["zeros"] * 2 != n * p
        ):
            raise ValueError("wrong outcome balance")
        identity = (r["hash"], r["zeros"])
        if manifest.get("stream_check") and (r["actual"] == r["hash"]) != (
            mode != "reverse"
        ):
            raise ValueError("unexpected stream order")
        if (
            patterns.setdefault(
                (n, p, t, "random" if mode == "reverse" else mode), identity
            )
            != identity
        ):
            raise ValueError("different input between matched runs")
        reasons = reject(r, c, cpu)
        if r["rejected"] != reasons:
            raise ValueError("replay rejection mismatch")
        if reasons:
            counts.update(reasons)
            continue
        accepted[idx, t] = r
    if len(accepted) != trials * len(grid):
        raise ValueError("missing accepted measurements")
    rows = []
    for idx, c in enumerate(grid):
        work = c["sites"] * c["period"] * c["laps"]
        metrics = defaultdict(list)
        for t in range(trials):
            r = accepted[idx, t]
            for key, value in dict(ns=r["ns"], **r["events"]).items():
                metrics[key].append(value / work)
        rows.append(dict(**c, values=metrics))
    return rows, dict(counts)


def summarize(folder):
    manifest = json.loads((folder / "manifest.json").read_text())
    with (folder / "samples.jsonl").open() as f:
        rows, rejected = analyze(manifest, map(json.loads, f))
    print(json.dumps(dict(rejected=rejected, rows=rows), indent=2))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    subs = ap.add_subparsers(dest="task", required=True)
    s = subs.add_parser("read")
    s.add_argument("logs", type=Path, nargs="+")
    subs.add_parser("summarize").add_argument("folder", type=Path)
    p = subs.add_parser("probe")
    p.add_argument("--cpu", type=int, required=True)
    p.add_argument("--control", type=int, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--asm", type=Path, required=True)
    p.add_argument(
        "--stock-elf",
        type=Path,
        help="match all upstream kernel PCs and instructions to a non-PIE ELF",
    )
    p.add_argument("--native-only", action="store_true", help="skip layout controls")
    p.add_argument(
        "--order-only",
        action="store_true",
        help="reverse the assignment of streams to fixed branch PCs",
    )
    p.add_argument("--sites", default="1,4,16,64,256,512")
    p.add_argument("--totals", default="8192,16384,32768")
    p.add_argument("--train", default="4,16,64,256,1024")
    p.add_argument("--trials", type=int, default=5)
    p.add_argument("--seed", type=int, default=31897)
    p.add_argument("--retries", type=int, default=12)
    p.add_argument(
        "--final-guard",
        action="store_true",
        help="sample the SMT peer around the last four warmup laps and measurement",
    )
    a = ap.parse_args()
    if a.task == "read":
        data = [stock(path.read_text()) for path in a.logs]
        print("sites,period,median_delta_ns,min_delta_ns,max_delta_ns")
        for n, p in data[0]:
            d = [r[n, p][0] - r[n, p][1] for r in data]
            print(n, p, median(d), min(d), max(d), sep=",")
    elif a.task == "summarize":
        summarize(a.folder)
    else:
        collect(a)


if __name__ == "__main__":
    main()
