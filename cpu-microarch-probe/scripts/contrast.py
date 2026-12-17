"""Paired Linux user PMU measurements for controlled mechanism contrasts."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import subprocess
import time

D = Path(__file__).resolve().parent


def cases(typ, seed, spec=""):
    if typ == "walk":
        # Same total line count within each plateau. Keep translation tests in FS.
        n = int(spec or 4096)
        if not 16 <= n <= 16384 or n % 16:
            raise ValueError("walk needs 16..16384 pages, multiple of 16")
        return {
            f"{kind}-{k}": [0, n, k, m, 4, seed]
            for m, kind in enumerate(("dense", "gap4", "paired", "apart"))
            for k in ((1, 2, 4, 8) if m < 2 else (2,))
        }
    if typ in ("early", "late"):
        return {
            f"{typ}-{kind}-{n}": [1, n, 0, m, 32768 // n, seed]
            for n in (256, 2048, 16384)
            for m, kind in enumerate(("alternating", "random"))
        }
    return more(typ, seed, spec)


def more(typ, seed, spec):
    if typ == "fixed":
        n = int(spec or 4096)
        if not 128 <= n <= 16384:
            raise ValueError(n)
        return {
            f"{where}-{order}-{d}": [7, n, d, b * 6 + i, 1, seed]
            for b, where in enumerate(("within", "across"))
            for i, order in ((0, "sorted"), (1, "shuffled"), (2, "last"), (5, "none"))
            for d in (1, 2, 4, 8, 16, 26)
            if order != "none" or d == 2
        }
    if typ == "mix":
        if platform.machine() != "aarch64":
            raise ValueError("mix requires AArch64")
        return {
            f"{pair}-{k}": [6, 8192, k, m, 1, seed]
            for m, pair in enumerate(("add-mul", "mul-madd", "add-fmul", "fadd-fmul", "mul-fmul"))
            for k in range(5)
        }
    if typ == "cache":
        from contrast_cache import cache_cases

        return cache_cases(seed)
    if typ == "distance":
        n = int(spec or 4096)
        if not 128 <= n <= 16384:
            raise ValueError(n)
        return {
            f"{where}-{order}-{d}": [5, n, d, b * 6 + i, 1, seed]
            for b, where in enumerate(("within", "across"))
            for i, order in enumerate(("sorted", "shuffled", "last"))
            for d in (1, 2, 4, 8, 16, 26)
        }
    if typ == "split":
        n = int(spec or 32768)
        if n < 2048 or n > 1048576 or n % 256:
            raise ValueError(n)
        return {
            f"{op}-{schedule}-{k}": [2, n, k, 2 * i + delay, 2, seed]
            for i, op in enumerate(("store", "copy", "read"))
            for k in (1, 2, 4, 8, 16, 32, 64, 128)
            for delay, schedule in enumerate(("whole", "gap"))
        }
    if typ == "probe":
        n = int(spec or 4096)
        if not 128 <= n <= 16384:
            raise ValueError(n)
        return {
            f"{where}-{line}-{order}-{delay}": [3, n, delay, b * 6 + f * 3 + i, 1, seed]
            for b, where in enumerate(("within", "across"))
            for f, line in enumerate(("pred", "far"))
            for i, order in enumerate(("sorted", "shuffled", "none"))
            for delay in (0, 64)
            if not delay or i < 2
        }
    if typ in ("write", "copy"):
        n = int(spec or 524288)
        if n < 2048 or n > 1048576 or n % 256:
            raise ValueError(n)
        return {
            f"{op}-{schedule}-{k}": [2, n, k, 2 * i + delay, 1, seed]
            for i, op in enumerate(("store", "copy", "read"))
            for k in (16, 128)
            for delay, schedule in enumerate(("whole", "gap"))
            if (n <= 65536 or k == 128) and (typ != "copy" or op == "copy")
        }
    raise ValueError(typ)


def build(path, late, fs=False, extra=False, *, m5ops=None):
    if path.exists():
        raise FileExistsError(path)
    cmd = [
        "gcc",
        "-O3",
        "-std=gnu11",
        "-fno-pie",
        "-no-pie",
        "-fno-tree-vectorize",
        "-Wall",
        "-Wextra",
        "-Werror",
        f"-DLATE={int(late)}",
    ]
    if extra:
        cmd.append("-DEXTRA")
    if fs:
        obj = m5ops or os.environ.get("M5OPS")
        if not obj:
            raise ValueError("A full-system build requires m5ops= or M5OPS pointing to the guest object")
        obj = Path(obj).resolve(strict=True)
        if not obj.is_file():
            raise ValueError("Expected an m5ops object file")
        cmd += ["-static", "-DGEM5_FS", "-I.", str(obj)]
    subprocess.run(cmd + [str(D / "contrast.c"), "-o", str(path)], check=True)
    with path.with_suffix(".asm").open("x") as f:
        subprocess.run(["objdump", "-d", "--no-show-raw-insn", str(path)], stdout=f, check=True)


def expand(cpu_list):
    values = set()
    for part in cpu_list.strip().split(","):
        ends = list(map(int, part.split("-")))
        values.update(range(ends[0], ends[-1] + 1))
    return values


def domains(cpu):
    root = Path(f"/sys/devices/system/cpu/cpu{cpu}")
    sibling = expand((root / "topology/thread_siblings_list").read_text()) - {cpu}
    paths = list((root / "cache").glob("index*"))
    llc = max(paths, key=lambda p: int((p / "level").read_text()))
    group = expand((llc / "shared_cpu_list").read_text())
    return sibling, group


def sched():
    return {
        int(a[0][3:]): int(a[7])
        for s in Path("/proc/schedstat").read_text().splitlines()
        if (a := s.split())[0].startswith("cpu")
    }


def busy(old, new, cpus):
    return sum(new[i] - old[i] for i in cpus)


def idle(cpu, group, sibling, timeout):
    start = time.monotonic()
    while True:
        t = time.monotonic_ns()
        a = sched()
        time.sleep(0.35)
        b = sched()
        dt = time.monotonic_ns() - t
        if busy(a, b, sibling | {cpu}) < 0.03 * dt and busy(a, b, group) < 0.15 * dt:
            return dict(busy_ns=busy(a, b, group), window_ns=dt)
        if time.monotonic() - start >= timeout:
            raise TimeoutError("busy core/LLC, partial samples retained")
        time.sleep(1.1)


def events(typ):
    if platform.machine() == "aarch64":
        names = (
            ["br_mis_pred_retired", "br_retired", "l1d_cache_refill", "stall_backend"]
            if typ in ("early", "late")
            else ["l1d_cache_refill", "l1d_cache_wb", "l2d_cache_refill", "l2d_cache_wb"]
            if typ in ("write", "copy", "split")
            else ["l1d_cache_refill", "l1d_tlb_refill", "dtlb_walk", "l2d_cache_refill"]
        )
        pmus = list(Path("/sys/bus/event_source/devices").glob("armv8_pmuv3*"))
        if len(pmus) == 1:
            root = pmus[0] / "events"
            return {
                n: (root / n).read_text().strip().split("=")[1]
                for n in names
                if (root / n).is_file()
            }
    return {"branches": "branches", "misses": "misses"} if typ in ("early", "late") else {}


def measure(path, job, cpu, pmu, sib, group, flux):
    cmd = ["taskset", "-c", str(cpu), str(path.resolve()), *map(str, job), *pmu.values()]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        if proc.stdout.readline().strip() != "ready":
            raise ValueError(cmd)
        # The input process is blocked after pre-fault and warmup.
        mappings = Path(f"/proc/{proc.pid}/numa_maps").read_text().splitlines()
        alloc = [s for s in mappings if "anon=" in s]
        a = sched()
        if flux:
            flux.start()
        proc.stdin.write("1\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if flux:
            flux.stop()
        b = sched()
        if proc.wait() != 0:
            raise ValueError(cmd)
    keys = [
        "start",
        "end",
        "faults",
        "cs",
        "ns",
        "work",
        "hash",
        "result",
        "enabled",
        "running",
        "cycles",
        "inst",
        *pmu,
    ]
    if job[0] in (3, 5, 7):
        keys.append("ticks")
    raw = dict(zip(keys, map(int, line.split()), strict=True))
    raw.update(sibling_ns=busy(a, b, sib), other_ns=busy(a, b, group - sib - {cpu}), mappings=alloc)
    failures = []
    if raw["start"] != cpu or raw["end"] != cpu:
        failures.append("cpu")
    if raw["enabled"] != raw["running"] or not raw["cycles"]:
        failures.append("PMU")
    if raw["cs"] or raw["faults"]:
        failures.append("preemption")
    if raw["sibling_ns"]:
        failures.append("SMT")
    if raw["other_ns"] > max(120000, raw["ns"] // 5):
        failures.append("LLC")
    if not alloc or not all("kernelpagesize_kB=4" in line for line in alloc):
        failures.append("pages")
    if flux:
        raw["ddr"] = flux.report()
    raw["invalid"] = failures
    return raw


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cpu", type=int, required=True)
    p.add_argument("--control", type=int, help="idle CPU outside the measured LLC for the driver")
    p.add_argument("--panels", default="walk,early,late")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--elf-root", type=Path, help="use checked FS binaries in PANEL/guest")
    p.add_argument("--seed", type=int, default=8186)
    p.add_argument("--trials", type=int, default=7)
    p.add_argument("--timeout", type=float, default=150)
    p.add_argument("--ddr", help="comma-separated memory controller PMU names or one DDRC domain prefix")
    p.add_argument("--ddr-events", metavar="READ,WRITE", help="two simple sysfs event aliases for --ddr")
    args = p.parse_args()
    if platform.system() != "Linux" or platform.machine() not in ("aarch64", "x86_64"):
        p.error("requires native AArch64 or x86-64 Linux")
    panels = args.panels.split(",")
    if len(panels) != len(set(panels)) or any(
        not name.replace("-", "").isalnum() for name in panels
    ):
        p.error("use distinct panel names")
    if args.ddr_events is not None and not args.ddr:
        p.error("--ddr-events requires --ddr")
    if args.ddr and any(
        name.partition("-")[0] not in ("write", "copy", "split") for name in panels
    ):
        p.error("measure shared DDR only on the stream panels")
    allowed = os.sched_getaffinity(0)
    if args.cpu not in allowed or args.seed < 1 or args.seed >= 2**32 or args.trials < 1:
        p.error("invalid CPU/seed/trials")
    if os.sysconf("SC_PAGE_SIZE") != 4096:
        p.error("requires 4 KiB base pages")
    sibling, group = domains(args.cpu)
    dirs = Path(f"/sys/devices/system/cpu/cpu{args.cpu}/cache").glob("index*")
    data = next(
        d
        for d in dirs
        if (d / "level").read_text().strip() == "1" and (d / "type").read_text().strip() == "Data"
    )
    geometry = [
        int((data / f).read_text())
        for f in ("coherency_line_size", "number_of_sets", "ways_of_associativity")
    ]
    if geometry[0] != 64:
        p.error("requires 64-byte lines")
    if "cache" in panels and geometry != [64, 256, 4]:
        p.error("cache requires 256 sets x 4 ways x 64 B")
    if args.control is not None:
        if args.control not in allowed or args.control in group:
            p.error("select a control CPU outside this LLC")
        os.sched_setaffinity(0, {args.control})
    else:
        os.sched_setaffinity(0, {args.cpu})
    out = args.out
    out.mkdir()
    todo = []
    plan = dict(
        host=dict(system=platform.system(), release=platform.release(), machine=platform.machine()),
        cpu=args.cpu,
        smt=sorted(sibling),
        llc=sorted(group),
        geometry=geometry,
        argv=os.sys.argv,
        panels={},
    )
    for name in panels:
        typ, _, spec = name.partition("-")
        if spec and typ not in ("walk", "split", "write", "copy", "probe", "fixed", "distance"):
            p.error("panel does not accept a size")
        jobs = cases(typ, args.seed, spec)
        path = (args.elf_root / name / "guest") if args.elf_root else out / name
        if args.elf_root:
            if jobs != json.loads((path.parent / "panel.json").read_text()):
                raise ValueError(name)
        else:
            build(path, typ == "late", extra=typ not in ("walk", "early", "late"))
        pmu = events(typ)
        plan["panels"][name] = dict(
            jobs=jobs, pmu=pmu, elf=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest()
        )
        todo.extend((name, k, path, v, pmu) for k, v in jobs.items())
    (out / "plan.json").write_text(json.dumps(plan, indent=2))
    flux = None
    if args.ddr:
        import atexit
        from contrast_flux import Flux

        flux = Flux(args.ddr, args.ddr_events)
        atexit.register(flux.close)
    rng = random.Random(args.seed)
    with (out / "samples.jsonl").open("x", buffering=1) as log:
        for t in range(args.trials):
            rng.shuffle(todo)
            check = idle(args.cpu, group, sibling, args.timeout)
            for name, k, path, job, pmu in todo:
                for attempt in range(4):
                    if attempt:
                        check = idle(args.cpu, group, sibling, args.timeout)
                    row = measure(path, job, args.cpu, pmu, sibling, group, flux)
                    row.update(panel=name, case=k, trial=t, attempt=attempt, preflight=check)
                    print(json.dumps(row), file=log)
                    if not row["invalid"]:
                        break
                    if "PMU" in row["invalid"]:
                        raise RuntimeError("PMU group did not run continuously")
            print(t + 1, "trials complete", flush=True)
    from contrast_score import summarize, contrasts

    summary = summarize(out)
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    (out / "contrasts.json").write_text(json.dumps(contrasts(summary), indent=2))
    if any(s["count"] < args.trials for s in summary.values()):
        raise SystemExit("incomplete pairs, inspect samples")


if __name__ == "__main__":
    main()
