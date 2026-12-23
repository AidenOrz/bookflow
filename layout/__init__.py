"""bookflow.layout — 版面清理、段落重组、印刷目录驱动的章节还原。

设计要点：
1. 清洗：去页眉页脚（按跨页重复频率学习）、去边缘竖排字（书脊字）、去页码
2. 合并：同一视觉行被切成多个框时按间距合并
3. 段落：首行缩进 > 0.9 字宽 起新段；行尾明显短于版心宽度 视为段尾
4. 章节：不靠字号猜，先用印刷目录页得到权威条目与层级，再在正文顺序匹配
   （匹配策略移植自 jarodise/pdf2epub-paddle，并加入"标题性"判定与页码约束）
"""
import glob
import os

import jsonio
import page_id
import pagedoc
import paths

from .toc import file_page_no
from .assemble import (
    BACK_COVER,
    _body_title,
    assemble,
    drop_back_cover,
    plan_regions,
    to_markdown,
    to_markdown_with_pages,
)
from .figures import (
    CAPTION_RE,
    CROP_PAD_X,
    CROP_PAD_Y,
    PLATE_MARGIN,
    TABLE_END,
    TABLE_MIN_COLS,
    TABLE_MIN_RATIO,
    _BLOCKING_REGIONS,
    _area,
    _caption_rank,
    _extract_caption_groups,
    _find_pages_dir,
    _has_intervening_block,
    _images_dir,
    _is_short_sublabel,
    _keep_raw,
    _merge_figure_boxes,
    _merge_figure_boxes_with_absorbed,
    _region_boxes,
    _row_is_tableish,
    _rows_of,
    _same_caption_text,
    _sanitize_caption,
    _table_flags,
    _visual_rows,
    crop_figure,
    emit_images,
    extract_figures,
    find_figures,
    find_tables,
    group_table_text,
    page_regions,
    plate_bbox,
    plate_like,
    table_blocks,
    table_quality,
)
from .heads import (
    NUM_MARK,
    PUNCT_TAIL,
    clean_page,
    detect_toc_pages,
    head_band,
    learn_running_heads,
    split_marker,
    unify_title,
)
from .notes import (
    _absorbed_vf_set,
    apply_note_bindings,
    apply_subs,
    classify_orphans,
    extract_notes,
    extract_star_notes,
    note_key,
    plan_notes,
    split_note_blocks,
)
from .text import (
    CJK,
    DROP_REGIONS,
    FIG_REGIONS,
    L1_PAT,
    L2_PAT,
    L3_PAT,
    MARK_RE,
    NOTE_HEAD,
    NOTE_HEAD2,
    NOTE_REGIONS,
    PAGE_NO,
    PUNCT_END,
    STAR_RE,
    TBL_REGIONS,
    TEXTISH_REGIONS,
    TOC_HEAD,
    WATERMARK,
    _SUPERSCRIPT_DIGITS,
    char_width,
    elen,
    mark_value,
    metrics,
    norm,
    split_note_head,
)
from .toc import (
    RANKS,
    _TOC_PAGE_ROMAN,
    _TOC_PAGE_SLASH,
    _looks_entry,
    _mk_entry,
    _page_file_no,
    _rank,
    _roman_to_int,
    aligned_overrides,
    anchor_outline,
    apply_toc_overrides,
    assign_levels,
    heading_score,
    match_entries,
    outline_entries,
    page_offset,
    parse_toc,
    unmatched_entries,
)


def load_pages(src):
    """读入全部页级 JSON。

    走 pagedoc 的版本检查：版本不认识时**明确报错**而不是带着错误的数据往下跑
    （下游会用它算 bw/bh、切章、配脚注，静默误读的后果是整本书结构错乱）。
    老工作目录里的 JSON 没有版本字段，pagedoc 按兼容处理，不会拦。
    """
    pages = []
    files = sorted(glob.glob(os.path.join(src, "*.json")), key=page_id.page_sort_key)
    if files:
        pagedoc.warn_legacy(files, label="%s 下" % os.path.basename(os.path.normpath(src)))
    for f in files:
        d = pagedoc.read(f)
        d["idx"] = len(pages)
        pages.append(d)
    return pages


def dedupe_pages(pages, min_dup=3):
    """去掉「内容完全重复」的页。

    扫描件常见两种重复：① 扫描仪卡纸/文件拼接，同一页被复制多份；
    ② 补扫时把一段页重复追加到末尾。它们会让成书出现成段的重复正文。
    判据用清洗前的行文本拼串——同一页重复扫描时 OCR 结果逐字相同。

    只在某个文本连续出现 ≥min_dup 次时才去重：偶尔两页正文恰好相同（如全书
    引同一段话）是正常的，不能动。
    """
    if not pages:
        return pages
    sig = ["".join(L["t"] for L in p["lines"]).strip() for p in pages]
    keep = [True] * len(pages)
    i = 0
    while i < len(pages):
        if not sig[i]:
            i += 1
            continue
        j = i + 1
        while j < len(pages) and sig[j] == sig[i]:
            j += 1
        n = j - i
        if n >= min_dup:
            for k in range(i + 1, j):
                keep[k] = False
            print("  去重：p%03d~p%03d 内容完全相同（%d 页），只保留第一页"
                  % (i + 1, j, n))
        i = j
    out = [p for p, k in zip(pages, keep) if k]
    for idx, p in enumerate(out):
        p["idx"] = idx
    return out


def build(src=None, meta=None):
    meta = meta or {}
    review = meta.get("review_dir") if "review_dir" in meta else None
    if "review_dir" not in meta and meta.get("out_dir"):
        out_abs = os.path.abspath(meta["out_dir"])
        if os.path.basename(out_abs) in ("report", "out"):
            review = paths.review_dir(os.path.dirname(out_abs))
    review_warnings = []

    def review_items(name):
        path = review and os.path.join(review, name)
        if not path or not os.path.isfile(path):
            return []
        try:
            data = jsonio.read(path)
        except (ValueError, OSError) as exc:
            msg = "人工覆写文件 %s 读取失败，已忽略（%s）" % (name, exc)
            print("  警告：" + msg)
            review_warnings.append({"kind": "parse_error", "file": name, "reason": msg})
            return []
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            msg = "人工覆写文件 %s 格式异常（缺少 items 列表），已忽略" % name
            print("  警告：" + msg)
            review_warnings.append({"kind": "invalid_schema", "file": name, "reason": msg})
            return []
        return data["items"]

    if src is None:
        src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ocr")
    pages = dedupe_pages(drop_back_cover(load_pages(src)))
    if not pages:
        raise SystemExit("源目录没有页级 JSON（%s）：先跑 ocr 阶段，或检查 --src" % src)
    bw, bh = metrics(pages)
    heads = learn_running_heads(pages, bh)
    band_top, band_bot = head_band(pages, heads, bh)
    toc_ids = detect_toc_pages(pages, bh)
    cleaned = {p["idx"]: clean_page(p, bw, bh, heads,
                                   keep_nums=(p["idx"] in toc_ids),
                                   band_top=band_top, band_bot=band_bot)
               for p in pages}
    # 目录来源：**PDF 书签与印刷目录页取更详细的那一份**（判据见下面的注释）。
    # 书签是数字文本（标题不会错、页码精确、层级就是嵌套深度），而目录页要过
    # OCR——它恰好是 OCR 最难的版面（字号大、行距紧、引导点和页码挤一行）。
    # 实测《拉康式主体》目录页 23 条只解析出 15 条，还把「附录1」和「附录2」
    # 粘成一条；而同一本书的 PDF 书签 23 条一条不差。但《中国僧官制度史》反过来：
    # 书签只有 3 条、目录页有 103 条。所以不能无条件优先。
    toc_source = "tocpage"
    entries, toc_why = [], ""
    pdf = meta.get("pdf") or ""
    if not pdf:
        # 页级 JSON 自带 source_pdf，重跑 md 不必再敲一遍 --pdf
        for p in pages:
            if p.get("source_pdf"):
                pdf = p["source_pdf"]
                break
    if pdf:
        entries, toc_why = outline_entries(pages, pdf)
    if entries:
        # **书签要比目录页更详细才用它。**
        #
        # 大多数书的书签只是"封面/正文/附录"这种导航跳板，根本不含章节结构；
        # 而印刷目录页才是出版方排出来的真目录。实测三本书把这个区别摆得很清楚：
        #
        #   《拉康式主体》书签 23 条，目录页也只解析出 23 条（还有 8 条没落到
        #                正文），书签一条不差 → 用书签
        #   《规训与惩罚》书签 17 条，目录页 16 条，书签还多一条「前言」→ 用书签
        #   《中国僧官制度史》书签只有 3 条（封面頁/序/正文），目录页有 103 条
        #                真条目 → **用书签就等于把 103 条目录全扔掉**
        #
        # 所以判据是"书签至少和目录页一样细"，而不是"有书签就用书签"。
        # 目录页一条都解析不出来时（toc_count = 0），书签有几条用几条。
        toc_count = len(parse_toc(pages, cleaned, bw, bh, toc_ids))
        if toc_count > len(entries):
            print("  目录来源：印刷目录页（%d 条 vs 书签 %d 条；书签太粗，不够当目录）"
                  % (toc_count, len(entries)))
            entries, toc_why = [], toc_why + "（书签 %d 条 < 目录页 %d 条）" % (
                len(entries), toc_count)
    offset = None
    if entries:
        toc_source = "outline"
        print("  目录来源：PDF 书签（%s），不再解析目录页" % toc_why)
        stream, matched = anchor_outline(pages, cleaned, entries, toc_ids, bw, bh)
        if len(matched) < len(entries):
            print("  书签 %d 条，落到正文 %d 条" % (len(entries), len(matched)))
    else:
        # 走这条路意味着"PDF 没书签 / 书签太少 / 没装 pypdf"之一，
        # toc_why 里写的是哪一条，原样打出来——用户得知道为什么没走书签。
        if toc_why:
            print("  目录来源：印刷目录页（%s）" % toc_why)
        entries = parse_toc(pages, cleaned, bw, bh, toc_ids)
        if not entries:
            # 目录页缺失时整条流水线会"成功"地产出一本无章节结构的书：
            # 全书拍成一个平面段落流，EPUB 只有一章、没有导航。rc=0、无告警，
            # 用户拿到成书只会以为"这书本来就这样"——必须显式警告。
            print("\n" + "!" * 68)
            print("! 未检测到目录条目：成书将没有章节结构（全书作为一章、无目录导航）。")
            print("! 如果原书确实有目录页，请检查：")
            print("!   1) 扫描件前 30 页是否有「目 录 / 目次 / Contents」页；")
            print("!   2) 目录页是否被 OCR 成了图片或整页乱码；")
            print("!   3) 目录条目的行尾页码是否被识别出来（parse_toc 靠它判条目）。")
            print("!   4) PDF 里有没有书签：pip install pypdf 后重跑，书签比目录页可靠。")
            print("! 检测到的目录页索引：%s" % (sorted(toc_ids) or "无"))
            print("!" * 68 + "\n")
        offset = page_offset(pages)
        stream, matched = match_entries(pages, cleaned, entries, toc_ids, bw, bh, offset)
    overrides = review_items("toc_overrides.json")
    if overrides:
        # 已命中的改名保留原锚点；未命中的用新题名再找一次。
        hit = {m["ei"] for m in matched}
        retry = {i: o["title"] for i, o in aligned_overrides(entries, overrides)
                 if o["action"] == "rename" and i not in hit}
        if retry:
            renamed = [dict(e, title=retry.get(i, e["title"])) for i, e in enumerate(entries)]
            if toc_source == "outline":
                _, extra_hits = anchor_outline(pages, cleaned, renamed, toc_ids, bw, bh)
            else:
                _, extra_hits = match_entries(pages, cleaned, renamed, toc_ids, bw, bh, offset)
            occupied = {m["pos"] for m in matched}
            matched.extend(m for m in extra_hits if m["ei"] in retry and m["pos"] not in occupied)
        matched = apply_toc_overrides(pages, cleaned, entries, stream, matched, overrides,
                                      unapplied=review_warnings)
    toc_unmatched = unmatched_entries(pages, cleaned, entries, matched, toc_ids, bw, bh, offset, overrides)
    start = 0
    if meta.get("drop_front", True) and matched and matched[0]["level"] == 1:
        start = matched[0]["pos"]
    # 脚注：抽区域 → 判断能否内联锚定 → 组装时替换成 [^id]
    # 两条通道：圈号注走 plan_notes 的严格配对；星号注走 extract_star_notes
    # 的"块数+句末"双校验。两条都产出同样结构的 notes/subs，可以合并。
    notes = extract_notes(pages)
    subs, orphan = plan_notes(notes, cleaned) if notes else ({}, {})
    star_notes, star_subs = extract_star_notes(pages, cleaned, bw, bh)
    if star_notes:
        # 星号通道接管这些页。extract_notes 把同一页注区合成了**一整条**无注号
        # 条目，留着会和星号切分出的注重复落盘（实测 83+75=158 条，同一条注
        # 出现两遍）。这些页只保留星号版本。
        removed_ids = {
            it["id"]
            for pi in star_notes
            for it in (notes.get(pi) or [])
            if it.get("id")
        }
        for pi in star_notes:
            notes.pop(pi, None)
            orphan.pop(pi, None)
        for key in list(subs.keys()):
            if key[0] in star_notes:
                del subs[key]
            elif removed_ids:
                kept = [x for x in subs[key] if x[2] not in removed_ids]
                if kept:
                    subs[key] = kept
                else:
                    del subs[key]
        # 两个通道都从 fn1 开始编号，混排时只重排冲突的星号引用。
        ids = {it["id"] for group in notes.values() for it in group}
        seq = max([sum(map(len, star_notes.values()))] + [int(n[2:]) for n in ids])
        remap = {}
        for group in star_notes.values():
            for it in group:
                if it["id"] in ids:
                    seq += 1
                    remap[it["id"]] = "fn%d" % seq
                    it["id"] = "fn%d" % seq
        notes.update(star_notes)
        for key, v in star_subs.items():
            subs[key] = [(s, e, remap.get(nid, nid)) for s, e, nid in v]
    def page_no_unknown_entries():
        out = []
        for p in pages:
            if file_page_no(p) is None:
                out.append({"kind": "page_no_unknown", "idx": p.get("idx"),
                            "file": p.get("name") or "",
                            "reason": "页名取不到文件页号（只认 p-NNN.png），该页的对外页码置空而不是退回 idx+1"})
        return out
    bindings = review_items("note_bindings.json")
    if bindings:
        apply_note_bindings(pages, notes, subs, orphan, cleaned, bindings,
                            unapplied=review_warnings)
    if review_warnings:
        for w in review_warnings[:10]:
            if w.get("kind") in ("toc", "note"):
                print("  警告：人工覆写未生效（%s）：%s" % (w["kind"], w.get("reason")))
    page_no_unknown = page_no_unknown_entries()
    if page_no_unknown:
        review_warnings.extend(page_no_unknown)
        print("  警告：%d 页页名取不到文件页号，相关页码留空（不猜 idx+1）：%s"
              % (len(page_no_unknown),
                 ", ".join(x["file"] or ("idx%d" % x["idx"]) for x in page_no_unknown[:10])))
    orphan_detail, orphan_by_reason = classify_orphans(pages, notes, orphan, cleaned, bw, bh)
    # 图 / 表：不再静默丢弃。plan_regions 决定「插在哪、吃掉哪些行」，
    # emit_images 负责真正把插图裁出来落盘。两者都只在页 JSON 带 regions 字段
    # 时有产出——没跑过版面分析的老工作目录，这一步是空操作（硬回归靠这个）。
    ins, reg_report = plan_regions(pages, cleaned, bw, bh, toc_ids)
    # 需按包围盒裁图的表格（tbl_img）：bbox 由 REG table 与 OCR 行框求并得来，
    # extract_figures 只处理 FIG_REGIONS，所以这里走 emit_images 的 extra 参数。
    extra = []
    for key, blks in ins.items():
        for b in blks:
            if b[0] in ("fig", "tbl_img") and len(b) > 4 and b[4]:
                extra.append({"page": b[2], "name": b[1], "bbox": b[4]})
    figs = emit_images(pages, src, meta, reg_report, cleaned, extra=extra)
    made = {f["name"] for f in figs}
    gone = set(reg_report.pop("_dedup_gone", []))
    fallback_to_tbl = {}
    dropped_names = set()
    for key in list(ins):
        kept = []
        for b in ins[key]:
            cap = b[5] if len(b) > 5 else ""
            if b[0] in ("fig", "tbl_img") and b[1] not in made:
                # 图/表没裁出来（缺页面图 / PIL 不可用）：退回表格文字聚合，避免死链
                plate = _rows_of(b[3], cleaned)
                text = group_table_text(plate, bw, bh).strip() if plate else ""
                if not text:
                    dropped_names.add((file_page_no(pages[b[2]]) if 0 <= b[2] < len(pages) else None, b[1]))
                    continue
                kept.append(("tbl", text, b[2], cap))
                fallback_to_tbl[(file_page_no(pages[b[2]]) if 0 <= b[2] < len(pages) else None, b[1])] = True
                reg_report["uncropped_figures"] = \
                    reg_report.get("uncropped_figures", 0) + 1
                gone.update(b[3])
                continue
            gone.update(b[3])
            kept.append((b[0], b[1], b[2], cap))
        if kept:
            ins[key] = kept
        else:
            del ins[key]
    items_out = []
    for it in reg_report.get("items", []):
        k_nm = (it["page"], it["name"])
        if it["kind"] in ("fig", "tbl_img"):
            if k_nm in dropped_names:
                continue
            if k_nm in fallback_to_tbl:
                it = dict(it, kind="tbl_text", name="")
        items_out.append(it)
    blocks = assemble(pages, cleaned, stream, matched, toc_ids, bw, bh, start,
                      notes=notes, subs=subs, orphan=orphan, ins=ins, gone=gone)
    # to_markdown_with_pages 需要页 idx -> 真实文件页号（1 基）映射；
    # 通过 meta 的私有键传入，不改动公开 meta 语义（不写回调用方 meta）。
    md_meta = dict(meta)
    md_meta["_page_nos"] = {p["idx"]: file_page_no(p) for p in pages
                            if file_page_no(p) is not None}
    md, page_map = to_markdown_with_pages(blocks, md_meta)
    # 对外投影：matched_detail[].page 保持原来的 0 基口径，但把「去重后 idx」
    # 换成「真实文件页号 - 1」。内部 matched 的 page 仍是 idx（assemble 用它
    # 定位 stream），只在写进 report 时投影，避免破坏内部下标契约。
    def _project_matched(m):
        pi = m.get("page")
        no = file_page_no(pages[pi]) if isinstance(pi, int) and 0 <= pi < len(pages) else None
        out = dict(m)
        out["page"] = (no - 1) if no is not None else None
        out["page_idx"] = pi
        return out
    matched_detail = [_project_matched(m) for m in matched]
    n_notes = sum(len(v) for v in notes.values())
    n_linked = n_notes - len(orphan_detail)
    report = {
        "pages": len(pages), "bw": round(bw, 2), "bh": round(bh, 2),
        "head_band": [round(band_top, 4), round(band_bot, 4)],
        "toc_pages": sorted(toc_ids),
        "toc_source": toc_source,
        "toc_note": toc_why,
        "toc_entries": len(entries),
        "toc_unmatched": toc_unmatched,
        "matched": len(matched),
        "levels": {1: sum(1 for m in matched if m["level"] == 1),
                   2: sum(1 for m in matched if m["level"] == 2),
                   3: sum(1 for m in matched if m["level"] == 3)},
        "toc_warning": ("未检测到目录条目，成书无章节结构" if not entries else ""),
        "entries": entries,
        "matched_detail": matched_detail,
        "chars": len(md),
        # md 字符偏移 → PDF 页码（1 基）。audit.py 用它把命中的字换算成
        # 「PDF 第几页」，校对的人才能直接翻原书。见 to_markdown_with_pages()。
        "page_map": page_map,
        "notes": {"total": n_notes, "linked": n_linked,
                  "orphan": len(orphan_detail), "pages": len(notes),
                  "orphan_by_reason": orphan_by_reason, "orphan_detail": orphan_detail},
        "review_warnings": review_warnings,
        "page_no_unknown": page_no_unknown,
        # 图 / 表降级的明细：裁了几张、并了几块表、各自吃掉多少行。
        # 这几项是「这次成书为什么和图版对得上」的唯一证据，必须进 report。
        "regions": {
            "garbled_tables": reg_report.get("garbled_tables", 0),
            "figures": reg_report.get("figures", 0),
            "plates": reg_report.get("plates", 0),
            "figure_lines": reg_report.get("figure_lines", 0),
            "tables": reg_report.get("tables", 0),
            "table_lines": reg_report.get("table_lines", 0),
            "images": reg_report.get("images", {}),
            "items": items_out,
        },
    }
    return md, report, cleaned, pages
