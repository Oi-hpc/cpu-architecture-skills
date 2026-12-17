"""Optional system-wide HiSilicon DDRC deltas. Units remain raw events."""
import ctypes
import os
from pathlib import Path
import platform
import re
import struct
import time


class Flux:
    def __init__(self, prefix):
        if not re.fullmatch(r"hisi_sccl[0-9]+", prefix) or platform.machine() != "aarch64":
            raise ValueError("expected a single native HiSilicon SCCL")
        self.devices = {}
        lib = ctypes.CDLL(None, use_errno=True)
        for pmu in sorted(Path("/sys/bus/event_source/devices").glob(prefix + "_ddrc*")):
            cpu = int(re.split("[-,]", (pmu / "cpumask").read_text())[0])
            typ = int((pmu / "type").read_text())
            for event in ("flux_rd", "flux_wr"):
                key, val = (pmu / "events" / event).read_text().strip().split("=")
                if key not in ("config", "event"):
                    raise ValueError(key)
                attr = ctypes.create_string_buffer(120)
                struct.pack_into("IIQQQQ", attr, 0, typ, len(attr), int(val, 0), 0, 0, 3)
                fd = lib.syscall(241, ctypes.byref(attr), -1, cpu, -1, 8)
                if fd < 0:
                    raise OSError(ctypes.get_errno(), pmu.name)
                self.devices[pmu.name + "." + event] = fd
        if not self.devices:
            raise ValueError("missing DDRC PMU")

    def snap(self):
        t = time.monotonic_ns()
        values = {k: struct.unpack("QQQ", os.read(fd, 24)) for k, fd in self.devices.items()}
        return (time.monotonic_ns() + t) // 2, values

    def start(self):
        self.before = self.snap()
        time.sleep(0.007)
        self.a = self.snap()

    def stop(self):
        self.b = self.snap()
        time.sleep(0.007)
        self.after = self.snap()

    def report(self):
        def delta(x, y):
            vals = {k: [b - a for a, b in zip(x[1][k], y[1][k])] for k in self.devices}
            ok = all(v[1] == v[2] and v[2] > 0 and v[0] >= 0 for v in vals.values())
            return dict(ns=y[0] - x[0], full=ok, events={k: v[0] for k, v in vals.items()})

        return [delta(self.before, self.a), delta(self.a, self.b), delta(self.b, self.after)]
