"""Adapters for profile.py, queues.py and strategy.py outputs. No chip constants."""
import csv
from uarch_report import read, source, page, curve, series, bar, matrix


def contains(mask, cpu):
    for part in mask.split(","):
        if not part:
            continue
        bounds = part.split("-")
        if int(bounds[0]) <= cpu <= int(bounds[-1]):
            return True
    return False


def inventory_labels(inv, cpu):
    labels = {}
    for c in inv.get("caches", []):
        if not c.get("shared") or not contains(c["shared"], cpu):
            continue
        level = int(c["level"])
        key = {
            (1, "Instruction"): "icache",
            (1, "Data"): "dcache",
            (2, "Unified"): "l2",
            (3, "Unified"): "l3",
        }.get((level, c["kind"]))
        if not key or not c.get("size"):
            continue
        size = c["size"]
        if size.endswith("K") and size[:-1].isdigit():
            kb = int(size[:-1])
            size = f"{kb/1024:g} MiB" if kb >= 1024 else f"{kb} KiB"
        label = size
        if all(str(c.get(n)).isdigit() for n in ("ways", "sets", "line_bytes")):
            kib = int(c["ways"]) * int(c["sets"]) * int(c["line_bytes"]) / 1024
            if (
                kib > 0
                and c["size"].endswith("K")
                and c["size"][:-1].isdigit()
                and kib != int(c["size"][:-1])
            ):
                labels[key] = [f"{kib/1024:g} MiB · {c['ways']} 路？", "estimate"]
                continue
            elif int(c["ways"]) > 0:
                label += f" · {c['ways']} 路"
        labels[key] = [label, "os"]
    return labels


def strategy_figs(kind, points):
    if not points:
        return []
    have = any(
        p["medians"].get(k, {}).get("cycles") is not None for p in points for k in p["medians"]
    )
    metric, unit = ("cycles", "周期") if have else ("ns", "ns")

    def value(p, mode):
        return p["medians"].get(mode, {}).get(metric)

    if kind == "direction":
        xs = sorted({p["period"] for p in points})
        ys = sorted({p["sites"] for p in points})
        data = {
            (p["sites"], p["period"]): p["pairs"]["blocks"]["delta"].get(metric)
            for p in points
            if "blocks" in p["pairs"]
        }
        if not any(v is not None for v in data.values()):
            return []
        return [
            matrix(
                "方向顺序改变的额外代价",
                unit + " / 目标分支",
                "静态位置 ↓   每位置序列周期 →",
                ys,
                xs,
                [[data.get((y, x)) for x in xs] for y in ys],
            )
        ]
    if kind == "fetch":
        groups = []
        offset = min(p["offset"] for p in points)
        for stride in sorted({p["stride"] for p in points}):
            rows = [
                (p["sites"], value(p, "jump"))
                for p in points
                if p["stride"] == stride and p["offset"] == offset
            ]
            if any(y is not None for x, y in rows):
                groups.append(series(f"{stride} B", rows))
        return (
            [curve(f"直接跳转 · 起始偏移 {offset} B", unit + " / 位置", "静态位置数", groups[:6], log=True)]
            if groups
            else []
        )
    if kind in ("ras", "tlb", "indirect"):
        filt = points
        if kind == "ras":
            layout = min((p["stride"], p["offset"]) for p in points)
            filt = [p for p in points if (p["stride"], p["offset"]) == layout]
            title = f"返回路径 · 间距 {layout[0]} B，偏移 {layout[1]} B"
            modes = ["nested", "flat"]
            axis, label = "sites", "调用深度"
        elif kind == "indirect":
            n = min(p["sites"] for p in points)
            filt = [p for p in points if p["sites"] == n]
            title = f"间接跳转 · {n} 个静态位置"
            modes = ["fixed", "cycle", "random", "linked", "unrelated"]
            axis, label = "choices", "候选目标数"
        else:
            title = "地址布局与加载延迟"
            modes = ["dense", "stride4", "huge", "split"]
            axis, label = "sites", "页面数"
        groups = []
        for m in modes:
            pts = [(p[axis], value(p, m)) for p in filt]
            if any(y is not None for x, y in pts):
                groups.append(series(m, pts))
        return [curve(title, unit + " / 目标操作", label, groups, log=kind != "ras")] if groups else []
    return []


def adapt(root, name=None):
    sources = {}

    def take(filename):
        p = root / filename
        sources[filename] = source(p, root)
        return read(p)

    profile = take("profile.json")
    cpu = int(profile["cpu"])
    inv = take("inventory.json")
    labels = inventory_labels(inv, cpu)
    names = {}
    host = name or (inv.get("machine") or "CPU")
    probes = profile["probes"]
    missing = [k for k, r in probes.items() if r["status"] != "measured"] + profile.get(
        "pending", []
    )
    pages = []
    links = {}
    for kind, item in probes.items():
        if item["status"] == "unavailable":
            continue
        if kind == "review":
            from review_result import panels, replay

            for n in ("plan.json", "raw.jsonl", "score.json"):
                f = root / "review" / n
                sources[n] = source(f, root)
            plan, scores = replay(root / "review")
            if plan["topology"]["cpu"] != cpu or plan["peer"] != item["peer"]:
                raise ValueError("review and profile use different CPUs")
            for item_page in panels(plan, scores):
                item_page["id"] = "review-" + item_page["id"]
                pages.append(item_page)
            links.update(
                {"rename": "review-rename", "decode": "review-code", "dcache": "review-reads"}
            )
        elif kind == "strategy":
            for test, summary in item["findings"].items():
                if test not in ("direction", "indirect", "ras", "fetch", "tlb"):
                    continue
                batch = take(f"strategy/{test}/score.json")
                if batch["summary"] != summary:
                    raise ValueError(f"strategy/{test} disagrees with profile")
                figs = strategy_figs(test, batch["points"])
                if not figs:
                    continue
                key = {"direction": "direction", "fetch": "btb", "ras": "ras", "tlb": "dtlb"}.get(
                    test
                )
                if key:
                    links[key] = test
                msg = {
                    "direction": "同轮打散减分块，保留符号。灰格没有可比较的数据。",
                    "indirect": "每目标包含额外控制流。固定目标对照可帮助区分提示分支的开销。",
                    "fetch": "结合相同字节数的顺序对照和指令缓存回填判读。曲线不能单独给出物理路数。",
                    "ras": "深度成本包含调用链开销。需结合配对误预测事件识别返回预测退化。",
                    "tlb": "页数相同不保证页表层级和缓存行为相同。大页只使用经探针核验的映射。",
                }[test]
                pages.append(
                    page(
                        test,
                        "策略",
                        figs[0]["title"],
                        msg,
                        figs,
                        [
                            (
                                "采集覆盖",
                                f"{summary['cases']} 个配置，每点 {summary['trials']} 轮，缺测 {summary['unavailable']} 个。",
                            )
                        ],
                        f"strategy/{test}/score.json",
                    )
                )
        elif kind == "queues":
            f = root / "queues/curves.csv"
            sources["queues"] = source(f, root)
            with f.open(encoding="utf-8") as raw:
                rows = list(csv.DictReader(raw))
            q = take("queues/score.json")
            for k, label in (
                ("nop", "ROB"),
                ("gpr", "GPR"),
                ("vec", "Vector"),
                ("ldq", "LQ"),
                ("stq", "SQ"),
                ("add_wait", "整数调度"),
                ("fadd_wait", "浮点调度"),
            ):
                valid = [r for r in rows if r["name"] == k]
                if not valid:
                    continue
                steps = [a["interval"] for a in q["steps"][k] if a["flag"] == "candidate"]
                links[
                    {"add_wait": "intq", "fadd_wait": "fpq", "nop": "rob"}.get(k, k)
                ] = "queue-" + k.replace("_", "-")
                msg = "未检出唯一持续拐点。"
                if len(steps) == 1:
                    lo, hi = steps[0]
                    labels[{"add_wait": "intq", "fadd_wait": "fpq", "nop": "rob"}.get(k, k)] = [
                        f"{(lo+hi+1)//2} 项" + ("可分配" if k in ("gpr", "vec") else ""),
                        "estimate",
                    ]
                    msg = f"两条独立慢加载在 ({lo}, {hi}] 条填充时出现持续减速。"

                def samples(col):
                    return [
                        (
                            int(r["gap"]),
                            float(r[col]) if int(r["n"]) >= q["minimum_pairs"] else None,
                        )
                        for r in valid
                    ]

                if not any(y is not None for x, y in samples("slow")):
                    continue
                fig = curve(
                    label + " · 同样填充下的冷热对照",
                    "周期 / 一对加载",
                    "填充指令数",
                    [series("慢链", samples("slow")), series("热链", samples("hot"))],
                    bands=[[a, b, f"({a}, {b}]"] for a, b in steps[:1]],
                )
                pages.append(
                    page(
                        "queue-" + k.replace("_", "-"),
                        "乱序",
                        label + " 的有效窗口",
                        msg,
                        [fig],
                        [("判读", "空点表示有效配对数不足。不同操作可能竞争相同资源，物理深度还需重排和稀释对照。")],
                        "queues/curves.csv · queues/score.json",
                    )
                )
        elif kind == "prf":
            score = take("prf/score.json")
            for key in ("gpr", "vec", "fp", "sve", "pred", "flags"):
                data = score["inference"].get(key)
                if not data:
                    continue
                edge = data["first_slow_writes_open_closed"]
                groups = []
                for variant in (key, key + "_half"):
                    pts = [
                        (p["gap"], p["slow"], p["slow_min"], p["slow_max"])
                        for p in score["curves"]
                        if p["variant"] == variant
                    ]
                    if pts:
                        groups.append(series(variant, pts))
                if not groups:
                    continue
                msg = f"写入压力拐点 ({edge[0]}, {edge[1]}] 次写入。" if edge else "写入与稀释对照未能确定唯一拐点。"
                # The register write sweep and the FMLA throughput sweep have different units.
                slot = "sve_rf" if key == "sve" else key
                links[slot] = "prf-" + key
                labels[slot] = ([f"{(edge[0]+edge[1]+1)//2} 项可分配", "estimate"]
                                if edge and data["status"] == "dilution_supported" else ["", "open"])
                if key == "sve" and (root / "prf/manifest.json").exists():
                    vl = take("prf/manifest.json").get("sve_vl_bytes")
                    if type(vl) is int and vl > 0 and vl % 16 == 0:
                        names[slot] = f"SVE · Z {vl*8} 位"
                        # The vector length names a test mode, not the physical datapath width.
                        names["wide"] = f"SVE · {vl*8} 位"
                pages.append(
                    page(
                        "prf-" + key,
                        "重命名",
                        key.upper() + " 写入与稀释对照",
                        msg,
                        [curve("两条独立加载链", score["unit"], "填充指令数", groups)],
                        [
                            ("观测条件", f"{data['status']} · 每配置 {score['trials']} 轮。阴影表示最小值至最大值。"),
                            ("推断边界", "稀释组仅部分指令写目的寄存器。估算物理总数还需提交映射和回收条件。"),
                        ],
                        "prf/score.json",
                    )
                )
        elif "cases" in item and item["cases"]:
            cases = item["cases"]
            label = {
                "cache": "依赖加载",
                "forward": "写后读",
                "returns": "调用与返回",
                "fma": "融合乘加",
                "branch": "条件分支",
                "handoff": "核间交接",
                "sharing": "共享写入",
                "batch": "核间传递",
            }.get(kind, kind)
            axis = next(
                (k for k in ("size_kib_per_stream", "depth", "lines") if k in cases[0]), None
            )
            if axis:
                groups = []
                for v in sorted({c["variant"] for c in cases}):
                    pts = [
                        (c[axis], c["ns_median"], c["ns_min"], c["ns_max"])
                        for c in cases
                        if c["variant"] == v
                    ]
                    groups.append(series(v, pts))
                fig = curve(label + " · 中位数与重复范围", "ns / 单位", axis, groups, log=True)
            else:
                fig = bar(
                    label + " · 中位数", "ns / 单位", [(c["variant"], c["ns_median"]) for c in cases]
                )
            pages.append(
                page(
                    kind,
                    "原生探针",
                    label,
                    "每个单位的定义为 " + item["unit"] + "。",
                    [fig],
                    [("计量范围", "使用时间读数，避免把缺失的 PMU 事件当成零。硬件周期和各点重复次数见原始记录。")],
                    item["source"],
                )
            )
    links = {k: v for k, v in links.items() if any(p["id"] == v for p in pages)}
    intro = "部分测量未完成或样本不足，详见 " + ", ".join(missing) if missing else "已记录所选探针。空缺的结构仍待验证。"
    arch = dict(kind="architecture", title=host + " · 单核微架构", labels=labels, links=links,
                isa=inv.get("machine", ""), names=names)
    pages.insert(
        0,
        page(
            "core",
            "总览",
            "单核微架构画像",
            intro,
            [arch],
            [],
            "inventory.json · profile.json  |  仅展示已识别的结构和探针，完整状态见 data.json",
        ),
    )
    peer = f" / 对端 {profile['peer']}" if profile.get("peer") is not None else ""
    return dict(
        version=1,
        platform=host,
        context=f"{inv.get('machine','')}  ·  CPU {cpu}{peer}  ·  {inv.get('base_page_bytes','?')} B 基页",
        pages=pages,
        sources=list(sources.values()),
        probes=probes,
        pending=profile.get("pending", []),
    )
