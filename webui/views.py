"""webui.views — 裁决/QA/报告/图示投影、PDF 探测与参数/命令行组装。"""
import argparse
import hashlib
import math
import os
import posixpath
import re
import shutil
import subprocess
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import decisions as dec  # noqa: E402
import jsonio            # noqa: E402
import lease as lease_mod  # noqa: E402
import manifest as mf    # noqa: E402
import paths             # noqa: E402
import runs              # noqa: E402
import runtime_guard     # noqa: E402
from decisions_core.schema import is_active_pending, is_invalid  # noqa: E402

from webui.jobs import BOOKFLOW, PY, _server_attr, preset_of  # noqa: E402

QA_LIST_CAPS = {"para_issues": 60, "short_lines": 40, "low_score": 40,
                "cross_page_sample": 40}

QA_LEVELS = {
    "EMPTY_PAGE": "error", "SPARSE_PAGE": "error",
    "LOW_SCORE": "warn", "SHORT_LINE": "warn",
    "断句被切开": "warn", "疑似连读": "warn",
}

QA_LOWER_BOUND_KINDS = ("SHORT_PARA", "DUP_PARA", "NO_END_PUNCT",
                        "断句被切开", "疑似连读")

RERUN_PARAM_KEYS = ("dpi", "procs", "device", "model", "ocr_engine", "mineru_tier", "mineru_ocr_mode", "toc_depth",
                    "text_layer", "conservative_fix", "clean_typography", "no_layout", "limit_pages")


def _load_decisions(run_root):
    p = paths.decisions_path(run_root)
    if not os.path.exists(p):
        return None, p
    try:
        return dec.read(p), p
    except (ValueError, OSError):
        return None, p


def _lease_conflict_of(run_root, token):
    """有活跃租约且 token 不匹配 -> 冲突 dict；否则 None（含裁决表读不出来）。"""
    doc, _p = _load_decisions(run_root)
    if doc is None:
        return None
    return lease_mod.check(doc, token)


def _diff_of(A, B):
    """字符级差异段（opcode 口径，前端照它渲染高亮，不再自己算）。

    任一侧为空（如 QA 低置信/可疑短行无 B 候选）时返回空数组，避免
    SequenceMatcher 生成覆盖整行的伪 delete/insert 导致候选全文被划删除线。
    """
    a_text = A or ""
    b_text = B or ""
    if not a_text or not b_text:
        return []
    from difflib import SequenceMatcher
    sm = SequenceMatcher(None, a_text, b_text, autojunk=False)
    out = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        out.append({"op": "replace" if (tag == "replace") else
                    ("delete" if tag == "delete" else "insert"),
                    "a": a_text[i1:i2], "b": b_text[j1:j2],
                    "i1": i1, "i2": i2, "j1": j1, "j2": j2})
    return out


def _suggestion_of(e):
    m = re.search("「([^」]{1,8})」→「([^」]{1,8})」", e.get("note") or "")
    return ("%s→%s" % (m.group(1), m.group(2))) if m else ""


def _item_view(run_root, run_id, e):
    y0 = e.get("y0")
    crop = ""
    if y0 is not None and e.get("page"):
        crop = "/api/runs/%s/crop?page=%s&y0=%s" % (
            urllib.parse.quote(run_id), urllib.parse.quote(str(e.get("page"))),
            urllib.parse.quote(dec.fmt_y(y0)))
    page_url = ""
    if e.get("page"):
        page_url = "/api/runs/%s/page?page=%s" % (
            urllib.parse.quote(run_id), urllib.parse.quote(str(e.get("page"))))
    return {"key": e.get("key"), "page": e.get("page"), "y0": y0,
            "A": e.get("A") or "", "B": e.get("B") or "",
            "verdict": e.get("verdict") or "?", "replacement": e.get("replacement"),
            "status": e.get("status") or "pending", "note": e.get("note") or "",
            "diff": _diff_of(e.get("A"), e.get("B")),
            "occ": e.get("occ") or None,
            "need_line_confirm": bool(e.get("need_line_confirm")),
            "by": e.get("by") or "", "at": e.get("at") or "",
            "level": e.get("level") or "L1",
            "history": e.get("history") or [],
            "conflict_locked": bool(e.get("conflict_locked")),
            "crop_url": crop, "page_url": page_url}


def decisions_view(run_root, run_id, only="eyes"):
    doc, path = _load_decisions(run_root)
    if doc is None:
        return {"total": 0, "pending": 0, "stats": {}, "groups": [], "unlocated": [],
                "kind_counts": {"eyes": 0, "noise": 0, "unlocated": 0, "all": 0},
                "revision": 0, "missing": True,
                "lease": lease_mod.state({}),
                "collab": dec.collab_stats({}),
                "path": mf.rel(run_root, path) if path else ""}
    import make_table as mt
    items = doc.get("decisions") or []
    stats = {"A": 0, "B": 0, "C": 0, "?": 0}
    for e in items:
        v = e.get("verdict") or "?"
        stats[v] = stats.get(v, 0) + 1

    groups, unlocated = {}, []
    kind_counts = {"eyes": 0, "noise": 0, "unlocated": 0, "all": 0}
    for e in items:
        if is_invalid(e):
            continue
        kind = mt.classify(e)
        if kind == "same":
            continue
        if kind == "unlocated":
            kind_counts["unlocated"] += 1
            y0 = e.get("y0")
            unlocated.append({
                "key": e.get("key"), "page": e.get("page"), "y0": y0,
                "suggestion": _suggestion_of(e) or mt.group_of(e),
                "why": e.get("note") or "",
                "verdict": e.get("verdict") or "?",
                "replacement": e.get("replacement"),
                "status": e.get("status") or "pending",
                "need_line_confirm": bool(e.get("need_line_confirm")),
                "by": e.get("by") or "", "at": e.get("at") or "",
            })
            continue
        if kind in ("eyes", "noise"):
            kind_counts[kind] += 1
        if only != "all" and kind != only:
            continue
        g = mt.group_of(e)
        groups.setdefault(g, []).append(e)
    kind_counts["all"] = kind_counts["eyes"] + kind_counts["noise"] + kind_counts["unlocated"]

    out = []
    for g, rows in groups.items():
        out.append({"group": g, "count": len(rows), "items": [
            _item_view(run_root, run_id, e) for e in rows]})
    out.sort(key=lambda x: -x["count"])
    return {"total": len(items),
            "pending": sum(1 for e in items if is_active_pending(e)),
            "stats": stats, "kind_counts": kind_counts,
            "groups": out, "unlocated": unlocated,
            "source": doc.get("source") or {},
            "revision": dec.revision_of(doc),
            "lease": lease_mod.state(doc),
            "collab": dec.collab_stats(doc),
            "missing": False, "path": mf.rel(run_root, path)}


def _has_pages(d):
    return bool(d) and os.path.isdir(d) and any(
        f.endswith(".png.json") for f in os.listdir(d))


def _bf_args(run_root):
    """造一个与 CLI 默认值同源、且继承 manifest.params 的 args 命名空间。"""
    import bookflow
    params = mf.read_params(run_root)
    return bookflow.build_args(
        work=run_root,
        ocr_src="",
        text_layer=params.get("text_layer") or "verify",
        ocr_engine="auto",
    )


def _apply_target(run_root):
    """回填目标目录 + 为什么选它。返回 (路径, 人话理由, 是否需要人确认)。"""
    from bookflow_lib.sources import resolve_for_run
    from bookflow_lib.textlayer_ops import MINERU_DIRS, OCR_DIRS, TEXTLAYER_DIR, uses_mineru

    try:
        res = resolve_for_run(run_root)
    except Exception:
        res = None
    if res and res.ok and res.chosen_dir and _has_pages(res.chosen_dir):
        return res.chosen_dir, "优先级最高的正文源（layout --force 也会读它）", res.chosen_name == "ocr_layout"
    work = paths.work_dir(run_root)
    args = _bf_args(run_root)
    tl_mode = getattr(args, "text_layer", "verify") or "verify"
    if tl_mode == "only":
        fallback = (TEXTLAYER_DIR,)
    else:
        base = MINERU_DIRS if uses_mineru(args) else OCR_DIRS
        fallback = tuple(d for d in base if d != "ocr_layout" and (tl_mode != "off" or d != TEXTLAYER_DIR))
        if "ocr_mineru" not in fallback:
            fallback = fallback + ("ocr_mineru",)
    for name in fallback:
        d = os.path.join(work, name)
        if _has_pages(d):
            return d, "没有可用的正文源，退回到 %s" % name, False
    return "", "没有可回填的 OCR 目录", False


def page_lines_view(run_root, page, src=None):
    """按回填选源和页码补零规则读取整页行。"""
    import pagedoc
    from webui.crops import _safe_rel

    if not re.fullmatch(r"p-\d+\.png", page or ""):
        raise ValueError("page 必须是 p-NNN.png")
    if src:
        directory = _safe_rel(paths.work_dir(run_root), src)
        if not directory:
            raise ValueError("src 必须是工作区内的 OCR 目录")
    else:
        directory = _apply_target(run_root)[0]
    path = dec.page_path(directory, page)
    if not path:
        return None
    lines = pagedoc.read(path)["lines"]
    return {"page": page, "src": os.path.basename(directory),
            "lines": [{"y0": line.get("y0"), "text": line.get("t") or "",
                       "region": line.get("region")} for line in lines]}


def plan_view(run_root, limit=20):
    """干跑：这一趟要改什么。复用 apply_decisions.plan，**不重写判定逻辑**。"""
    import apply_decisions as ap
    doc, _p = _load_decisions(run_root)
    if doc is None:
        return {"error": "找不到裁决表"}
    src, why, need_confirm = _apply_target(run_root)
    if not src:
        return {"error": why}
    items, _pages = ap.plan(doc, src)
    counts = {"apply": 0, "already": 0, "missing": 0, "skip": 0, "text_fallback": 0}
    sample = []
    for it in items:
        kind, e = it["kind"], it["entry"]
        counts[kind] += 1
        counts["text_fallback"] += it.get("matched_by") == "text"
        # 每条未定位项都需要独立处理，不能截在样本上限之外。
        if kind == "skip" or (kind != "missing" and limit <= 0):
            continue
        row = {"kind": kind, "key": e.get("key"), "reason": it["reason"],
               "old": it["old"][:200], "new": it["new"][:200]}
        if kind == "missing":
            row.update(page=it["page"], y0=e.get("y0"), A=e.get("A") or "",
                       want=it["new"], diag=it["diag"])
        else:
            row["matched_by"] = it["matched_by"]
            limit -= 1
        sample.append(row)
    return {"counts": counts, "items": sample, "src": os.path.basename(src),
            "revision": dec.revision_of(doc),
            "src_reason": why,
            "needs_layout_rebuild": need_confirm}


def _qa_page_no(v):
    try:
        return int(v) + 1
    except (TypeError, ValueError):
        return None


def _qa_triple(item):
    if not isinstance(item, (list, tuple)):
        return str(item or ""), None, ""
    kind = str(item[0]) if len(item) > 0 and item[0] is not None else ""
    where = item[1] if len(item) > 1 else None
    text = str(item[2]) if len(item) > 2 and item[2] is not None else ""
    return kind, where, text


def qa_issues(qa):
    """把 report.json 的 qa 块投影成 issues 数组。**不重算 book.md**。"""
    out = []
    if not isinstance(qa, dict):
        return out
    for item in qa.get("sparse_pages") or []:
        kind, page, text = _qa_triple(item)
        out.append({"level": QA_LEVELS.get(kind, "info"), "page": _qa_page_no(page),
                    "kind": kind, "text": text})
    for key in ("low_score", "short_lines"):
        for item in qa.get(key) or []:
            kind, page, text = _qa_triple(item)
            out.append({"level": QA_LEVELS.get(kind, "info"), "page": _qa_page_no(page),
                        "kind": kind, "text": text})
    for item in qa.get("cross_page_sample") or []:
        if not isinstance(item, (list, tuple)) or len(item) < 4:
            continue
        kind = str(item[1] or "")
        out.append({"level": QA_LEVELS.get(kind, "info"), "page": _qa_page_no(item[0]),
                    "kind": kind,
                    "text": "%s ‖ %s" % (item[2] or "", item[3] or "")})
    for item in qa.get("para_issues") or []:
        kind, _line, text = _qa_triple(item)
        out.append({"level": QA_LEVELS.get(kind, "info"), "page": None,
                    "kind": kind, "text": text})
    notes = qa.get("notes") or {}
    for item in notes.get("issues") or []:
        kind, n, text = _qa_triple(item)
        out.append({"level": QA_LEVELS.get(kind, "info"), "page": None, "kind": kind,
                    "text": ("%s ×%s" % (text, n)) if kind == "FN_DUP_REF" else text})
    dashes = qa.get("dashes") or {}
    if dashes.get("suspect"):
        out.append({"level": "warn", "page": None, "kind": "DASH_SUSPECT",
                    "text": "「一一」%s 处 ｜ 「——」%s 处：疑为破折号被认成两个「一」"
                            % (dashes.get("yi"), dashes.get("dash"))})
    return out


def _qa_issue_list(qa):
    qa = qa if isinstance(qa, dict) else {}
    explicit = qa.get("issues")
    if isinstance(explicit, list) and explicit:
        out = []
        for it in explicit:
            if isinstance(it, dict):
                out.append({"level": it.get("level") or "info",
                            "page": it.get("page"),
                            "kind": str(it.get("kind") or ""),
                            "text": str(it.get("text") or "")})
        if out:
            return out
    return qa_issues(qa)


def qa_counts(qa):
    """各 kind 的**真实**条数。"""
    qa = qa if isinstance(qa, dict) else {}
    raw = qa.get("issue_counts") or {}
    counts = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                counts[str(k)] = int(v)
            except (TypeError, ValueError):
                continue
    issues = _qa_issue_list(qa)
    for item in issues:
        if item["kind"] not in counts:
            counts[item["kind"]] = sum(1 for i in issues if i["kind"] == item["kind"])
    return counts


def qa_lower_bound(qa):
    """counts 里**哪些 kind 只是下界**（清单被截断，真数可能更多）。"""
    qa = qa if isinstance(qa, dict) else {}
    present = set(i["kind"] for i in _qa_issue_list(qa))
    return [k for k in QA_LOWER_BOUND_KINDS if k in present]


def _qa_total(qa):
    qa = qa if isinstance(qa, dict) else {}
    return sum(qa_counts(qa).values())


def figures_view(run_root, run_id):
    """读取 report.json 的 layout.regions.items（无则扫描 images/），返回统一图廊列表。"""
    rep = {}
    rp = os.path.join(paths.report_dir(run_root), "report.json")
    if os.path.exists(rp):
        try:
            rep = jsonio.read(rp) or {}
        except (ValueError, OSError):
            rep = {}
    lay = rep.get("layout") or {}
    reg = lay.get("regions") or rep.get("regions") or {}
    raw_items = reg.get("items") if isinstance(reg, dict) else None
    out = []
    if isinstance(raw_items, list) and raw_items:
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            name = str(it.get("name") or "")
            page = it.get("page")
            kind = str(it.get("kind") or ("tbl_img" if name.startswith("tbl-") else "fig"))
            caption = str(it.get("caption") or "")
            url = ("/api/runs/%s/images?name=%s" % (
                urllib.parse.quote(run_id), urllib.parse.quote(name))) if name else ""
            page_url = ""
            if page is not None:
                try:
                    page_url = "/api/runs/%s/page?page=%s" % (
                        urllib.parse.quote(run_id), urllib.parse.quote("p-%03d.png" % int(page)))
                except (TypeError, ValueError):
                    page_url = ""
            out.append({
                "kind": kind,
                "page": page,
                "name": name,
                "caption": caption,
                "url": url,
                "page_url": page_url,
            })
        return {"items": out}

    img_dir = paths.images_dir(run_root)
    if os.path.isdir(img_dir):
        for fname in sorted(os.listdir(img_dir)):
            if not fname.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                continue
            m = re.search(r"p-?0*(\d+)", fname)
            page = int(m.group(1)) if m else None
            kind = "tbl_img" if fname.startswith("tbl-") else "fig"
            url = "/api/runs/%s/images?name=%s" % (
                urllib.parse.quote(run_id), urllib.parse.quote(fname))
            page_url = ("/api/runs/%s/page?page=%s" % (
                urllib.parse.quote(run_id), urllib.parse.quote("p-%03d.png" % page))) if page else ""
            out.append({
                "kind": kind,
                "page": page,
                "name": fname,
                "caption": "",
                "url": url,
                "page_url": page_url,
            })
    return {"items": out}


_EPUB_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
_OPS_TYPE = "{http://www.idpf.org/2007/ops}type"


def _local_tag(tag):
    if not tag:
        return ""
    return tag.rsplit("}", 1)[-1].lower()


def _epub_spine_xhtmls(z):
    """按 OPF spine 顺序列出 EPUB 内章节 XHTML 路径（跳过 nav 与 cover）。"""
    names = set(z.namelist())
    ordered = []
    try:
        opf_path = ""
        if "META-INF/container.xml" in names:
            c_root = ET.fromstring(z.read("META-INF/container.xml"))
            for el in c_root.iter():
                if _local_tag(el.tag) == "rootfile" and el.get("full-path"):
                    opf_path = el.get("full-path")
                    break
        if opf_path and opf_path in names:
            opf_root = ET.fromstring(z.read(opf_path))
            opf_dir = posixpath.dirname(opf_path)
            manifest_map = {}
            nav_ids = set()
            for el in opf_root.iter():
                if _local_tag(el.tag) == "item":
                    iid = el.get("id") or ""
                    href = urllib.parse.unquote((el.get("href") or "").split("#")[0])
                    if not iid or not href:
                        continue
                    rel = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else posixpath.normpath(href)
                    mtype = (el.get("media-type") or "").lower()
                    props = (el.get("properties") or "").split()
                    if "nav" in props:
                        nav_ids.add(iid)
                    if mtype in ("application/xhtml+xml", "text/html") or rel.lower().endswith((".xhtml", ".html")):
                        manifest_map[iid] = rel
            for el in opf_root.iter():
                if _local_tag(el.tag) == "itemref":
                    idref = el.get("idref") or ""
                    if not idref or idref in nav_ids:
                        continue
                    path = manifest_map.get(idref)
                    if not path or path not in names:
                        continue
                    if posixpath.basename(path).lower() in ("nav.xhtml", "cover.xhtml"):
                        continue
                    if path not in ordered:
                        ordered.append(path)
    except Exception:
        ordered = []

    if ordered:
        return ordered

    for n in sorted(names):
        low = n.lower()
        if not low.endswith((".xhtml", ".html")):
            continue
        if posixpath.basename(low) in ("nav.xhtml", "cover.xhtml"):
            continue
        ordered.append(n)
    return ordered


def _collect_footnotes(root):
    """解析章节内的 <aside epub:type="footnote">，返回 {id: {id, num, text}}。"""
    notes = {}
    for el in root.iter():
        if _local_tag(el.tag) != "aside":
            continue
        cls = (el.get("class") or "").split()
        if el.get(_OPS_TYPE) != "footnote" and "footnote" not in cls:
            continue
        fid = (el.get("id") or "").strip()
        if not fid:
            continue
        num = ""
        buf = [el.text or ""]

        def walk(node):
            nonlocal num
            for child in node:
                ccls = (child.get("class") or "").split()
                if child.get("role") == "doc-backlink" or "fnback" in ccls:
                    if not num:
                        num = "".join(child.itertext()).strip()
                    if child.tail:
                        buf.append(child.tail)
                    continue
                buf.append(child.text or "")
                walk(child)
                if child.tail:
                    buf.append(child.tail)

        walk(el)
        txt = re.sub(r"\s+", " ", "".join(buf)).strip()
        notes[fid] = {"id": fid, "num": num, "text": txt}
    return notes


def _extract_inlines(el, ref_ids):
    """把 XML 节点转为安全只读行内 token 列表，并记录引用到的脚注 id。"""
    tokens = []

    def emit(t, text, fid=""):
        if not text:
            return
        if t == "text" and tokens and tokens[-1]["t"] == "text":
            tokens[-1]["text"] += text
        else:
            tok = {"t": t, "text": text}
            if fid:
                tok["id"] = fid
            tokens.append(tok)

    def walk(node, kind="text"):
        if node.text:
            emit(kind, node.text)
        for child in node:
            ctag = _local_tag(child.tag)
            href = child.get("href") or ""
            cls = (child.get("class") or "").split()
            is_fn = ctag == "a" and (
                child.get(_OPS_TYPE) == "noteref"
                or "fnref" in cls
                or href.startswith("#fn-")
            )
            if is_fn:
                nid = href.partition("#")[2] if "#" in href else href.lstrip("#")
                txt = "".join(child.itertext()).strip()
                if nid and nid not in ref_ids:
                    ref_ids.append(nid)
                tokens.append({"t": "fnref", "text": txt, "id": nid})
            elif ctag in ("strong", "b"):
                walk(child, "strong")
            elif ctag in ("em", "i"):
                walk(child, "em")
            elif ctag == "code":
                walk(child, "code")
            elif ctag == "sup":
                walk(child, "sup")
            elif ctag == "sub":
                walk(child, "sub")
            elif ctag == "br":
                emit("text", "\n")
            else:
                walk(child, kind)
            if child.tail:
                emit(kind, child.tail)

    walk(el, "text")
    return tokens


def _img_url_for_epub(run_root, run_id, src, xhtml_path, zip_names):
    clean = urllib.parse.unquote((src or "").split("#")[0].split("?")[0]).strip()
    if not clean:
        return ""
    basename = posixpath.basename(clean)
    if basename:
        local_img = os.path.join(paths.images_dir(run_root), basename)
        if os.path.isfile(local_img):
            return "/api/runs/%s/images?name=%s" % (
                urllib.parse.quote(run_id), urllib.parse.quote(basename))
    xdir = posixpath.dirname(xhtml_path)
    member = posixpath.normpath(posixpath.join(xdir, clean)) if xdir else posixpath.normpath(clean)
    if member in zip_names:
        return "/api/runs/%s/epub/asset?path=%s" % (
            urllib.parse.quote(run_id), urllib.parse.quote(member))
    return ""


def _is_footnote_node(el):
    tag = _local_tag(el.tag)
    cls = (el.get("class") or "").split()
    ops = el.get(_OPS_TYPE) or ""
    if tag == "section" and (ops == "footnotes" or "footnotes" in cls):
        return True
    if tag == "aside" and (ops == "footnote" or "footnote" in cls):
        return True
    return False


def _chapter_blocks(root):
    """提取章节正文块级节点（排除脚注容器）。"""
    body = next((e for e in root.iter() if _local_tag(e.tag) == "body"), None)
    if body is None:
        return []
    chapter_sec = None
    for child in body:
        if _local_tag(child.tag) == "section" and child.get(_OPS_TYPE) == "chapter":
            chapter_sec = child
            break
    if chapter_sec is None:
        for el in body.iter():
            if el is not body and _local_tag(el.tag) == "section" and el.get(_OPS_TYPE) == "chapter":
                chapter_sec = el
                break
    container = chapter_sec if chapter_sec is not None else body
    return [c for c in container if not _is_footnote_node(c)]


def _block_img_names(el):
    out = []
    if _local_tag(el.tag) == "img":
        nodes = [el]
    else:
        nodes = [im for im in el.iter() if _local_tag(im.tag) == "img"]
    for im in nodes:
        src = (im.get("src") or "").strip()
        clean = urllib.parse.unquote(src.split("#")[0].split("?")[0])
        bn = posixpath.basename(clean)
        if bn:
            out.append(bn)
    return out


def _serialize_block(el, idx, target_name, is_target, run_root, run_id, xhtml_path, zip_names, ref_ids):
    tag = _local_tag(el.tag)
    if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
        return {
            "index": idx,
            "kind": "heading",
            "level": int(tag[1]),
            "inlines": _extract_inlines(el, ref_ids),
            "is_target": is_target,
        }

    imgs = [el] if tag == "img" else [im for im in el.iter() if _local_tag(im.tag) == "img"]
    if tag in ("figure", "img") or (is_target and imgs):
        chosen = None
        for im in imgs:
            src = (im.get("src") or "").strip()
            bn = posixpath.basename(urllib.parse.unquote(src.split("#")[0].split("?")[0]))
            if bn == target_name:
                chosen = im
                break
        if chosen is None and imgs:
            chosen = imgs[0]
        src = (chosen.get("src") or "").strip() if chosen is not None else ""
        alt = (chosen.get("alt") or "").strip() if chosen is not None else ""
        bn = posixpath.basename(urllib.parse.unquote(src.split("#")[0].split("?")[0])) if src else ""
        cap_el = next((c for c in el.iter() if _local_tag(c.tag) == "figcaption"), None)
        caption = re.sub(r"\s+", " ", "".join(cap_el.itertext())).strip() if cap_el is not None else ""
        url = _img_url_for_epub(run_root, run_id, src, xhtml_path, zip_names) if src else ""
        return {
            "index": idx,
            "kind": "figure",
            "name": bn,
            "src": src,
            "url": url,
            "alt": alt,
            "caption": caption,
            "is_target": is_target,
        }

    tbl_el = el if tag == "table" else (
        next((c for c in el if _local_tag(c.tag) == "table"), None) if tag == "div" else None
    )
    if tbl_el is not None:
        headers = []
        rows = []
        thead = next((c for c in tbl_el if _local_tag(c.tag) == "thead"), None)
        if thead is not None:
            tr = next((c for c in thead if _local_tag(c.tag) == "tr"), None)
            if tr is not None:
                headers = [re.sub(r"\s+", " ", "".join(c.itertext())).strip()
                           for c in tr if _local_tag(c.tag) in ("th", "td")]
        tbody_containers = [c for c in tbl_el if _local_tag(c.tag) == "tbody"]
        tr_nodes = []
        if tbody_containers:
            for tb in tbody_containers:
                tr_nodes.extend(c for c in tb if _local_tag(c.tag) == "tr")
        else:
            tr_nodes = [c for c in tbl_el if _local_tag(c.tag) == "tr"]
        raw_rows = []
        for tr in tr_nodes:
            cells = [c for c in tr if _local_tag(c.tag) in ("th", "td")]
            raw_rows.append(([re.sub(r"\s+", " ", "".join(c.itertext())).strip() for c in cells],
                             all(_local_tag(c.tag) == "th" for c in cells) if cells else False))
        if not headers and len(raw_rows) > 1 and raw_rows[0][1]:
            headers = raw_rows[0][0]
            rows = [r[0] for r in raw_rows[1:]]
        else:
            rows = [r[0] for r in raw_rows]
        return {
            "index": idx,
            "kind": "table",
            "headers": headers,
            "rows": rows,
            "is_target": is_target,
        }

    if tag == "pre":
        return {
            "index": idx,
            "kind": "pre",
            "text": "".join(el.itertext()),
            "is_target": is_target,
        }
    if tag == "aside":
        return {
            "index": idx,
            "kind": "endnote",
            "inlines": _extract_inlines(el, ref_ids),
            "is_target": is_target,
        }
    if tag == "blockquote":
        return {
            "index": idx,
            "kind": "blockquote",
            "inlines": _extract_inlines(el, ref_ids),
            "is_target": is_target,
        }
    return {
        "index": idx,
        "kind": "p",
        "inlines": _extract_inlines(el, ref_ids),
        "is_target": is_target,
    }


EPUB_CONTEXT_MAX = 60


def epub_context_view(run_root, run_id, name, before=3, after=3, match=0):
    """在当前 run 最新 EPUB 中查找图片所在章节与前后文只读投影。"""
    target = str(name or "").strip()
    if not target or "/" in target or "\\" in target or ".." in target or os.path.basename(target) != target:
        raise ValueError("图片名非法：%r" % (name,))
    before = max(0, min(EPUB_CONTEXT_MAX, int(before)))
    after = max(0, min(EPUB_CONTEXT_MAX, int(after)))
    match = max(0, int(match))

    has, epub_path = runs._epub_of(run_root)
    if not has or not epub_path or not os.path.isfile(epub_path):
        return {
            "found": False,
            "reason": "当前任务还没有生成 EPUB 文件，暂无法预览书中上下文。",
            "epub_name": "",
            "target_name": target,
            "blocks": [],
            "footnotes": [],
        }

    epub_name = os.path.basename(epub_path)
    try:
        with zipfile.ZipFile(epub_path, "r") as z:
            zip_names = set(z.namelist())
            xhtmls = _epub_spine_xhtmls(z)
            hits = []
            parsed_cache = {}
            for xp in xhtmls:
                try:
                    root = ET.fromstring(z.read(xp))
                except Exception:
                    continue
                blocks = _chapter_blocks(root)
                parsed_cache[xp] = (root, blocks)
                for b_idx, b_el in enumerate(blocks):
                    if target in _block_img_names(b_el):
                        hits.append((xp, b_idx))
    except (zipfile.BadZipFile, OSError) as e:
        return {
            "found": False,
            "reason": "EPUB 文件读取失败：%s" % e,
            "epub_name": epub_name,
            "target_name": target,
            "blocks": [],
            "footnotes": [],
        }

    if not hits:
        return {
            "found": False,
            "reason": "当前 EPUB（%s）正文中未引用图片 %s，可能是重跑版面后尚未重新生成 EPUB。" % (epub_name, target),
            "epub_name": epub_name,
            "target_name": target,
            "blocks": [],
            "footnotes": [],
        }

    match_idx = min(match, len(hits) - 1)
    xp, hit_idx = hits[match_idx]
    root, blocks = parsed_cache[xp]

    chapter_title = ""
    for b_el in blocks:
        if _local_tag(b_el.tag) in ("h1", "h2", "h3"):
            chapter_title = re.sub(r"\s+", " ", "".join(b_el.itertext())).strip()
            if chapter_title:
                break
    if not chapter_title:
        title_el = next((e for e in root.iter() if _local_tag(e.tag) == "title"), None)
        if title_el is not None:
            chapter_title = re.sub(r"\s+", " ", "".join(title_el.itertext())).strip()

    start = max(0, hit_idx - before)
    end = min(len(blocks) - 1, hit_idx + after)
    ref_ids = []
    serialized = []
    for i in range(start, end + 1):
        serialized.append(_serialize_block(
            blocks[i], i, target, i == hit_idx,
            run_root, run_id, xp, zip_names, ref_ids,
        ))

    fn_map = _collect_footnotes(root)
    footnotes = []
    for fid in ref_ids:
        note = fn_map.get(fid)
        if note:
            footnotes.append(note)

    remaining_before = start
    remaining_after = max(0, (len(blocks) - 1) - end)
    return {
        "found": True,
        "reason": "",
        "epub_name": epub_name,
        "chapter_file": xp,
        "chapter_title": chapter_title,
        "target_name": target,
        "match_index": match_idx,
        "total_matches": len(hits),
        "block_index": hit_idx,
        "total_blocks": len(blocks),
        "range": {"start": start, "end": end},
        "max_window": EPUB_CONTEXT_MAX,
        "remaining_before": remaining_before,
        "remaining_after": remaining_after,
        "has_more_before": remaining_before > 0 and before < EPUB_CONTEXT_MAX,
        "has_more_after": remaining_after > 0 and after < EPUB_CONTEXT_MAX,
        "blocks": serialized,
        "footnotes": footnotes,
    }


def epub_asset_bytes(run_root, rel_path):
    """从当前 run 最新 EPUB 包内读取图片字节（只读兜底）。"""
    raw = str(rel_path or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or ":" in raw:
        raise ValueError("非法资源路径")
    norm = posixpath.normpath(raw)
    if not norm or norm == "." or norm.startswith("..") or norm.startswith("/"):
        raise ValueError("非法资源路径")
    ext = posixpath.splitext(norm)[1].lower()
    ctype = _EPUB_IMAGE_TYPES.get(ext)
    if not ctype:
        raise ValueError("仅支持图片资源扩展名：%s" % ext)

    has, epub_path = runs._epub_of(run_root)
    if not has or not epub_path or not os.path.isfile(epub_path):
        return None, None, "当前任务还没有 EPUB 文件"
    try:
        with zipfile.ZipFile(epub_path, "r") as z:
            if norm not in z.namelist():
                return None, None, "EPUB 中找不到该图片：%s" % norm
            return z.read(norm), ctype, ""
    except (zipfile.BadZipFile, OSError, KeyError) as e:
        return None, None, "读取 EPUB 图片失败：%s" % e


def _load_review_items(path):
    if not os.path.isfile(path):
        return []
    try:
        data = jsonio.read(path)
    except (ValueError, OSError):
        return []
    return data.get("items") if isinstance(data, dict) and isinstance(data.get("items"), list) else []


def load_toc_overrides(run_root):
    return _load_review_items(paths.toc_overrides_path(run_root))


def load_note_bindings(run_root):
    return _load_review_items(paths.note_bindings_path(run_root))


def save_toc_override(run_root, body):
    if not isinstance(body, dict) or body.get("action") not in ("bind", "rename", "keep_unmatched", "clear"):
        raise ValueError("无效的目录操作")
    ei, action = body.get("ei"), body["action"]
    if type(ei) is not int or ei < 0:
        raise ValueError("ei 必须为非负整数")
    new_item = None
    if action != "clear":
        orig = body.get("orig_title", "")
        if not isinstance(orig, str):
            raise ValueError("orig_title 必须为字符串")
        new_item = {"ei": ei, "orig_title": orig, "action": action}
        if action == "bind":
            page, y0 = body.get("page"), body.get("y0")
            if type(page) is not int or page < 1:
                raise ValueError("page 必须为正整数")
            if y0 is not None and (type(y0) not in (float, int) or not math.isfinite(y0)):
                raise ValueError("y0 必须为数值或 null")
            new_item.update(page=page, y0=y0, page_basis="file")
        if action == "rename" or "title" in body:
            if not isinstance(body.get("title"), str) or not body["title"].strip():
                raise ValueError("title 必须为非空字符串")
            new_item["title"] = body["title"].strip()
        if "level" in body:
            if type(body["level"]) is not int or body["level"] < 1:
                raise ValueError("level 必须为正整数")
            new_item["level"] = body["level"]

    if new_item is not None:
        runtime_guard.check_review_item("toc_overrides", new_item)
    paths.review_dir(run_root, create=True)
    target = paths.toc_overrides_path(run_root)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with dec.locked(target):
        items = [o for o in load_toc_overrides(run_root) if o.get("ei") != ei]
        if new_item is not None:
            items.append(new_item)
        jsonio.write(target, {"version": 1, "items": items}, indent=2)
    return {"ok": True, "items": items}


def save_note_binding(run_root, body):
    if not isinstance(body, dict) or body.get("action") not in ("bind", "unbind"):
        raise ValueError("无效的脚注操作")
    key = body.get("key")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("key 必须为非空字符串")
    new_item = None
    if body["action"] == "bind":
        page, y0 = body.get("body_page"), body.get("body_y0")
        if type(page) is not int or page < 1:
            raise ValueError("body_page 必须为正整数")
        if type(y0) not in (float, int) or not math.isfinite(y0):
            raise ValueError("body_y0 必须为数值")
        new_item = {"key": key, "body_page": page, "body_y0": y0, "page_basis": "file"}
        if "page" in body:
            if type(body["page"]) is not int or body["page"] < 1:
                raise ValueError("page 必须为正整数")
            new_item["page"] = body["page"]
        for field in ("mark", "text_prefix", "after_text"):
            if field in body:
                if not isinstance(body[field], str):
                    raise ValueError("%s 必须为字符串" % field)
                new_item[field] = body[field]

    if new_item is not None:
        runtime_guard.check_review_item("note_bindings", new_item)
    paths.review_dir(run_root, create=True)
    target = paths.note_bindings_path(run_root)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with dec.locked(target):
        items = [b for b in load_note_bindings(run_root) if b.get("key") != key]
        if new_item is not None:
            items.append(new_item)
        jsonio.write(target, {"version": 1, "items": items}, indent=2)
    return {"ok": True, "items": items}


def _broken_note_details(run_root, qa, rep):
    """为不闭合的脚注（FN_NO_REF / FN_NO_DEF / FN_DUP_REF）捞取原文/定义摘录。"""
    import qa as _qa
    md_path = os.path.join(paths.report_dir(run_root), "book.md")
    md_text = ""
    raw_issues = None
    if os.path.isfile(md_path):
        try:
            md_text = jsonio.read_text(md_path)
            raw_issues = _qa.check_notes(md_text)
        except (OSError, UnicodeDecodeError):
            md_text = ""
    if raw_issues is None:
        raw_issues = ((qa.get("notes") or {}).get("issues") or [])
    if not raw_issues:
        return []
    lines = md_text.splitlines() if md_text else []
    out = []
    for item in raw_issues[:30]:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        kind, count, nid = str(item[0]), item[1], str(item[2])
        snippet = ""
        needle = "[^%s]" % nid
        for ln in lines:
            idx = ln.find(needle)
            if idx >= 0:
                a = max(0, idx - 30)
                snippet = ln[a:idx + len(needle) + 60].strip()
                break
        out.append({"kind": kind, "id": nid, "count": count or 0, "snippet": snippet})
    return out


def report_view(run_root):
    rep = {}
    p = os.path.join(paths.report_dir(run_root), "report.json")
    if os.path.exists(p):
        try:
            rep = jsonio.read(p) or {}
        except (ValueError, OSError):
            rep = {}
    lay = rep.get("layout") or {}
    qa = rep.get("qa") or {}
    figures = (lay.get("regions") or {}).get("images") or {}
    entries = rep.get("entries") or []
    matched = rep.get("matched") or []
    notes = lay.get("notes") or {}
    broken_notes = _broken_note_details(run_root, qa, rep)
    # review_warnings 在 layout.build 的 report 里，make_md.py 把它整体放进
    # report.json 的 layout 块（老版本或直出 report 时也可能在顶层，两处都读）。
    review_warnings = rep.get("review_warnings") or lay.get("review_warnings") or []
    page_no_unknown = rep.get("page_no_unknown") or lay.get("page_no_unknown") or []
    return {
        "book": rep.get("book") or {},
        "pages": lay.get("pages") or rep.get("pages") or 0,
        "cjk_chars": qa.get("cjk_chars") or 0,
        "fix": {"fixed": rep.get("fix") or 0,
                "candidates": len(rep.get("fix_candidates") or [])},
        "toc": {"entries": lay.get("toc_entries") or len(entries),
                "matched": lay.get("matched") or len(matched),
                "source": lay.get("toc_source") or "",
                "unmatched": lay.get("toc_unmatched") or [],
                "overrides": load_toc_overrides(run_root),
                "tree": [{"level": m.get("level"), "title": m.get("title"),
                          "page": m.get("page"), "printed_page": m.get("printed_page"),
                          "score": m.get("score")} for m in matched]},
        "notes": {"total": notes.get("total", 0), "linked": notes.get("linked", 0),
                  "orphan": notes.get("orphan", 0), "pages": notes.get("pages", 0),
                  "orphan_by_reason": notes.get("orphan_by_reason") or {},
                  "orphan_detail": notes.get("orphan_detail") or [],
                  "broken": broken_notes,
                  "bindings": load_note_bindings(run_root)},
        "qa": {"issues": _qa_issue_list(qa),
               "counts": qa_counts(qa),
               "truncated": any(len(qa.get(k) or []) >= cap
                                for k, cap in QA_LIST_CAPS.items()),
               "total": _qa_total(qa),
               "lower_bound": qa_lower_bound(qa)},
        "figures": {"made": figures.get("made", 0),
                    "files": len(figures.get("files") or [])},
        # 人工覆写件未生效 / 页名取不到文件页号的留痕：原样带 {kind,file/key,reason}，
        # 前端不展示它就等于把「人工判定被丢弃」藏起来（静默错误）。
        "review_warnings": review_warnings,
        "page_no_unknown": page_no_unknown,
    }


def _pdf_pages(p):
    """读 PDF 页数：pdfinfo 优先，其次 pypdf。都失败返回 None。"""
    if not p or not os.path.isfile(p):
        return None
    info = shutil.which("pdfinfo")
    if info:
        try:
            out = subprocess.run([info, p], capture_output=True, text=True,
                                 timeout=20, errors="replace").stdout or ""
            m = re.search(r"^Pages:\s*(\d+)", out, re.M)
            if m:
                return int(m.group(1))
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        import pypdf
        with open(p, "rb") as f:
            return len(pypdf.PdfReader(f).pages)
    except Exception:
        return None


def _pdf_meta(p, original_name=""):
    """从 PDF 元信息尽力猜书名/作者。猜不到就用**上传时的原始文件名**。"""
    meta = {"title": "", "author": "", "publisher": ""}
    if not p or not os.path.isfile(p):
        return meta
    try:
        import pypdf
        with open(p, "rb") as f:
            info = pypdf.PdfReader(f).metadata or {}
        meta["title"] = (info.get("/Title") or "").strip()
        meta["author"] = (info.get("/Author") or "").strip()
    except Exception:
        pass
    if not meta["title"] or meta["title"].lower() in ("source", "untitled", "无标题"):
        base = os.path.basename(original_name or p)
        meta["title"] = os.path.splitext(base)[0]
    meta["title"] = re.sub(r"\s*[（(]\d{1,2}[)）]\s*$", "", meta["title"]).strip()
    return meta


def _sanitize_id(s):
    """书名/文件名 -> 安全目录名 book_id（支持中文、字母、数字、下划线与连字符）。"""
    s = (s or "").strip().lower()
    s = re.sub(r"[^\w-]+", "-", s)
    s = re.sub(r"-{2,}", "-", s)
    s = s.strip("-._")[:40].rstrip("-._")
    if not s or not runs.is_valid_id(s):
        return ""
    return s


def _fallback_id(pdf_path, original_name=""):
    """中文书名时的兜底 id：book-<内容哈希前 8 位>。"""
    h = mf.sha256_of(pdf_path)[:8] if pdf_path and os.path.isfile(pdf_path) else ""
    if not h:
        h = "%08x" % (abs(hash(original_name or "book")) & 0xFFFFFFFF)
    return "book-" + h


def build_argv(run_root, stages, params, pdf="", title="", author="", publisher=""):
    """把「阶段 + 参数」翻译成 bookflow.py 的命令行。"""
    params = params or {}
    py = _server_attr("PY", PY)
    bf = _server_attr("BOOKFLOW", BOOKFLOW)
    base = [py, bf, "all" if stages == ["all"] else stages[0],
            "--work", run_root]
    if pdf:
        base += ["--pdf", pdf]
    if title:
        base += ["--title", title]
    if author:
        base += ["--author", author]
    if publisher:
        base += ["--publisher", publisher]
    for k, flag in (("dpi", "--dpi"), ("procs", "--procs"), ("device", "--device"),
                    ("model", "--model"), ("ocr_engine", "--ocr-engine"),
                    ("mineru_tier", "--mineru-tier"),
                    ("mineru_ocr_mode", "--mineru-ocr-mode"), ("toc_depth", "--toc-depth"),
                    ("text_layer", "--text-layer"), ("ocr_src", "--ocr-src"),
                    ("ocr_alt", "--ocr-alt"), ("only", "--only"), ("out", "--out"),
                    ("pages", "--text-pages"), ("dst", "--dst"), ("engine", "--engine"),
                    ("lang", "--lang"), ("psm", "--psm"), ("tessdata", "--tessdata")):
        v = params.get(k)
        if v not in (None, ""):
            base += [flag, str(v)]
    from_val = params.get("from_") if params.get("from_") not in (None, "") else params.get("from")
    if from_val not in (None, ""):
        base += ["--from", str(from_val)]
    lp = params.get("limit_pages")
    if lp not in (None, "", 0, False):
        try:
            if int(lp) > 0:
                base += ["--limit-pages", str(int(lp))]
        except (TypeError, ValueError):
            pass
    if params.get("merge"):
        base += ["--merge"]
    if params.get("with_dual"):
        base += ["--with-dual"]
    if params.get("conservative_fix"):
        base += ["--conservative-fix"]
    if params.get("clean_typography") is False:
        base += ["--no-clean-typography"]
    if params.get("no_layout"):
        base += ["--no-layout"]
    if params.get("force"):
        base += ["--force"]
    if params.get("new_run"):
        base += ["--new-run"]
    return base


def resolve_params(preset_id, explicit):
    """preset + 显式覆盖 = 最终生效参数（界面上批准的必须是这一份）。"""
    p = preset_of(preset_id)
    if p is None:
        raise ValueError("未知预设：%r" % (preset_id,))
    out = dict(p["params"])
    for k, v in (explicit or {}).items():
        if v is not None:
            out[k] = v
    tl = out.get("text_layer")
    if tl not in (None, ""):
        if tl not in ("off", "verify", "only"):
            raise ValueError("不支持的 text_layer：%r（仅支持 off / verify / only）" % (tl,))
    eng = out.get("ocr_engine")
    if eng not in (None, ""):
        if eng not in ("auto", "mineru", "rapidocr"):
            raise ValueError("不支持的 ocr_engine：%r（仅支持 auto / mineru / rapidocr）" % (eng,))
    mtier = out.get("mineru_tier")
    if mtier not in (None, ""):
        if mtier not in ("flash", "basic", "standard", "advanced"):
            raise ValueError("不支持的 mineru_tier：%r（仅支持 flash / basic / standard / advanced）" % (mtier,))
    mmode = out.get("mineru_ocr_mode")
    if mmode not in (None, ""):
        if mmode not in ("auto", "terms", "ocr"):
            raise ValueError("不支持的 mineru_ocr_mode：%r（仅支持 auto / terms / ocr）" % (mmode,))
    if "clean_typography" in out and out["clean_typography"] is not None:
        out["clean_typography"] = bool(out["clean_typography"])
    return out


def restore_params(run_root, explicit=None):
    """重跑一个阶段时的生效参数：**manifest 里记的那次** + 请求里的显式覆盖。"""
    saved = (mf.read(run_root).get("params") or {})
    out = {}
    for k in RERUN_PARAM_KEYS:
        v = saved.get(k)
        if v is not None and v != "":
            out[k] = v
    for k, v in (explicit or {}).items():
        if v is not None:
            out[k] = v
    eng = out.get("ocr_engine")
    if eng not in (None, ""):
        if eng not in ("auto", "mineru", "rapidocr"):
            raise ValueError("不支持的 ocr_engine：%r（仅支持 auto / mineru / rapidocr）" % (eng,))
    mtier = out.get("mineru_tier")
    if mtier not in (None, ""):
        if mtier not in ("flash", "basic", "standard", "advanced"):
            raise ValueError("不支持的 mineru_tier：%r（仅支持 flash / basic / standard / advanced）" % (mtier,))
    mmode = out.get("mineru_ocr_mode")
    if mmode not in (None, ""):
        if mmode not in ("auto", "terms", "ocr"):
            raise ValueError("不支持的 mineru_ocr_mode：%r（仅支持 auto / terms / ocr）" % (mmode,))
    if "clean_typography" in out and out["clean_typography"] is not None:
        out["clean_typography"] = bool(out["clean_typography"])
    return out


def restore_input(run_root):
    """重跑时恢复输入身份：源 PDF 与书名/作者/出版社。"""
    inp = (mf.read(run_root).get("input") or {})
    pdf, _why = runs._source_pdf(run_root)
    return {"pdf": pdf or "",
            "title": inp.get("title") or "",
            "author": inp.get("author") or "",
            "publisher": inp.get("publisher") or ""}


def _ascii_name(name):
    return re.sub(r"[^A-Za-z0-9._-]", "_", name) or "book.epub"


class PayloadTooLarge(ValueError):
    """HTTP 请求体或上传文件超过允许上限。"""


MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_TEXT_FIELD_BYTES = 64 * 1024
_PDF_MAGIC = b"%PDF-"


def max_upload_bytes():
    """单次 PDF 上传上限（字节），可通过 BOOKFLOW_MAX_UPLOAD_MB 覆盖，默认 2048 MiB。"""
    raw = (os.environ.get("BOOKFLOW_MAX_UPLOAD_MB") or "").strip()
    mb = 2048
    if raw:
        try:
            mb = max(1, int(raw))
        except ValueError:
            mb = 2048
    return mb * 1024 * 1024


def _parse_part_headers(head_bytes):
    name = filename = None
    for line in head_bytes.split(b"\r\n"):
        try:
            t = line.decode("utf-8")
        except UnicodeDecodeError:
            t = line.decode("latin-1")
        m = re.search(r'name="([^"]*)"', t)
        if m and name is None:
            name = m.group(1)
        m = re.search(r'filename="([^"]*)"', t)
        if m:
            filename = m.group(1)
    return name, filename


def stream_multipart_upload(rfile, content_length, boundary, dest_path,
                            max_bytes=None, chunk_size=1024 * 1024):
    """分块流式解析 multipart/form-data，把 `file` 字段直接落盘并同步计算 SHA-256。

    避免把数百 MB~数 GB 的扫描 PDF 整份读进内存，同时校验 PDF 文件头魔数。
    返回 `{"filename": str, "book_id": str, "size": int, "sha256": str}`。
    """
    limit = max_upload_bytes() if max_bytes is None else int(max_bytes)
    try:
        total = int(content_length)
    except (TypeError, ValueError):
        raise ValueError("缺少合法的 Content-Length")
    if total < 0:
        raise ValueError("Content-Length 不能为负数")
    if total > limit:
        raise PayloadTooLarge(
            "上传文件超过上限（最大 %d MiB）；大文件请直接填写本机 PDF 路径导入"
            % max(1, limit // (1024 * 1024))
        )
    if not boundary:
        raise ValueError("缺少 multipart boundary")

    first_delim = b"--" + boundary
    delim = b"\r\n--" + boundary
    guard = len(delim) + 2
    remaining = total
    buf = bytearray()
    state = "preamble"
    cur_name = cur_filename = None
    cur_fh = None
    cur_text = bytearray()
    sha = hashlib.sha256()
    head = bytearray()
    file_bytes = 0
    file_seen = False
    book_id_val = ""
    saved_filename = "book.pdf"
    chunk_sz = max(64, int(chunk_size))

    def _fill():
        nonlocal remaining
        if remaining <= 0:
            return False
        want = min(chunk_sz, remaining)
        data = rfile.read(want)
        if not data:
            return False
        remaining -= len(data)
        buf.extend(data)
        return True

    def _emit(chunk):
        nonlocal file_bytes
        if not chunk:
            return
        if cur_fh is not None:
            file_bytes += len(chunk)
            if file_bytes > limit:
                raise PayloadTooLarge("上传文件超过大小上限")
            if len(head) < len(_PDF_MAGIC):
                need = len(_PDF_MAGIC) - len(head)
                head.extend(chunk[:need])
            sha.update(chunk)
            cur_fh.write(chunk)
        elif cur_name == "book_id" and cur_filename is None:
            if len(cur_text) < MAX_TEXT_FIELD_BYTES:
                cur_text.extend(chunk[:MAX_TEXT_FIELD_BYTES - len(cur_text)])

    def _close_part():
        nonlocal cur_fh, book_id_val
        if cur_fh is not None:
            cur_fh.close()
            cur_fh = None
        elif cur_name == "book_id" and cur_filename is None:
            book_id_val = cur_text.decode("utf-8", "replace").strip()

    try:
        while state != "done":
            if state == "preamble":
                idx = buf.find(first_delim)
                if idx >= 0:
                    need = idx + len(first_delim) + 2
                    while len(buf) < need and _fill():
                        pass
                    suffix = bytes(buf[idx + len(first_delim):idx + len(first_delim) + 2])
                    if suffix == b"--":
                        state = "done"
                        break
                    if suffix == b"\r\n":
                        del buf[:need]
                        state = "headers"
                        continue
                    raise ValueError("multipart 起始边界格式无效")
                if len(buf) > len(first_delim) + 4:
                    del buf[:len(buf) - (len(first_delim) + 4)]
                if not _fill():
                    raise ValueError("multipart 请求体不完整：未找到起始边界")

            elif state == "headers":
                idx = buf.find(b"\r\n\r\n")
                if idx >= 0:
                    head_bytes = bytes(buf[:idx])
                    del buf[:idx + 4]
                    cur_name, cur_filename = _parse_part_headers(head_bytes)
                    cur_text = bytearray()
                    if cur_name == "file" and cur_filename is not None:
                        if file_seen:
                            raise ValueError("一次只支持上传一个 file 字段")
                        file_seen = True
                        saved_filename = cur_filename or "book.pdf"
                        cur_fh = open(dest_path, "wb")
                    state = "body"
                    continue
                if len(buf) > MAX_TEXT_FIELD_BYTES:
                    raise ValueError("multipart 字段头过长")
                if not _fill():
                    raise ValueError("multipart 请求体不完整：字段头未结束")

            elif state == "body":
                idx = buf.find(delim)
                if idx >= 0:
                    _emit(bytes(buf[:idx]))
                    _close_part()
                    del buf[:idx + len(delim)]
                    while len(buf) < 2 and _fill():
                        pass
                    suffix = bytes(buf[:2])
                    if suffix == b"--":
                        state = "done"
                        break
                    if suffix == b"\r\n":
                        del buf[:2]
                        state = "headers"
                        continue
                    state = "done"
                    break
                if len(buf) > guard:
                    emit_len = len(buf) - guard
                    _emit(bytes(buf[:emit_len]))
                    del buf[:emit_len]
                if not _fill():
                    raise ValueError("multipart 请求体不完整：缺少结束边界")

        # 排空可能残余的 trailing CRLF/bytes（保持 keep-alive 连接干净）
        while remaining > 0 and _fill():
            buf.clear()

        if not file_seen or file_bytes <= 0:
            raise ValueError("缺少 file 字段")
        if not bytes(head).startswith(_PDF_MAGIC):
            raise ValueError("上传的文件不是有效的 PDF（缺少 %PDF- 文件头）")
        return {
            "filename": saved_filename,
            "book_id": book_id_val,
            "size": file_bytes,
            "sha256": sha.hexdigest(),
        }
    except Exception:
        if cur_fh is not None:
            cur_fh.close()
            cur_fh = None
        if os.path.exists(dest_path):
            try:
                os.remove(dest_path)
            except OSError:
                pass
        raise


def _parse_multipart(raw, boundary):
    """极简 multipart 解析：够上传一个 PDF。"""
    out = {}
    sep = b"--" + boundary
    for part in raw.split(sep):
        if not part.strip(b"\r\n-"):
            continue
        head, _, body = part.partition(b"\r\n\r\n")
        if not _:
            continue
        if body.endswith(b"\r\n"):
            body = body[:-2]
        name = filename = None
        for line in head.split(b"\r\n"):
            try:
                t = line.decode("utf-8")
            except UnicodeDecodeError:
                t = line.decode("latin-1")
            m = re.search(r'name="([^"]*)"', t)
            if m and name is None:
                name = m.group(1)
            m = re.search(r'filename="([^"]*)"', t)
            if m:
                filename = m.group(1)
        if not name:
            continue
        if filename is not None:
            out[name] = {"filename": filename, "data": body}
        else:
            out[name] = {"text": body.decode("utf-8", "replace")}
    return out
