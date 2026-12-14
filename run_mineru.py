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
            # para_start 的契约是「段落/目录条目的首条伪行」（pagedoc.py），
            # toc 块的续行不是段落首行。以前对 toc 每一行都打 True，配合
            # layout.parse_toc 的免聚类判据会让「标题」与「……(1)」各自成独立
            # 视觉行，印刷页码丢失；下游 pend 兜底只是容错，源头在这里改。
            if k == 0:
                row["para_start"] = True
            lines.append(row)
    lines.sort(key=lambda line: (round(line["y0"] / 10), line["x0"]))
    d = {"name": name, "w": w, "h": h, "lines": lines, "regions": regions}
    return pagedoc.stamp(d, pagedoc.producer("mineru", ver), has_confidence=False)


def _layout_bh(pages):
    """与 layout.metrics 同口径的版面行高估计（整行且 >=15 字的行高中位数）。

    去掉 toc 续行的 para_start 后，相邻目录伪行是否被 parse_toc 聚成同一视觉行
    就只剩几何判据（0.6*bh）。这里直接按 layout 的口径估算 bh，避免两处阈值分叉。
    """
    hs = []
    for d in pages:
        W = d["w"]
        for L in d["lines"]:
            if (L["x1"] - L["x0"]) > 0.45 * W and len(L["t"]) >= 15:
                hs.append(L["y1"] - L["y0"])
    return median(hs) if hs else 30.0


def _separate_toc_rows(pages):
    """目录伪行拉开到 > 0.6*bh 的间距，保证去掉续行 para_start 后不被误聚类。

    为什么需要这一步：MinerU 的 index 块按块高均分伪行（0.75*line_h）。实测
    hegel 目录行距 93.0，而 layout 估出的 bh 是 159.2，0.6*bh=95.5——只改
    para_start 会让相邻条目粘连，目录条目与印刷页码一起减少。这里只改伪行的
    y0/y1（保持行高），间距用 0.601*bh 留一点浮点余量，且不越出页底。
    """
    if not pages:
        return
    step = 0.601 * _layout_bh(pages)
    for d in pages:
        H = d["h"]
        groups = {}
        for L in d["lines"]:
            if L.get("region") == "toc":
                groups.setdefault(L.get("block_idx"), []).append(L)
        for grp in groups.values():
            if len(grp) < 2:
                continue
            grp.sort(key=lambda L: L["y0"])
            if grp[1]["y0"] - grp[0]["y0"] >= step:
                continue
            y = grp[0]["y0"]
            h0 = grp[0]["y1"] - grp[0]["y0"]
            for L in grp:
                if y + h0 > H:
                    break
                L["y0"] = round(y, 1)
                L["y1"] = round(min(y + h0, H), 1)
                y += step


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
    _separate_toc_rows(list(result.values()))
    return result


def _read_middle(path):
    try:
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                return json.loads(archive.read("middle_json.json"))
        return jsonio.read(path)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        sys.exit("无法读取 MinerU middle_json（%s）：%s" % (path, exc))


def _middle_full_page_count(doc):
    """MinerU middle_json 里的「全书页数」来源，返回 (页数或 None, 来源说明)。

    真实结构（docvortex.middle 2.0）：
      · metadata.document.page_count 属于**完整源文件**而非本次解析选页
        （docvortex/schema.py DocumentProperties 注释），是首选；
      · extensions.docvortex_layout.pages 是本次解析选中的页面几何，只有
        is_full_document=True（或旧版没有该标记）时才能当全书页数兜底；
        is_full_document=False 说明这是部分解析，不能拿它的页数冒充全书。
    """
    meta = doc.get("metadata") if isinstance(doc, dict) else None
    document = meta.get("document") if isinstance(meta, dict) else None
    n = document.get("page_count") if isinstance(document, dict) else None
    if isinstance(n, int) and not isinstance(n, bool) and n > 0:
        return n, "metadata.document.page_count"
    if doc.get("is_full_document") is False:
        return None, ""
    layout = ((doc.get("extensions") or {}).get("docvortex_layout") or {})
    pages = layout.get("pages") if isinstance(layout, dict) else None
    if isinstance(pages, list) and pages:
        idxs = [p.get("page_idx") for p in pages
                if isinstance(p, dict) and isinstance(p.get("page_idx"), int)]
        if len(idxs) == len(pages):
            return max(idxs) + 1, "extensions.docvortex_layout.pages"
        return len(pages), "extensions.docvortex_layout.pages(长度)"
    return None, ""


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
    full_n, full_src = (None, "")
    if doc is not None:
        doc_pages = {p.get("page_idx", i) + 1 for i, p in enumerate(doc.get("pages") or [])}
        full_n, full_src = _middle_full_page_count(doc)
        if full_n:
            want = set(images) | set(range(1, full_n + 1))
        elif images:
            # 有页图但没有「全书页数」口径：至少能按页图页号校验，但仍无法判定
            # 页图本身是否全本——明确告警，不能静默当成全本。
            want = set(images)
            print("警告：无法校验是否全本（middle_json 没有可信的全书页数来源，"
                  "仅按 pages/ 现有的 %d 页比对）" % len(images))
        else:
            # 两者都拿不到：只能退化到文档自身页数，必须把「无法校验」说清楚。
            want = set(doc_pages)
            print("警告：无法校验是否全本（没有 pages/ 页图，middle_json 也没有"
                  " metadata.document.page_count 或可信全书页数），仅转换文档自身的 %d 页"
                  % len(doc_pages))
    else:
        count = pdf_page_count(a.pdf)
        want = set(range(1, count + 1)) if count else set(images)
        if not count:
            print("警告：无法校验是否全本（读不出 PDF 页数%s）"
                  % ("，仅按 pages/ 现有的 %d 页比对" % len(images) if images else ""))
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
