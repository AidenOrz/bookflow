"""decisions_core.sources — 多路候选（disagree/audit/fix/qa/homoglyph/queue）转裁决表。"""
import difflib
import glob
import os
import re

import jsonio
import pagedoc

from .schema import (
    INSTANCE_MARGIN,
    INSTANCE_MIN_SCORE,
    VERDICTS,
    _doc,
    key_of,
    make_decision,
    page_name,
    page_path,
)
from .store import normalize


def _ocr_source(ocr_dir):
    """提取真实 OCR 来源目录名供 decisions.source 记录；缺省返回 None 保留旧默认。"""
    if not ocr_dir:
        return None
    name = os.path.basename(os.path.normpath(str(ocr_dir)))
    return {"a": name, "b": ""} if name else None


def from_disagree(disagree_list, source=None):
    """disagree.json（两版分歧）-> decisions。

    verdict A/B 是词表已经判出胜负的，直接可用（A = 原样保留，B = 采用第二版）；
    `?` = 词表判不出、要看图，转成 verdict=? 待裁决。
    """
    out = []
    for c in disagree_list or []:
        v = c.get("verdict") if c.get("verdict") in VERDICTS else "?"
        why = c.get("why") or ""
        if v == "A":
            note = "词表判 A 对（原样保留，仅登记）：" + why
        elif v == "B":
            note = "词表判 B 对（采用第二版）：" + why
        else:
            note = "待看图裁决：" + why
        out.append(make_decision(c.get("page"), c.get("y0"),
                                 A=c.get("A") or "", B=c.get("B") or "",
                                 verdict=v, replacement=None,
                                 level="L1", note=note))
    return _doc(out, queue_from="disagree", source=source)


def from_queue(queue_list):
    """旧 review_queue.json -> decisions（字段与 disagree 完全一致，只是来源标记不同）。"""
    d = from_disagree(queue_list)
    d["source"]["queue_from"] = "queue"
    return d


def _page_lines(ocr_dir, page):
    """某一页的全部行（按阅读顺序），连同页文件路径。

    同页去歧义（_pick_instance）需要**整页**的行与偏移，只拿「含错词的行」
    无法算出实例在页内的位置，所以这里与 _lines_with 分开。
    """
    path = page_path(ocr_dir, page)
    if not path:
        return path, []
    return path, (pagedoc.read(path).get("lines") or [])


def _lines_with(ocr_dir, page, wrong):
    """在某一页里找所有含 wrong 的行。返回 (页文件路径, [行])。"""
    path, lines = _page_lines(ocr_dir, page)
    return path, [L for L in lines if wrong in (L.get("t") or "")]


def _page_text(lines):
    """把一页的行按阅读顺序拼成整页文本，并给出每行的起始偏移。"""
    starts, parts, pos = [], [], 0
    for L in lines or []:
        starts.append(pos)
        t = L.get("t") or ""
        parts.append(t)
        pos += len(t) + 1
    return "\n".join(parts), starts


def _occurrences(lines, wrong):
    """按阅读顺序列出 wrong 在页内的每一处：(行下标, 行内偏移)。"""
    out = []
    for li, L in enumerate(lines or []):
        t = L.get("t") or ""
        i = t.find(wrong)
        while i >= 0:
            out.append((li, i))
            i = t.find(wrong, i + len(wrong))    # 不重叠，与 audit 的滑窗口径一致
    return out


def _instance_ordinal(lines, wrong, li, off):
    """这一处实例在本页里排第几（1 基）。给 note 说明用。"""
    occ = _occurrences(lines, wrong)
    try:
        return occ.index((li, off)) + 1
    except ValueError:
        return 1


def _pick_instance(lines, wrong, ctx):
    """同一页出现多处同一个错词时，挑出**候选真正来自的那一处**。"""
    occ = _occurrences(lines, wrong)
    if not occ:
        return None, None, ""
    if len(occ) == 1:
        return occ[0][0], occ[0][1], ""      # 全页只此一处，本来就没有歧义
    if not ctx:
        return None, None, ("本页有 %d 处「%s」，候选没带上下文（老数据），"
                            "无法确定是哪一处" % (len(occ), wrong))
    text, starts = _page_text(lines)
    n = len(wrong)
    cw = 20 if ctx[20:20 + n] == wrong else ctx.find(wrong)
    if cw < 0:
        cw = 0
    ctxn = ctx.replace("\n", " ")
    scored = []
    for li, off in occ:
        g = starts[li] + off
        a = g - cw
        win = text[max(0, a):a + len(ctxn)].replace("\n", " ")
        scored.append((difflib.SequenceMatcher(None, ctxn, win,
                       autojunk=False).ratio(), li, off))
    scored.sort(key=lambda x: -x[0])
    best, second = scored[0], scored[1]
    if best[0] < INSTANCE_MIN_SCORE or (best[0] - second[0]) < INSTANCE_MARGIN:
        return None, None, ("本页有 %d 处「%s」，上下文区分不出来（最高相似度 %.2f、"
                            "次高 %.2f），为避免改错位置交人工"
                            % (len(occ), wrong, best[0], second[0]))
    return best[1], best[2], ""


def find_cross_line(ocr_dir, page, wrong, right):
    """词被行长切断时的定位：wrong 的后半截在下一行行首。"""
    path = page_path(ocr_dir, page)
    if not path or not wrong:
        return None
    lines = pagedoc.read(path).get("lines") or []
    hits = []
    for i in range(len(lines) - 1):
        t = lines[i].get("t") or ""
        nxt = lines[i + 1].get("t") or ""
        for k in range(1, len(wrong)):
            head, tail = wrong[:k], wrong[k:]
            if t.endswith(head) and nxt.startswith(tail):
                hits.append((lines[i], lines[i + 1]))
                break
    if len(hits) != 1:
        return None
    L, nxt_line = hits[0]
    t = L.get("t") or ""
    nxt = nxt_line.get("t") or ""
    for k in range(1, len(wrong)):
        head, tail = wrong[:k], wrong[k:]
        if not (t.endswith(head) and nxt.startswith(tail)):
            continue
        if head != right[:k]:                       # 错在前半截 -> 本行
            return L, t[: -len(head)] + right[:k]
        if tail != right[k:]:                       # 错在后半截 -> 下一行
            return nxt_line, right[k:] + nxt[len(tail):]
        return None
    return None


def _overlay_line(target, cross_new, wrong, right):
    """把"跨行替换算出来的整行"叠加到"行内替换算出来的整行"上。"""
    wrong, right = wrong or "", right or ""
    if not target or not wrong:
        return None, "行内替换后的整行为空"
    for k in range(len(wrong) - 1, 0, -1):
        head = wrong[:k]
        if cross_new.endswith(right[:k]) and len(cross_new) >= k:
            if not target.endswith(head) or target.count(head) != 1:
                continue
            return target[: len(target) - k] + right[:k], None
        if cross_new.startswith(right[k:]) and target.startswith(head) \
                and target.count(head) == 1:
            return right[:k] + target[k:], None
    return None, "行内替换后的「%s」里找不到跨行那段「%s」" % (target, wrong)


def _find_nearby_audit_page(ocr_dir, page, wrong, ctx, back=15, fwd=2):
    """当前页找不到 audit 候选时，凭上下文在邻页（如章末页尾注的原页）严格唯一回溯。"""
    if page is None or not wrong or not ctx or not ocr_dir:
        return None
    ctx_norm = re.sub(r"[^\u4e00-\u9fff0-9a-zA-Z]", "", ctx)
    if len(ctx_norm) < 6:
        return None
    w_norm = re.sub(r"[^\u4e00-\u9fff0-9a-zA-Z]", "", wrong)
    cw = ctx_norm.find(w_norm) if w_norm else -1
    if cw < 0:
        cw = len(ctx_norm) // 2

    cand_pages = sorted(
        (p for p in range(max(1, int(page) - back), int(page) + fwd + 1) if p != int(page)),
        key=lambda p: (abs(p - int(page)), p),
    )
    scored = []
    for p in cand_pages:
        _path, plain = _page_lines(ocr_dir, p)
        if not plain:
            continue
        joined = "".join(L.get("t") or "" for L in plain)
        if wrong not in joined:
            continue
        j_norm = re.sub(r"[^\u4e00-\u9fff0-9a-zA-Z]", "", joined)
        best_r = 0.0
        pos = j_norm.find(w_norm) if w_norm else -1
        while pos >= 0:
            a = max(0, pos - cw)
            win = j_norm[a:a + len(ctx_norm)]
            r = difflib.SequenceMatcher(None, ctx_norm, win, autojunk=False).ratio()
            if r > best_r:
                best_r = r
            pos = j_norm.find(w_norm, pos + max(1, len(w_norm)))
        if best_r >= 0.65:
            scored.append((best_r, p, plain))
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    if len(scored) > 1 and (scored[0][0] - scored[1][0]) < INSTANCE_MARGIN:
        return None
    return scored[0][1], scored[0][2]


def from_audit(audit_list, report_json_path=None, ocr_dir=""):
    """audit.json（词表可疑字）-> decisions。audit 只出清单、不自动改，这里补上回路。"""
    try:
        import audit as _audit
        page_map = _audit.load_page_map(report_json_path) if report_json_path else None
    except Exception:
        _audit, page_map = None, None

    out = []
    grouped = {}
    for i, h in enumerate(audit_list or []):
        wrong = h.get("wrong") or ""
        right = h.get("right") or ""
        pos = h.get("pos")
        page = h.get("page")
        if page is None and pos is not None and page_map and _audit is not None:
            page = _audit.page_of(page_map, int(pos))
        path, plain = _page_lines(ocr_dir, page) if page is not None else (None, [])
        hits = [L for L in plain if wrong in (L.get("t") or "")]

        if not hits:
            cross = find_cross_line(ocr_dir, page, wrong, right) if page is not None else None
            orig_page = page
            nearby_note = ""
            if not cross:
                nearby = _find_nearby_audit_page(ocr_dir, page, wrong, h.get("ctx"))
                if nearby:
                    page, plain = nearby
                    nearby_note = "邻页回溯 %s→%s" % (page_name(orig_page), page_name(page))
                    hits = [L for L in plain if wrong in (L.get("t") or "")]
                    if not hits:
                        cross = find_cross_line(ocr_dir, page, wrong, right)
            if cross:
                L, new = cross
                page = page_name(page)
                cross_li = None
                for idx_l, item_l in enumerate(plain):
                    if item_l is L:
                        cross_li = idx_l
                        break
                if cross_li is None:
                    sig_l = (L.get("y0"), L.get("x0"), L.get("t"))
                    for idx_l, item_l in enumerate(plain):
                        if (item_l.get("y0"), item_l.get("x0"), item_l.get("t")) == sig_l:
                            cross_li = idx_l
                            break
                if cross_li is not None:
                    k = (page, cross_li)
                else:
                    k = (page, "cross", L.get("y0"), L.get("x0"), L.get("t"))
                g = grouped.get(k)
                if g is None:
                    g = grouped[k] = {"page": page, "y0": L.get("y0"),
                                      "A": L.get("t") or "", "B": L.get("t") or "",
                                      "pairs": [], "freq": [], "cross": [], "nearby": []}
                if nearby_note:
                    g["nearby"].append(nearby_note)
                g["cross"].append({
                    "wrong": wrong, "right": right, "new": new,
                    "note": "跨行定位：「%s」→「%s」（词被行长切断，%s）；"
                            "整行覆盖只作用在错误那一行，另一半留在原来的行"
                            % (wrong, right,
                               "错字是前半截，就在本行"
                               if L is not None and (L.get("t") or "").endswith(wrong[:1])
                               else "错字是后半截，落在下一行"),
                })
                continue
        else:
            nearby_note = ""
        if not hits:
            if page is None:
                why = "缺页码映射（report.json 的 layout.page_map），无法定位到页"
            elif not path:
                why = "找不到页文件 p-%s.png.json" % (("%03d" % page) if page is not None else "?")
            else:
                why = "%s 里没有含「%s」的行" % (os.path.basename(path), wrong)
            out.append(make_decision(
                page, None, A="", B="", verdict="?", replacement=None,
                level="L3",
                note="未定位行：" + why + "；建议人工翻原书核对「%s」→「%s」" % (wrong, right),
                tag=pos if pos is not None else i))
            continue

        li, off, why = _pick_instance(plain, wrong, h.get("ctx"))
        if li is None:
            out.append(make_decision(
                page_name(page), None, A="", B="", verdict="?", replacement=None,
                level="L3", need_line_confirm=True,
                note="未定位到具体实例：%s；必须人工整行确认后再改「%s」→「%s」"
                     % (why or "本页有多处同词，上下文对不上", wrong, right)
                     + ("（%s）" % nearby_note if nearby_note else ""),
                tag=pos if pos is not None else i))
            continue
        L = plain[li]
        t = L.get("t") or ""
        page = page_name(page)
        k = (page, li)
        g = grouped.get(k)
        if g is None:
            g = grouped[k] = {"page": page, "y0": L.get("y0"), "A": t, "B": t,
                              "pairs": [], "freq": [], "cross": [], "nearby": []}
        if nearby_note:
            g["nearby"].append(nearby_note)
        g["B"] = g["B"][:off] + right + g["B"][off + len(wrong):]
        g["pairs"].append("%s→%s" % (wrong, right))
        g["freq"].append(h.get("freq"))
        occ = _occurrences(plain, wrong)
        g.setdefault("occ", []).append({
            "line": li, "col": off,
            "ordinal": _instance_ordinal(plain, wrong, li, off),
            "total": len(occ),
        })
        if len(occ) > 1:
            g.setdefault("multi", len(occ))
            g.setdefault("where", []).append(_instance_ordinal(plain, wrong, li, off))

    for k, g in grouped.items():
        pairs = "、".join(g["pairs"])
        note = "audit 词表建议 %s；需看图确认" % pairs if pairs else "需看图确认"
        if g.get("nearby"):
            note += "（" + "、".join(dict.fromkeys(g["nearby"])) + "）"
        if g.get("multi"):
            note += "；本页有 %d 处该词，按上下文定位到第 %s 处" % (
                g["multi"], "、".join(str(x) for x in (g.get("where") or [1])))
        cross = g.get("cross") or []
        if not cross:
            out.append(make_decision(
                g["page"], g["y0"], A=g["A"], B=g["B"],
                verdict="B", replacement=None, level="L1", note=note,
                occ=(g.get("occ") or [None])[0]))
            continue
        base = g["B"] if g["pairs"] else g["A"]
        target, ok, extra = base, True, []
        for c in cross:
            cand, why = _overlay_line(target, c["new"], c["wrong"], c["right"])
            if cand is not None:
                target = cand
            else:
                ok = False
                extra.append(why)
        if ok:
            out.append(make_decision(
                g["page"], g["y0"], A=g["A"], B=target,
                verdict="B", replacement=None, level="L1",
                note="；".join([note] + [c["note"] for c in cross])))
        elif not g["pairs"]:
            out.append(make_decision(
                g["page"], g["y0"], A=g["A"], B=cross[0]["new"],
                verdict="B", replacement=None, level="L1",
                note="；".join([note] + [cross[0]["note"]])))
        else:
            out.append(make_decision(
                g["page"], g["y0"], A="", B="", verdict="?", replacement=None,
                level="L3",
                note="同一行有两种改法，须人工裁决：①行内 %s → 「%s」；②跨行 %s"
                     "（按行内替换先算，叠加后仍不等于期望：%s）"
                     % (pairs or "（无）", base,
                        "；".join(c["note"] for c in cross),
                        "、".join(extra) or "结果不一致")))
    return _doc(out, queue_from="audit", source=_ocr_source(ocr_dir))


def _load_page_map_helper(report_json_path):
    """读取 report.json 中的 layout.page_map；缺失返回 (None, {}, '')。"""
    if not report_json_path or not os.path.exists(report_json_path):
        return None, {}, ""
    try:
        rep = jsonio.read(report_json_path) or {}
    except (ValueError, OSError):
        return None, {}, ""
    pm = ((rep.get("layout") or {}).get("page_map") or None)
    if pm:
        pm = [(int(o), int(p)) for o, p in pm]
    md_flat = ""
    md_p = os.path.join(os.path.dirname(os.path.abspath(report_json_path)), "book.md")
    if os.path.isfile(md_p):
        try:
            md_flat = jsonio.read_text(md_p).replace("\n", " ")
        except (OSError, UnicodeDecodeError):
            md_flat = ""
    return pm, rep, md_flat


def _page_of_offset(page_map, offset):
    if not page_map or offset is None:
        return None
    try:
        import audit as _audit
        return _audit.page_of(page_map, int(offset))
    except Exception:
        lo, hi, best = 0, len(page_map) - 1, None
        off = int(offset)
        while lo <= hi:
            mid = (lo + hi) // 2
            if page_map[mid][0] <= off:
                best = page_map[mid][1]
                lo = mid + 1
            else:
                hi = mid - 1
        return best


def _scan_ocr_page_for_ctx(ocr_dir, wrong, ctx):
    """缺 page_map 时兜底在 ocr_dir 里按上下文唯一定位页名；不唯一则返回 None。"""
    if not ocr_dir or not os.path.isdir(ocr_dir) or not wrong or not ctx:
        return None
    hits = []
    for fp in sorted(glob.glob(os.path.join(ocr_dir, "*.png.json"))):
        try:
            pd = pagedoc.read(fp)
        except (ValueError, OSError):
            continue
        lines = pd.get("lines") or []
        if not any(wrong in (L.get("t") or "") for L in lines):
            continue
        li, _off, _why = _pick_instance(lines, wrong, ctx)
        if li is not None:
            hits.append(page_name(pd.get("name") or os.path.basename(fp).replace(".json", "")))
            if len(hits) > 1:
                return None
    return hits[0] if len(hits) == 1 else None


def from_fix_candidates(report_json_path, ocr_dir=""):
    """report.json 的 fix_candidates + dash_candidates -> decisions。

    利用 layout.page_map + book.md 上下文偏移 + _pick_instance 精确定位 page@y0。
    默认 verdict="?"（待裁决，尤其是破折号候选绝不盲改），B 侧填入建议替换后的整行。
    """
    page_map, rep, md_flat = _load_page_map_helper(report_json_path)
    raw = list(rep.get("fix_candidates") or []) + list(rep.get("dash_candidates") or [])
    seen_raw = set()
    cands = []
    for c in raw:
        if not isinstance(c, dict):
            continue
        sig = (c.get("suggest") or "", c.get("ctx") or "", c.get("page"))
        if sig in seen_raw:
            continue
        seen_raw.add(sig)
        cands.append(c)

    out = []
    grouped = {}
    ctx_cursors = {}

    for i, c in enumerate(cands):
        suggest = str(c.get("suggest") or "")
        if "→" not in suggest:
            continue
        wrong, right = suggest.split("→", 1)
        if not wrong:
            continue
        rule = str(c.get("rule") or suggest)
        ctx = str(c.get("ctx") or "")
        page = c.get("page")
        pos = c.get("pos")

        if page is None:
            if pos is not None and page_map:
                page = _page_of_offset(page_map, pos)
            elif md_flat and ctx and page_map:
                start = ctx_cursors.get(ctx, 0)
                idx = md_flat.find(ctx, start)
                if idx < 0 and start > 0:
                    idx = md_flat.find(ctx)
                if idx >= 0:
                    ctx_cursors[ctx] = idx + 1
                    w_off = ctx.find(wrong)
                    page = _page_of_offset(page_map, idx + (w_off if w_off >= 0 else 0))
            if page is None:
                page = _scan_ocr_page_for_ctx(ocr_dir, wrong, ctx)

        if page is None:
            out.append(make_decision(
                None, None, A="", B="", verdict="?", replacement=None, level="L3",
                note="未定位 fix 候选（缺页码映射或上下文未命中）：%s" % suggest,
                tag="fix%d" % i))
            continue

        pn = page_name(page)
        path, plain = _page_lines(ocr_dir, pn)
        hits = [L for L in plain if wrong in (L.get("t") or "")]
        if not hits:
            why = ("找不到页文件 %s" % pn) if not path else ("%s 里没有含「%s」的行" % (os.path.basename(path), wrong))
            out.append(make_decision(
                pn, None, A="", B="", verdict="?", replacement=None, level="L3",
                note="未定位行：%s；fix 候选「%s」→「%s」" % (why, wrong, right),
                tag="fix%d" % i))
            continue

        li, off, why = _pick_instance(plain, wrong, ctx)
        if li is None:
            out.append(make_decision(
                pn, None, A="", B="", verdict="?", replacement=None,
                level="L3", need_line_confirm=True,
                note="未定位到具体实例：%s；fix 候选「%s」→「%s」" % (why, wrong, right),
                tag="fix%d" % i))
            continue

        L = plain[li]
        t = L.get("t") or ""
        k = (pn, li)
        g = grouped.get(k)
        if g is None:
            occ_all = _occurrences(plain, wrong)
            g = grouped[k] = {
                "page": pn, "y0": L.get("y0"), "A": t,
                "edits": [], "rules": [],
                "occ": {
                    "line": li, "col": off,
                    "ordinal": _instance_ordinal(plain, wrong, li, off),
                    "total": len(occ_all),
                },
            }
        g["edits"].append((off, len(wrong), right))
        g["rules"].append("%s（%s）" % (suggest, rule) if rule != suggest else suggest)

    for _k, g in grouped.items():
        b_text = g["A"]
        seen_off = set()
        for off, wlen, right in sorted(g["edits"], key=lambda x: -x[0]):
            if off in seen_off:
                continue
            seen_off.add(off)
            b_text = b_text[:off] + right + b_text[off + wlen:]
        note = "fix 候选 %s；需看图裁决" % "、".join(dict.fromkeys(g["rules"]))
        out.append(make_decision(
            g["page"], g["y0"], A=g["A"], B=b_text,
            verdict="?", replacement=None, level="L1",
            note=note, occ=g["occ"]))

    return _doc(out, queue_from="fix", source=_ocr_source(ocr_dir))


def _group_visual_lines(plain):
    """按视觉行（纵坐标相近）对页内文本框分组，组内按 x0 从左到右排列。"""
    items = []
    for L in plain:
        try:
            y0 = float(L.get("y0") or 0.0)
            y1 = float(L.get("y1") if L.get("y1") is not None else (y0 + 40.0))
            x0 = float(L.get("x0") or 0.0)
        except (TypeError, ValueError):
            continue
        h = max(20.0, y1 - y0)
        yc = (y0 + y1) / 2.0
        items.append((yc, y0, x0, h, L))
    items.sort(key=lambda t: (t[0], t[2]))

    groups = []
    cur = []
    grp_yc = grp_y0 = grp_h = 0.0
    for yc, y0, x0, h, L in items:
        if not cur:
            cur = [(x0, L)]
            grp_yc, grp_y0, grp_h = yc, y0, h
            continue
        tol_h = max(grp_h, h)
        if abs(yc - grp_yc) <= 0.5 * tol_h and abs(y0 - grp_y0) <= 0.6 * tol_h:
            cur.append((x0, L))
            grp_h = max(grp_h, h)
        else:
            cur.sort(key=lambda p: p[0])
            groups.append([p[1] for p in cur])
            cur = [(x0, L)]
            grp_yc, grp_y0, grp_h = yc, y0, h
    if cur:
        cur.sort(key=lambda p: p[0])
        groups.append([p[1] for p in cur])
    return groups


def _match_merged_low_score(plain, snippet, score_val):
    """当单行文本无法匹配 QA LOW_SCORE 时，按同视觉行合并多框文本后再匹配。"""
    snip_norm = re.sub(r"\s+", "", snippet or "")
    if len(snip_norm) < 2:
        return [], ""

    cand_groups = []
    for grp in _group_visual_lines(plain):
        if len(grp) < 2:
            continue
        joined = "".join((L.get("t") or "") for L in grp)
        joined_norm = re.sub(r"\s+", "", joined)
        if joined_norm.startswith(snip_norm) or snip_norm in joined_norm:
            cand_groups.append((grp, joined))

    if not cand_groups:
        return [], ""

    win_grp = win_joined = None
    if len(cand_groups) == 1:
        win_grp, win_joined = cand_groups[0]
    elif score_val is not None:
        scored = sorted(
            cand_groups,
            key=lambda gj: min(abs(float(L.get("s", 1.0)) - score_val) for L in gj[0]),
        )
        d0 = min(abs(float(L.get("s", 1.0)) - score_val) for L in scored[0][0])
        d1 = min(abs(float(L.get("s", 1.0)) - score_val) for L in scored[1][0])
        if d0 + 0.02 < d1:
            win_grp, win_joined = scored[0]

    if not win_grp:
        return [], ""

    if score_val is not None:
        chosen = min(
            win_grp,
            key=lambda L: (abs(float(L.get("s", 1.0)) - score_val), float(L.get("x0") or 0.0)),
        )
    else:
        chosen = min(
            win_grp,
            key=lambda L: (float(L.get("s", 1.0)), float(L.get("x0") or 0.0)),
        )
    return [chosen], win_joined


def from_qa(report_json_path, ocr_dir=""):
    """report.json 的 qa.low_score + qa.short_lines -> decisions。

    qa 中的页号通常是 0 基 idx；反查对应页 JSON 精确定位到 page@y0，
    A 填原行文本、B 留空、verdict="?" 待看图核对（选 A 保留或 C 改写）。
    """
    page_map, rep, _md = _load_page_map_helper(report_json_path)
    qa_blk = rep.get("qa") or {}
    raw_items = []
    for item in (qa_blk.get("low_score") or []):
        raw_items.append(("LOW_SCORE", item))
    for item in (qa_blk.get("short_lines") or []):
        raw_items.append(("SHORT_LINE", item))

    out = []
    grouped = {}
    for idx, (fallback_kind, item) in enumerate(raw_items):
        if isinstance(item, dict):
            kind = item.get("kind") or fallback_kind
            page = item.get("page")
            if page is None and item.get("page_idx") is not None:
                page = int(item["page_idx"]) + 1
            if page is None and item.get("pos") is not None and page_map:
                page = _page_of_offset(page_map, item["pos"])
            detail = str(item.get("text") or item.get("detail") or "")
        elif isinstance(item, (list, tuple)) and len(item) >= 3:
            kind = str(item[0] or fallback_kind)
            page = int(item[1]) + 1 if item[1] is not None else None
            detail = str(item[2] or "")
        else:
            continue

        if page is None:
            out.append(make_decision(
                None, None, A="", B="", verdict="?", replacement=None, level="L3",
                note="未定位 QA %s（缺页码）：%s" % (kind, detail), tag="qa%d" % idx))
            continue

        pn = page_name(page)
        path, plain = _page_lines(ocr_dir, pn)
        if not plain:
            why = ("找不到页文件 %s" % pn) if not path else ("%s 为空" % os.path.basename(path))
            out.append(make_decision(
                pn, None, A="", B="", verdict="?", replacement=None, level="L3",
                note="未定位 QA %s（%s）：%s" % (kind, why, detail), tag="qa%d" % idx))
            continue

        matched_lines = []
        note_desc = ""
        if kind == "LOW_SCORE":
            parts = detail.split(" ", 1)
            score_val = None
            snippet = detail.strip()
            if len(parts) == 2:
                try:
                    score_val = float(parts[0])
                    snippet = parts[1].strip()
                except ValueError:
                    pass
            cands_l = [L for L in plain if snippet and (
                (L.get("t") or "").strip().startswith(snippet) or snippet in (L.get("t") or ""))]
            if len(cands_l) > 1 and score_val is not None:
                scored = sorted(cands_l, key=lambda L: abs(float(L.get("s", 1.0)) - score_val))
                if len(scored) == 1 or abs(float(scored[0].get("s", 1.0)) - score_val) + 0.02 < abs(float(scored[1].get("s", 1.0)) - score_val):
                    cands_l = [scored[0]]
            merged_text = ""
            if not cands_l and snippet:
                cands_l, merged_text = _match_merged_low_score(plain, snippet, score_val)
            matched_lines = cands_l
            if merged_text:
                note_desc = "QA 低置信行(%s，同行分段定位：%s)：请看图核对，保留选 A 或人工改写选 C" % (
                    detail, merged_text[:40])
            else:
                note_desc = "QA 低置信行(%s)：请看图核对，保留选 A 或人工改写选 C" % detail
        else:
            snippet = detail.strip()
            matched_lines = [L for L in plain if (L.get("t") or "").strip() == snippet]
            note_desc = "QA 可疑短行(%s)：请看图核对，保留选 A 或人工改写选 C" % snippet

        if len(matched_lines) == 1:
            L = matched_lines[0]
            k = key_of(pn, L.get("y0"))
            g = grouped.get(k)
            if g is None:
                g = grouped[k] = {"page": pn, "y0": L.get("y0"), "A": L.get("t") or "", "notes": []}
            g["notes"].append(note_desc)
        elif len(matched_lines) > 1 and snippet:
            li, _off, why = _pick_instance(plain, snippet, snippet)
            if li is not None:
                L = plain[li]
                k = key_of(pn, L.get("y0"))
                g = grouped.get(k)
                if g is None:
                    g = grouped[k] = {"page": pn, "y0": L.get("y0"), "A": L.get("t") or "", "notes": []}
                g["notes"].append(note_desc)
            else:
                out.append(make_decision(
                    pn, None, A="", B="", verdict="?", replacement=None,
                    level="L3", need_line_confirm=True,
                    note="QA %s（同页多处，须整行确认）：%s" % (kind, detail),
                    tag="qa%d" % idx))
        else:
            out.append(make_decision(
                pn, None, A="", B="", verdict="?", replacement=None, level="L3",
                note="未定位 QA %s（%s 内无匹配）：%s" % (kind, os.path.basename(path), detail),
                tag="qa%d" % idx))

    for _k, g in grouped.items():
        out.append(make_decision(
            g["page"], g["y0"], A=g["A"], B="", verdict="?", replacement=None,
            level="L1", note="；".join(dict.fromkeys(g["notes"]))))

    return _doc(out, queue_from="qa", source=_ocr_source(ocr_dir))


def _homo_key(s):
    """同形字归一键：一一<->——、O<->0、l<->1（不将单字「一」视同「—」）。"""
    return (s or "").replace("一一", "\u2014\u2014").replace("O", "0").replace("l", "1")


def homoglyph_candidates(ocr_text_dir, ocr_dir):
    """检测文字层(ocr_text)与 OCR(ocr_dir)之间的同形字差异，优先采用 OCR 视觉字形。

    覆盖三类：一一<->——（破折号映射错）、0<->O、1<->l。
    """
    src_meta = {
        "a": os.path.basename(os.path.normpath(ocr_text_dir or "")),
        "b": os.path.basename(os.path.normpath(ocr_dir or "")),
    }
    if not ocr_text_dir or not ocr_dir or not os.path.isdir(ocr_text_dir) or not os.path.isdir(ocr_dir):
        return _doc([], queue_from="homoglyph", source=src_meta)

    import disagree as _dis

    def _by_no(d):
        m = {}
        for fp in sorted(glob.glob(os.path.join(d, "*.png.json"))):
            bn = os.path.basename(fp)
            mm = re.search(r"(\d+)", bn)
            if mm:
                m[int(mm.group(1))] = (bn[:-5], fp)
        return m

    ma = _by_no(ocr_text_dir)
    mb = _by_no(ocr_dir)
    out = []
    for no in sorted(set(ma) & set(mb)):
        pn, fa = ma[no]
        _bn, fb = mb[no]
        try:
            la = pagedoc.read(fa).get("lines") or []
            lb = pagedoc.read(fb).get("lines") or []
        except (ValueError, OSError):
            continue
        for A, B in _dis._align_lines_by_y(la, lb):
            ta = A.get("t") or ""
            tb = B.get("t") or ""
            if not ta or not tb or ta == tb:
                continue
            sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
            homo_ops = []
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag != "replace":
                    continue
                sa, sb = ta[i1:i2], tb[j1:j2]
                if sa != sb and _homo_key(sa) == _homo_key(sb):
                    homo_ops.append((i1, i2, sa, sb))
            if not homo_ops:
                continue
            new_b = ta
            pairs = []
            for i1, i2, sa, sb in sorted(homo_ops, key=lambda x: -x[0]):
                new_b = new_b[:i1] + sb + new_b[i2:]
                pairs.append("%s→%s" % (sa, sb))
            pairs.reverse()
            if new_b == ta:
                continue
            out.append(make_decision(
                page_name(pn), A.get("y0"), A=ta, B=new_b,
                verdict="B", replacement=None, level="L1",
                note="同形字核对（文字层 vs OCR 视觉字形，采用 OCR）：%s" % "、".join(pairs)))
    return _doc(out, queue_from="homoglyph", source=src_meta)


def guess_kind(items):
    """猜一份候选列表是哪一路来源：audit 的 hit 有 wrong/right，disagree 有 A/B + why。"""
    for it in items or []:
        if isinstance(it, dict) and "wrong" in it and "right" in it:
            return "audit"
    for it in items or []:
        if isinstance(it, dict) and ("why" in it or "sA" in it or ("A" in it and "B" in it)):
            return "disagree"
    return "queue"


def load_any(path, kind=None, report=None, ocr_dir="", ocr=""):
    """按文件内容自动分派到 from_disagree / from_audit / from_queue。

    `ocr` 是 `ocr_dir` 的别名——bookflow.py 的 decisions 阶段用 dec.load_any(p, kind=…,
    report=…, ocr=…) 调用，参数名对齐调用方。
    """
    data = jsonio.read(path)
    if isinstance(data, dict) and "decisions" in data:
        return normalize(data)
    if isinstance(data, dict) and "candidates" in data:
        return from_disagree(data.get("candidates") or [],
                             source=data.get("source"))
    kind = kind or guess_kind(data)
    if kind == "audit":
        rp = report or os.path.join(os.path.dirname(os.path.abspath(path)), "report.json")
        return from_audit(data, rp, ocr or ocr_dir)
    if kind == "disagree":
        return from_disagree(data)
    return from_queue(data)
