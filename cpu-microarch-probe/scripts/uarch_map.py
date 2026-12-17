"""Single-core logical data paths. Geometry never encodes physical port counts."""
from uarch_figures import frame, rect, line, text, esc, INK, MUTED


def diagram(spec):
    labels = spec.get("labels", {})
    # All dimensions in the same coordinate system as the downloadable SVG.
    out = [
        '<defs><marker id="tip" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto">'
        '<path d="M0 0 L7 3.5 L0 7 Z" fill="#486478"/></marker></defs>'
    ]

    def region(x, y, w, h, color, label, tag, ink):
        out.extend(
            [
                rect(x, y, w, h, color, 'rx="10"'),
                text(x + 17, y + 28, label, 20, ink, "start", 700),
                text(x + w - 17, y + 27, tag, 14, ink, "end", 650),
            ]
        )

    def arrow(coords, uncertain=False):
        dash = 'stroke-dasharray="6 5"' if uncertain else ""
        out.append(
            f'<path d="{coords}" stroke="#486478" stroke-width="2" fill="none" marker-end="url(#tip)" {dash}/>'
        )

    def box(key, x, y, w, title, fill="#ffffff", h=59):
        val = labels.get(key)
        if val is None:
            val = ["待测", "open"]
        label, flag = val
        if flag == "estimate" and "~" not in label:
            label = "~" + label
        color = {"os": "#265a91", "measure": "#086e66", "estimate": "#99510c", "open": "#647585"}[
            flag
        ]
        dash = 'stroke-dasharray="6 3"' if flag in ("estimate", "open") else ""
        group = [
            rect(x, y, w, h, fill, f'rx="4" stroke="{color}" stroke-width="1.4" {dash}'),
            text(x + w / 2, y + h / 2 - 5, title, 17, INK, "middle", 650),
            text(x + w / 2, y + h / 2 + 17, label, 16, color, "middle", 600),
        ]
        anchor = spec.get("links", {}).get(key)
        name = esc(title + " · " + label)
        out.append(
            (f'<a href="#{esc(anchor)}">' if anchor else "<g>")
            + f"<title>{name}</title>"
            + "".join(group)
            + ("</a>" if anchor else "</g>")
        )

    out.extend(
        [
            text(10, 29, spec["title"], 24, INK, "start", 750),
            text(1430, 27, "单个物理核的逻辑数据通路", 16, MUTED, "end", 600),
        ]
    )
    region(6, 49, 1110, 243, "#fff5d8", "前端", "FRONT END", "#835309")
    region(6, 300, 1110, 411, "#e3f5ed", "乱序执行引擎", "OUT-OF-ORDER ENGINE", "#136654")
    region(1124, 49, 310, 662, "#eaeefa", "存储层次", "MEMORY", "#434d89")
    region(6, 719, 1428, 88, "#f2f5f8", "数据来源", "LEGEND", "#36546b")
    # The orange region models instruction delivery; the inventory supplies L1 geometry.
    box("btb", 25, 97, 255, "分支目标缓冲区  ·  BTB")
    box("direction", 25, 176, 255, "条件分支预测")
    box("icache", 360, 92, 420, "L1 指令缓存")
    box("decode", 360, 174, 420, "取指与译码")
    box("itlb", 839, 92, 254, "指令地址翻译  ·  ITLB")
    if "jump" in labels:
        box("jump", 839, 174, 254, "直接跳转吞吐")
    else:
        box("ras", 839, 174, 254, "返回预测  ·  RAS")
    box("rename", 360, 253, 420, "寄存器重命名与分派", "#fffdf4", 58)
    arrow("M280 126 H359")
    arrow("M152 176 V157")
    arrow("M839 122 H781")
    arrow("M570 151 V173")
    arrow("M570 233 V252")
    arrow("M839 204 H781", True)
    arrow("M570 311 V345")
    box("rob", 25, 346, 1068, "重排序缓冲区  ·  ROB", "#fff3ee", 56)
    for x in (187, 552, 923):
        arrow(f"M{x} 402 V421")
    box("gpr", 25, 422, 325, "整数物理寄存器  ·  PRF")
    box("vec", 375, 422, 354, "浮点与向量物理寄存器")
    box("agu", 754, 422, 339, "地址生成与访存分派")
    for x in (187, 552, 923):
        arrow(f"M{x} 481 V503", True)
    box("intq", 25, 504, 325, "整数调度窗口")
    box("fpq", 375, 504, 354, "浮点调度窗口")
    box("ldq", 754, 504, 160, "加载队列")
    box("stq", 933, 504, 160, "存储队列")
    for x, u, v in ((187, 102, 273), (552, 460, 644)):
        out.append(line(x, 563, x, 579, "#486478", 'stroke-width="2"'))
        arrow(f"M{x} 579 H{u} V595", True)
        arrow(f"M{x} 579 H{v} V595", True)
    for x in (834, 1013):
        arrow(f"M{x} 563 V595")
    box("add", 25, 596, 155, "整数 ADD", "#f9fffc")
    box("mul", 195, 596, 155, "整数 MUL", "#f9fffc")
    box("neon", 375, 596, 170, "NEON", "#f9fffc")
    box("sve", 559, 596, 170, "SVE", "#f9fffc")
    box("load", 754, 596, 160, "64 位读", "#f9fffc")
    box("store", 933, 596, 160, "64 位写", "#f9fffc")
    out.append(text(28, 691, "执行单元按指令类型分组。虚线表示推测的连接关系，实际端口数量尚未确定。", 16, "#285a4f"))
    box("l2", 1144, 92, 270, "统一 L2 缓存", "#fafbff")
    box("l3", 1144, 212, 270, "共享 L3 缓存", "#fafbff")
    box("memory", 1144, 325, 270, "大工作集随机加载", "#fafbff")
    box("dtlb", 1144, 504, 270, "数据地址翻译  ·  DTLB")
    box("dcache", 1144, 596, 270, "L1 数据缓存", "#fafbff")
    arrow("M780 105 H810 V85 H1116 V121 H1143")
    arrow("M1279 151 V211")
    arrow("M1279 271 V324")
    arrow("M1279 563 V595")
    arrow("M1093 625 H1143")
    arrow("M834 655 V671 H1115 V638 H1143")
    arrow("M1414 625 H1425 V121 H1415")
    out.append(text(1292, 183, "多核共享", 15, "#565c8b"))
    out.append(text(1276, 424, "随机指针链", 16, "#4a597c", "middle", 650))
    out.append(text(1276, 451, "延迟包含地址翻译开销", 15, MUTED, "middle"))
    for x, c, s in [
        (25, "#265a91", "系统报告"),
        (226, "#086e66", "直接测量"),
        (389, "#99510c", "实测推算"),
        (554, "#647585", "待验证"),
    ]:
        out.extend([rect(x, 765, 13, 13, c), text(x + 21, 778, s, 16, c, "start", 600)])
    out.append(text(1413, 779, spec.get("legend", "窗口按填充指令计。吞吐按目标指令 / 周期计。"), 16, MUTED, "end"))
    return frame(1440, 815, spec["title"], out)
