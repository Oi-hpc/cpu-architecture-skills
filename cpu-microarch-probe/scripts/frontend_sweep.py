"""Separate instruction translations, direct-branch footprints and pattern recall on Linux/AArch64."""
import argparse
import json
import os
from pathlib import Path
import platform
import random
import re
from statistics import median
import subprocess

from contrast import idle
from strategy import topology, snapshot, changes, events, dump, sha

RAW = "inst_retired br_mis_pred_retired l1i_cache_refill l1i_tlb_refill itlb_walk".split()
NAMES = ["cycles", *RAW]
PANELS = (
    "itlb",
    "pages",
    "large",
    "btb",
    "layout",
    "history",
    "direction",
    "sets",
    "thp",
    "targets",
    "aliases",
    "gaps",
    "context",
    "packing",
    "alignment",
    "conflict",
)
KIND = (
    "calls512",
    "calls",
    "jump512",
    "ordered",
    "shuffled",
    "linear",
    "rotated",
    "pattern",
    "aligned",
    "permuted",
    "packed",
)
FILL = ("nop", "jump", "taken", "untaken", "next")
REL = ("random", "copy", "random2", "first", "second", "xor", "padded_random", "padded_copy")
H = 2**21


def cases(panel, axis=None, stride_pages=32):
    # Optional integer sweep near a knee found by the broader panels.
    if axis is not None and panel not in (
        "sets",
        "thp",
        "gaps",
        "alignment",
        "targets",
        "packing",
        "conflict",
    ):
        raise ValueError("use --axis with sets/thp/gaps/alignment/targets/packing/conflict")
    if axis is not None:
        limits = {
            "sets": (1, 512),
            "thp": (1, 511),
            "conflict": (1, 128),
            "gaps": (1, 512),
            "alignment": (1, 512),
            "targets": (4, 65536),
            "packing": (4, 65536),
        }
        lo, hi = limits[panel]
        if (
            not axis
            or len(set(axis)) != len(axis)
            or min(axis) < lo
            or max(axis) > hi
            or (panel == "packing" and any(i % 4 for i in axis))
        ):
            raise ValueError(
                f"invalid sweep, expected unique integers in [{lo},{hi}] and multiples of four for packing"
            )
    if panel == "conflict":
        if not 1 <= stride_pages <= 256:
            raise ValueError("choose a 1..256-page period")
        return [
            (1, n, 4096 * stride_pages, i * 4096, 0)
            for n in (axis or range(3, 17))
            for i in range(stride_pages)
        ]
    if panel == "itlb":
        return [
            (kind, n, 4096, 0, 0)
            for kind in (0, 2, 1)
            for n in (8, 16, 24, *range(32, 257, 8), *range(272, 513, 16))
        ]
    if panel == "pages":
        return [
            (1, n, 4096 * s, 0, 0)
            for s in (1, 2, 3, 4, 8, 16, 17, 32, 64, 65, 128)
            for n in (
                4,
                6,
                8,
                12,
                16,
                20,
                24,
                28,
                32,
                40,
                48,
                56,
                64,
                72,
                80,
                88,
                96,
                104,
                112,
                120,
                128,
                144,
                160,
                176,
                184,
                192,
                200,
                208,
                224,
                256,
            )
        ]
    if panel == "large":
        return [
            (1, n, H, 0, 0)
            for n in (
                4,
                8,
                16,
                24,
                32,
                48,
                64,
                80,
                96,
                112,
                128,
                144,
                160,
                176,
                184,
                188,
                192,
                196,
                200,
                208,
                224,
                240,
                256,
            )
        ]
    if panel == "btb":
        counts = (
            16,
            32,
            48,
            64,
            80,
            96,
            112,
            128,
            160,
            192,
            224,
            256,
            320,
            384,
            448,
            512,
            576,
            640,
            768,
            896,
            1024,
            1280,
            1536,
            1792,
            2048,
            2560,
            3072,
            3584,
            4096,
            5120,
            6144,
            7168,
            7680,
            8192,
            8704,
            9216,
            10240,
            11264,
            12288,
            14336,
            16384,
            20480,
            24576,
        )
        return [
            (k, n, s, off, 0)
            for s in (8, 16, 32, 64)
            for n in counts
            for k in (3, 4, 5)
            for off in (0, 64)
            if n * s <= 2**20 and (off == 0 or k != 5)
        ]
    if panel == "layout":
        return [
            (k, n, s, off, 0)
            for s in (4096, 8192, 16384, 32768, 65536, 131072, 262144)
            for n in (4, 6, 8, 10, 12, 14, 16, 18, 20, 24, 28, 32, 40, 48, 64, 96, 128)
            for k in (4, 6)
            for off in (0, 128)
        ]
    if panel == "history":
        return [
            (7, g + 1, mode, off, rel)
            for g in (
                0,
                1,
                2,
                4,
                8,
                12,
                16,
                20,
                24,
                28,
                32,
                40,
                48,
                56,
                64,
                72,
                80,
                96,
                112,
                128,
                160,
                192,
                224,
                256,
                384,
                512,
            )
            for mode in ((0,) if not g else (1, 2, 3, 4))
            for off in (0, 128)
            for rel in (0, 1)
        ]
    if panel == "direction":
        return [
            (7, g + 1, int(g > 0), off, rel)
            for g in (0, 1, 2, 4, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384, 512)
            for off in (0, 4, 128, 1024)
            for rel in range(2, 6)
        ]
    if panel == "sets":
        return [
            (1, n, 4096 * s, off, 0)
            for s in (1, 2, 4, 8, 16, 32, 33, 64)
            for n in (axis or (*range(3, 33), *range(36, 129, 4), *range(136, 257, 8)))
            for off in (0, 4096)
        ]
    if panel == "thp":
        return [(1, n, H, off, 0) for n in (axis or range(4, 129, 2)) for off in (0, 4096)]
    if panel == "targets":
        return [
            (k, n, s, off, 0)
            for s in (8, 12, 16)
            for n in (axis or range(1024, 16385, 512))
            for k in (3, 4, 5)
            for off in (0, 128)
        ]
    if panel == "aliases":
        return [
            (k, n, s, off, 0)
            for k in (8, 9)
            for off in (0, 128)
            for s in (256, 512, 1024, 2048, 4096, 8192)
            for n in (*range(4, 21), 24, 28, 32, 36, 40, 48, 56, 64, 72, 80)
        ]
    if panel == "gaps":
        return [
            (7, g + 1, mode, off, rel)
            for mode in (1, 2, 4)
            for g in (axis or range(1, 257, 4))
            for off in (0, 128)
            for rel in (0, 1)
        ]
    if panel == "context":
        return [
            (7, g + 1, 1, off, rel)
            for g in (8, 16, 32, 48, 56, 64, 72, 80, 96, 112, 120, 128, 160, 192, 256)
            for off in (0, 8, 128, 1024)
            for rel in (0, 1, 2, 3, 5, 6, 7)
        ]
    if panel == "packing":
        return [
            (10, n, 12, off, pattern)
            for n in (axis or range(1024, 16385, 512))
            for off in (0, 4, 128)
            for pattern in range(4)
        ]
    if panel == "alignment":
        return [
            (7, g + 1, mode, off, rel)
            for mode in (1, 4)
            for g in (axis or (8, 16, 32, 48, 64, 96, 128, 192, 256, 512))
            for off in range(0, 64, 4)
            for rel in (0, 1)
        ]
    raise ValueError(panel)


def work(job):
    kind, n, stride, _, opt = job
    if kind == 7:
        steps = 16384
        extra = int(2 <= opt <= 5)
        skipped = n - 1 if stride in (1, 2) else 0
        return steps, 3 + steps * (1029 + extra + 2 * (opt >= 6) - skipped) + steps * (2 + extra) // 2
    sites = 512 if kind in (0, 2) else n
    laps = (65536 + sites - 1) // sites
    if kind in (0, 1):
        return laps * sites, laps * (5 * sites + 4) + 3
    if kind in (8, 9):
        return laps * sites, laps * (sites + 1) + 1
    return laps * sites, laps * ((n * stride // 4 if kind == 5 else sites) + 3) + 1


def label(job):
    kind, n, pitch, offset, opt = job
    if kind == 7:
        return dict(mode=FILL[pitch], n=n - 1, relation=REL[opt], offset=offset)
    if kind == 10:
        return dict(mode=KIND[kind], n=n, stride=pitch, offset=offset, pattern=opt)
    return dict(mode=KIND[kind], n=n, stride=pitch, offset=offset)


def valid(v, cpu):
    return (
        v["cpu"] == cpu
        and v["faults"] == v["cs"] == v["sib"] == 0
        and 0 < v["enabled"] == v["running"] <= v["ns"]
        and v["cycles"] > 0
        and 0 <= v["inst_retired"] - v["expected"] <= 128
        and v["other"] is not None
        and 0 <= v["other"] <= max(90000, v["ns"] // 4)
        and (not all(v["freq"]) or abs(v["freq"][0] / v["freq"][1] - 1) < 0.02)
    )


def score(plan, rows):
    if (
        not plan["jobs"]
        or plan["trials"] < 3
        or len({tuple(job) for job in plan["jobs"]}) != len(plan["jobs"])
    ):
        raise ValueError("empty or repeated jobs, or too few trials")
    buckets = [{} for _ in plan["jobs"]]
    for v in rows:
        i, t = v["id"], v["trial"]
        if not (0 <= i < len(buckets) and 0 <= t < plan["trials"]):
            raise ValueError("invalid observation")
        if (v["steps"], v["expected"]) != work(plan["jobs"][i]) or v["ok"] != valid(
            v, plan["topology"]["cpu"]
        ):
            raise ValueError("work or quality mismatch")
        if v["ok"]:
            if t in buckets[i]:
                raise ValueError("duplicate observation")
            buckets[i][t] = v
    result = []
    for job, bucket in zip(plan["jobs"], buckets, strict=True):
        if len(bucket) != plan["trials"]:
            raise ValueError("incomplete cell")
        d = label(job)
        for key in NAMES:
            seq = [v[key] / v["steps"] for v in bucket.values()]
            d[key] = [median(seq), min(seq), max(seq)]
        result.append(d)
    return result


def paired(plan, rows):
    """Call score first to verify completeness. Compare identical trial, PCs and random bits."""
    samples = {}
    for v in rows:
        if not v["ok"]:
            continue
        kind, n, mode, off, relation = plan["jobs"][v["id"]]
        if kind == 7:
            samples.setdefault((n, mode, off, relation), {})[v["trial"]] = (
                v["br_mis_pred_retired"] / v["steps"]
            )
    results = []
    baseline = {1: 0, 3: 2, 4: 2, 5: 2, 7: 6}
    for (n, mode, off, relation), values in sorted(samples.items()):
        if relation not in baseline:
            continue
        key = (n, mode, off, baseline[relation])
        if key not in samples or any(
            set(seq) != set(range(plan["trials"])) for seq in (values, samples[key])
        ):
            raise ValueError("missing matched independent control")
        # Record exact PCs relative to the generated function mapping.
        second = off + (24 if relation >= 2 else 16) + 4096
        gain = [samples[key][t] - values[t] for t in sorted(values)]
        results.append(
            dict(
                **label((7, n, mode, off, relation)),
                source_pc=off + 8,
                target_pc=second,
                avoided_per_input=[median(gain), min(gain), max(gain)],
            )
        )
    return results


def replay(folder):
    """Recompute both files without executing any program from a result directory."""
    plan = json.loads((folder / "plan.json").read_bytes())
    rows = [json.loads(line) for line in (folder / "raw.jsonl").read_bytes().splitlines()]
    for filename in ("worker", "asm"):
        if sha(folder / filename) != plan["sha256"][filename]:
            raise ValueError("binary or disassembly digest mismatch")
    for name, values in (("score", score(plan, rows)), ("paired", paired(plan, rows))):
        path = folder / (name + ".json")
        if (values or path.exists()) and values != json.loads(path.read_bytes()):
            raise ValueError(name + " does not match raw rows")
    return len(plan["jobs"]), sum(v["ok"] for v in rows), len(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for key in ("cpu", "node", "control"):
        ap.add_argument("--" + key, type=int)
    ap.add_argument("--panel", choices=PANELS)
    ap.add_argument(
        "--axis", nargs="+", type=int, help="override page count, gap or site count on a refinement panel"
    )
    ap.add_argument("--huge", action="store_true", help="require full THP coverage of the generated code")
    ap.add_argument("--trials", type=int, default=5)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--stride-pages", type=int, default=32, help="page period for a conflict sweep")
    ap.add_argument(
        "--loop-pages", type=int, default=0, help="shift the call loop at link time, in 4 KiB pages"
    )
    ap.add_argument("--seed", type=int, default=3691)
    ap.add_argument("--replay", type=Path, help="check an existing run offline and exit")
    a = ap.parse_args()
    if a.replay:
        print("jobs, accepted, attempts", *replay(a.replay))
        return
    if None in (a.cpu, a.control, a.node, a.panel, a.out):
        ap.error("collection needs --panel --cpu --control --node --out")
    if not (0 <= a.seed < 2**32 - a.trials):
        ap.error("seed plus trial must fit an unsigned integer")
    cpu = a.cpu
    topo = topology(cpu)
    group = {cpu, *topo["siblings"], *topo["shared"]}
    if (
        platform.machine() != "aarch64"
        or a.trials < 3
        or topo["page_size"] != 4096
        or topo["data_lines"] != [64]
        or (a.huge and topo["thp_size"] != 2097152)
        or a.control in group
        or not {a.control, cpu} <= os.sched_getaffinity(0)
        or any("node" + str(a.node) not in topology(i)["nodes"] for i in [cpu, a.control])
    ):
        ap.error("use a native core and control outside its LLC on the same node, 4 KiB pages, 64 B lines")
    os.sched_setaffinity(0, {a.control})
    _, src = events("aarch64", cpu, "fetch")
    pmu = Path(src)
    ev = {"cycles": (0, 0)}
    for name in RAW:
        path = pmu / "events" / name
        if not path.exists():
            ap.error(f"required PMU event {name} unavailable")
        event = path.read_text().strip()
        if not re.fullmatch(r"event=(0x[0-9a-fA-F]+|[0-9]+)", event):
            ap.error("unsupported event description")
        ev[name] = (int((pmu / "type").read_text()), int(event[6:], 0))
    try:
        if not 0 <= a.loop_pages <= 256:
            raise ValueError("choose 0..256 pages of padding")
        jobs = cases(a.panel, a.axis, a.stride_pages)
    except ValueError as exc:
        ap.error(str(exc))
    size = max(2 * H, ((max(n * s + off + 32 for _, n, s, off, _ in jobs) + H - 1) // H) * H)
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    c = Path(__file__).with_suffix(".c")
    exe = out / "worker"
    subprocess.run(
        ["gcc", "-Wall", "-Wextra", "-Werror", "-O2", f"-DLOOP_PAGES={a.loop_pages}", c, "-o", exe],
        check=True,
    )
    with (out / "asm").open("x") as f:
        subprocess.run(["objdump", "-d", exe], stdout=f, check=True)
    plan = dict(
        topology=topo,
        node=a.node,
        loop_pages=a.loop_pages,
        control=a.control,
        huge=a.huge,
        pmu={k: ev[k] for k in NAMES},
        source=src,
        panel=a.panel,
        bytes=size,
        jobs=jobs,
        trials=a.trials,
        seed=a.seed,
        sha256={
            p.name: sha(p)
            for p in (
                Path(__file__),
                c,
                exe,
                out / "asm",
                c.with_name("strategy.py"),
                c.with_name("contrast.py"),
            )
        },
    )
    dump(out / "plan.json", plan)
    cmd = [
        "taskset",
        "-c",
        str(cpu),
        exe,
        str(int(a.huge)),
        str(size),
        str(ev[RAW[0]][0]),
        *[str(ev[k][1]) for k in RAW],
    ]
    rows = []
    rng = random.Random(plan["seed"])
    with (out / "raw.jsonl").open("x") as log, subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as p:
        hello = p.stdout.readline().split()
        if not hello or hello[0] != "ready":
            raise RuntimeError("check PMU or page coverage")
        (out / "base").write_text(hello[1])
        (out / "call_pc").write_text(hello[2])
        maps = Path(f"/proc/{p.pid}/numa_maps").read_text()
        if {int(k) for l in maps.splitlines() if "anon=" in l for k in re.findall(r"\bN(\d+)=", l)} != {
            a.node
        }:
            raise RuntimeError("NUMA mismatch")
        (out / "maps").write_text(maps)
        for t in range(a.trials):
            idle(cpu, {cpu, *topo["siblings"]}, set(topo["siblings"]), 30)
            for i in rng.sample(range(len(plan["jobs"])), len(plan["jobs"])):
                for attempt in range(32):
                    if attempt and attempt % 8 == 0:
                        idle(cpu, {cpu, *topo["siblings"]}, set(topo["siblings"]), 30)
                    print(*plan["jobs"][i], plan["seed"] + t, file=p.stdin, flush=True)
                    if p.stdout.readline().strip() != "warm":
                        raise RuntimeError("warmup failed")
                    x, f = snapshot(topo)
                    print(1, file=p.stdin, flush=True)
                    values = list(map(int, p.stdout.readline().split()))
                    y, g = snapshot(topo)
                    v = dict(
                        zip(
                            "cpu steps expected ns cs faults enabled running".split() + NAMES,
                            values,
                            strict=True,
                        )
                    )
                    v.update(
                        id=i,
                        trial=t,
                        attempt=attempt,
                        sib=changes(topo["siblings"], x, y),
                        other=changes(topo["shared"], x, y),
                        freq=[f, g],
                    )
                    v["ok"] = valid(v, cpu)
                    rows.append(v)
                    print(json.dumps(v), file=log, flush=True)
                    if v["ok"]:
                        break
                else:
                    raise RuntimeError(f"no clean observation: {v}")
            print(out.name, t + 1, len(plan["jobs"]), len(rows), flush=True)
        p.stdin.close()
        if p.wait():
            raise RuntimeError("worker failed")
    dump(out / "score.json", score(plan, rows))
    pairs = paired(plan, rows)
    if pairs:
        dump(out / "paired.json", pairs)


if __name__ == "__main__":
    main()
