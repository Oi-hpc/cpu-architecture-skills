"""Dependency-free SVG plots for a single CPU. None is an unmeasured value."""
from html import escape
from math import ceil, floor, isfinite, log2, log10


INK, MUTED, GRID = "#122e43", "#46647a", "#dbe4e9"
COLORS = ("#087c79", "#c3592c", "#4060b2", "#8b488d", "#907115", "#22577c")
FONT = "Segoe UI,Microsoft YaHei,Noto Sans CJK SC,sans-serif"


def esc(value):
    return escape(str(value), quote=True)


def number(value):
    if not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError("expected a finite number")
    return value


def fmt(v):
    return f"{v:,.3f}".rstrip("0").rstrip(".")


def text(x, y, label, size=15, color=INK, anchor="start", weight=400):
    return (
        f'<text x="{x:g}" y="{y:g}" text-anchor="{anchor}" fill="{color}" '
        f'font-size="{size}" font-weight="{weight}">{esc(label)}</text>'
    )


def rect(x, y, w, h, fill, more=""):
    return f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" fill="{fill}" {more}/>'


def line(x, y, u, v, color=GRID, more=""):
    return f'<path d="M{x:g} {y:g}L{u:g} {v:g}" fill="none" stroke="{color}" {more}/>'


def mark(msg, body):
    return f'<g tabindex="0" data-tip="{esc(msg)}"><title>{esc(msg)}</title>{body}</g>'


def frame(w, h, title, shapes):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{esc(title)}" '
        f'viewBox="0 0 {w} {h}" width="{w}" height="{h}" font-family="{FONT}">'
        f'<title>{esc(title)}</title>{rect(0,0,w,h,"white")}' + "".join(shapes) + "</svg>"
    )


def ticks(lo, hi, count=5):
    if lo == hi:
        hi = lo + 1
    step = (hi - lo) / count
    unit = 10 ** floor(log10(step))
    step = next(k for k in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10) if k * unit >= step) * unit
    return [i * step for i in range(floor(lo / step), ceil(hi / step) + 1)]


def series_points(s):
    prev = None
    for pt in s["data"]:
        if len(pt) not in (2, 4):
            raise ValueError("expected [x,y] or [x,y,min,max]")
        x, y = pt[:2]
        number(x)
        if prev is not None and prev >= x:
            raise ValueError("duplicate or unsorted sweep")
        prev = x
        if y is None and len(pt) == 2:
            yield x, None, None, None
            continue
        lo, hi = pt[2:] or [y, y]
        if not number(lo) <= number(y) <= number(hi):
            raise ValueError("range must contain the median")
        yield x, y, lo, hi


def lines(fig, w, h):
    a, z, t, b = 73, w - 32, 94, h - 63
    curves = [(s, list(series_points(s))) for s in fig["series"]]
    all_x = sorted(set(x for _, pts in curves for x, *_ in pts))
    if not all_x:
        raise ValueError("empty plot")
    log = fig.get("log", False)
    if log and min(all_x) <= 0:
        raise ValueError("log axis requires positive values")
    axis = log2 if log else float
    ext = [v for _, pts in curves for _, _, lo, hi in pts if lo is not None for v in (lo, hi)]
    if not ext:
        raise ValueError("plot has no measurements")
    yt = ticks(min(0, *ext) if not fig.get("zoom") else min(ext), max(ext))
    x0, x1 = axis(all_x[0]), axis(all_x[-1])

    def X(v):
        return a + (z - a) * ((axis(v) - x0) / (x1 - x0) if x1 != x0 else 0.5)

    def Y(v):
        return b - (b - t) * (v - yt[0]) / (yt[-1] - yt[0])

    out = [
        text(a, 76, fig["unit"], 14, MUTED),
        text((a + z) / 2, h - 10, fig["x"], 15, MUTED, "middle"),
    ]
    for v in yt:
        out += [line(a, Y(v), z, Y(v)), text(a - 9, Y(v) + 5, fmt(v), 14, MUTED, "end")]
    xt = fig.get("ticks", all_x)
    last = -1000
    for i, v in enumerate(xt):
        if not all_x[0] <= v <= all_x[-1]:
            continue
        pos = X(v)
        if i and i != len(xt) - 1 and (pos - last < 45 or X(xt[-1]) - pos < 45):
            continue
        label = (
            fmt(v / 1024) + "K"
            if v >= 1024 and v % 1024 == 0
            else (f"{v:.1f}" if not float(v).is_integer() else fmt(v))
        )
        out += [line(pos, t, pos, b, "#eff3f6"), text(pos, b + 24, label, 14, MUTED, "middle")]
        last = pos
    for lo, hi, label in fig.get("bands", []):
        if not all_x[0] <= lo <= hi <= all_x[-1]:
            raise ValueError("marker outside sweep")
        pos = (X(lo) + X(hi)) / 2
        out += [
            rect(X(lo), t, max(X(hi) - X(lo), 2), b - t, "#f9d288", 'opacity=".5"'),
            line(pos, t, pos, b, "#b7751b", 'stroke-dasharray="4 4"'),
            text(max(a + 235, min(z - 65, pos)), t - 18, label, 14, "#92520b", "middle", 650),
        ]
    for i, (s, pts) in enumerate(curves):
        c = COLORS[i % len(COLORS)]
        lx = 16 + (i % 3) * (w - 25) / 3
        ly = 20 + (i // 3) * 24
        dash = 'stroke-dasharray="7 4"' if s.get("dash") else ""
        seg = [
            line(lx, ly - 4, lx + 24, ly - 4, c, 'stroke-width="3" ' + dash),
            text(lx + 30, ly, s["label"], 15, INK, "start", 600),
        ]
        run = []

        def trace():
            if not run:
                return
            if any(p[2] != p[3] for p in run):
                xy = [(X(p[0]), Y(p[3])) for p in run] + [(X(p[0]), Y(p[2])) for p in reversed(run)]
                seg.append(
                    '<polygon points="'
                    + " ".join(f"{x:.2f},{y:.2f}" for x, y in xy)
                    + f'" fill="{c}" opacity=".12"/>'
                )
            coords = " ".join(f"{X(x):.2f},{Y(y):.2f}" for x, y, _, _ in run)
            seg.append(
                f'<polyline points="{coords}" stroke-width="2.7" stroke="{c}" fill="none" stroke-linejoin="round" {dash}/>'
            )
            run.clear()

        for pt in pts:
            if pt[1] is not None:
                run.append(pt)
            else:
                trace()
        trace()
        for x, y, lo, hi in pts:
            if y is None:
                continue
            extra = f"  [{fmt(lo)}, {fmt(hi)}]" if lo != hi else ""
            seg.append(
                mark(
                    f'{s["label"]} · {fmt(x)} → {fmt(y)} {fig["unit"]}{extra}',
                    f'<circle cx="{X(x):.2f}" cy="{Y(y):.2f}" r="4" stroke="white" stroke-width="1.2" fill="{c}"/>',
                )
            )
        out.append(f'<g class="curve">{"".join(seg)}</g>')
    return out


def heat(fig, w, h):
    cols, rows, cells = fig["cols"], fig["rows"], fig["data"]
    if (
        len(cols) != len(set(cols))
        or len(rows) != len(set(rows))
        or len(rows) != len(cells)
        or any(len(r) != len(cols) for r in cells)
    ):
        raise ValueError("invalid matrix labels or shape")
    vs = [number(v) for r in cells for v in r if v is not None]
    lo, hi = fig.get("scale", (min(vs), max(vs)))
    if lo > min(vs) or hi < max(vs):
        raise ValueError("matrix color scale clips data")
    colors = ("#ecf6f2", "#bce0d6", "#77c3b7", "#369d99", "#197d81", "#125663", "#13394c")
    if fig.get("reverse"):
        colors = colors[::-1]
    x, y = fig.get("margin", 106), 75
    dx, dy = (w - x - 12) / len(cols), (h - y - 45) / len(rows)
    out = [text(14, 20, fig["unit"], 15, MUTED), text(w - 14, 20, fig["x"], 15, INK, "end", 600)]
    for j, k in enumerate(cols):
        out.append(text(x + (j + 0.5) * dx, y - 12, k, 14, MUTED, "middle", 600))
    for i, (key, row) in enumerate(zip(rows, cells)):
        out.append(text(x - 12, y + (i + 0.5) * dy + 5, key, 14, MUTED, "end", 600))
        for j, v in enumerate(row):
            u, d = x + j * dx, y + i * dy
            level = 0 if v is None or hi == lo else round((v - lo) / (hi - lo) * 6)
            bg = colors[level] if v is not None else "#f0f3f6"
            fg = (
                "#93a6b1"
                if v is None
                else "white"
                if (level if not fig.get("reverse") else 6 - level) >= 4
                else INK
            )
            lab = "–" if v is None else f'{v:.{fig.get("precision",2)}f}'
            out.append(
                mark(
                    f"{key} · {cols[j]} → " + ("未测" if v is None else fmt(v) + " " + fig["unit"]),
                    rect(u, d, dx - 2, dy - 2, bg)
                    + text(
                        u + dx * 0.5,
                        d + dy * 0.5 + 5,
                        lab,
                        min(15, dx / 3.8, dy * 0.6),
                        fg,
                        "middle",
                        550,
                    ),
                )
            )
    out.append(text(x, h - 12, fmt(lo), 13, MUTED))
    for i, c in enumerate(colors):
        out.append(rect(x + 46 + i * 18, h - 23, 18, 11, c))
    out += [
        text(x + 178, h - 12, fmt(hi), 13, MUTED),
        text(w - 14, h - 12, fig.get("note", "灰色表示缺测"), 13, MUTED, "end"),
    ]
    return out


def bars(fig, w, h):
    rows = fig["data"]
    mn = min(0, *(number(v) for _, v in rows))
    mx = max(0, *(v for _, v in rows))
    a, b = fig.get("margin", 142), w - 65
    step = (h - 55) / len(rows)
    scale = (b - a) / (mx - mn or 1)
    zero = a - mn * scale
    out = [text(12, 23, fig["unit"], 15, MUTED), line(zero, 40, zero, h - 9)]
    for i, (lab, v) in enumerate(rows):
        y = 42 + (i + 0.5) * step
        wid = abs(v * scale)
        c = COLORS[1 if v < 0 else 0]
        height = min(24, step * 0.59)
        out.append(text(a - 12, y + 5, lab, 15, INK, "end"))
        out.append(
            mark(
                lab + " · " + fmt(v) + " " + fig["unit"],
                rect(min(zero, zero + v * scale), y - height / 2, wid, height, c),
            )
        )
        out.append(text(max(zero, zero + v * scale) + 7, y + 5, fmt(v), 14, INK, "start", 600))
    return out


def dense(fig, w, h):
    """Matrix for independent store/load offsets. Never interpolate unmeasured cells."""
    xs, ys = fig["cols"], fig["rows"]
    values = fig["data"]
    if (
        len(xs) != len(set(xs))
        or len(ys) != len(set(ys))
        or len(ys) != len(values)
        or any(len(row) != len(xs) for row in values)
    ):
        raise ValueError("invalid dense matrix")
    vs = [number(v) for row in values for v in row if v is not None]
    lo, hi = fig.get("scale", (min(vs), max(vs)))
    if min(vs) < lo or max(vs) > hi:
        raise ValueError("heatmap scale excludes values")
    colors = [
        "#e0f3ee",
        "#a1dcd4",
        "#55b1b1",
        "#206986",
        "#6c5598",
        "#b04e67",
        "#de6c38",
        "#92212c",
    ]
    a, t, b, z = 55, 49, h - 43, w - 48
    dx, dy = (z - a) / len(xs), (b - t) / len(ys)
    out = [text(15, 18, fig["unit"], 14, MUTED), text(z, 18, fig["x"], 14, INK, "end")]
    for i, row in enumerate(values):
        for j, v in enumerate(row):
            c = "#cdd3d6" if v is None else colors[round((v - lo) / (hi - lo or 1) * 7)]
            msg = f"S +{ys[i]} / L +{xs[j]} · " + ("缺测" if v is None else fmt(v))
            out.append(
                f'<rect x="{a+j*dx:.2f}" y="{t+i*dy:.2f}" width="{dx+.05:.2f}" height="{dy+.05:.2f}" fill="{c}" data-tip="{esc(msg)}"/>'
            )
    for j, v in enumerate(xs):
        if v % 8 == 0:
            out.append(text(a + dx * j, t - 8, str(v), 13, MUTED, "middle"))
            if v % 16 == 0:
                out.append(line(a + dx * j, t, a + dx * j, b, "#193341", 'opacity=".42"'))
    for i, v in enumerate(ys):
        if v % 8 == 0:
            out.append(text(a - 7, t + dy * i + 4, str(v), 13, MUTED, "end"))
            if v % 16 == 0:
                out.append(line(a, t + dy * i, z, t + dy * i, "#193341", 'opacity=".42"'))
    out += [text(a, b + 28, fmt(lo), 13, MUTED), text(a + 220, b + 28, fmt(hi), 13, MUTED)]
    for i, c in enumerate(colors):
        out.append(rect(a + 50 + i * 20, b + 17, 20, 11, c))
    out.append(text(z, b + 28, "灰色为缺测", 13, MUTED, "end"))
    return out


def table(fig, w, h):
    cols = fig["cols"]
    if len(cols) < 2 or any(len(row) != len(cols) for row in fig["data"]):
        raise ValueError("bad comparison table")
    top = 15
    dy = (h - 35) / (1 + len(fig["data"]))
    widths = fig.get("widths", [1.0 / len(cols)] * len(cols))
    if len(widths) != len(cols) or abs(1 - sum(widths)) > 1e-6:
        raise ValueError("bad column widths")
    out = []
    for i, row in enumerate([cols] + fig["data"]):
        u = 0
        y = top + i * dy
        out.append(
            rect(0, y, w, dy, "#164059" if i == 0 else "#eef5f6" if i % 2 == 0 else "#ffffff")
        )
        for j, v in enumerate(row):
            out.append(
                text(
                    u + 12,
                    y + dy / 2 + 6,
                    v,
                    17,
                    "white" if not i else INK,
                    "start",
                    650 if not i or not j else 400,
                )
            )
            u += w * widths[j]
        out.append(line(0, y + dy, w, y + dy))
    return out


def surface(fig, w, h):
    """Orthographic wire surface on the actual log2 coordinates, no bridging holes."""
    xs, ys, cells = fig["cols"], fig["rows"], fig["data"]
    if len(cells) != len(ys) or any(len(r) != len(xs) for r in cells):
        raise ValueError("wrong surface dimensions")
    for axis in (xs, ys):
        if len(axis) < 2 or min(axis) <= 0 or list(axis) != sorted(set(axis)):
            raise ValueError("surface axes must be increasing and positive")
    values = [number(v) for r in cells for v in r if v is not None]
    hi = max(1, ceil(max(values)))
    lo = min(0, floor(min(values)))

    def xy(i, j, value):
        x = log2(xs[j] / xs[0]) / log2(xs[-1] / xs[0])
        y = log2(ys[i] / ys[0]) / log2(ys[-1] / ys[0])
        return (105 + (w - 390) * x + 200 * y, h - 60 - 98 * y - 195 * (value - lo) / (hi - lo))

    plots = [
        text(8, 19, fig["unit"], 15, MUTED),
        text(w / 2, h - 8, fig["x"], 15, INK, "middle", 600),
        text(w - 15, 45, fig.get("row_label", "静态分支数"), 15, MUTED, "end"),
    ]
    for v in range(lo, hi + 1) if hi - lo <= 8 else ticks(lo, hi):
        x, y = xy(0, 0, v)
        plots.extend(
            [
                text(x - 12, y + 5, fmt(v), 14, MUTED, "end"),
                line(x, y, *xy(-1, 0, v)),
                line(*xy(-1, 0, v), *xy(-1, -1, v)),
            ]
        )
    for j, v in enumerate(xs):
        x, y = xy(0, j, lo)
        plots.extend([line(x, y, *xy(-1, j, lo)), text(x, y + 21, fmt(v), 14, MUTED, "middle")])
    for i in reversed(range(len(ys))):
        x, y = xy(i, -1, lo)
        plots.extend([line(*xy(i, 0, lo), x, y), text(x + 12, y + 5, ys[i], 14, INK, "start", 550)])
    for i in reversed(range(len(ys))):
        pts = []
        for j, v in enumerate(cells[i]):
            if v is None:
                continue
            x, y = xy(i, j, v)
            if j and cells[i][j - 1] is not None:
                plots.append(
                    line(x, y, *xy(i, j - 1, cells[i][j - 1]), "#12686d", 'stroke-width="2"')
                )
            if i + 1 < len(ys) and cells[i + 1][j] is not None:
                plots.append(line(x, y, *xy(i + 1, j, cells[i + 1][j]), "#5e9394"))
                if j and cells[i][j - 1] is not None and cells[i + 1][j - 1] is not None:
                    idx = [(i, j - 1), (i, j), (i + 1, j), (i + 1, j - 1)]
                    coords = " ".join("%.2f,%.2f" % xy(a, b, cells[a][b]) for a, b in idx)
                    c = ["#c1ece4", "#6fc6ba", "#308f98", "#4077a1", "#475c95"][
                        max(0, min(4, round(v * 4 / hi)))
                    ]
                    plots.append(
                        f'<polygon points="{coords}" fill="{c}" opacity=".85" stroke="#286476"/>'
                    )
            pts.append(
                mark(
                    f'{ys[i]} × {xs[j]} · {fmt(v)} {fig["unit"]}',
                    f'<circle cx="{x:.2f}" cy="{y:.2f}" r="4" stroke="white" fill="{INK}"/>',
                )
            )
        plots.extend(pts)
    return plots


def draw(fig, wide=False):
    w, h = (1152, 413) if wide else (555, 413)
    shapes = {
        "line": lines,
        "heat": heat,
        "bars": bars,
        "dense": dense,
        "table": table,
        "surface": surface,
    }[fig["kind"]](fig, w, h)
    return frame(w, h, fig["title"], shapes)
