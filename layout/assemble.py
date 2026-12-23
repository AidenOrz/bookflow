"""layout.assemble — 图表插入规划、正文合段组装、Markdown 渲染与页码映射。"""
from dataclasses import dataclass
from difflib import SequenceMatcher
import re
import statistics
from typing import Any

from .figures import (
    TABLE_MIN_COLS,
    TABLE_MIN_RATIO,
    _extract_caption_groups,
    _has_intervening_block,
    _is_short_sublabel,
    _keep_raw,
    _merge_figure_boxes,
    _sanitize_caption,
    find_figures,
    find_tables,
    group_table_text,
    plate_bbox,
    plate_like,
    table_blocks,
    table_quality,
)
from .heads import unify_title
from .notes import apply_subs
from .text import FIG_REGIONS, L1_PAT, PAGE_NO, TBL_REGIONS, char_width, elen, norm
from .toc import file_page_of

BACK_COVER = re.compile(r"ISBN|图书在版编目|定价|责任编辑")


def drop_back_cover(pages):
    """剥掉封底：末页含 ISBN/定价 且行数明显偏少时，整页丢弃（最多看末两页）。"""
    n_lines = [len(p["lines"]) for p in pages]
    med = statistics.median(n_lines) if n_lines else 0
    while len(pages) > 1:
        last = pages[-1]
        txt = "".join(L["t"] for L in last["lines"])
        if BACK_COVER.search(txt) and len(last["lines"]) < 0.6 * med:
            pages.pop()
        else:
            break
    return pages


def plan_regions(pages, cleaned, bw, bh, toc_ids=None):
    """把图 / 表区变成「在原文位置插入的块」，返回 (ins, report)。

      ins    {(页idx, 行idx): [块, ...]}，表示「在清洗后的这一行之前插入」。
             块是 ("fig"|"tbl_img"|"tbl", 内容, 页idx, [(页idx, 行idx), ...], ...)，
             其中 [(页idx, 行idx), ...] 是这个块取代（消费）的所有行（含图/表注）。
      report 计数与 items，写进 report.json 供核对与 WebUI 画廊展示。

    行索引按 **clean_page 之后** 的行序，因为 assemble 遍历的正是那份行。
    """
    ins = {}
    report = {"figures": 0, "tables": 0, "table_lines": 0, "figure_lines": 0,
              "plates": 0, "items": [], "_dedup_gone": []}

    def anchor_before(rows, y):
        """第一个 y0 >= y 的清洗行索引；没有就返回 len(rows)（= 插在页末）。"""
        for i, L in enumerate(rows):
            if L["y0"] >= y:
                return i
        return len(rows)

    toc_ids = toc_ids or set()
    def page_no_of(pi):
        """页 idx -> 真实文件页号（1 基）；页名未知返回 None，不猜 pi+1。"""
        return file_page_of(pages, pi)
    for p in pages:
        pi = p["idx"]
        rows = cleaned.get(pi) or []
        if not rows:
            continue
        # 目录页整页跳过：目录本身是「一串短行 + 行尾页码」，几何上跟表格一模一样
        if pi in toc_ids:
            continue
        pos = {id(L): i for i, L in enumerate(rows)}
        tabs = find_tables(p)
        page_blocks = []  # [{"kind": "fig"|"tbl_img"|"tbl_text", "name": ..., "bbox": ..., ...}]
        covered_tabs = set()
        tbl_img_seq = 0

        # ---- 表格：整块聚成一段文字或按完整表框裁图
        for blk in table_blocks(p, rows, bw, bh):
            idxs = [pos[id(L)] for L in blk if id(L) in pos]
            if not idxs:
                continue
            ys0 = min(L["y0"] for L in blk)
            ys1 = max(L["y1"] for L in blk)
            xs0 = min(L["x0"] for L in blk)
            xs1 = max(L["x1"] for L in blk)
            bbox = (xs0, ys0, xs1, ys1)
            for ti, tb in enumerate(tabs):
                overlaps = (min(xs1, tb[2]) > max(xs0, tb[0])
                            and min(ys1, tb[3]) > max(ys0, tb[1]))
                has_line = any(tb[1] <= (L["y0"] + L["y1"]) / 2.0 <= tb[3]
                               and tb[0] - 0.5 * bw <= L["x0"] <= tb[2] + 0.5 * bw
                               for L in blk)
                if overlaps or has_line:
                    bbox = (min(bbox[0], tb[0]), min(bbox[1], tb[1]),
                            max(bbox[2], tb[2]), max(bbox[3], tb[3]))
                    covered_tabs.add(ti)

            ratio, modal, _nvis = table_quality(blk, bw, bh)
            rows_gone = [(pi, i) for i in idxs]
            if ratio >= TABLE_MIN_RATIO and modal >= TABLE_MIN_COLS:
                text = group_table_text(blk, bw, bh).strip()
                if not text:
                    continue
                page_blocks.append({
                    "kind": "tbl_text", "ins_kind": "tbl", "content": text,
                    "name": "", "bbox": bbox, "anchor": min(idxs),
                    "rows_gone": rows_gone, "captions": [], "cap_x0s": [],
                })
                report["tables"] += 1
                report["table_lines"] += len(idxs)
            else:
                tbl_img_seq += 1
                tname = "tbl-p%03d-%d.png" % (pi + 1, tbl_img_seq)
                report["garbled_tables"] = report.get("garbled_tables", 0) + 1
                page_blocks.append({
                    "kind": "tbl_img", "ins_kind": "tbl_img", "content": tname,
                    "name": tname, "bbox": bbox, "anchor": min(idxs),
                    "rows_gone": rows_gone, "captions": [], "cap_x0s": [],
                })
                report["figures"] += 1
                report["figure_lines"] += len(idxs)

        # 未被多行 table_blocks 覆盖的孤立 REG table（0~1 行 OCR）也按完整表框裁图
        for ti, tb in enumerate(tabs):
            if ti in covered_tabs:
                continue
            tbl_img_seq += 1
            tname = "tbl-p%03d-%d.png" % (pi + 1, tbl_img_seq)
            inside = [i for i, L in enumerate(rows)
                      if tb[1] <= (L["y0"] + L["y1"]) / 2.0 <= tb[3]
                      and tb[0] - 0.5 * bw <= L["x0"] <= tb[2] + 0.5 * bw
                      and not _keep_raw(p, L)]
            a = inside[0] if inside else anchor_before(rows, tb[3])
            report["garbled_tables"] = report.get("garbled_tables", 0) + 1
            page_blocks.append({
                "kind": "tbl_img", "ins_kind": "tbl_img", "content": tname,
                "name": tname, "bbox": tb, "anchor": a,
                "rows_gone": [(pi, i) for i in inside], "captions": [], "cap_x0s": [],
            })
            report["figures"] += 1
            report["figure_lines"] += len(inside)

        # ---- 插图：同带聚合并把区域里的 OCR 行换成裁出来的图
        boxes = _merge_figure_boxes(p, find_figures(p), bh)
        if not boxes and plate_like(p, rows):
            boxes = [plate_bbox(p)]
            report["plates"] = report.get("plates", 0) + 1
        for k, b in enumerate(boxes, 1):
            inside = []
            for i, L in enumerate(rows):
                cy = (L["y0"] + L["y1"]) / 2.0
                cx = (L["x0"] + L["x1"]) / 2.0
                if b[1] <= cy <= b[3] and b[0] <= cx <= b[2] and not _keep_raw(p, L):
                    inside.append(i)
            a = inside[0] if inside else anchor_before(rows, b[3])
            fname = "fig-p%03d-%d.png" % (pi + 1, k)
            page_blocks.append({
                "kind": "fig", "ins_kind": "fig", "content": fname,
                "name": fname, "bbox": b, "anchor": a,
                "rows_gone": [(pi, i) for i in inside], "captions": [], "cap_x0s": [],
            })
            report["figures"] += 1
            report["figure_lines"] += len(inside)

        # ---- 图注 / 表注：去重并绑定到对应图/表块，全部命中行加入 gone
        cap_groups = _extract_caption_groups(p, rows, bh)
        cap_block_regs = {"text", "content", "paragraph_title", "doc_title"} | FIG_REGIONS | TBL_REGIONS
        for cg in cap_groups:
            cb = cg["bbox"]
            ctext = cg["text"]
            is_tbl_cap = bool(re.match(r"^(?:表|附表|Table)", ctext, re.I))
            best_blk, best_score = None, None
            for blk in page_blocks:
                bb = blk["bbox"]
                vgap = max(0.0, cb[1] - bb[3], bb[1] - cb[3])
                if vgap > 3.0 * bh:
                    continue
                if vgap > 0:
                    g_top, g_bot = min(cb[3], bb[3]), max(cb[1], bb[1])
                    if _has_intervening_block(
                            p, g_top, g_bot, bh, [bb, cb],
                            block_regions=cap_block_regs,
                            line_block_regions={"text", "content", "paragraph_title", "doc_title"},
                            allow_unassigned_sublabels=True):
                        continue
                blk_is_tbl = blk["kind"] in ("tbl_img", "tbl_text")
                kind_bonus = 1 if (is_tbl_cap == blk_is_tbl) else 0
                if is_tbl_cap:
                    side_bonus = 1 if bb[1] >= cb[1] - 0.5 * bh else 0
                else:
                    side_bonus = 1 if bb[3] <= cb[3] + 0.5 * bh else 0
                sc = (kind_bonus, side_bonus, -vgap)
                if best_score is None or sc > best_score:
                    best_blk, best_score = blk, sc
            if best_blk is not None:
                best_blk["cap_x0s"].append((cb[0], ctext))
                existing = {i for _, i in best_blk["rows_gone"]}
                for ci in cg["idxs"]:
                    if ci not in existing:
                        best_blk["rows_gone"].append((pi, ci))
                        existing.add(ci)
                # 若图框与图注之间夹着短未归属子标签（如 p-088「思考」），一并消费以免粘连正文
                bb = best_blk["bbox"]
                if cb[1] > bb[3]:
                    for si, sL in enumerate(rows):
                        if si in existing:
                            continue
                        scy = (sL["y0"] + sL["y1"]) / 2.0
                        if (sL.get("region") in (None, "unassigned")
                                and bb[3] - 0.1 * bh <= scy <= cb[1] + 0.1 * bh
                                and _is_short_sublabel(sL["t"])):
                            best_blk["rows_gone"].append((pi, si))
                            existing.add(si)
            else:
                for ci in cg["idxs"]:
                    if ci != cg["best_idx"]:
                        report["_dedup_gone"].append((pi, ci))

        page_blocks.sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))
        for blk in page_blocks:
            cap = " ".join(t for _, t in sorted(blk["cap_x0s"], key=lambda x: x[0])).strip()
            item_bbox = [round(v, 1) for v in blk["bbox"]]
            if blk["ins_kind"] == "tbl_img":
                ins_entry = (blk["ins_kind"], blk["content"], pi, blk["rows_gone"],
                             blk["bbox"], cap)
            else:
                ins_entry = (blk["ins_kind"], blk["content"], pi, blk["rows_gone"],
                             None, cap)
            ins.setdefault((pi, blk["anchor"]), []).append(ins_entry)
            report["items"].append({
                "kind": blk["kind"],
                "page": page_no_of(pi),
                "name": blk["name"],
                "caption": cap,
                "bbox": item_bbox,
            })

    return ins, report


def _body_title(toc, body):
    """目录页条目的标题：拿正文命中行补齐（书签条目不走这里，见 assemble）。

    两个来源各有残缺，这里做三件事：unify_title 取更完整的那份；剥掉标题里
    残留的 markdown 标记；把「第X部/章」和紧跟的内容用全角空格隔开——目录页
    OCR 常把编号和标题黏成「第一章犯人的肉体」。

    最后那条**不能用在书签标题上**：书签里作者写的就是「第1部分结构：异化与他者」
    （"部分"是一个词），硬插空格会变成「第1部　分结构：异化与他者」。
    这正是用户报的那个多出来的空格，所以书签条目绕过整个函数。
    """
    title = unify_title(toc, body)
    # 「部」后面可能紧跟「分」构成一个词（第1部分），不能把它拆成「第1部　分」。
    # 这条是测试逼出来的：`第1部分结构：异化与他者` 原本会被插成
    # 「第1部　分结构：异化与他者」——正是用户报的那个多余空格。
    # 所以「部」这一类把可选的「分」一起吃进标记里。
    mm = re.match(r"^(第\s*[零一二三四五六七八九十百千两0-9]+\s*(?:部分?|[讲章节篇卷编])"
                 r"|绪论|前言|导论|引言|后记|结语|结论|参考书目|参考文献|致谢|序言)"
                 r"(?=[^\s、，,.．·:：\-—　])", title)
    if mm:
        title = mm.group(1) + "　" + title[mm.end():]
    return title


@dataclass
class AssembleInput:
    """`assemble()` 流水线组装的不可变/显式参数包。"""

    pages: list[dict[str, Any]]
    cleaned: dict[int, list[dict[str, Any]]]
    stream: list[tuple[int, int]]
    matched: list[dict[str, Any]]
    toc_ids: set[int]
    bw: float
    bh: float
    start: int = 0
    notes: dict[int, list[dict[str, Any]]] | None = None
    subs: dict[tuple[int, int], list[tuple[int, int, str]]] | None = None
    orphan: dict[int, list[dict[str, Any]]] | None = None
    ins: dict[tuple[int, int], list[Any]] | None = None
    gone: set[tuple[int, int]] | None = None


def _build_heading_index(stream, cleaned, matched, bw, gone):
    """构建同位置标题表 `head_at` 与被标题残片/图表块消费掉的 `consumed` 行集合。"""
    # 同一个 (页, 行) 上可能有多条标题（分部与首章常落同页），用 list 保序。
    head_at = {}
    for m in matched:
        head_at.setdefault((m["page"], m["line"]), []).append(m)

    consumed = set(gone or ())
    pos_of = {p: i for i, p in enumerate(stream)}
    for m in matched:
        k = pos_of.get((m["page"], m["line"]))
        if k is None:
            continue
        nt = norm(m["title"])
        if not nt:
            continue
        for step in (-1, 1):
            j = k + step
            for _ in range(3):
                if not (0 <= j < len(stream)):
                    break
                pi, li = stream[j]
                L = cleaned[pi][li]
                if pi != m["page"]:
                    break
                n = norm(L["t"])
                is_residue = (n and 2 <= len(n) and n in nt
                              and char_width(L) > 1.12 * bw
                              and (pi, li) != (m["page"], m["line"]))
                if is_residue:
                    consumed.add((pi, li))
                    j += step
                else:
                    break
    return head_at, consumed


def _build_note_buckets(pages, stream, matched, notes, subs, orphan):
    """把孤立注与被跳过锚点行的脚注按章切分，返回 `(note_defs, by_chapter, note_page)`。"""
    note_defs = {it["id"]: it["text"] for items in (notes or {}).values() for it in items}
    subs_ids = {nid for v in (subs or {}).values() for _s, _e, nid in v}

    page_pos = {}
    for k, (pi_, _li) in enumerate(stream):
        page_pos.setdefault(pi_, k)
    h1 = sorted(m["pos"] for m in matched if m["level"] == 1)

    def chapter_of(page):
        p = page_pos.get(page, -1)
        cur = -1
        for hp in h1:
            if hp <= p:
                cur = hp
            else:
                break
        return cur

    by_chapter = {}
    for pi in sorted(orphan or {}):
        by_chapter.setdefault(chapter_of(pi), []).extend(orphan[pi])

    owner_of = {}
    for pi, items in (notes or {}).items():
        for it in items:
            owner_of[it["id"]] = chapter_of(pi)
    in_orphan = {it["id"] for items in (orphan or {}).values() for it in items}
    for items in (notes or {}).values():
        for it in items:
            if it["id"] in in_orphan or it["id"] in subs_ids:
                continue
            by_chapter.setdefault(owner_of.get(it["id"], -1), []).append(it)

    note_page = {}
    for pi, items in (notes or {}).items():
        for it in items:
            note_page[it["id"]] = file_page_of(pages, pi)
    return note_defs, by_chapter, note_page


def _should_start_new_para(pi, line, prev, left_margin, bw):
    """判定当前行是否开启新自然段（跨页只看收句标点，页内看图注/para_start/缩进）。"""
    if prev is None:
        return True
    if (line.get("region") in ("figure_title", "table_title")
            or prev[1].get("region") in ("figure_title", "table_title")):
        return True
    if prev[0] != pi:
        return prev[1]["t"][-1] in "。！？…”』」）)】》!?"
    if line.get("para_start"):
        return True
    return (line["x0"] - left_margin) > 1.2 * bw


def _assemble_from_input(inp: AssembleInput):
    """基于 `AssembleInput` 执行块拼装（标题块 + 段落块 + 章末脚注块 + 图/表块）。"""
    pages = inp.pages
    cleaned = inp.cleaned
    stream = inp.stream
    matched = inp.matched
    toc_ids = inp.toc_ids
    bw = inp.bw
    start = inp.start
    notes = inp.notes
    subs = inp.subs or {}
    orphan = inp.orphan
    ins = inp.ins or {}
    gone = inp.gone or set()

    head_at, consumed = _build_heading_index(stream, cleaned, matched, bw, gone)
    note_defs, by_chapter, note_page = _build_note_buckets(
        pages, stream, matched, notes, subs, orphan
    )

    blocks = []
    buf = []                     # 段落文本片段
    buf_page = []                # [(段内偏移, 页idx)]，flush 时随段落块落盘
    buf_len = [0]                # 段内已累积字符数（避免每次 sum(buf) 变 O(n^2)）
    prev = None
    last_head = None
    used = set()                 # 已真正写进正文的脚注 id
    emitted = set()              # 已作为页尾注落盘的 id
    pend = []                    # 本章已引用、尚未落盘的脚注 id（按引用顺序）

    def emit_notes(upto=None):
        """落盘本章脚注（先出内联定义，再出未能锚定的页尾注）。"""
        if pend:
            for nid in pend:
                blocks.append(("def", nid, note_defs.get(nid, "")))
            del pend[:]
        rest = []
        for ch in sorted(by_chapter):
            if upto is not None and ch >= upto:
                break
            rest.extend(by_chapter.pop(ch))
        if rest:
            emitted.update(it["id"] for it in rest)
            blocks.append(("pn", [(it.get("mark") or "", it["text"]) for it in rest],
                           [note_page.get(it["id"]) for it in rest]))

    left = {}
    for p in pages:
        ls = sorted(L["x0"] for L in cleaned[p["idx"]] if L["w"] > 0.3 * p["w"])
        left[p["idx"]] = ls[int(len(ls) * 0.1)] if ls else 0

    def flush():
        if buf:
            blocks.append(("p", "".join(buf), list(buf_page)))
            buf.clear()
            buf_page.clear()
            buf_len[0] = 0

    placed = set()

    def put_regions(pi, li):
        """把「本来该在这一行之前」的图/表块落盘并断段。"""
        items = ins.get((pi, li))
        if not items:
            return
        flush()
        for b in items:
            cap = b[3] if len(b) > 3 else ""
            if b[0] in ("fig", "tbl_img"):
                blocks.append(("img", b[1], file_page_of(pages, b[2]), cap))
            else:
                blocks.append(("tbl", b[1], file_page_of(pages, b[2]), cap))
        placed.add((pi, li))

    for (pi, li) in stream[start:]:
        L = cleaned[pi][li]
        ms = head_at.get((pi, li)) or []
        if ins:
            put_regions(pi, li)
        if ms:
            for m in ms:
                flush()
                if m["level"] == 1:
                    emit_notes(upto=m["pos"])
                title = m["title"] if m.get("authoritative") \
                    else _body_title(m["title"], m["body_text"])
                title = title.strip(" #*")
                last_head = (pi, title)
                if title.strip():
                    blocks.append(("h", m["level"], title, file_page_of(pages, pi)))
            prev = None
            continue
        if pi in toc_ids or (pi, li) in consumed:
            continue
        if (elen(L["t"]) <= 8 and L1_PAT.match(L["t"].strip())
                and last_head and last_head[0] == pi
                and norm(L["t"]) in norm(last_head[1])):
            continue
        H = pages[pi]["h"]
        if ((L["y1"] < 0.18 * H or L["y0"] > 0.90 * H)
                and (not norm(L["t"]) or PAGE_NO.match(L["t"].strip())
                     or elen(L["t"]) <= 1)):
            continue
        if _should_start_new_para(pi, L, prev, left.get(pi, L["x0"]), bw):
            flush()
        t = L["t"]
        sp = subs.get((pi, li))
        if sp:
            t = apply_subs(t, sp)
            for _s, _e, nid in sp:
                if nid not in used:
                    used.add(nid)
                    pend.append(nid)
        buf_page.append((buf_len[0], pi))
        buf_len[0] += len(t)
        buf.append(t)
        prev = (pi, L)

    flush()
    for key in sorted(ins, key=lambda k: (k[0], k[1])):
        if key not in placed:
            put_regions(*key)
    flush()
    emit_notes()
    stray = [it for items in (notes or {}).values() for it in items
             if it["id"] not in used and it["id"] not in emitted]
    if stray:
        blocks.append(("pn", [(it.get("mark") or "", it["text"]) for it in stray],
                       [note_page.get(it["id"]) for it in stray]))
    return blocks


def assemble(pages, cleaned, stream, matched, toc_ids, bw, bh, start=0,
             notes=None, subs=None, orphan=None, ins=None, gone=None):
    """把正文行拼成块：标题块 + 段落块 + 章末脚注块 + 图/表块（兼容签名入口）。"""
    return _assemble_from_input(AssembleInput(
        pages=pages, cleaned=cleaned, stream=stream, matched=matched,
        toc_ids=toc_ids, bw=bw, bh=bh, start=start, notes=notes,
        subs=subs, orphan=orphan, ins=ins, gone=gone,
    ))


def to_markdown(blocks, meta):
    """块列表 → Markdown。

    脚注用 Pandoc 的 [^id] 引用语法：正文里是可点击的引用，定义在章末。
    EPUB 侧由 epub3.py 渲染成 <a epub:type="noteref"> + <aside epub:type="footnote">，
    这是 EPUB3 标准的弹窗脚注结构，阅读器据此弹出注文并可跳回原处。
    """
    text, _ = to_markdown_with_pages(blocks, meta)
    return text


def to_markdown_with_pages(blocks, meta):
    """同 to_markdown，额外返回「md 字符偏移 → PDF 页码」映射。

    校对清单必须能让人**直接翻到原书那一页**：只给 book.md 里的字符位置，
    人工复核时无从下手（成书 1957 个段落，逐段找等于重读一遍）。
    块里带的页码是 assemble() 记下的（1 基，即 PDF 第几页），这里记下每个块
    在 md 里的起始偏移，audit 就能把命中位置换算成页码。

    返回 (md_text, page_map)，page_map 为 [(char_offset, page_no), ...] 升序。
    """
    out = []
    page_map = []
    # 页 idx -> 真实文件页号（1 基）映射；由 layout.build 通过 meta 传入。
    # 直调本函数的单元测试/调用方拿不到映射时退回 pi+1（未去重的书两者相同）。
    page_nos = meta.get("_page_nos") if isinstance(meta, dict) else None
    has_map = isinstance(page_nos, dict)
    if not has_map:
        page_nos = {}

    def map_page(pi):
        # layout.build 一定传映射：映射里没有该页 = 页名取不到文件页号，
        # 返回 None 让调用方留空（不退回 pi+1 静默错位）。
        # 仅直调本函数的旧调用（未传 _page_nos）保留 pi+1 兼容行为。
        if pi in page_nos:
            return page_nos[pi]
        return None if has_map else pi + 1

    pos = [0]                 # 当前已输出字符数（out 拼接后的长度）

    def emit(s):
        # join("\n") 会在相邻片段之间插入分隔符，pos 必须把它算进去。
        # 漏算时偏移会随块数单调偏小（1100 个块 × 每个两次 emit ≈ 2200 个分隔符），
        # 最终页码整体偏 3 页——这是实测「土气」记成 p360、实为 p357 的原因。
        if out:
            pos[0] += 1
        out.append(s)
        pos[0] += len(s)
    import fix as _fix
    do_clean = True if not isinstance(meta, dict) else bool(meta.get("clean_typography", True))
    typo_stat = {}

    def _clean(s, *, is_heading=False):
        if not do_clean or not s:
            return s
        c, st = _fix.clean_typography(s, is_heading=is_heading)
        for k, v in st.items():
            typo_stat[k] = typo_stat.get(k, 0) + v
        return c

    def _clean_with_offsets(txt, lines_pg, lead):
        """整段执行排版清洗并用 SequenceMatcher 映射行级偏移，兼顾跨行清洗与精准 page_map。"""
        if not do_clean or not isinstance(lines_pg, list) or not lines_pg:
            cleaned = _clean(txt, is_heading=False)
            if isinstance(lines_pg, list):
                return cleaned, [(max(0, min(len(cleaned), off - lead)), pi) for off, pi in lines_pg]
            return cleaned, []
        rel_items = [(max(0, min(len(txt), off - lead)), pi) for off, pi in lines_pg]
        cleaned = _clean(txt, is_heading=False)
        if cleaned == txt:
            return cleaned, rel_items
        opcodes = SequenceMatcher(None, txt, cleaned, autojunk=False).get_opcodes()
        new_pg = []
        op_idx = 0
        for r, pi in rel_items:
            while op_idx < len(opcodes) and opcodes[op_idx][2] <= r and r < len(txt):
                op_idx += 1
            if r >= len(txt):
                new_pg.append((len(cleaned), pi))
                continue
            tag, i1, i2, j1, j2 = opcodes[op_idx]
            if tag == "equal":
                mapped = j1 + (r - i1)
            elif tag == "delete":
                mapped = j1
            else:
                mapped = j1 + min(r - i1, j2 - j1)
            new_pg.append((mapped, pi))
        return cleaned, new_pg

    # 书名走 EPUB 元数据，不在正文里再放一个 h1，否则章节切分会把整本书当成一章
    for b in blocks:
        if b[0] == "h":
            pg = b[3] if len(b) > 3 else None
            if pg:
                page_map.append((pos[0], pg))
            emit("#" * min(b[1], 6) + " " + _clean(b[2], is_heading=True))
            emit("")
        elif b[0] == "def":
            # 定义必须自成一段（前后各一个空行），否则会被并进上一段正文
            txt = (b[2] or "").strip().replace("\n", " ")
            if not txt:
                continue
            emit("[^%s]: %s" % (b[1], _clean(txt, is_heading=False)))
            emit("")
        elif b[0] == "img":
            # 图：md 里是 ![caption](images/xxx.png) 或 ![](images/xxx.png)。
            # 页码放进 page_map，让 audit 也能把插图换算成原书页。
            pg = b[2] if len(b) > 2 else None
            cap = _sanitize_caption(b[3]) if len(b) > 3 and b[3] else ""
            if pg:
                page_map.append((pos[0], pg))
            emit("![%s](images/%s)" % (cap, b[1]))
            emit("")
        elif b[0] == "tbl":
            # 表：整块文字放进 ```table 围栏。
            pg = b[2] if len(b) > 2 else None
            cap = _sanitize_caption(b[3]) if len(b) > 3 and b[3] else ""
            if pg:
                page_map.append((pos[0], pg))
            if cap:
                emit(cap)
                emit("")
            emit("```table")
            for ln in (b[1] or "").split("\n"):
                emit(ln)
            emit("```")
            emit("")
        elif b[0] == "pn":
            # 没能锚定的注：排成引用块（视觉上区隔于正文），形如「① 《晋书》卷九五…」
            # 每条注各自带来源页（b[2] 是 [(mark, text, page)] 或旧式二元组），
            # 逐条映射才能保证「自白」这种落在第 2 条注里的词被指到正确页。
            pages_of = b[2] if len(b) > 2 else None
            for j, item in enumerate(b[1]):
                mark, txt = item[0], item[1]
                line = (mark + " " + (txt or "")).strip()
                if not line:
                    continue
                if pages_of and j < len(pages_of) and pages_of[j]:
                    # pn 块的页码在 assemble() 里就已经是 1 基文件页号，这里直接用。
                    page_map.append((pos[0], pages_of[j]))
                emit("> " + _clean(line, is_heading=False))
                emit("")
        else:
            raw = b[1]
            txt = raw.strip()
            if not re.search(r"[0-9A-Za-z\u4e00-\u9fff]", txt):
                continue          # 纯符号行（OCR 噪声）
            if len(txt) <= 1:
                continue          # 单字符行一定是版边残留
            base = pos[0]
            # strip() 会把开头空白吃掉，段内偏移是按**未 strip** 的串记的，
            # 必须先换算掉这段前缀，否则整段的页码会整体偏几行（实测偏 4 页）。
            lead = len(raw) - len(raw.lstrip())
            # 先整段清洗并映射行级偏移，再做行首 # 转义并同步后移偏移 1 字符
            lines_pg = b[2] if len(b) > 2 else None
            if isinstance(lines_pg, list):
                txt, rel_pg = _clean_with_offsets(txt, lines_pg, lead)
                esc_txt = re.sub(r"^(#+)", r"\\\1", txt)
                if esc_txt != txt:
                    txt = esc_txt
                    rel_pg = [(rel + 1 if rel > 0 else 0, pi) for rel, pi in rel_pg]
                for rel, pi in rel_pg:
                    pgno = map_page(pi)
                    if pgno is not None:
                        page_map.append((base + rel, pgno))
            else:
                txt = _clean(txt, is_heading=False)
                txt = re.sub(r"^(#+)", r"\\\1", txt)
            emit(txt)
            emit("")
    # page_map 必须升序：audit.page_of() 用二分查找。标题块与段落块的偏移
    # 是各自追加的，跨块时天然有序；但段落内的 (off, page) 是本段偏移，
    # 加上 base 后仍升序。这里再排一次兜底，成本可忽略（千级）。
    page_map.sort(key=lambda x: x[0])
    return "\n".join(out), page_map
