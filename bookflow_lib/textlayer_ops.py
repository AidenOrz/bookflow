"""bookflow_lib.textlayer_ops — 文字层统计、页数守恒补齐、可用性判定与选源目录列表。"""
import json
import os
import re
import sys

import jsonio
import manifest
import paths

TEXTLAYER_MIN_CJK_PER_PAGE = 50
TEXTLAYER_MIN_AVG_CJK = 50
TEXTLAYER_MIN_PAGE_RATIO = 0.95

TEXTLAYER_MODES = ("verify", "only", "off")

TEXTLAYER_DIR = "ocr_text"
TEXTLAYER_RAW_DIR = "ocr_text_raw"
TEXTLAYER_META = "_textlayer.meta"

OCR_DIRS = ("ocr_layout", "ocr_merged", "ocr_text", "ocr_fix", "ocr")
MINERU_DIRS = ("ocr_merged", "ocr_mineru", "ocr_text", "ocr_layout", "ocr_fix", "ocr")

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def _page_jsons(d):
    """目录下的页级 JSON 文件名（按页序），不含任何非页文件。"""
    return sorted(f for f in os.listdir(d) if f.endswith(".png.json"))


def textlayer_meta(work):
    """读 <work>/ocr_text/_textlayer.meta；不存在或坏了返回 {}。"""
    p = os.path.join(paths.ocr_dir(work, TEXTLAYER_DIR), TEXTLAYER_META)
    if not os.path.exists(p):
        return {}
    try:
        return jsonio.read(p) or {}
    except (ValueError, OSError):
        return {}


def page_cjk(text):
    """一段文本里的汉字数。"""
    return len(_CJK.findall(text or ""))


def textlayer_stats(d):
    """扫 ocr_text/ 现算每页汉字数，返回 SUMMARY 形状的 dict。"""
    pages = with_text = empty = cjk_total = 0
    for f in _page_jsons(d):
        pages += 1
        try:
            doc = jsonio.read(os.path.join(d, f))
        except (ValueError, OSError):
            empty += 1
            continue
        n = page_cjk("".join((L.get("t") or "") for L in (doc.get("lines") or [])))
        cjk_total += n
        if n >= TEXTLAYER_MIN_CJK_PER_PAGE:
            with_text += 1
        elif n == 0:
            empty += 1
    return {"pages": pages, "with_text": with_text, "empty": empty,
            "cjk_total": cjk_total,
            "cjk_per_page": (cjk_total / pages) if pages else 0.0}


def page_image_index(work=None, *, pages_dir=None):
    """<work>/pages/ 下页图的 页号 -> 文件名 索引。"""
    idx = {}
    d = pages_dir if pages_dir is not None else os.path.join(work, "pages")
    if not os.path.isdir(d):
        return idx
    for f in sorted(os.listdir(d)):
        if not f.lower().endswith(".png"):
            continue
        m = re.search(r"(\d+)", f)
        if m:
            idx.setdefault(int(m.group(1)), f)
    return idx


def _page_no(name):
    m = re.search(r"(\d+)", name or "")
    return int(m.group(1)) if m else None


def _norm_page_name(name):
    """把页级 JSON 文件名归一到 p-NNN.png，用于跨目录对页。"""
    m = re.search(r"p-0*(\d+)\.png", name or "")
    return ("p-%03d.png" % int(m.group(1))) if m else name


def _target_page_name(name, index):
    """按 pages/ 里的实际文件名给这一页命名；没有页图时退回 p-NNN.png。"""
    n = _page_no(name)
    if n is not None and n in index:
        return index[n]
    return _norm_page_name(name)


def page_has_text(doc):
    """一页的文字层是否有正文：汉字数达到 TEXTLAYER_MIN_CJK_PER_PAGE 才算。"""
    lines = (doc or {}).get("lines") or []
    return page_cjk("".join((L.get("t") or "") for L in lines)) >= TEXTLAYER_MIN_CJK_PER_PAGE


def copy_usable_pages(src, dst, overwrite=False, include_empty=False, index=None):
    """把 src 里"有正文"的页筛选到 dst，返回筛选出的页数。"""
    os.makedirs(dst, exist_ok=True)
    index = page_image_index(os.path.dirname(os.path.abspath(dst))) if index is None else index
    keep = set()
    n = 0
    for f in _page_jsons(src):
        name = _target_page_name(f, index)
        keep.add(name)
        out = os.path.join(dst, name + ".json")
        if not overwrite and os.path.exists(out):
            n += 1
            continue
        try:
            doc = jsonio.read(os.path.join(src, f))
        except (ValueError, OSError):
            continue
        if not include_empty and not page_has_text(doc):
            continue
        doc["name"] = name
        jsonio.write(out, doc)
        n += 1
    for f in _page_jsons(dst):
        if f[:-5] not in keep:
            os.remove(os.path.join(dst, f))
    return n


def complete_textlayer(work, ocr_src):
    """ocr_text 里还缺的页，从 OCR 结果补齐（**页数守恒是硬要求**）。"""
    dst = paths.ocr_dir(work, TEXTLAYER_DIR)
    raw = paths.ocr_dir(work, TEXTLAYER_RAW_DIR)
    if not (os.path.isdir(raw) and os.path.isdir(dst)):
        return -1
    index = page_image_index(work)
    want = {_page_no(f) for f in _page_jsons(raw)} - {None}
    have = {_page_no(f) for f in _page_jsons(dst)} - {None}
    missing = sorted(want - have)
    if not missing:
        return 0
    for name in (ocr_src, "ocr_layout", "ocr_merged", "ocr"):
        src = paths.ocr_dir(work, name)
        if not (os.path.isdir(src) and _page_jsons(src)):
            continue
        by_no = {}
        for f in _page_jsons(src):
            n = _page_no(f)
            if n is not None:
                by_no.setdefault(n, f)
        n = 0
        for no in missing:
            f = by_no.get(no)
            if not f:
                continue
            doc = jsonio.read(os.path.join(src, f))
            dst_name = _target_page_name(f, index)
            doc["name"] = dst_name
            jsonio.write(os.path.join(dst, dst_name + ".json"), doc)
            n += 1
        if n:
            print("  %d 页没有文字层，用 %s 的识别结果补齐（页数守恒）" % (n, name))
            return n
    return -1


def ensure_textlayer_coverage(a):
    """verify 模式下，ocr_text 里缺的页从 OCR 补回来；补不齐就明确报错。"""
    if getattr(a, "text_layer", "verify") != "verify":
        return
    if not os.path.isdir(paths.ocr_dir(a.work, TEXTLAYER_RAW_DIR)):
        return
    ok, _ = textlayer_state(a.work)
    if not ok:
        return
    if os.path.isdir(paths.ocr_dir(a.work, TEXTLAYER_DIR)):
        complete_textlayer(a.work, "ocr_mineru" if uses_mineru(a) else "ocr_fix")
    got, total = textlayer_coverage(a.work)
    if total and got < total:
        sys.exit("ocr_text 只有 %d/%d 页：缺的页既没有文字层也没有 OCR 结果可补。\n"
                 "  缺页会让成书直接少掉那些页的正文，这里停下而不是静默产出残书。\n"
                 "  先跑 bookflow.py ocr + repair，或加 --text-layer off。"
                 % (got, total))


def textlayer_coverage(work):
    """(已覆盖页数, 原书页数)：ocr_text 与 raw 的页数对比。"""
    raw = paths.ocr_dir(work, TEXTLAYER_RAW_DIR)
    dst = paths.ocr_dir(work, TEXTLAYER_DIR)
    return (len(_page_jsons(dst)) if os.path.isdir(dst) else 0,
            len(_page_jsons(raw)) if os.path.isdir(raw) else 0)


def textlayer_usable(st):
    """判定文字层能不能当正文用。返回 (是否可用, 人话理由)。"""
    if not st or not st.get("pages"):
        return False, "没有产出任何页（文字层为空或 pdftotext 失败）"
    per = float(st.get("cjk_per_page") or 0.0)
    pages = int(st.get("pages") or 1)
    ratio = float(st.get("with_text") or 0) / pages
    if per < TEXTLAYER_MIN_AVG_CJK:
        return False, ("每页平均只有 %.1f 个汉字（阈值 %d）：文字层要么是纯扫描件（实测 0），"
                       "要么只剩页眉/页码（实测 10 汉字/页）"
                       % (per, TEXTLAYER_MIN_AVG_CJK))
    if ratio < TEXTLAYER_MIN_PAGE_RATIO:
        return False, ("只有 %d/%d 页有正文（阈值 %.0f%%）：其余页是扫描图，"
                       "拿文字层当正文会让那些页整页消失"
                       % (st.get("with_text", 0), pages,
                          TEXTLAYER_MIN_PAGE_RATIO * 100))
    return True, ("%d/%d 页有文字，每页平均 %.1f 个汉字"
                  % (st.get("with_text", 0), pages, per))


def textlayer_state(work):
    """文字层现在能不能用：先看 marker，没有 marker 就现扫一遍目录。"""
    meta = textlayer_meta(work)
    if meta:
        return bool(meta.get("usable")), meta.get("reason") or ""
    for name in (TEXTLAYER_DIR, TEXTLAYER_RAW_DIR):
        d = paths.ocr_dir(work, name)
        if os.path.isdir(d) and _page_jsons(d):
            return textlayer_usable(textlayer_stats(d))
    return False, "还没有跑过 textlayer 阶段"


def uses_mineru(a):
    engine = getattr(a, "ocr_engine", "")
    if engine in ("mineru", "rapidocr"):
        return engine == "mineru"
    return manifest.read(a.work)["params"].get("ocr_engine") == "mineru"


def active_dirs(a):
    """按 --text-layer 过滤选源候选目录。"""
    mode = getattr(a, "text_layer", "verify")
    if mode == "only":
        return (TEXTLAYER_DIR,)
    dirs = MINERU_DIRS if uses_mineru(a) else OCR_DIRS
    if mode == "off" or not textlayer_state(a.work)[0]:
        return tuple(d for d in dirs if d != TEXTLAYER_DIR)
    return dirs


def parse_summary(text):
    """从 textlayer.py 的 stdout 里取最后一行 SUMMARY {...}。没有/坏了解析返回 None。"""
    got = None
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("SUMMARY"):
            continue
        try:
            got = json.loads(line[len("SUMMARY"):].strip())
        except ValueError:
            continue
    return got if isinstance(got, dict) else None
