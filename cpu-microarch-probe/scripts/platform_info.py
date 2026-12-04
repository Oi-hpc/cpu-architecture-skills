"""Discover topology using the target OS. A hardware sharing mask can exceed a job's CPU set."""

import ctypes
import os
import platform
import shutil
import struct
import subprocess
from pathlib import Path


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return None


def linux_info():
    root = Path("/sys/devices/system/cpu")
    allowed = sorted(os.sched_getaffinity(0))
    cores, caches = {}, {}
    for n in allowed:
        cpu = root / ("cpu%d" % n)
        siblings = read(cpu / "topology/thread_siblings_list")
        core_id = (read(cpu / "topology/physical_package_id"), read(cpu / "topology/core_id"), siblings)
        node = next(cpu.glob("node[0-9]*"), None)
        cores.setdefault(core_id, {
            "package": core_id[0], "core": core_id[1], "siblings": siblings,
            "node": node.name if node else None, "capacity": read(cpu / "cpu_capacity"),
            "core_type": read(cpu / "topology/core_type"), "representative": n,
            "midr": read(cpu / "regs/identification/midr_el1"),
        })
        for index in cpu.glob("cache/index*"):
            shared = read(index / "shared_cpu_list")
            level, kind = read(index / "level"), read(index / "type")
            key = (level, kind, shared if shared is not None else str(n))
            if key not in caches:
                caches[key] = {
                    "level": level, "kind": kind, "shared": shared, "representative": n,
                    "size": read(index / "size"), "line_bytes": read(index / "coherency_line_size"),
                    "ways": read(index / "ways_of_associativity"), "sets": read(index / "number_of_sets"),
                }
    cpuinfo = (read(Path("/proc/cpuinfo")) or "").split("\n\n")[0].splitlines()
    identity = {"model name", "vendor_id", "cpu family", "model", "stepping", "microcode",
                "CPU implementer", "CPU part", "CPU variant", "CPU revision"}
    nodes = {}
    for node in Path("/sys/devices/system/node").glob("node[0-9]*"):
        nodes[node.name] = {"cpus": read(node / "cpulist"), "distance": read(node / "distance")}
    pmus = Path("/sys/bus/event_source/devices")
    return {
        "allowed_cpus": allowed, "online_cpus": read(root / "online"),
        "identity_cpuinfo_first": [s for s in cpuinfo if s.partition(":")[0].strip() in identity],
        "cores": list(cores.values()), "caches": list(caches.values()), "numa": nodes,
        "base_page_bytes": os.sysconf("SC_PAGE_SIZE"), "perf": shutil.which("perf"),
        "core_pmu_names": sorted(p.name for p in pmus.glob("*")
                                 if p.name.startswith(("cpu", "armv8", "apple_", "armv7"))),
        "perf_event_paranoid": read(Path("/proc/sys/kernel/perf_event_paranoid")),
        "thp_policy": read(Path("/sys/kernel/mm/transparent_hugepage/enabled")),
        "memory_policy": "inherited; record external NUMA binding",
    }


def windows_info():
    import winreg
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetLogicalProcessorInformationEx.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.GetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
    native = os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE")
    process_isa = os.environ.get("PROCESSOR_ARCHITECTURE")
    if hasattr(k32, "IsWow64Process2"):
        k32.IsWow64Process2.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ushort), ctypes.POINTER(ctypes.c_ushort)]
        guest, host = ctypes.c_ushort(), ctypes.c_ushort()
        if k32.IsWow64Process2(k32.GetCurrentProcess(), ctypes.byref(guest), ctypes.byref(host)):
            names = {0x8664: "x86_64", 0x14c: "x86", 0xaa64: "aarch64", 0x1c4: "arm"}
            native = names.get(host.value, hex(host.value))
            process_isa = names.get(guest.value, hex(guest.value)) if guest.value else native
    ptr_bytes = ctypes.sizeof(ctypes.c_void_p)
    length = ctypes.c_ulong()
    k32.GetLogicalProcessorInformationEx(0xffff, None, ctypes.byref(length))
    buf = ctypes.create_string_buffer(length.value)
    if not k32.GetLogicalProcessorInformationEx(0xffff, buf, ctypes.byref(length)):
        raise ctypes.WinError(ctypes.get_last_error())
    data = buf.raw

    def mask_cpus(offset, count):
        ids = []
        for i in range(count):
            start = offset + i * (ptr_bytes + 8)
            mask = int.from_bytes(data[start:start + ptr_bytes], "little")
            group = struct.unpack_from("<H", data, start + ptr_bytes)[0]
            ids.extend(64 * group + bit for bit in range(8 * ptr_bytes) if mask & (1 << bit))
        return ids

    cores, caches, packages, nodes = [], [], [], {}
    cache_types = {0: "Unified", 1: "Instruction", 2: "Data", 3: "Trace"}
    pos = 0
    while pos + 8 <= len(data):
        relation, size = struct.unpack_from("<II", data, pos)
        if size < 8 or pos + size > len(data):
            raise ValueError("invalid Windows topology record")
        p = pos + 8
        if relation in (0, 3):
            groups = struct.unpack_from("<H", data, p + 22)[0]
            cpus = mask_cpus(p + 24, groups)
            if relation == 0:
                cores.append({"cpus": cpus, "efficiency_class": data[p + 1]})
            else:
                packages.append(cpus)
        elif relation == 2:
            level, ways, line, capacity, kind = struct.unpack_from("<BBHII", data, p)
            groups = struct.unpack_from("<H", data, p + 30)[0] or 1
            caches.append({"level": level, "kind": cache_types.get(kind, str(kind)),
                           "size_bytes": capacity, "line_bytes": line,
                           "ways_reported": ways, "cpus": mask_cpus(p + 32, groups)})
        elif relation in (1, 6):
            node = struct.unpack_from("<I", data, p)[0]
            groups = struct.unpack_from("<H", data, p + 22)[0] or 1
            nodes.setdefault(node, set()).update(mask_cpus(p + 24, groups))
        pos += size
    allowed = None
    if k32.GetActiveProcessorGroupCount() == 1:
        process, system = ctypes.c_size_t(), ctypes.c_size_t()
        if k32.GetProcessAffinityMask(k32.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(system)):
            allowed = [n for n in range(8 * ptr_bytes) if process.value & (1 << n)]
    model = None
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            model = winreg.QueryValueEx(key, "ProcessorNameString")[0]
    except OSError:
        pass
    return {"cpu_model": model, "machine": native, "process_isa": process_isa,
            "allowed_cpus": allowed, "cpu_numbering": "64 * group + index",
            "cores": cores, "packages": packages, "caches": caches,
            "numa": {n: sorted(ids) for n, ids in nodes.items()},
            "pmu": "native helper uses wall time on Windows"}


def darwin_info():
    keys = ["machdep.cpu.brand_string", "hw.model", "hw.cachelinesize", "hw.pagesize",
            "hw.nperflevels", "hw.physicalcpu", "hw.logicalcpu", "sysctl.proc_translated"]
    def get(key):
        p = subprocess.run(["sysctl", "-n", key], text=True, capture_output=True)
        return p.stdout.strip() if p.returncode == 0 else None
    rows = {key: get(key) for key in keys}
    for i in range(int(rows["hw.nperflevels"] or 0)):
        for field in ("name", "physicalcpu", "logicalcpu", "l1icachesize", "l1dcachesize", "l2cachesize", "cpusperl2"):
            key = "hw.perflevel%d.%s" % (i, field)
            rows[key] = get(key)
    return {"sysctl": rows, "allowed_cpus": None, "binding": "unverified placement",
            "pmu": "native helper uses wall time on macOS"}


def inventory():
    system = platform.system()
    facts = {"os": system, "machine": platform.machine(), "kernel": platform.release(),
             "pointer_bits": 8 * struct.calcsize("P"), "python": platform.python_version()}
    collect = {"Linux": linux_info, "Windows": windows_info, "Darwin": darwin_info}.get(system)
    if collect:
        try:
            facts.update(collect())
        except OSError as err:
            facts["inventory_warning"] = str(err)
            facts["allowed_cpus"] = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
    return facts
