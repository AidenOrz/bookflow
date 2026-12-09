"""webui.views — 裁决/QA/报告/图示投影、PDF 探测与参数/命令行组装。"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import urllib.parse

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

RERUN_PARAM_KEYS = ("dpi", "procs", "device", "model", "toc_depth",
                    "text_layer", "conservative_fix", "no_layout", "limit_pages")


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
    """字符级差异段（opcode 口径，前端照它渲染高亮，不再自己算）。"""
    from difflib import SequenceMatcher
    sm = SequenceMatcher(None, A or "", B or "", autojunk=False)
    out = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        out.append({"op": "replace" if (tag == "replace") else
                    ("delete" if tag == "delete" else "insert"),
                    "a": (A or "")[i1:i2], "b": (B or "")[j1:j2],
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
            "pending": sum(1 for e in items if (e.get("verdict") or "?") == "?"),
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
    """造一个 bookflow 阶段函数认识的 args 命名空间。"""
    params = (mf.read(run_root).get("params") or {})
    return argparse.Namespace(work=run_root,
                              ocr_src="",
                              text_layer=params.get("text_layer") or "verify")


def _apply_target(run_root):
    """回填目标目录 + 为什么选它。返回 (路径, 人话理由, 是否需要人确认)。"""
    try:
        import bookflow
        src = bookflow.ocr_dir(_bf_args(run_root))
    except (SystemExit, Exception):
        src = ""
    if src and _has_pages(src):
        name = os.path.basename(os.path.normpath(src))
        return src, "优先级最高的正文源（layout --force 也会读它）", name == "ocr_layout"
    work = paths.work_dir(run_root)
    for name in ("ocr_merged", "ocr_fix", "ocr"):
        d = os.path.join(work, name)
        if _has_pages(d):
            return d, "没有可用的正文源，退回到 %s" % name, name == "ocr_layout"
    return "", "没有可回填的 OCR 目录", False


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
    counts = {"apply": 0, "already": 0, "missing": 0, "skip": 0}
    for it in items:
        counts[it["kind"]] = counts.get(it["kind"], 0) + 1
    sample = []
    for it in items:
        if it["kind"] == "skip":
            continue
        sample.append({"kind": it["kind"], "key": it["entry"].get("key"),
                       "old": (it["old"] or "")[:200], "new": (it["new"] or "")[:200],
                       "reason": it.get("reason") or ""})
        if len(sample) >= limit:
            break
    return {"counts": counts, "items": sample, "src": os.path.basename(src),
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
    return {
        "book": rep.get("book") or {},
        "pages": lay.get("pages") or rep.get("pages") or 0,
        "cjk_chars": qa.get("cjk_chars") or 0,
        "fix": {"fixed": rep.get("fix") or 0,
                "candidates": len(rep.get("fix_candidates") or [])},
        "toc": {"entries": lay.get("toc_entries") or len(entries),
                "matched": lay.get("matched") or len(matched),
                "source": lay.get("toc_source") or "",
                "tree": [{"level": m.get("level"), "title": m.get("title"),
                          "page": m.get("page"), "printed_page": m.get("printed_page"),
                          "score": m.get("score")} for m in matched]},
        "notes": {"total": (lay.get("notes") or {}).get("total", 0),
                  "linked": (lay.get("notes") or {}).get("linked", 0),
                  "orphan": (lay.get("notes") or {}).get("orphan", 0),
                  "pages": (lay.get("notes") or {}).get("pages", 0)},
        "qa": {"issues": _qa_issue_list(qa),
               "counts": qa_counts(qa),
               "truncated": any(len(qa.get(k) or []) >= cap
                                for k, cap in QA_LIST_CAPS.items()),
               "total": _qa_total(qa),
               "lower_bound": qa_lower_bound(qa)},
        "figures": {"made": figures.get("made", 0),
                    "files": len(figures.get("files") or [])},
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
    """书名 -> book id。只留 ascii 小写字母数字与连字符。"""
    s = (s or "").strip().lower()
    s = re.sub(r"[^a-z0-9-]+", "-", s)
    return s.strip("-")[:40]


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
                    ("model", "--model"), ("toc_depth", "--toc-depth"),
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
    if params.get("conservative_fix"):
        base += ["--conservative-fix"]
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
