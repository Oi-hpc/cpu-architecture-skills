"""Build an offline CPU report and reproducible figures from a versioned dataset."""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import re
import subprocess

from uarch_figures import draw, esc
from uarch_map import diagram

HERE = Path(__file__).resolve().parent


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def source(path, root):
    return {
        "path": path.relative_to(root).as_posix(),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def series(label, rows, dash=False):
    return dict(label=label, data=sorted(rows, key=lambda pt: pt[0]), dash=dash)


def curve(title, unit, x, groups, **opts):
    return dict(kind="line", title=title, unit=unit, x=x, series=groups, **opts)


def matrix(title, unit, x, rows, cols, data, **opts):
    return dict(kind="heat", title=title, unit=unit, x=x, rows=rows, cols=cols, data=data, **opts)


def bar(title, unit, data, **opts):
    return dict(kind="bars", title=title, unit=unit, data=data, **opts)


def page(key, section, title, intro, figs, findings, origin):
    return dict(
        id=key,
        section=section,
        title=title,
        intro=intro,
        figures=figs,
        findings=findings,
        source=origin,
    )


def table_rows(fig):
    if fig["kind"] == "line":
        for s in fig["series"]:
            for pt in s["data"]:
                yield [s["label"], *pt, *(["", ""] if len(pt) == 2 else [])]
    elif fig["kind"] in ("heat", "dense", "surface"):
        for key, row in zip(fig["rows"], fig["data"]):
            for name, v in zip(fig["cols"], row):
                yield [key, name, v, "", ""]
    elif fig["kind"] == "table":
        for row in fig["data"]:
            for name, v in zip(fig["cols"][1:], row[1:]):
                yield [row[0], name, v, "", ""]
    elif fig["kind"] == "bars":
        for name, v in fig["data"]:
            yield ["", name, v, "", ""]


def render(data, out, pdf=False, png=False):
    if data.get("version") != 1:
        raise ValueError("expected CPU report schema v1")
    pages = data["pages"]
    ids = [p["id"] for p in pages]
    if (
        not pages
        or len(set(ids)) != len(ids)
        or not all(re.fullmatch("[a-z][a-z0-9-]*", k) for k in ids)
    ):
        raise ValueError("invalid or duplicate page identifiers")
    document = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
    sheets, images, rows, nav = [], {}, [], []
    sections = Counter(p["section"] for p in pages)
    for i, p in enumerate(pages, 1):
        key = p["id"]
        label = p["section"] if sections[p["section"]] == 1 else p["title"]
        nav.append(f'<a href="#{key}" title="{esc(p["title"])}">{i:02}  {esc(label)}</a>')
        pieces = []
        specs = p["figures"]
        if not 1 <= len(specs) <= 2:
            raise ValueError("choose one or two figures per page")
        for pos, spec in enumerate(specs, 1):
            name = f"{key}-{pos}"
            kind = spec["kind"]
            if kind == "architecture":
                if set(spec.get("links", {}).values()) - set(ids):
                    raise ValueError("unknown architecture link")
                svg = diagram(spec)
            else:
                svg = draw(spec, len(specs) == 1)
                for row in table_rows(spec):
                    rows.append(
                        [
                            key,
                            name,
                            spec["title"],
                            spec.get("x", ""),
                            *row,
                            spec["unit"],
                            p["source"],
                        ]
                    )
            images[name] = svg
            cap = "" if kind == "architecture" else f'<figcaption>{esc(spec["title"])}</figcaption>'
            tools = f'<button type="button" data-save="{name}">SVG ↓</button>'
            pieces.append(f'<figure id="{name}">{cap}{tools}{svg}</figure>')
        notes = "".join(
            f"<div><strong>{esc(name)}</strong><p>{esc(body)}</p></div>"
            for name, body in p["findings"]
        )
        sheets.append(
            f"""<section id="{key}">
<header><b>{esc(data['platform'])}</b><span>{esc(data['context'])}</span>
<em>{esc(p['section'])}　/　{i:02} · {len(pages):02}</em></header>
<h1>{esc(p['title'])}</h1><p class="intro">{esc(p['intro'])}</p>
<main>{''.join(pieces)}</main><aside>{notes}</aside>
<footer><span>{esc(p['source'])}</span><a href="#{ids[0]}">↑ {esc(data['platform'])}</a></footer>
</section>"""
        )
    assets = HERE / "report_assets"
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(data['platform'])} · 单平台微架构评测</title>
<style>{(assets/'report.css').read_text(encoding='utf-8')}</style>
<body><nav>{''.join(nav)}</nav>{''.join(sheets)}<div id="tipbox" role="status" hidden></div>
<script>{(assets/'report.js').read_text(encoding='utf-8')}</script></body></html>"""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    art = out / "figures"
    art.mkdir()
    (out / "report.html").write_text(html, encoding="utf-8")
    (out / "data.json").write_text(document + "\n", encoding="utf-8")
    with (out / "points.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow("page figure title axis series x value minimum maximum unit source".split())
        writer.writerows(rows)
    for name, svg in images.items():
        (art / (name + ".svg")).write_text(svg, encoding="utf-8")
    if pdf or png:
        subprocess.run(
            ["node", str(assets / "export.cjs"), str(out.resolve()), str(int(pdf)), str(int(png))],
            check=True,
        )
    print(f"{len(pages)} pages, {len(images)} figures, {len(rows)} cells -> {out/'report.html'}")


def options(parser):
    parser.add_argument("--out", required=True, type=Path, help="new output directory")
    parser.add_argument(
        "--pdf", action="store_true", help="print with Node Playwright and Chromium"
    )
    parser.add_argument(
        "--png", action="store_true", help="export high resolution PNG in addition to SVG"
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--input", type=Path, help="previous report data.json")
    src.add_argument("--profile", type=Path, help="profile.py result directory")
    ap.add_argument("--name", help="optional display name for a native profile")
    options(ap)
    args = ap.parse_args()
    if args.profile:
        from uarch_profile import adapt

        data = adapt(args.profile, args.name)
    else:
        data = read(args.input)
    render(data, args.out, args.pdf, args.png)


if __name__ == "__main__":
    main()
