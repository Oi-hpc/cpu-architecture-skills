"""Validate one AArch64 panel capture and derive plot specifications offline."""
import argparse
import json
from pathlib import Path
import tarfile

from review_probe import summarize
from uarch_report import page, curve, series, matrix, bar, source, options, render


def replay(path):
    if path.is_dir():
        plan, rows, score = (
            (path / n).read_bytes() for n in ("plan.json", "raw.jsonl", "score.json")
        )
    else:
        with tarfile.open(path) as archive:
            names = [m.name for m in archive if m.name.endswith("/plan.json")]
            if len(names) != 1:
                raise ValueError("expected a single plan")
            base = names[0].rsplit("/", 1)[0]
            plan, rows, score = (
                archive.extractfile(base + "/" + n).read()
                for n in ("plan.json", "raw.jsonl", "score.json")
            )
    plan = json.loads(plan)
    data = summarize(plan, [json.loads(s) for s in rows.splitlines()])
    if data != json.loads(score):
        raise ValueError("score disagrees with raw windows")
    return plan, data


def panels(plan, data):
    points = data["points"]
    by = {(p["name"], p["mode"], p["x"]): p for p in points if p["name"] != "copy"}
    title = {"alone": "单线程", "tiny": "加法循环", "twin": "两线程同测"}
    pages = []

    def get(name, mode, x, field="front"):
        return by.get((name, mode, x), {}).get(field, [None])[0]

    def value(name, mode, x, field="front"):
        v = get(name, mode, x, field)
        return f"{v:.2f}" if v is not None else "缺测"

    def plot(name, unit, label, xlab, modes, field="front", **kwargs):
        groups = []
        for k, mode, desc in modes:
            pts = [
                [n, *p.get(field, [None])]
                for (item, m, n), p in by.items()
                if k == item and m == mode
            ]
            if any(pt[1] is not None for pt in pts):
                groups.append(series(desc, pts, mode == "twin"))
        if not groups:
            raise ValueError("no valid data for " + name)
        return curve(label, unit, xlab, groups, log=True, **kwargs)

    def options_for(name):
        return [(name, k, v) for k, v in title.items()]

    def note(what):
        lost = sum("front" not in p for p in points if p["name"] in what)
        desc = f"{lost} 个配置缺测" if lost else "全部测点均有结果"
        return (
            f"CPU {plan['topology']['cpu']} / {plan['peer']} · 每点 {plan['trials']} 轮 · {desc} · review_probe / "
            + ", ".join(what)
            + " · “加法循环”表示第二个线程执行相互依赖的整数加法"
        )

    if "frontend" in plan["panels"]:
        pages.append(
            page(
                "btb",
                "分支预测",
                "同时多线程与分支吞吐",
                "左图让第二个硬件线程空闲、执行整数加法或运行另一段跳转代码，统计第一个线程每次跳转的耗时。右图只启用一个线程，改变条件分支的跳转比例。",
                [
                    plot("btb", "周期 / 跳转", "直接跳转 · 指令间距 16 B", "静态分支数", options_for("btb")),
                    plot(
                        "always",
                        "周期 / 被测分支",
                        "条件分支 · 指令间距 8 B",
                        "静态分支数",
                        [("always", "alone", "总是跳转"), ("seven", "alone", "每八轮一次不跳")],
                    ),
                ],
                [
                    (
                        "64 条直接跳转",
                        f"每次跳转耗时 {value('btb','alone',64)} 周期。第二个线程只执行加法循环时，耗时为 {value('btb','tiny',64)} 周期。让它执行同样多的直接跳转，则为 {value('btb','twin',64)} 周期。",
                    ),
                    ("每八轮有一轮不跳转", "不跳转时，分支后面的 NOP 也会执行。图中计入了这条指令的开销。我们可以测出程序执行分支的速度，无法直接计算预测器每周期发出了多少次预测。"),
                ],
                note(["btb", "always", "seven"]),
            )
        )
        pages.append(
            page(
                "code",
                "取指",
                "指令缓存与取指带宽",
                "逐步增加 4 KiB 对齐的 NOP 序列长度。双线程同测时，两段代码大小相同、地址不同。左图按第一个线程统计，右图给出整个物理核每秒执行的 NOP 字节数。",
                [
                    plot(
                        "code", "NOP 字节数 / 周期", "单个线程的有效取指带宽", "每线程代码占用 / KiB", options_for("code")
                    ),
                    plot(
                        "code",
                        "有效带宽 / GB/s",
                        "整核有效取指带宽",
                        "每线程代码占用 / KiB",
                        options_for("code"),
                        "core_per_ns",
                    ),
                ],
                [
                    (
                        "从何处开始下降",
                        f"单线程的代码从 128 增至 160 KiB，带宽从每周期 {value('code','alone',128)} 降至 {value('code','alone',160)} 字节。两个线程各自从 64 增至 96 KiB，第一个线程的带宽从 {value('code','twin',64)} 降至 {value('code','twin',96)} 字节/周期。",
                    ),
                    ("第二个线程只执行整数加法", f"代码大小固定为 128 KiB，第二个线程只运行短循环，第一个线程仍可执行 {value('code','tiny',128)} 字节/周期。这里测得的持续带宽还取决于译码、分派和退休速度。"),
                ],
                note(["code"]),
            )
        )
    if "rename" in plan["panels"]:

        def group(field, label, unit):
            rows = []
            for k, t in [("mov", "依赖 MOV"), ("independent", "独立 MOV"), ("add", "依赖 ADD")]:
                for mode, l in title.items():
                    v = get(k, mode, 1, field)
                    if v is not None:
                        rows.append((t + " · " + l, v))
            return bar(label, unit, rows, margin=190)

        pages.append(
            page(
                "rename",
                "重命名与分派",
                "寄存器重命名与 MOV 消除",
                "两条 MOV 在寄存器间来回传递同一个值。如果处理器在重命名阶段就能处理其中一些传送，下一条指令便无需等待执行结果。独立 MOV 和相互依赖的 ADD 用作对照。",
                [
                    group("front", "第一个线程的指令吞吐", "指令数 / 周期"),
                    group("core_per_ns", "执行相同任务时的整核吞吐", "指令数 / ns"),
                ],
                [
                    (
                        "依赖链",
                        f"单线程每周期能完成 {value('mov','alone',1)} 条相互依赖的 MOV，换成 ADD 则为 {value('add','alone',1)} 条。如果 MOV 稳定领先，部分传送可能在重命名时已经完成。",
                    ),
                    (
                        "两个线程各执行一条依赖链",
                        f"两个线程分别达到每周期 {value('mov','twin',1)} 和 {value('mov','twin',1,'second')} 条 MOV。用两者完成的指令总数除以实际经过的时间，整核吞吐为每纳秒 {value('mov','twin',1,'core_per_ns')} 条。",
                    ),
                ],
                note(["mov", "independent", "add"]),
            )
        )
    if "memory" in plan["panels"]:
        pages.append(
            page(
                "reads",
                "缓存与内存",
                "同时多线程下的一级数据缓存",
                "顺序读取时，16 条 NEON 成对加载指令每轮读取 512 字节。随机读取时，每次加载返回下一个地址。两项测试都使用普通页，先预热，再测量第一个线程。",
                [
                    plot("read", "有效字节 / 核心周期", "顺序读带宽", "每线程数据 / KiB", options_for("read")),
                    plot("ring", "周期 / 依赖加载", "随机加载延迟", "每线程数据 / KiB", options_for("ring")),
                ],
                [
                    (
                        "小工作集",
                        f"读取 8 KiB 数据时，单线程每周期读取 {value('read','alone',8)} 字节。两个线程各读 8 KiB，第一个线程的带宽为每周期 {value('read','twin',8)} 字节。",
                    ),
                    ("第二个线程只执行整数加法", f"在 64 KiB 的随机指针链上，第二个线程空闲时，每次加载需要 {value('ring','alone',64)} 周期。它执行加法时，耗时为 {value('ring','tiny',64)} 周期。带宽变化和缓存容量需要分开看。"),
                ],
                note(["read", "ring"]),
            )
        )
    if "forward" in plan["panels"]:
        cells = {
            (p["x"], p["store"], p["load"]): p.get("front", [None])[0]
            for p in points
            if p["name"] == "copy"
        }
        axis = sorted({k[1] for k in cells})
        scale = [0, max(v for v in cells.values() if v is not None)]

        def picture(width):
            fig = matrix(
                f"{width} B 写 → {width} B 读",
                "周期 / 读写对",
                "存储偏移 ↓   加载偏移 →  字节",
                axis,
                axis,
                [[cells.get((width, i, j)) for j in axis] for i in axis],
                scale=scale,
            )
            fig["kind"] = "dense"
            return fig

        def cost(w, k):
            v = cells.get((w, k, k))
            return f"{v:.2f}" if v is not None else "缺测"

        pages.append(
            page(
                "offsets",
                "加载与存储",
                "存储转发与访问对齐",
                "每次存储后立即加载，再把读回的值写回。主对角线上两次访问的地址相同，靠近对角线时部分重叠。两图颜色代表相同的周期数，参考线相隔 16 字节。",
                [picture(8), picture(16)],
                [
                    (
                        "跨越行内边界",
                        f"同址 8 B 操作在偏移 0、28、60 处为 {cost(8,0)}、{cost(8,28)}、{cost(8,60)} 周期。偏移 28 跨过半行，60 跨过整行。",
                    ),
                    (
                        "宽度对照",
                        f"16 B 同址操作在相同三个位置为 {cost(16,0)}、{cost(16,28)}、{cost(16,60)} 周期。部分重叠和互不重叠的迭代依赖不同，不能将整张图当成纯转发延迟。",
                    ),
                ],
                f"CPU {plan['topology']['cpu']} · 每轮 8,192 对读写 · 起点均相对 64 B 对齐地址 · {plan['trials']} 轮 · {data['unavailable']} 格未达重复要求 · review_probe / forward",
            )
        )
    if {"frontend", "memory", "rename"} <= set(plan["panels"]):

        def gain(name, size, factor=1):
            both = get(name, "twin", size, "core_per_ns")
            alone = get(name, "alone", factor * size, "core_per_ns")
            return both / alone if both and alone else None

        comparisons = [
            ("依赖 MOV", "mov", 1),
            ("依赖 ADD", "add", 1),
            ("独立 MOV", "independent", 1),
            ("直接跳转 · 64 处", "btb", 64),
            ("NOP · 64 KiB", "code", 64),
            ("NOP · 128 KiB", "code", 128),
            ("顺序读 · 8 KiB", "read", 8),
            ("顺序读 · 64 KiB", "read", 64),
        ]
        # Only plot comparisons with measured single-thread baselines, never interpolate them.
        sizes = sorted(
            x
            for name, mode, x in by
            if name == "read" and mode == "twin" and ("read", "alone", 2 * x) in by
        )
        ratios = [gain(k, x) for _, k, x in comparisons]
        if all(ratios) and gain("read", 64, 2):
            pages.append(
                page(
                    "smt",
                    "同时多线程",
                    "第二个线程带来的吞吐增益",
                    "两个线程运行相同任务，按实际经过的时间计算整核吞吐。左图保持每个线程的工作量不变。右图比较两种单线程基准，分别读取一个线程和两个线程的数据量。",
                    [
                        bar(
                            "双线程相对单线程 · 每线程规模相同",
                            "整核吞吐变化 / %",
                            [
                                (label, (v - 1) * 100)
                                for (label, _, _), v in zip(comparisons, ratios)
                            ],
                            margin=158,
                        ),
                        curve(
                            "顺序读 · 改变单线程基准",
                            "整核带宽倍数 · 1 表示持平",
                            "双线程中每线程数据量 N / KiB",
                            [
                                series("单线程读 N", [(x, gain("read", x)) for x in sizes]),
                                series("单线程读 2N", [(x, gain("read", x, 2)) for x in sizes]),
                                series("持平", [(sizes[0], 1), (sizes[-1], 1)], True),
                            ],
                            log=True,
                        ),
                    ],
                    [
                        (
                            "一个线程能用掉多少带宽",
                            f"让两个线程各执行一条 MOV 依赖链，合计吞吐达到单线程的 {gain('mov',1):.2f} 倍。换成相互独立的 MOV，双线程达到 {gain('independent',1):.2f} 倍。单线程能利用的执行带宽越多，留给第二个线程的余量就越小。",
                        ),
                        (
                            "两线程各读 64 KiB",
                            f"合计带宽是单线程读 64 KiB 的 {gain('read',64):.3f} 倍。把单线程的工作集也增加到 128 KiB，双线程的相对带宽就变为 {gain('read',64,2):.3f} 倍。两种比较使用了同一组双线程数据。",
                        ),
                    ],
                    f"CPU {plan['topology']['cpu']} / {plan['peer']}  ·  每点 {plan['trials']} 轮速率中位数之比  ·  右图选择两种基准均有采样的规模  ·  微基准不代表应用收益",
                )
            )
    return pages


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    options(parser)
    args = parser.parse_args()
    plan, data = replay(args.capture)
    paths = (
        [args.capture / n for n in ("plan.json", "raw.jsonl", "score.json")]
        if args.capture.is_dir()
        else [args.capture]
    )
    render(
        dict(
            version=1,
            platform="AArch64",
            context="单核专项实测",
            pages=panels(plan, data),
            sources=[source(p, p.parent) for p in paths],
            measurements=data,
        ),
        args.out,
        args.pdf,
        args.png,
    )
