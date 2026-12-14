"""MinerU standard 独立进程识别，或将已有 middle_json 转成带版面的页级 JSON。"""
import argparse
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
import tempfile
import zipfile

from PIL import Image

import jsonio
import pagedoc
import stdio
from bookflow_lib.env import detect_mineru, pdf_page_count
from bookflow_lib.textlayer_ops import page_image_index


REGION_MAP = {
    "doc_title": "doc_title", "paragraph_title": "paragraph_title", "title": "paragraph_title",
    "text": "text", "list": "text", "ref_text": "text",
    "page_footnote": "footnote", "footnote": "footnote",
    "footer": "footer", "page_footer": "footer", "header": "header", "page_header": "header",
    "page_number": "number", "number": "number", "image": "figure", "figure": "figure",
    "image_caption": "figure_title", "table_caption": "table_title",
    "image_footnote": "vision_footnote", "table_footnote": "vision_footnote",
    "table": "table", "equation": "display_formula", "interline_equation": "display_formula",
    "index": "toc",
}
TOC_END = re.compile(r"[（(\[【]?\s*\d{1,4}\s*[)）\]】]?\s*$")
TOC_PAGE = re.compile(r"^[.…．·\s]*" + TOC_END.pattern)
SENT_END = re.compile(r"[。！？；…”」』!?](?!\s*[*\\①-⑳㉑-㉟⁰¹²³⁴-⁹。！？；，、…”」』）)】》])")


def flatten_text(node):
    if isinstance(node, str):
        text = re.sub(r"<[^>]+>", " ", node) if "<" in node else node
        return text.replace(r"\*", "*")
    if isinstance(node, list):
        return "".join(map(flatten_text, node))
    if not node or node.get("type") == "image_body":
        return ""
    return flatten_text(node.get("content"))


def block_segments(b):
    """目录按顶层 text 分条，独立页码并回尚无页码的条目。"""
    content = b.get("content") or []
    parts = [content]
    if b["type"] == "index" and isinstance(content, list):
        entries = [c for c in content if isinstance(c, dict) and c.get("type") == "text"]
        if len(entries) > 1:
            parts = entries
    out = []
    for part in parts:
        text = re.sub(r"[ \t]+", " ", flatten_text(part)).strip()
        if out and TOC_PAGE.match(text) and not TOC_END.search(out[-1]):
            out[-1] += " " + text
        elif text:
            out.append(text)
    return out


def _estimate_line_h(blocks, H):
    default = max(24.0, H / 38.0)
    singles = []
    for b in blocks:
        if b["type"] not in ("text", "list", "ref_text", "paragraph_title", "page_footnote"):
            continue
        box = b["bbox"]
        h = (box[3] - box[1]) * H
        if 0.4 * default <= h <= 1.8 * default and 4 <= len(flatten_text(b).strip()) <= 36:
            singles.append(h)
    return median(singles) if len(singles) >= 3 else default


def split_lines(text, est_lines=1):
    """按估算行长找句末；注号与右标点留在原句。"""
    text = text.strip()
    if est_lines <= 1 or len(text) <= 12:
        return [text] if text else []
    target = max(8, len(text) // est_lines)
    parts, start = [], 0
    for m in SENT_END.finditer(text):
        if m.end() - start >= target:
            parts.append(text[start:m.end()].strip())
            start = m.end()
    if start < len(text):
        parts.append(text[start:].strip())
    return parts


def _page_doc(name, w, h, blocks, ver):
    line_h = _estimate_line_h(blocks, h)
    lines, regions = [], []
    for bi, b in enumerate(blocks):
        cls = REGION_MAP.get(b["type"], "text")
        x0, y0, x1, y1 = (round(v * scale, 1) for v, scale in zip(b["bbox"], (w, h, w, h)))
        regions.append({"x0": x0, "y0": y0, "x1": x1, "y1": y1, "cls": cls, "s": 1.0})
        parts = block_segments(b)
        if not parts:
            continue
        if cls not in ("toc", "footnote"):
            parts = split_lines(parts[0], max(1, round((y1 - y0) / line_h)))
        band = (y1 - y0) / len(parts)
        if cls == "toc":
            band = max(band, 0.75 * line_h)
        for k, text in enumerate(parts):
            top = round(y0 + band * k, 1)
            bottom = top + min(band, line_h) if cls == "toc" else y0 + band * (k + 1)
            row = {"x0": x0, "x1": x1, "y0": top, "y1": round(bottom, 1),
                   "t": text, "s": 1.0, "region": cls, "r": 1.0, "block_idx": bi}
            if k == 0 or cls == "toc":
                row["para_start"] = True
            lines.append(row)
    lines.sort(key=lambda line: (round(line["y0"] / 10), line["x0"]))
    d = {"name": name, "w": w, "h": h, "lines": lines, "regions": regions}
    return pagedoc.stamp(d, pagedoc.producer("mineru", ver), has_confidence=False)


def convert(doc, pages_dir=None, limit_pages=0):
    """返回 {从 1 开始的页号: pagedoc}。优先对齐渲染页图的文件名和实际像素尺寸。"""
    images = page_image_index(pages_dir=pages_dir) if pages_dir else {}
    layout = doc.get("extensions", {}).get("docvortex_layout", {})
    sizes = {p.get("page_idx", i) + 1: p for i, p in enumerate(layout.get("pages", []))}
    ver = doc.get("metadata", {}).get("producer", {}).get("version", "4.4.4")
    result = {}
    for i, page in enumerate(doc["pages"]):
        no = page.get("page_idx", i) + 1
        if limit_pages and no > limit_pages:
            continue
        name = images.get(no, "p-%03d.png" % no)
        if no in images:
            with Image.open(os.path.join(pages_dir, name)) as im:
                w, h = im.size
        elif no in sizes:
            w, h = (round(sizes[no][key] * 300 / 72) for key in ("width_pt", "height_pt"))
        else:
            raise ValueError("第 %d 页没有页图或 PDF 页面尺寸" % no)
        result[no] = _page_doc(name, w, h, page["blocks"], ver)
    return result


def _read_middle(path):
    try:
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                return json.loads(archive.read("middle_json.json"))
        return jsonio.read(path)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        sys.exit("无法读取 MinerU middle_json（%s）：%s" % (path, exc))


def _parse(a):
    kit = a.mineru_kit or detect_mineru()["kit"]
    if not kit:
        sys.exit("找不到 mineru-kit，请指定 --mineru-kit 或 BOOKFLOW_MINERU_KIT")
    span = "1-%d" % a.limit_pages if a.limit_pages else "all"
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run([kit, "parse", "-p", span, "-f", "middle_json", "--tier", "standard",
                            "-o", tmp, a.pdf], check=False)
        for p in sorted(Path(tmp).rglob("*.json")):
            try:
                doc = jsonio.read(p)
            except (ValueError, OSError):
                continue
            if isinstance(doc, dict) and isinstance(doc.get("pages"), list):
                return doc
        rc = getattr(r, "returncode", 0)
        if rc not in (0, None):
            sys.exit("MinerU 解析失败（退出码 %s）且未产出有效 middle_json" % rc)
    sys.exit("MinerU 未产出有效 middle_json")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--pdf")
    src.add_argument("--from-middle-json", type=Path, help="离线转换 middle_json 文件或含它的 MinerU ZIP")
    ap.add_argument("--pages")
    ap.add_argument("--dst", required=True)
    ap.add_argument("--mineru-kit")
    ap.add_argument("--limit-pages", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    doc = _read_middle(a.from_middle_json) if a.from_middle_json else None
    images = page_image_index(pages_dir=a.pages) if a.pages else {}
    if doc is not None:
        doc_pages = {p.get("page_idx", i) + 1 for i, p in enumerate(doc.get("pages") or [])}
        want = set(images) if images else doc_pages
    else:
        count = pdf_page_count(a.pdf)
        want = set(range(1, count + 1)) if count else set(images)
    if a.limit_pages:
        want = {no for no in want if no <= a.limit_pages}
    targets = (Path(a.dst) / (images.get(no, "p-%03d.png" % no) + ".json") for no in want)
    if not a.force and want and all(p.is_file() for p in targets):
        print("MinerU 已覆盖 %d 页，跳过" % len(want))
        return
    result = convert(doc if doc is not None else _parse(a), a.pages, a.limit_pages)
    if not result or want - result.keys():
        sys.exit("MinerU 产出不完整，缺页：%s（--from-middle-json 仅适用于全本产物）"
                 % sorted(want - result.keys()))
    for d in result.values():
        pagedoc.write(os.path.join(a.dst, d["name"] + ".json"), d)
    print("MinerU standard：%d 页 -> %s" % (len(result), a.dst))


if __name__ == "__main__":
    stdio.utf8_stdio()
    main()
