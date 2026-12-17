"""Optional Linux memory-controller PMU deltas. Units remain raw events."""
import ctypes
import os
from pathlib import Path
import platform
import re
import struct
import time


def names(value):
    items = value.split(",")
    if len(items) != len(set(items)) or any(
        not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", item) for item in items
    ):
        raise ValueError("expected distinct sysfs names")
    return items


def counters(selection, aliases=None, root=Path("/sys/bus/event_source/devices")):
    requested = names(selection)
    events = names("flux_rd,flux_wr" if aliases is None else aliases)
    if len(events) != 2:
        raise ValueError("provide one read and one write event alias")
    pmus = [root / name for name in requested]
    if len(pmus) == 1 and not pmus[0].is_dir():
        pmus = sorted(root.glob(selection + "_ddrc[0-9]*"))
    if not pmus or not all(p.is_dir() for p in pmus):
        raise ValueError("missing memory controller PMU")
    for pmu in pmus:
        cpu = int(re.split("[-,]", (pmu / "cpumask").read_text())[0])
        typ = int((pmu / "type").read_text())
        if cpu < 0 or typ < 0:
            raise ValueError("invalid PMU binding")
        for event in events:
            key, val = (pmu / "events" / event).read_text().strip().split("=")
            width = 64
            if key == "event":
                layout = (pmu / "format" / key).read_text().strip()
                match = re.fullmatch(r"config:0(?:-(\d+))?", layout)
                if not match:
                    raise ValueError("only contiguous, low-bit event selectors are supported")
                width = int(match[1] or 0) + 1
            elif key != "config":
                raise ValueError("unsupported PMU event encoding")
            value = int(val, 0)
            if not 1 <= width <= 64 or not 0 <= value < (1 << width):
                raise ValueError("selector does not fit the advertised PMU format")
            yield pmu.name + "." + event, cpu, typ, value


class Flux:
    def __init__(self, selection, aliases=None):
        syscall = {"aarch64": 241, "x86_64": 298}.get(platform.machine())
        if platform.system() != "Linux" or syscall is None:
            raise ValueError("requires native 64-bit Arm or x86 Linux")
        self.devices = {}
        lib = ctypes.CDLL(None, use_errno=True)
        specs = list(counters(selection, aliases))
        try:
            for name, cpu, typ, value in specs:
                attr = ctypes.create_string_buffer(120)
                struct.pack_into("IIQQQQ", attr, 0, typ, len(attr), value, 0, 0, 3)
                fd = lib.syscall(syscall, ctypes.byref(attr), -1, cpu, -1, 8)
                if fd < 0:
                    raise OSError(ctypes.get_errno(), name)
                self.devices[name] = fd
        except BaseException:
            self.close()
            raise

    def close(self):
        for fd in self.devices.values():
            os.close(fd)
        self.devices.clear()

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
