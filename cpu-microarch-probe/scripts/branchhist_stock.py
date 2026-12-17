"""Run the upstream branchhist timed sweep unchanged. Log scheduler activity out of process."""
import argparse
import json
import os
import subprocess
import time
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--cpu", type=int, required=True)
p.add_argument("--control", type=int, required=True)
p.add_argument("--trials", type=int, default=3)
p.add_argument("--name", default="stock")
args = p.parse_args()
cpu = args.cpu


from strategy import topology

topo = topology(cpu)
peers = set(topo["siblings"])
llc = peers | set(topo["shared"]) | {cpu}
if (
    args.trials < 1
    or args.control in llc
    or not {args.control, cpu} <= os.sched_getaffinity(0)
):
    raise ValueError("choose an allowed controller on a different cache domain")
os.sched_setaffinity(0, {args.control})


def snap():
    # schedstat counts actual run time in ns, including activity too short to register in /proc/stat.
    with open("/proc/schedstat") as f:
        return {
            int(r[0][3:]): int(r[7])
            for r in map(str.split, f)
            if r[0].startswith("cpu") and int(r[0][3:]) in llc
        }


for trial in range(args.trials):
    fn = f"{args.name}{trial}"
    with open(fn + ".log", "x") as log, open(fn + ".jsonl", "x") as monitor:

        def emit(**kwargs):
            print(
                json.dumps(dict(time_ns=time.time_ns(), sched=snap(), **kwargs)),
                file=monitor,
                flush=True,
            )

        for attempt in range(60):
            a = snap()
            time.sleep(1)
            b = snap()
            if (
                a
                and all(b[i] - a[i] < 5_000_000 for i in peers | {cpu})
                and sum(b[i] - a[i] for i in llc) < 100_000_000
            ):
                break
            emit(wait=attempt)
        else:
            raise SystemExit("no quiet core")
        cmd = ["taskset", "-c", str(cpu), "stdbuf", "-oL", "./branchhist", "branchhist"]
        emit(command=cmd, cpu=cpu, peers=sorted(peers), control=args.control)
        with subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        ) as proc:
            start = None
            for line in proc.stdout:
                log.write(line)
                log.flush()
                if line.startswith("Testing ") or line[0].isdigit():
                    sched = Path(f"/proc/{proc.pid}/schedstat")
                    try:
                        task = list(map(int, sched.read_text().split()))
                    except (OSError, ValueError):
                        task = []
                    emit(row=line.strip(), task=task)
                    if line.startswith("Testing "):
                        start = task
                    elif not start:
                        continue
                    elif task and task[1] - start[1] > 250_000_000:
                        proc.terminate()
                        raise SystemExit("contested CPU, stopped own benchmark")
        emit(status=proc.returncode)
        if proc.returncode:
            raise SystemExit(proc.returncode)
