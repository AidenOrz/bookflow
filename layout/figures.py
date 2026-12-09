"""layout.figures — 图/表区分析、同带多框合并、图注去重、表格可读性与裁图。

这两块刻意**不做结构重建**（列对齐、合并单元格、公式转 LaTeX 是另一类问题，
而且我们没有任何列对齐证据）。目标只有一条：**别把东西丢了**。

实测依据（《中国僧官制度史》350 页）：table region 4 个（138 行）、image region
4 个（22 行），既不在 DROP_REGIONS 里、也没有任何裁图/聚合代码，于是表格页把
每一行都独立成段，成书 1820 段里冒出 97 个 ≤6 字碎片（「共公僧」「卜座」），占
5.3%；插图页的标注字同样当正文流出去。
"""
import os
import re
from difflib import SequenceMatcher

from .text import (
    CJK,
    DROP_REGIONS,
    FIG_REGIONS,
    TBL_REGIONS,
    TEXTISH_REGIONS,
    elen,
    metrics,
    norm,
    split_note_head,
)

CAPTION_RE = re.compile(
    r"^(?:图|表|插图|附表|附图|Figure|Table)\s*"
    r"(?:[A-Za-z]\s*)?[\d一二三四五六七八九十]+(?:[.\-—,:：]\d+)*"
    r"(?:\s+.*|[\u4e00-\u9fff（(【\[,，].*)?$",
    re.I,
)
_BLOCKING_REGIONS = {"text", "content", "paragraph_title", "doc_title",
                     "table", "figure_title", "table_title"}

PLATE_MARGIN = 0.02       # 图版页整页裁图时四周留 2% 页宽/页高，避免切到装订线阴影

# 表格行的「收句」判据比正文窄：只认真正的句末/分句标点。
# 不能直接复用 PUNCT_END——那里含「）」「)」，而表格单元格本来就常以括号收尾
# （实测 p120 沿革表的「鸿胪寺（崇玄署）」「暂归祠部检校」都带括号），
# 用宽判据会把表格从中间截成两段。
TABLE_END = "。！？；…"

# 表格块可读性的门槛。ratio 是"列数与众数列相同的行占比"，modal 是众数列数。
# 0.7 是实测值：真表格（僧官 p120 沿革表、p306 封赐表）一致率 0.67~1.00，
# 被打散的框图（p135/p320/p321）0.25~0.43，中间几乎没有样本。
TABLE_MIN_RATIO = 0.7
TABLE_MIN_COLS = 2

# 裁图的外扩边距，与 make_review.py 保持一致（8px 左右、6px 上下）。
# 不另写一套：同一本书的审查图与成书插图用同一个边距，人工比对时位置才对得上。
CROP_PAD_X = 8
CROP_PAD_Y = 6


def page_regions(p):
    """页 JSON 的 regions 字段，没有就是空表。

    regions 是 run_layout.py 写进去的 [{x0,y0,x1,y1,cls,s}]。老工作目录
    （没跑过版面分析）没有这个字段，那本书的行为完全不变。
    """
    regs = p.get("regions")
    return regs if isinstance(regs, list) else []


def _area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def plate_bbox(p):
    """整页图版的裁切框（四周留一点边距）。"""
    W, H = float(p["w"]), float(p["h"])
    mx, my = PLATE_MARGIN * W, PLATE_MARGIN * H
    return (mx, my, W - mx, H - my)


def _region_boxes(p, classes):
    """p 里 cls 属于 classes 的 region bbox 列表（首页/封面整页容器框排除）。

    封面（idx < 2）的整页框必须排除：实测封面那个 image region 几乎就是整张
    扫描页，照它裁出来是一张重复的封面。正文页（idx >= 2）上的整页大图/大表
    保留并按 2% 页边距裁切（plate_bbox），避免丢失整页图版/大表。
    """
    page_area = float(p["w"]) * float(p["h"])
    is_front = p.get("idx", 0) < 2
    pm = None if is_front else plate_bbox(p)
    out = []
    for R in page_regions(p):
        if R.get("cls") not in classes:
            continue
        b = (float(R["x0"]), float(R["y0"]), float(R["x1"]), float(R["y1"]))
        a = _area(b)
        if a <= 0:
            continue
        if a > 0.80 * page_area:
            if is_front:
                continue
            b = (max(b[0], pm[0]), max(b[1], pm[1]),
                 min(b[2], pm[2]), min(b[3], pm[3]))
            if _area(b) <= 0:
                continue
        out.append(b)
    out.sort(key=lambda b: (b[1], b[0]))
    return out


def _is_short_sublabel(t):
    """判断未归属行是否为图内短子标签（如「莫比乌斯带」或空格分隔的短标签列）。"""
    t = (t or "").strip()
    if not t:
        return True
    if CAPTION_RE.match(t):
        return False
    if any(c in "。！？，；" for c in t):
        return False
    parts = t.split()
    if parts and max(elen(x) for x in parts) <= 8.0 and len(parts) <= 8:
        return True
    return elen(t) <= 8.0


def _has_intervening_block(p, y_top, y_bot, bh, active_boxes=(),
                           block_regions=None, line_block_regions=None,
                           allow_unassigned_sublabels=True):
    """检查 (y_top, y_bot) 区间内是否存在阻断合并/绑定的非图注块。"""
    if y_bot <= y_top:
        return False
    regs_set = block_regions if block_regions is not None else _BLOCKING_REGIONS
    line_regs_set = line_block_regions if line_block_regions is not None else regs_set
    W = float(p.get("w") or 2000.0)
    for R in page_regions(p):
        if R.get("cls") not in regs_set:
            continue
        ry0, ry1 = float(R["y0"]), float(R["y1"])
        rcy = (ry0 + ry1) / 2.0
        if y_top - 0.1 * bh <= rcy <= y_bot + 0.1 * bh:
            rx0, rx1 = float(R["x0"]), float(R["x1"])
            inside = any(bx0 <= rx0 and rx1 <= bx1 and by0 <= ry0 and ry1 <= by1
                         for bx0, by0, bx1, by1 in active_boxes)
            if inside:
                continue
            # 重叠目标图/表框边缘的窄小 text 框（如「槽位数:」170×55px）属于图内标签，不阻断图注绑定
            if (line_block_regions is not None and R.get("cls") == "text"
                    and (rx1 - rx0) < 0.25 * W and (ry1 - ry0) <= 1.5 * bh
                    and any(min(rx1, bx1) > max(rx0, bx0) and min(ry1, by1) > max(ry0, by0)
                            for bx0, by0, bx1, by1 in active_boxes)):
                continue
            return True
    for L in p.get("lines") or []:
        ly0, ly1 = float(L["y0"]), float(L["y1"])
        lcy = (ly0 + ly1) / 2.0
        if not (y_top - 0.1 * bh <= lcy <= y_bot + 0.1 * bh):
            continue
        lx0, lx1 = float(L["x0"]), float(L["x1"])
        if any(bx0 <= lx0 and lx1 <= bx1 and by0 <= ly0 and ly1 <= by1
               for bx0, by0, bx1, by1 in active_boxes):
            continue
        reg = L.get("region")
        if reg in line_regs_set:
            if line_block_regions is not None and _is_short_sublabel(L["t"]):
                continue
            return True
        if reg in (None, "unassigned"):
            if not allow_unassigned_sublabels or not _is_short_sublabel(L["t"]):
                return True
    return False


def _merge_figure_boxes_with_absorbed(p, boxes, bh):
    """聚合同页同带图区并吸收子标注 vision_footnote，返回 (merged, absorbed_vf)。"""
    if not boxes:
        return [], []
    sb = sorted(boxes, key=lambda b: (b[1], b[0]))
    clusters = [[sb[0]]]
    for b in sb[1:]:
        cur = clusters[-1]
        cy1 = max(x[3] for x in cur)
        if b[1] <= cy1:
            cur.append(b)
        elif b[1] - cy1 <= 2.6 * bh and not _has_intervening_block(p, cy1, b[1], bh, cur + [b]):
            cur.append(b)
        else:
            clusters.append([b])

    merged = [(min(x[0] for x in c), min(x[1] for x in c),
               max(x[2] for x in c), max(x[3] for x in c)) for c in clusters]
    vf_regs = [R for R in page_regions(p) if R.get("cls") == "vision_footnote"]
    if not vf_regs:
        return merged, []

    ft_y0s = sorted(float(R["y0"]) for R in page_regions(p)
                    if R.get("cls") in ("figure_title", "table_title"))
    lines = p.get("lines") or []
    absorbed = []
    seen_vf = set()
    out = []
    for ub in merged:
        ux0, uy0, ux1, uy1 = ub
        ft_below = next((y for y in ft_y0s if y >= uy1 - 0.3 * bh), None)
        nx0, ny0, nx1, ny1 = ux0, uy0, ux1, uy1
        for idx_vf, R in enumerate(vf_regs):
            if idx_vf in seen_vf:
                continue
            vb = (float(R["x0"]), float(R["y0"]), float(R["x1"]), float(R["y1"]))
            if vb[2] < ux0 - 1.5 * bh or vb[0] > ux1 + 1.5 * bh:
                continue
            interior = vb[1] >= uy0 - 0.3 * bh and vb[3] <= uy1 + 0.3 * bh
            imm_below = False
            if not interior and vb[1] >= uy0 and 0 <= vb[1] - uy1 <= 1.5 * bh:
                if (ft_below is None or vb[3] <= ft_below + 0.2 * bh) and not _has_intervening_block(
                        p, uy1, vb[1], bh, [ub]):
                    if ft_below is not None:
                        imm_below = True
                    elif vb[3] - vb[1] <= 2.2 * bh:
                        # 无 figure_title 锚定时，防止误吞真页底多行脚注
                        vf_lines = [L for L in lines if L.get("region") == "vision_footnote"
                                    and vb[0] - 8 <= (L["x0"] + L["x1"]) / 2.0 <= vb[2] + 8
                                    and vb[1] - 8 <= (L["y0"] + L["y1"]) / 2.0 <= vb[3] + 8]
                        if not any(split_note_head(L["t"].strip())[1] for L in vf_lines):
                            imm_below = True
            if interior or imm_below:
                nx0, ny0 = min(nx0, vb[0]), min(ny0, vb[1])
                nx1, ny1 = max(nx1, vb[2]), max(ny1, vb[3])
                absorbed.append(vb)
                seen_vf.add(idx_vf)
        out.append((nx0, ny0, nx1, ny1))
    out.sort(key=lambda b: (b[1], b[0]))
    return out, absorbed


def _merge_figure_boxes(p, boxes, bh):
    """聚合同页同带复合插图（含纵叠/横排子图与图内 vision_footnote 子标注）。"""
    return _merge_figure_boxes_with_absorbed(p, boxes, bh)[0]


def find_figures(p):
    """这一页要被裁出来的插图区，按版面上从上到下的次序返回 bbox 列表。"""
    return _region_boxes(p, FIG_REGIONS)


def find_tables(p):
    """这一页的表格区 bbox，按从上到下的次序返回。"""
    return _region_boxes(p, TBL_REGIONS)


def _keep_raw(p, L):
    """这一行即使落在图/表区里也必须当正文保留吗？

    只有一种情况：region 被标成 header、位置却明显低于页眉带——那是版面模型把
    居中大字标题误判成书眉（clean_page 里那条同样的例外）。真书眉（页高 10% 上下）
    不在此列。
    """
    if L.get("region") != "header":
        return False
    return L["y0"] > 0.14 * float(p["h"])


def extract_figures(pages, cleaned=None, bh=None):
    """收集全书插图区，并给每个区分配稳定文件名。

    返回 [{"page": 0 基页 idx, "name": "fig-p143-1.png", "bbox": (...)}]。
    文件名带页码，人工核对时能直接对回原书；序号按页内自上而下的次序从 1
    开始，同一页两张图不会互相覆盖。

    cleaned 给出来时，额外把「整页图版」页（见 plate_like）也算成一张插图。
    不给就只认 region 标签——旧调用方不受影响。
    """
    if bh is None:
        _, bh = metrics(pages) if pages else (20.0, 30.0)
    out = []
    for p in pages:
        boxes = _merge_figure_boxes(p, find_figures(p), bh)
        rows = (cleaned or {}).get(p["idx"])
        tagged_plate = False
        if rows is not None and plate_like(p, rows):
            boxes = [plate_bbox(p)]
            tagged_plate = True
        for k, b in enumerate(boxes, 1):
            out.append({"page": p["idx"],
                        "name": "fig-p%03d-%d.png" % (p["idx"] + 1, k),
                        "bbox": b,
                        "plate": tagged_plate})
    return out


def _visual_rows(rows, bw, bh):
    """把一组行聚成「视觉行」，并数出每行的列数。

    同一视觉行 = 中心线相差不超过 0.6 个行高。表格一行里各列是并排的，按 x0
    排好就是列序——这是聚合所需的全部信息，**不猜哪列是哪列**。

    列数 = 按字宽把 x0 聚类后的簇数。1.6 字宽是实测值：同一列的字常有十几像素
    的抖动（70 像素的字，「共公僧」x0=1759.6 与「监导」x0=1747.3 差 12px），
    小于 1.6 字宽必然同列，而真正的不同列至少隔着一个字宽。
    """
    rows = sorted(rows, key=lambda L: (L["y0"], L["x0"]))
    out = []
    for L in rows:
        cy = (L["y0"] + L["y1"]) / 2.0
        if out and abs(cy - out[-1]["cy"]) <= 0.6 * bh:
            out[-1]["lines"].append(L)
        else:
            out.append({"cy": cy, "lines": [L]})
    for r in out:
        r["lines"].sort(key=lambda L: L["x0"])
        cols = []
        for L in r["lines"]:
            if cols and L["x0"] - cols[-1][0] <= 1.6 * bw:
                cols[-1].append(L["x0"])
            else:
                cols.append([L["x0"]])
        r["ncol"] = len(cols)
        r["x0"] = r["lines"][0]["x0"]
    return out


def _row_is_tableish(row, bw):
    """这一视觉行像不像表格的一行：≥2 列，且列与列之间隔着一段空白。

    只数「列数」不够：目录页的行尾页码也是第 2 列（实测《规训与惩罚》目录页会
    被整页判成表格）。目录的页码紧贴着引导点，间隙很小；表格的列之间有明显的
    空白区。实测列间隙 > 3 字宽能把两者分开：表格行全部成立，目录行全部不到。
    """
    if row["ncol"] < 2:
        return False
    xs = [L["x0"] for L in row["lines"]]
    return max(b - a for a, b in zip(xs, xs[1:])) > 3.0 * bw


def _table_flags(p, rows, bw, bh):
    """逐行判定「这行属于表格块」，返回与 rows 等长的布尔列表。

    两路证据，取并集：

    ① region 标签（run_layout.py 给的）。有标签就直接信，这是最硬的证据。
    ② 没标签时按几何判：连续的「表格行」（多列 + 大列间隙 + 行距紧密 + 行尾
       不收句），至少 3 行才算一块。

    为什么必须有 ②：table 标签实测只覆盖 4 页 / 138 行，而同一本书里散在正文中
    的表格（p120 的沿革表、p150/p151 的牒文、p306/p320/p321 的喇嘛表）版面模型
    全标成了 unassigned，光靠标签会整片漏掉，碎片照旧。

    ② 的阈值是实测出来的，不是拍脑袋：
      · 行距紧密（> 1.6 行高就断）：正文行距恒定在 1.0~1.1 行高，只有段落之间
        才留空行；表格行之间几乎不留空。
      · 行尾不收句：表格单元格里极少出现句号。少了这条，正文里连续几行的短行
        也会被并进来（实测《规训与惩罚》p006 的章标题页有 3 行「章名 + 页码」）。
      · 至少 3 行：两行凑不出一个「块」。
    """
    tabs = find_tables(p)
    tagged = []
    for L in rows:
        if _keep_raw(p, L):
            tagged.append(False)
            continue
        if L.get("region") in TBL_REGIONS:
            tagged.append(True)
            continue
        cy = (L["y0"] + L["y1"]) / 2.0
        inside = any(b[1] <= cy <= b[3]
                     and b[0] - 0.5 * bw <= L["x0"] <= b[2] + 0.5 * bw for b in tabs)
        tagged.append(bool(inside))

    geo = [False] * len(rows)
    loose = [L for L, f in zip(rows, tagged) if not f]
    if loose:
        vis = _visual_rows(loose, bw, bh)
        segs, cur, prev_cy = [], [], None
        for r in vis:
            t = "".join(L["t"] for L in r["lines"]).strip()
            closed = bool(t) and t[-1] in TABLE_END
            tight = prev_cy is None or (r["cy"] - prev_cy) <= 1.6 * bh
            if _row_is_tableish(r, bw) and not closed and tight:
                cur.append(r)
            else:
                if len(cur) >= 3:
                    segs.append(cur)
                cur = []
            prev_cy = r["cy"]
        if len(cur) >= 3:
            segs.append(cur)
        pos = {id(L): i for i, L in enumerate(rows)}
        for seg in segs:
            for r in seg:
                for L in r["lines"]:
                    geo[pos[id(L)]] = True

    return [bool(a) or b for a, b in zip(tagged, geo)]


def table_quality(rows, bw, bh):
    """表格块的"可读性"：视觉行列数的一致性，返回 (一致率, 众数列数, 行数)。

    为什么要判这个：表格**不是**随便什么都能当整段文字读的。一层文字层的表
    （列被拆成散框）读出来是「A B A和B　A和B / T T T　第1行 / F F　第2行」——
    列已经错位；而两层文字的 XOR 表读出来是「·F　F 第3行　T」，连行列关系都
    没有了。这类表留在正文里是**假信息**：读者会以为书上就是这么排的。

    判据是"每行的列数基本一致"：真表格每行都是同样几列（表头除外），
    列数乱跳说明这一块被拆碎或认残了。实测：
      · 僧官 3 块可读（责任编辑/僧人沿革表，列数 2/3 稳定）、
        4 块不可读（p135/p320/p321 的框图，列数在 1~9 之间乱跳）
      · 拉康 3 块可读、13 块不可读（表格页码多、字母矩阵多）

    可读的走原来的整段文字路径；不可读的**改成裁图**（见 plan_regions）。
    裁图不丢信息——读者看到的是书上那张表的原样。
    """
    vis = _visual_rows(rows, bw, bh)
    if len(vis) < 2:
        return 0.0, 0, len(vis)
    ncol = [r["ncol"] for r in vis]
    best = max(set(ncol), key=ncol.count)
    return ncol.count(best) / len(ncol), best, len(vis)


def table_blocks(p, rows, bw, bh):
    """一页里被并成「表格块」的行组（每组是一串行对象，按阅读顺序）。

    只有 ≥2 行才成块：单行的「表格」既没有可聚合的东西，也修不掉碎片。
    目录页在调用方（plan_regions）就整页跳过了——目录行和表格行几何上分不开，
    见那里的注释。
    """
    flag = _table_flags(p, rows, bw, bh)
    blocks, cur = [], []
    for L, f in zip(rows, flag):
        if f:
            cur.append(L)
        else:
            if len(cur) >= 2:
                blocks.append(cur)
            cur = []
    if len(cur) >= 2:
        blocks.append(cur)
    return blocks


def group_table_text(rows, bw, bh):
    """把表格区的行聚成一块**整段文字**，不拆碎、也不假装是 Markdown 表格。

    按视觉行分段，同一行内的单元格之间插一个全角空格（表格的列边界），行与行
    之间用换行——读者能看出这是个表，我们又没有伪造列对齐。
    行内用全角空格而不是空串拼接：单元格是独立的词（「共公僧」「池方僧官」），
    直接粘起来会造出「共公僧池方僧官」这种书里不存在的词。
    """
    lines = []
    for r in _visual_rows(rows, bw, bh):
        parts = [L["t"].strip() for L in r["lines"]]
        parts = [t for t in parts if t]
        if parts:
            lines.append("　".join(parts))
    return "\n".join(lines)


def plate_like(p, rows):
    """这一页是不是「一整页都是图/表」的图版，但版面模型没认出来？

    实测《中国僧官制度史》p053：页 JSON 里只有一个 header region，33 行 OCR
    结果全是噪声（t-- / J. / 二 / ÷），没有一行带 text/content/paragraph_title
    之类的正文区标签。这不是正文，是一整页插图的照片——照正文输出会在成书里
    留下 12 个 ≤6 字碎片。

    判据刻意保守（三条都要满足），因为误判会把整页正文换成一张图，那比丢字
    更糟：
      ① 页 JSON 确实跑过版面分析（有 regions 字段）。没跑过的老工作目录根本
         没有证据，一律不当图版。
      ② 清洗后的行里没有任何一行的 region 属于 TEXTISH_REGIONS。只要有一行
         被标成正文，就说明这页有真文字。
      ③ 清洗后至少 8 行。少于 8 行多半是空白页/章节扉页，不是图版。
      ④ 页内几乎没有「长行」（≥12 个汉字）。图版的 OCR 结果全是符号和单字；
         正文页即使整页被标成 unassigned，也必然有一批长行。这一条是兜底：
         万一版面模型整页失效，也不能把正文换掉。

    实测这条只命中僧官 1 页（p053），《规训与惩罚》0 页、黑格尔 0 页。
    """
    if not page_regions(p):
        return False
    if any(L.get("region") in TEXTISH_REGIONS for L in rows):
        return False
    if len(rows) < 8:
        return False
    # 再加一层：图版的 OCR 结果全是符号/单字（实测 p053 最长的一行只有 5 个字）。
    # 正文页即使全部被标成 unassigned，也必然有一批 ≥12 汉字的长行——
    # 少了这条保护，一次版面模型全军覆没就会把整页正文换成一张图。
    long_cjk = sum(1 for L in rows if len(CJK.findall(L["t"])) >= 12)
    return long_cjk <= 1


def _rows_of(pairs, cleaned):
    """[(页idx, 行idx), ...] → 行对象列表（保持顺序）。"""
    out = []
    for pi, li in pairs:
        rows = (cleaned or {}).get(pi) or []
        if 0 <= li < len(rows):
            out.append(rows[li])
    return out


def _sanitize_caption(s):
    """清洗图注/表注，确保可用于 Markdown ![caption](...) 与 HTML 属性。"""
    t = re.sub(r"[\r\n\t]+", " ", str(s or "")).strip()
    t = t.replace("[", "［").replace("]", "］")
    return re.sub(r" {2,}", " ", t)


def _caption_rank(L):
    """图/表注去重择优：标准序号与小数点（表1.2）优于逗号错字（表1,2）与多余空格。"""
    t = (L.get("t") or "").strip()
    in_reg = 1 if L.get("region") in ("figure_title", "table_title") else 0
    has_comma_typo = 1 if (re.search(r"\d,\d", t) or t.endswith((",", "，"))) else 0
    has_clean_num = 1 if re.match(
        r"^(?:图|表|插图|附表|附图|Figure|Table)\s*[A-Za-z]?\d+(?:\.\d+)*", t, re.I
    ) else 0
    spaces = t.count(" ") + t.count("\u3000")
    len_pref = -len(t) if has_clean_num else len(t)
    return (in_reg, has_clean_num, -has_comma_typo, -spaces, L.get("s", 0.0), len_pref)


def _same_caption_text(a, b):
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if (na in nb or nb in na) and min(len(na), len(nb)) >= 3:
        return True
    return SequenceMatcher(None, na, nb).ratio() >= 0.72


def _extract_caption_groups(p, rows, bh):
    """识别并去重本页图注/表注行，返回 [{"text", "bbox", "idxs", "best_idx"}]。"""
    cap_regs = [
        (ri, (float(R["x0"]), float(R["y0"]), float(R["x1"]), float(R["y1"])))
        for ri, R in enumerate(page_regions(p))
        if R.get("cls") in ("figure_title", "table_title")
    ]
    cands = []
    for i, L in enumerate(rows):
        t = (L.get("t") or "").strip()
        if not t:
            continue
        reg = L.get("region")
        if reg in DROP_REGIONS:
            continue
        cx = (L["x0"] + L["x1"]) / 2.0
        cy = (L["y0"] + L["y1"]) / 2.0
        reg_id = None
        for ri, rb in cap_regs:
            if rb[0] - 6 <= cx <= rb[2] + 6 and rb[1] - 6 <= cy <= rb[3] + 6:
                reg_id = ri
                break
        is_cap_reg = reg in ("figure_title", "table_title") or reg_id is not None
        cand_t = t
        if not is_cap_reg:
            if (L["y1"] - L["y0"]) > 3.0 * bh:
                continue
            # 容忍行首粘连的边栏注号（如 p-065「27 表3.1」）与图注框重叠
            stripped = re.sub(r"^\d{1,3}\s+(?=(?:图|表|插图|附表|附图|Figure|Table))", "", t)
            if stripped != t and any(
                rb[0] - 6 <= L["x1"] and L["x0"] <= rb[2] + 6
                and max(0.0, min(L["y1"], rb[3]) - max(L["y0"], rb[1])) >= 0.5 * max(1.0, L["y1"] - L["y0"])
                for _, rb in cap_regs
            ):
                cand_t = stripped
            if not CAPTION_RE.match(cand_t):
                continue
            if any(c in "。；？！" for c in cand_t):
                continue
            if re.match(r"^(?:图|表|插图|附表|附图|Figure|Table)\s*"
                        r"(?:[A-Za-z]\s*)?[\d一二三四五六七八九十]+(?:[.\-—,:：]\d+)*\s*[）)】\]]", cand_t, re.I):
                continue
            if reg == "text" and elen(cand_t) > 16:
                continue
        L_cand = L if cand_t == t else dict(L, t=cand_t)
        cands.append((i, L_cand, reg_id))

    groups = []
    used = set()
    for pos_a, (ia, La, ra) in enumerate(cands):
        if ia in used:
            continue
        grp = [(ia, La, ra)]
        used.add(ia)
        ha = max(1.0, La["y1"] - La["y0"])
        for ib, Lb, rb in cands[pos_a + 1:]:
            if ib in used:
                continue
            same_reg = (ra is not None and rb is not None and ra == rb)
            hb = max(1.0, Lb["y1"] - Lb["y0"])
            iy = max(0.0, min(La["y1"], Lb["y1"]) - max(La["y0"], Lb["y0"]))
            ix = max(0.0, min(La["x1"], Lb["x1"]) - max(La["x0"], Lb["x0"]))
            vert_ov = iy / min(ha, hb)
            if (same_reg or (vert_ov >= 0.5 and ix > 0)) and _same_caption_text(La["t"], Lb["t"]):
                grp.append((ib, Lb, rb))
                used.add(ib)
        best_i, best_L, _ = max(grp, key=lambda x: _caption_rank(x[1]))
        bbox = (min(x[1]["x0"] for x in grp), min(x[1]["y0"] for x in grp),
                max(x[1]["x1"] for x in grp), max(x[1]["y1"] for x in grp))
        groups.append({
            "text": _sanitize_caption(best_L["t"]),
            "bbox": bbox,
            "idxs": [x[0] for x in grp],
            "best_idx": best_i,
        })
    return groups


def crop_figure(page_png, bbox, dst, page_wh=None):
    """按 region bbox 从整页 PNG 裁出插图，写到 dst。返回 (宽, 高) 或 None。

    边距逻辑直接复用 make_review.py 的那两行：外扩 8/6 像素后夹到图像范围内。
    不外扩的话，插图四周的细线会被切掉半像素，看着像被裁残了。

    page_wh 是页 JSON 里的 (w, h)，即 bbox 所在的坐标系。实际 PNG 的分辨率
    可能与它不同（换过 DPI 重渲、或工作目录是分几次跑出来的），此时必须按比例
    换算——否则裁出来的是「差不多位置的一张图」，肉眼很难发现裁歪了。
    实测：ocr_merged 的页 JSON 是 2480×3508，同目录的 pages/*.png 是 2594×3588，
    差 4.6%，不换算就会偏出去几十像素。

    裁剪失败（缺页面图 / PIL 装不上 / bbox 退化）返回 None，**绝不抛异常**：
    一张图裁不出来不该让整本书的成书阶段失败。调用方负责报数。
    """
    try:
        from PIL import Image
    except Exception:
        return None
    if not page_png or not os.path.exists(page_png):
        return None
    try:
        img = Image.open(page_png).convert("RGB")
    except Exception:
        return None
    x0, y0, x1, y1 = bbox
    if page_wh:
        sw = img.width / float(page_wh[0] or img.width)
        sh = img.height / float(page_wh[1] or img.height)
        if abs(sw - 1.0) > 0.01 or abs(sh - 1.0) > 0.01:
            x0, x1 = x0 * sw, x1 * sw
            y0, y1 = y0 * sh, y1 * sh
    box = (max(0, int(x0) - CROP_PAD_X), max(0, int(y0) - CROP_PAD_Y),
           min(img.width, int(x1) + CROP_PAD_X), min(img.height, int(y1) + CROP_PAD_Y))
    if box[2] - box[0] < 8 or box[3] - box[1] < 8:
        return None
    d = os.path.dirname(os.path.abspath(dst))
    if d:
        os.makedirs(d, exist_ok=True)
    img.crop(box).save(dst, "PNG", optimize=True)
    return box[2] - box[0], box[3] - box[1]


def _find_pages_dir(src, meta):
    """页面 PNG 所在目录：优先 meta["pages_dir"]，否则 src 旁边/下面的 pages/。"""
    if meta.get("pages_dir"):
        return meta["pages_dir"]
    base = os.path.dirname(os.path.abspath(src))
    for cand in (os.path.join(base, "pages"), os.path.join(src, "pages"),
                 os.path.join(base, os.path.basename(os.path.normpath(src)), "pages")):
        if os.path.isdir(cand):
            return cand
    return os.path.join(base, "pages")


def _images_dir(src, meta):
    """插图落盘目录。

    优先 meta["out_dir"]（make_md.py 传的 --out），让图片和 book.md 落在同一个
    产物目录下，md 里写 images/xxx.png 就能直接相对引用；没给时退到
    <src 的父目录>/out/images（bookflow 的工作目录布局正是 <work>/out）。
    """
    if meta.get("images_dir"):
        return meta["images_dir"]
    if meta.get("out_dir"):
        return os.path.join(meta["out_dir"], "images")
    base = os.path.dirname(os.path.abspath(src))
    return os.path.join(base, "out", "images")


def emit_images(pages, src, meta, report, cleaned=None, extra=None):
    """把每个插图区裁成 PNG，返回要插入 md 的 [(页idx, 裁图文件名)]。

    页面 PNG 用的是**未清洗的原始页**（p["name"]）：clean_page 会把页眉页脚删掉，
    但裁图要的是原始扫描像素，两者无关。

    extra 是"版面模型没标成图、但也要裁出来"的额外区域，形如
    [{"page": idx, "name": "fig-p135-1.png", "bbox": (x0,y0,x1,y1)}]。
    目前只有一处来源：列数乱跳的表格块（见 plan_regions 的 table_quality 分支）。
    """
    outdir = _images_dir(src, meta)
    pagesdir = _find_pages_dir(src, meta)
    made, failed = [], []
    for f in list(extract_figures(pages, cleaned)) + list(extra or []):
        p = pages[f["page"]]
        png = os.path.join(pagesdir, p.get("name") or ("p-%03d.png" % (f["page"] + 1)))
        dst = os.path.join(outdir, f["name"])
        size = crop_figure(png, f["bbox"], dst, (p["w"], p["h"]))
        if size is None:
            failed.append({"page": f["page"] + 1, "name": f["name"],
                           "reason": "缺页面图或裁剪失败"})
            continue
        made.append(f)
    report["images"] = {
        "dir": outdir, "made": len(made), "failed": len(failed),
        "files": [f["name"] for f in made], "failed_detail": failed,
    }
    if failed:
        # 静默丢图正是这次要修的病，裁不出来必须吭声（但不中断成书）。
        print("  警告：%d 个插图区裁剪失败（缺页面图？），这些位置不会出现图片："
              % len(failed))
        for x in failed[:10]:
            print("    p%03d %s（%s）" % (x["page"], x["name"], x["reason"]))
    return made
