"""Capacity schematic. Never infer hardware counts from measured instruction rates."""
from re import fullmatch
from unicodedata import east_asian_width

from uarch_figures import frame, rect, text, esc, INK, MUTED

QUEUE = "#ffd3d1"
PIPE = "#daebff"
CTRL = "#ffebce"
TLB = "#ffd199"
WIRE = "#233943"
BORDER = 'stroke="#65585a" stroke-width="1.1"'


def diagram(spec):
    labels = spec.get("labels", {})
    links = spec.get("links", {})
    units = spec.get("units", {})
    names = spec.get("names", {})
    arm = spec.get("isa", "").lower() in ("aarch64", "arm64")
    sve = arm and any(k in labels or k in units or k in names
                      for k in ("sve", "sve_rf", "pred", "wide"))
    out = ['<defs><marker id="tip" markerWidth="6" markerHeight="6" refX="5" '
           'refY="3" orient="auto-start-reverse"><path d="M0 0 L6 3 L0 6Z" '
           f'fill="{WIRE}"/></marker></defs>']

    def wire(d, both=False):
        start = 'marker-start="url(#tip)"' if both else ''
        out.append(f'<path d="{d}" fill="none" stroke="{WIRE}" stroke-width="1.55" '
                   f'marker-end="url(#tip)" {start}/>')

    def fit(x, y, width, value, size=16, weight=500, anchor="middle"):
        length = sum(1.02 if east_asian_width(c) in "WF" else .57 for c in value)
        return text(x, y, value, min(size, (width-8)/max(1, length)), INK, anchor, weight)

    def capacity(key):
        # Old bundles may carry arbitrary experiment prose, even under "estimate".
        val, kind = labels.get(key, ("", "open"))
        if kind not in ("os", "estimate", "spec"):
            return ""
        if not fullmatch(r"~?\d+(?:\.\d+)?\s*(?:[KMG]iB|B|项|路|层|位|项可分配)?(?: · \d+ 路)?[？?]?", val):
            return ""
        return ("~" if kind == "estimate" and not val.startswith("~") else "") + val

    def group(key, children, summary):
        href = links.get(key)
        tag = "a" if href else "g"
        ref = f' href="#{esc(href)}"' if href else ""
        out.append(f'<{tag}{ref} data-block="{esc(key)}"><title>{esc(summary)}</title>'
                   + "".join(children) + f"</{tag}>")

    def box(key, x, y, w, h, title, fill=QUEUE, size=16):
        value = capacity(key)
        name = names.get(key, title) if key in ("sve_rf", "vec", "fp", "pred", "l3") else title
        caption = name + ("   " + value if value else "")
        body = [rect(x, y, w, h, fill, BORDER)]
        mid, cy = x+w/2, y+h/2
        if value and h >= 49:
            body += [fit(mid, cy-4, w, name, size, 600), fit(mid, cy+16, w, value, size)]
        else:
            body.append(fit(mid, cy+5.5, w, caption, size, 600))
        group(key, body, caption)

    def unit_count(key):
        count = units.get(key)
        if count is not None and (type(count) is not int or not 1 <= count <= 12):
            raise ValueError("expected an explicit integer execution-unit estimate")
        return count

    def bank(key, x, y, w, heading, cell, color=PIPE):
        count = unit_count(key)
        if count is None:
            wire(f"M{x+w/2} {y-22} v21")
            box(key, x, y, w, 52, heading, color)
            return
        pitch = w/count
        caption = f"{heading}   × ~{count}"
        body = [rect(x, y, w, 52, "#f7fbfe", BORDER),
                fit(x+w/2, y+15, w, caption, 16, 600)]
        for i in range(count):
            mid = x + pitch*(i+.5)
            wire(f"M{mid} {y-22} v21")
            body.extend([rect(mid-pitch/2, y+22, pitch, 30, color, BORDER),
                         fit(mid, y+43, pitch-4, cell, 15, 600)])
        group(key, body, caption)

    def vector_views(x, y, w, h, heading, fill, left, right):
        # One outline, but independent evidence links. A test of one width
        # supplies neither the effective capacity nor the unit count of the other.
        mid, cy = x + w/2, y + h/2
        out.append(f'<g data-views="{left[0]} {right[0]}">{rect(x, y, w, h, fill, BORDER)}')
        out.append(fit(mid, cy-5, w, heading, 16, 600))
        out.append(text(mid, cy+16, "/", 16, INK, "middle", 600))
        for (key, default), side in ((left, -1), (right, 1)):
            name = names.get(key, default).removeprefix("FP / ")
            count = unit_count(key) if key in ("vector", "wide") else None
            value = f"× ~{count}" if count else capacity(key)
            # Older bundles store execution counts as labels such as "N 路？".
            if key in ("vector", "wide") and (ways := fullmatch(r"(~?\d+)\s*路([？?]?)", value)):
                value = f"× {ways[1]}{ways[2]}"
            caption = name + ("  " + value if value else "")
            label = fit(mid + side*11, cy+16, w/2-11, caption, anchor="end" if side < 0 else "start")
            group(key, [label], caption)
        out.append("</g>")

    # Control flow, retirement feedback and the two L1 paths to unified L2.
    out.extend([text(208, 29, spec["title"], 26, INK, "start", 700),
                rect(208, 42, 1020, 202, "#fff6d7"),
                rect(0, 254, 1228, 385, "#ddf8e9"),
                rect(1236, 408, 204, 389, "#ece6ff"),
                rect(838, 639, 398, 158, "#ece6ff"),
                '<path d="M907 79 H1328 V457 M1395 478 H1425 V755 H1207" '
                'fill="none" stroke="#aaa9f3" stroke-width="15"/>'])
    out.append(text(1023, 151, "前端", 24, "#865212", "start", 700))
    out.append(rect(222, 55, 247, 176, CTRL, BORDER))
    out.append(fit(345, 80, 236, "分支预测器", 18, 650))
    for i, (key, name) in enumerate((("direction", "方向预测"), ("btb", "分支目标缓冲区  BTB"),
                                      ("ras", "返回地址栈  RAS"))):
        box(key, 231, 90+i*44, 229, 44, name)
    box("itlb", 541, 55, 125, 50, "ITLB", TLB)
    box("icache", 666, 55, 275, 50, "L1 指令缓存")
    wire("M469 79 H540")
    for i, (key, name) in enumerate((("decode", "取指与译码"), ("rename", "重命名与分派"))):
        box(key, 522, 124+i*63, 438, 44, name, CTRL, 18)
    wire("M741 105 V123")
    wire("M741 168 V186")
    wire("M741 231 V266")
    box("rat", 1023, 187, 189, 44, "寄存器映射表")
    wire("M961 209 H1022", True)
    wire("M1117 267 V232")
    out.append(text(1130, 254, "退休", 15, INK))
    box("rob", 16, 267, 1196, 40, "重排序缓冲区  ROB", QUEUE, 18)
    wire("M741 307 V327")

    # One register/forwarding group. The views do not imply disjoint banks.
    out.append(rect(16, 328, 1196, 101, CTRL, BORDER))
    out.append(fit(614, 351, 1160, "物理寄存器与数据转发", 17, 650))
    box("flags", 25, 360, 142, 60, "条件码 NZCV" if arm else "条件码")
    box("gpr", 167, 360, 229, 60, "整数寄存器")
    if sve:
        if "fp" in labels:
            box("fp", 396, 360, 138, 60, "浮点")
        x = 534 if "fp" in labels else 396
        vector_views(x, 360, 978-x, 60, "Vector Registers" if "fp" in labels else "FP / Vector Registers",
                     QUEUE, ("vec", "NEON · V 128 位"), ("sve_rf", "SVE · Z"))
        box("pred", 978, 360, 225, 60, "SVE 谓词 · P")
    else:
        box("fp", 396, 360, 355, 60, "标量浮点")
        box("vec", 751, 360, 452, 60, "NEON · V" if arm else "向量寄存器")
    for x in (97, 285, 514, 736, 938, 1090):
        wire(f"M{x} 429 V454")
    box("intq", 16, 455, 396, 44, "整数调度器", QUEUE, 17)
    box("fpq", 432, 455, 400, 44, "浮点与向量调度器", QUEUE, 17)
    box("memq", 852, 455, 360, 44, "访存调度器", QUEUE, 17)
    bank("alu", 16, 521, 396, "整数算术逻辑单元", "ALU")
    box("mul", 16, 579, 194, 32, "整数乘法", PIPE)
    box("branch", 218, 579, 194, 32, "分支执行", PIPE)
    if sve:
        wire("M632 499 V520")
        vector_views(432, 521, 400, 90, "FP / Vector Pipelines", PIPE,
                     ("vector", "NEON · 128 位"), ("wide", "SVE"))
    else:
        bank("vector", 432, 521, 400, names.get("vector", "浮点与向量执行"), "FP/Vec")
    bank("agu", 852, 521, 360, "地址生成单元", "AGU", "#cfedcf")
    wire("M942 573 V599")
    wire("M1122 573 V599")
    out.append(rect(852, 600, 360, 97, CTRL, BORDER))
    out.append(fit(1032, 623, 350, "加载与存储单元  LSU", 17, 650))
    box("ldq", 861, 632, 171, 56, "加载队列  LQ")
    box("stq", 1032, 632, 171, 56, "存储队列  SQ")
    wire("M1064 698 V724", True)
    box("dtlb", 852, 725, 119, 60, "DTLB", TLB)
    box("dcache", 971, 725, 241, 60, "L1 数据缓存")
    box("l2", 1248, 439, 156, 81, "统一 L2 缓存")
    wire("M1326 521 V567", True)
    box("l3", 1248, 568, 156, 81, "L3 缓存")
    out.append(text(18, 677, "乱序执行引擎", 24, "#165e4e", "start", 700))
    out.append(text(1422, 786, "存储子系统", 22, "#504786", "end", 700))
    out.append(text(18, 735, "~ 表示估算，？表示证据有限。未标数量的模块仅表示功能。", 16, MUTED))
    note = ("NEON / SVE 按位宽分别估算，数值不能相加。V 与 Z 重叠，物理共享方式需另行验证。"
            if sve else "方格表示等效执行通路，不同位宽可复用同一组硬件。")
    out.append(text(18, 767, note, 16, MUTED))
    return frame(1440, 806, spec["title"], out)
