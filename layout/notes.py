"""layout.notes — 圈号注与星号注抽取、正文锚定配对与注号替换。"""
import math
import re
from collections import Counter, OrderedDict

from .figures import _merge_figure_boxes_with_absorbed, find_figures, page_regions
from .text import (
    MARK_RE,
    NOTE_REGIONS,
    STAR_RE,
    WATERMARK,
    mark_value,
    metrics,
    split_note_head,
)
from .toc import file_page_no, resolve_page_binding


def _absorbed_vf_set(p, bh):
    """返回页 p 中被插图区吸收的 vision_footnote 行 id 集合。"""
    regs = page_regions(p)
    if not regs:
        return set()
    lines = p.get("lines") or []
    if not any(L.get("region") == "vision_footnote" for L in lines):
        return set()
    boxes = find_figures(p)
    if not boxes:
        return set()
    _, absorbed = _merge_figure_boxes_with_absorbed(p, boxes, bh)
    if not absorbed:
        return set()
    out = set()
    for L in lines:
        if L.get("region") != "vision_footnote":
            continue
        cx = (L["x0"] + L["x1"]) / 2.0
        cy = (L["y0"] + L["y1"]) / 2.0
        la = max(0.0, L["x1"] - L["x0"]) * max(0.0, L["y1"] - L["y0"])
        for b in absorbed:
            if b[0] - 8 <= cx <= b[2] + 8 and b[1] - 8 <= cy <= b[3] + 8:
                out.add(id(L))
                break
            if la > 0:
                ix = max(0.0, min(L["x1"], b[2]) - max(L["x0"], b[0]))
                iy = max(0.0, min(L["y1"], b[3]) - max(L["y0"], b[1]))
                if (ix * iy) / la >= 0.3:
                    out.add(id(L))
                    break
    return out


def extract_notes(pages, bh=None):
    """从带 region 标签的 OCR 结果里抽出脚注：[{pi: [ {id,n,mark,text} ]}]。

    只认 region 为 footnote/vision_footnote 的行——没有跑过 run_layout.py 的
    工作目录里一个 region 字段都没有，这个函数就返回空表，全书行为不变。

    被插图区吸收的子标注（vision_footnote）会在此剔除，避免变成假脚注。

    一条脚注在版面上常折成 2~4 行，续行没有注号，要拼回去；拼的时候不加分隔符，
    因为中文折行处本来就没有空格（加了反而在字中间插入空格）。
    """
    if bh is None and any(
        p.get("regions") and any(L.get("region") == "vision_footnote" for L in p.get("lines") or [])
        for p in pages
    ):
        _, bh = metrics(pages)
    bh = bh or 30.0
    out = OrderedDict()
    seq = 0
    for p in pages:
        skip_vf = _absorbed_vf_set(p, bh)
        rows = [L for L in p["lines"]
                if L.get("region") in NOTE_REGIONS and id(L) not in skip_vf]
        if not rows:
            continue
        rows.sort(key=lambda L: (L["y0"], L["x0"]))
        items = []
        for L in rows:
            t = L["t"].strip()
            if not t or WATERMARK.search(t):
                continue
            n, mark, rest = split_note_head(t)
            if mark and rest:
                items.append({"n": n, "mark": mark, "text": rest})
            elif items and not L.get("para_start"):
                items[-1]["text"] += t
            else:
                # 注区或脚注块首行漏了注号，仍按一条落盘
                items.append({"n": None, "mark": "", "text": t})
        keep = []
        for it in items:
            it["text"] = it["text"].strip()
            if len(re.sub(r"[^\u4e00-\u9fff]", "", it["text"])) < 2:
                continue        # 只有符号/书名号的碎片，不要
            it["id"] = "fn%d" % (seq + 1)
            seq += 1
            keep.append(it)
        if keep:
            out[p["idx"]] = keep
    return dict(out)


def split_note_blocks(rows, bw, k=1.0):
    """按左缩进把一个页尾的注区切成多条注释。

    扫描件的注区里，新的一条注往往只是比续行**多缩进一个字宽**——没有注号
    可依赖时，缩进是唯一的断点信号。返回 [[line,...], ...]，每个子列表是
    一条注（续行已并入前一条，不含注号）。
    """
    if not rows:
        return []
    rows = sorted(rows, key=lambda L: (L["y0"], L["x0"]))
    left = min(L["x0"] for L in rows)
    out = []
    for L in rows:
        if not out or L["x0"] > left + k * bw:
            out.append([L])
        else:
            out[-1].append(L)
    return out


_STAR_HEAD = re.compile(r"^\s*\*{1,6}\s*")


def _split_star_note_blocks(rows, bw):
    """按块首标记、行首星号或左缩进切分星号注区。"""
    has_para = any(L.get("para_start") for L in rows)
    has_star = any(_STAR_HEAD.match(L["t"]) for L in rows)
    if not has_para and not has_star:
        return split_note_blocks(rows, bw)

    ordered = sorted(rows, key=lambda L: (L["y0"], L["x0"]))
    left = min(L["x0"] for L in ordered)
    blocks = []
    for L in ordered:
        m = _STAR_HEAD.match(L["t"])
        new_blk = bool(m or L.get("para_start") or (not has_para and L["x0"] > left + bw))
        if not blocks or new_blk:
            blocks.append([])
        if m:
            L = dict(L, t=L["t"][m.end():])
        blocks[-1].append(L)
    return blocks


def _prev_ends_sentence(text):
    """前一行是否以句末标点（含右引号）收尾；用于区分项目符号列表与折行残留星号。"""
    s = (text or "").rstrip().rstrip("”’』」）)】》")
    return bool(s and s[-1] in "。！？；…!?")


def _star_page(p, cleaned, bw, bh):
    """有正文星号和注区才参与配对；有位置但无合格注文即整页失配。"""
    # 允许非段首续行以 * 开头（如 MinerU/换行折行把上标 * 留在下一伪行行首），
    # 但上一行必须未收句；若上一行已结束句子，行首 * 视作列表项目符号而非星号注。
    rows_c = cleaned.get(p["idx"], [])
    spots = [(li, m.start(), m.end(), len(m.group()))
             for li, L in enumerate(rows_c)
             for m in STAR_RE.finditer(L["t"])
             if m.start() > 0 or (li > 0 and not L.get("para_start")
                                  and not _prev_ends_sentence(rows_c[li - 1].get("t")))]
    if not spots:
        return [], []
    skip_vf = _absorbed_vf_set(p, bh)
    rows = [L for L in p["lines"] if L.get("region") in NOTE_REGIONS
            and id(L) not in skip_vf and not WATERMARK.search(L["t"])]
    if not rows:
        return [], []
    blocks = _split_star_note_blocks(rows, bw)
    texts = ["".join(L["t"] for L in b).strip() for b in blocks]
    texts = [t for t in texts if len(re.sub(r"[^\u4e00-\u9fff0-9]", "", t)) >= 2]
    if len(texts) != len(spots) or any(t[-1] not in "。！？…”』」）)】》" for t in texts[:-1]):
        return spots, []
    return spots, texts


def extract_star_notes(pages, cleaned, bw, bh):
    """抽取星号注（* / ** / ***…），返回 (notes, subs)。

    这本书的脚注用星号而不是圈号，且**注区里的星号在 OCR 后大量丢失**
    （168 行注文里只有 6 行残留纯星号），所以不能靠"注文带几个星号"来配对。
    从正文侧数星号，注区按行首星号、块首标记或缩进切块，再用两条证据校验：

      ① 块数 == 正文星号数；
      ② 每块（除末块）都以句末标点收尾——切错边界时几乎必然切在句中。

    两条都过才配对，否则整页退化成页尾注。宁可少弹窗，也不能把甲注挂到乙处，
    读者点开看到不相干的引文比不弹窗糟得多。

    返回 notes 结构与 extract_notes() 一致，可直接并入。
    """
    notes, subs = {}, {}
    seq = 0
    for p in pages:
        spots, texts = _star_page(p, cleaned, bw, bh)
        if not texts:
            continue
        items = []
        for (li, s, e, nstar), t in zip(spots, texts):
            seq += 1
            nid = "fn%d" % seq
            items.append({"n": nstar, "mark": "*" * nstar, "text": t, "id": nid})
            subs.setdefault((p["idx"], li), []).append((s, e, nid))
        notes[p["idx"]] = items
    return notes, subs


def _body_marks(rows):
    for li, L in enumerate(rows):
        for m in MARK_RE.finditer(L["t"]):
            if m.start() == 0:  # 行首编号通常是并列项
                continue
            v = mark_value(m.group())
            if v is not None:
                yield li, m.start(), m.end(), v


def plan_notes(notes, cleaned):
    """决定每条注能不能内联锚定。

    返回 (subs, orphan)：
      subs   {(page, line): [(char_start, char_end, note_id)]}  按字符区间替换成 [^id]
      orphan {page: [note]}                                     无法定位的注

    判据只有一条，但很严格：**同一页里，正文恰好出现一个该编号的注号，且脚注区
    恰好有一条该编号的注**。相邻页也参与（脚注常因版面溢出挪到下一页），但只有
    在本页找不到时才启用。

    为什么不用"注数 == 注号数 → 按顺序配对"：正文里的 ①②③ 也可能是并列项
    编号（本书大量如此），一旦按顺序配对，会把并列项错接成脚注，读者点开看到
    完全不相干的引文。宁可少内联，也不能错配。
    """
    by_page_val = {}
    for pi, items in notes.items():
        for it in items:
            if it.get("n") is None:
                continue
            by_page_val.setdefault((pi, it["n"]), []).append(it)

    subs, used = {}, set()
    for pi in sorted(cleaned):
        spots = list(_body_marks(cleaned[pi]))
        seen_val = Counter(v for _, _, _, v in spots)
        for (li, s, e, v) in spots:
            if seen_val[v] != 1:
                continue          # 同一编号在本页正文出现多次 → 分不清，不内联
            cand = None
            for q in (pi, pi - 1, pi + 1):
                hit = [x for x in by_page_val.get((q, v), []) if x["id"] not in used]
                if len(hit) == 1:
                    cand = hit[0]
                    break
                if len(hit) > 1:
                    cand = None
                    break
            if cand is None:
                continue
            subs.setdefault((pi, li), []).append((s, e, cand["id"]))
            used.add(cand["id"])

    orphan = {}
    for pi, items in notes.items():
        rest = [it for it in items if it["id"] not in used]
        if rest:
            orphan[pi] = rest
    return subs, orphan


def note_key(page_1based, mark, text):
    prefix = "".join(text.split())[:24]
    return "p%d|%s|%s" % (page_1based, (mark or "").strip() or "-", prefix)


def _file_page_no(pages, pi, unknown=None):
    """pages 下标 -> 真实文件页号；取不到时留下告警（旧调用兼容名）。"""
    no = file_page_no(pages[pi]) if 0 <= pi < len(pages) else None
    if no is None:
        if unknown is not None:
            name = pages[pi].get("name") if 0 <= pi < len(pages) else None
            unknown.append({"kind": "page_no_unknown", "idx": pi, "file": name or "",
                            "reason": "页名取不到文件页号，已跳过该页的页码投影（不猜 pi+1）"})
        return None
    return no


def classify_orphans(pages, notes, orphan, cleaned, bw, bh):
    counts = dict(no_body_mark=0, ambiguous_body_mark=0, missing_note_mark=0, star_page_mismatch=0)
    detail = []
    page_no_unknown = []
    nearby = {q for pi in orphan for q in (pi, pi - 1, pi + 1)}
    marks = Counter((q, v) for q in nearby for _, _, _, v in _body_marks(cleaned.get(q, [])))
    for pi in sorted(orphan):
        pno = _file_page_no(pages, pi, unknown=page_no_unknown)
        if pno is None:
            # 页名不是 p-NNN.png：不退回 pi+1（那会把去重造成的错位原样请回来），
            # 这条注仍按页尾注保留，但页码字段明确留空并留痕给调用方。
            for it in orphan[pi]:
                counts["page_no_unknown"] = counts.get("page_no_unknown", 0) + 1
                detail.append({"id": it["id"], "key": note_key(pi + 1, it.get("mark"), it["text"]),
                               "page": None, "mark": it.get("mark") or "",
                               "text": it["text"], "reason": "page_no_unknown"})
            continue
        spots, texts = _star_page(pages[pi], cleaned, bw, bh)
        numbers = Counter(it.get("n") for it in notes[pi])
        for it in orphan[pi]:
            n, mark = it.get("n"), it.get("mark") or ""
            if spots and not texts:
                reason = "star_page_mismatch"
            elif n is None:
                reason = "missing_note_mark"
            elif numbers[n] > 1 or any(marks[q, n] > 1 for q in (pi, pi - 1, pi + 1)):
                reason = "ambiguous_body_mark"
            else:
                reason = "no_body_mark"
            counts[reason] += 1
            detail.append({"id": it["id"], "key": note_key(pno, mark, it["text"]),
                           "page": pno, "mark": mark, "text": it["text"], "reason": reason})
    return detail, counts


def apply_note_bindings(pages, notes, subs, orphan, cleaned, bindings, unapplied=None):
    """仅补挂自动配对剩下的注，插入引用，不替换原文。"""
    items = bindings.get("items", []) if isinstance(bindings, dict) else bindings
    by_key = {}
    alias_keys = {}   # id(注对象) -> 该注的新/旧两套 key
    consumed_keys = set()   # 已被成功绑定消费的 key（含同一注的别名）
    for pi, group in orphan.items():
        pno = _file_page_no(pages, pi)
        if pno is None:
            continue
        for it in group:
            k_pdf = note_key(pno, it.get("mark"), it["text"])
            by_key[k_pdf] = (pi, it)
            alias_keys.setdefault(id(it), []).append(k_pdf)
            if pno != pi + 1:
                k_legacy = note_key(pi + 1, it.get("mark"), it["text"])
                by_key.setdefault(k_legacy, (pi, it))
                if k_legacy != k_pdf:
                    alias_keys.setdefault(id(it), []).append(k_legacy)
    applied = 0
    for b in items:
        if not isinstance(b, dict) or not b.get("key"):
            if unapplied is not None:
                unapplied.append({"kind": "note", "reason": "脚注绑定条目格式无效"})
            continue
        hit = by_key.get(b["key"])
        body_pi, why_page = resolve_page_binding(pages, b.get("body_page"),
                                                 page_basis=b.get("page_basis"))
        if body_pi is None:
            if unapplied is not None:
                unapplied.append({"kind": "note", "key": b["key"],
                                  "body_page": b.get("body_page"), "reason": why_page})
            continue
        rows = cleaned.get(body_pi, [])
        if not hit:
            # 同一条注可能已有另一条绑定（新/旧 key 别名）先它一步成功消费。
            # 此时旧 key 被清掉不是「未找到」，而是「该注已绑定过」——如实说明。
            reason = ("该脚注已由另一条绑定生效（同一注的新旧 key 别名）"
                      if b["key"] in consumed_keys else
                      "未找到对应的孤立脚注（可能已被自动关联或原文已变动）")
            if unapplied is not None:
                unapplied.append({"kind": "note", "key": b["key"],
                                  "body_page": b.get("body_page"), "reason": reason})
            continue
        if not rows:
            if unapplied is not None:
                why = "目标正文页没有可用行"
                unapplied.append({"kind": "note", "key": b["key"], "body_page": b.get("body_page"), "reason": why})
            continue
        raw_y0 = b.get("body_y0")
        try:
            body_y0 = float(raw_y0) if raw_y0 is not None else float("nan")
        except (TypeError, ValueError):
            body_y0 = float("nan")
        if not math.isfinite(body_y0):
            if unapplied is not None:
                unapplied.append({"kind": "note", "key": b["key"],
                                  "body_page": b.get("body_page"),
                                  "reason": "脚注绑定缺少有效的纵坐标 body_y0"})
            continue
        pi, it = hit
        li = min(range(len(rows)), key=lambda j: abs(float(rows[j].get("y0", 0.0)) - body_y0))
        text = rows[li]["t"]
        anchor = b.get("after_text") or ""
        pos = text.find(anchor) if anchor else -1
        s = pos + len(anchor) if pos >= 0 else len(text)
        subs.setdefault((body_pi, li), []).append((s, s, it["id"]))
        if it in orphan.get(pi, []):
            orphan[pi].remove(it)
            if not orphan[pi]:
                del orphan[pi]
        # 成功消费后清掉这条注的所有别名 key（新文件页号 key 与旧 idx+1 key
        # 指向同一条注）；不清会让同一注被重复绑定到两页。
        for k in alias_keys.get(id(it), []):
            by_key.pop(k, None)
            consumed_keys.add(k)
        consumed_keys.add(b["key"])
        applied += 1
    return applied


def apply_subs(t, subs):
    """按字符区间把注号替换成 [^id]；区间来自原文，必须倒序替换。"""
    for s, e, nid in sorted(subs, key=lambda x: -x[0]):
        t = t[:s] + "[^%s]" % nid + t[e:]
    return t
