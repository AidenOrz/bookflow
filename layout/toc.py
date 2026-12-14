"""layout.toc — 目录页解析、层级映射、顺序/页码匹配与 PDF 书签锚定。"""
import re
from collections import Counter
from difflib import SequenceMatcher

from .heads import split_marker
from .text import L1_PAT, L2_PAT, L3_PAT, PUNCT_END, TOC_HEAD, char_width, elen, norm

_TITLE_REGIONS = ("doc_title", "paragraph_title")

# 目录条目行尾的页码分隔符：斜杠后面直接跟数字或罗马数字。
# 实测出处：《拉康式主体》（上海文艺，2024）的目录页整页都是「标题 /页码」——
# 「第3部分拉康式对象：爱、欲望、享乐 /113」「总序 /III」「参考书目/255」。
# 这类排版两条旧判据都接不住：
#   ① 页码不在右侧独立列：整行是**一个** OCR 行框，x0 在最左边（19% 页宽），
#      而判据要求 x0 > 0.5W；
#   ② 也没有省略号/引导点，判据要求页码前有 [.…．·]。
# 于是每个条目都被当成"没有页码的折行"，一层层拼到下一条上，13 条目录被压成
# 12 条互不相同的怪物（「总序 /III总序翻译之为精神分析家的任务/III」），
# 层级全错、命中 0 条，成书没有任何章节结构。
#
# 误伤评估：三本书 28,471 行正文里，行尾匹配「斜杠+数字」的只有 18 行，
# **而且全部 18 行都在目录页**（p-006/p-007）。正文里的分数线、日期、链接写法
# 都没撞上。所以这条判据在当前语料上零误伤。
# 斜杠前**不能紧贴数字**：目录页码是「标题 /113」，斜杠前面一定有空格或汉字；
# 而正文里的分数「3/4」「1/2」、日期「2012/9」斜杠前必然是数字。
# 这条负向断言是测试逼出来的：不加它，目录页上一行「比例 3/4」会把 4 当成页码。
_TOC_PAGE_SLASH = re.compile(r"(?<![0-9])/\s*(\d{1,4})\s*$")
# 罗马数字页码（前言/序常编成 I, II, III…）。单独一条规则，因为 "III" 不是数字，
# 上一条匹配不到；而"行尾是拉丁字母"在正文里太常见，必须限定"斜杠 + 纯罗马数字"。
_TOC_PAGE_ROMAN = re.compile(r"(?<![0-9A-Za-z])/\s*([IVXLCDM]{1,7})\s*$")


def file_page_no(p):
    """页 JSON 文件名里的真实文件页号（p-007.png -> 7）；取不到返回 None。

    这是全 layout 唯一的页号解析口。pages 的下标是 dedupe_pages() 删掉重复页
    之后的 idx，和真实文件页号不是一回事；凡是要输出/回查 PDF 页码的地方都必须
    走这里，不能自己再抄一份正则。只认生产端约定的 p-NNN.png：像 page-021.png /
    021.png / scan_0001.png 这类非标准页名宁可返回 None 让上层留痕，也不猜一个
    看起来像页号的数字把错位悄悄带回来。
    """
    m = re.search(r"p-0*(\d+)\.png", p.get("name") or "")
    return int(m.group(1)) if m else None


def file_page_of(pages, pi):
    """pages 下标 -> 真实文件页号（1 基）。

    取不到文件页号时返回 None，但**不要**悄悄退回 pi+1：
    调用方（report/qa 等）必须显式留痕，只有确实没有去重可能的内部旧路径
    才按 pi+1 兼容。因此这里直接返回 None。
    """
    if 0 <= pi < len(pages):
        return file_page_no(pages[pi])
    return None


def resolve_page_binding(pages, page_no, page_basis=None):
    """把人工件里保存的页码解析成 pages 下标，返回 (idx, None) 或 (None, reason)。

    历史原因这里同时存在两套口径：
      新口径：页码 = 真实文件页号（去重前 PDF 页号），新 WebUI 写入时显式标 page_basis="file"；
      旧口径：页码 = 去重后 idx + 1（旧版 apply_toc_overrides/apply_note_bindings，无 page_basis）。
    · 显式标明 page_basis="file" 的新记录只按真实文件页号查，避免在中间去重书上
      被「文件页号恰好落在 1..len(pages)」误判成新旧冲突而整批失效；
    · 未标明 page_basis 的旧 review/*.json 同时算两种解释：都指向同一页或只有文件页号
      命中才放行，指向不同页或无法确定就返回原因落 unapplied，绝不静默绑错页。
    """
    pages = pages or []
    if type(page_no) is not int or page_no < 1:
        return None, "页码必须是正整数，实际为 %r" % (page_no,)
    if not pages:
        # 单元测试/旧直调会传空 pages 数组，此时没有文件页号可核对，
        # 只能按旧 idx+1 口径解释（无去重可言）。
        return page_no - 1, None
    by_file = {}
    dup = set()
    unknown = []
    for p in pages:
        no = file_page_no(p)
        if no is None:
            unknown.append(p.get("name") or ("idx%d" % p.get("idx", -1)))
            continue
        idx = p["idx"]
        if no in by_file and by_file[no] != idx:
            dup.add(no)
        else:
            by_file[no] = idx
    file_idx = None if page_no in dup else by_file.get(page_no)
    legacy_idx = page_no - 1 if 0 <= page_no - 1 < len(pages) else None

    def label(idx):
        if idx is None or not (0 <= idx < len(pages)):
            return "无对应页"
        no = file_page_no(pages[idx])
        name = pages[idx].get("name") or "无文件名"
        pno = ("文件页 %d" % no) if no is not None else "文件页号未知"
        return "%s（%s，idx %d）" % (pno, name, idx)

    if page_no in dup:
        return None, "页码 %d 对应多个同名文件页，无法确定，已跳过" % page_no
    if page_basis == "file":
        if file_idx is not None:
            return file_idx, None
        extra = ("（另有 %d 页页名取不到文件页号）" % len(unknown)) if unknown else ""
        return None, "页码 %d 按文件页号无法定位%s，已跳过" % (page_no, extra)
    if file_idx is not None and legacy_idx is not None:
        if file_idx == legacy_idx:
            return file_idx, None
        return None, ("页码 %d 有两种解释且指向不同页：按文件页号解释指向 %s，"
                      "按旧 idx+1 口径指向 %s；无法确定，已跳过"
                      % (page_no, label(file_idx), label(legacy_idx)))
    if file_idx is None and legacy_idx is None:
        extra = ("（另有 %d 页页名取不到文件页号）" % len(unknown)) if unknown else ""
        return None, "页码 %d 按文件页号与旧 idx+1 口径都无法定位%s" % (page_no, extra)
    if file_idx is None and unknown:
        # 文件页号解析不完整时，旧口径候选不能当成唯一证据（可能正是新格式的目标页
        # 页名取不到页号，而不是旧格式）。
        return None, ("页码 %d 按文件页号无法定位（%d 页页名取不到文件页号），"
                      "旧 idx+1 口径指向 %s；无法确定，已跳过"
                      % (page_no, len(unknown), label(legacy_idx)))
    if file_idx is not None:
        return file_idx, None
    # 只剩旧口径候选：文件页号解释指向不存在（或页名解析失败）的页。旧格式
    # 页码为 1..len(pages) 时才会走到这里，确实可能是旧 idx+1；但同样可能是
    # 新格式绑定了一个已不在正文里的文件页。两种解释不一致，按要求宁可落
    # unapplied 交给人看，也不按旧口径猜一个页绑上去。
    return None, ("页码 %d 按文件页号无法定位%s，按旧 idx+1 口径指向 %s；"
                  "两种解释不一致，已跳过" % (
                      page_no,
                      ("（%d 页页名取不到文件页号）" % len(unknown)) if unknown else "",
                      label(legacy_idx)))

# 标题前缀的"层级名次"。名次只用来排序，真实层级由 assign_levels() 映射成
# 本书实际出现的几档。列表顺序即优先级：`第X节` 必须排在通用 L1 模式之前，
# 否则它先被 L1_PAT 命中，和 `第X章` 归成同一名次，章与节就被拍平了。
# 编号字符类里带上 `-—–iIl`：扫描件把「第一节」认成「第-节」是常事。
RANKS = [
    (re.compile(r"^第\s*[零一二三四五六七八九十百千两0-9\-—–iIl]{1,3}\s*节"), 20),
    # 「第X部/编/卷/篇」是比章更高的一层。它必须单独给一个名次，否则和
    # 「第X章」共用名次 10，两者被压成同一级——本书「第一部分」与「第一章」
    # 会被判成平级，16 条目录全变一级，章也全部挂到 part 下面看不出层次。
    # 只在本书这类**真有分部**的书里生效：僧官制度史没有「第X部」，
    # 名次表里少一档不影响它的 章/节/一、 三档映射。
    (re.compile(r"^第\s*[零一二三四五六七八九十百千两0-9\-—–iIl]{1,3}\s*[部编卷篇]"), 5),
    (re.compile(r"^第\s*[零一二三四五六七八九十百千两0-9\-—–iIl]{1,3}\s*[讲章]"), 10),
    # 无编号的独立标题（序言/绪论/后记/参考书目…）与章同级：
    # 少了这一档，旧书的「参考书目」会因为没有编号而按缩进降到二级。
    (L1_PAT, 10),
    (re.compile(r"^[零一二三四五六七八九十]+\s*[、，,．.:：·～~]"), 30),
    (re.compile(r"^\d{1,2}\s*[、，,．.:.:：·～~]"), 40),
]


def heading_score(L, bw, bh):
    """0~1：越大越像标题。大字号 + 独占一行 + 短。"""
    cw = char_width(L)
    s = 0.0
    if cw > 1.35 * bw:
        s += 0.6
    elif cw > 1.12 * bw:
        s += 0.35
    if elen(L["t"]) <= 26:
        s += 0.25
    if L["t"][-1] not in PUNCT_END:
        s += 0.15
    if L.get("region") in _TITLE_REGIONS:
        s += 0.25
    return min(s, 1.0)


def _roman_to_int(s):
    """罗马数字 → 整数；不合法返回 None（目录页码只到几十，不需要通用解析）。"""
    vals = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
    total, prev = 0, 0
    for ch in reversed(s.upper()):
        v = vals.get(ch)
        if v is None:
            return None
        total += -v if v < prev else v
        prev = max(prev, v)
    return total or None


def parse_toc(pages, cleaned, bw, bh, toc_ids):
    """解析已判定的印刷目录页，得到条目与层级。"""
    entries = []
    W = pages[0]["w"] if pages else 0   # 目录页为空时 _mk_entry 也要有页宽可用
    for p in pages:
        if p["idx"] not in toc_ids:
            continue
        lines = cleaned[p["idx"]]
        if not lines:
            continue
        W = p["w"]
        # 按行聚类（同一视觉行）
        rows, cur = [], []
        for L in lines:
            if TOC_HEAD.match(L["t"].replace(" ", "")):
                continue
            # MinerU 的 index 块把多条目录按行竖排切分成同 block_idx 的 toc 伪行；
            # 去掉续行 para_start 后，行距可能略小于 0.6*bh（如 hegel 93.0 < 95.5）。
            # 同 block_idx 且 y0 严格递增的 toc 伪行必然属于不同目录视觉行，直接分行，
            # 无需在 run_mineru.py 里篡改伪行的原始像素坐标（避免裁图偏位/触底倒挂）。
            same_toc_blk = (bool(cur)
                            and L.get("region") == "toc"
                            and cur[0].get("region") == "toc"
                            and L.get("block_idx") is not None
                            and L.get("block_idx") == cur[0].get("block_idx")
                            and L["y0"] > cur[0]["y0"])
            if cur and (L.get("para_start") or same_toc_blk
                        or abs(L["y0"] - cur[0]["y0"]) > 0.6 * bh):
                rows.append(cur)
                cur = [L]
            else:
                cur.append(L)
        if cur:
            rows.append(cur)

        pend = None      # 累积未闭合的条目标题
        for row in rows:
            row.sort(key=lambda L: L["x0"])
            # 右侧页码
            page_no, title_parts = None, []
            for L in row:
                m = re.search(r"[（(\[【]?\s*(\d{1,4})\s*[)）\]】]?\s*$", L["t"])
                # 行尾是页码（可能带括号，也可能紧跟在引导点之后）即视为页码列
                # 页码列判据：① 位于页面右半侧；② 或页码前有引导点（………… / ……　·）
                # 注意不能要求"连续 ≥2 个引导点"：有些排版是「……　· ( 54 )」，
                # 全角空格会把点串打断，那样整行会被误当标题并粘到下一条上。
                # ③ 或页码前是斜杠（「第3部分 拉康式对象 /113」，见 _TOC_PAGE_SLASH 的说明）。
                #    这一条不要求位置：斜杠是排版里明确的"标题│页码"分隔符，
                #    而这类排版的整行只有一个行框、x0 就在版心左边界。
                slash = _TOC_PAGE_SLASH.search(L["t"])
                roman = None if slash else _TOC_PAGE_ROMAN.search(L["t"])
                if m and (L["x0"] > 0.5 * W
                          or re.search(r"[.…．·]", L["t"][:m.start()])):
                    page_no = int(m.group(1))
                    head = L["t"][:m.start()].strip(" .…．·")
                    if head:
                        title_parts.append((L["x0"], head))
                elif m and L["t"].strip().startswith(("(", "（")) and len(L["t"]) <= 8:
                    page_no = int(m.group(1))
                elif slash:
                    page_no = int(slash.group(1))
                    head = L["t"][:slash.start()].strip(" .…．·")
                    if head:
                        title_parts.append((L["x0"], head))
                elif roman and _roman_to_int(roman.group(1)):
                    # 罗马数字页码（总序 /III）。只收"斜杠 + 纯罗马数字"这一种写法，
                    # 不接受"行尾任意拉丁字母"——那在正文里满地都是。
                    page_no = _roman_to_int(roman.group(1))
                    head = L["t"][:roman.start()].strip(" .…．·")
                    if head:
                        title_parts.append((L["x0"], head))
                else:
                    title_parts.append((L["x0"], L["t"]))
            title_parts.sort()
            title = "".join(t for _, t in title_parts)
            # 引导点连写是版面装饰；单个的 `…` 是标题自带的分隔（「序…牟钟鉴」），
            # 只在它前后都是空白/行首行尾时才算装饰。
            title = re.sub(r"[.．·\-—_]{2,}|…{2,}", "", title)
            title = re.sub(r"^[.…．·\-—_]+|[.…．·\-—_]+$", "", title.strip())
            title = re.sub(r"[\s…·.．]+$", "", title).strip(" 、，,.．·:：-—")
            x0 = title_parts[0][0] if title_parts else 0
            if not title:
                if page_no is not None and pend is not None:
                    entries.append(_mk_entry(pend, page_no, W, p["idx"]))
                    pend = None
                continue
            # 「目 录」两个大字常被 OCR 拆成两行/两块，且字号大到会被单独聚成一行。
            # 它们不是条目，留着会把下一条真正条目标题粘成「目序…牟钟鉴」。
            if title.strip() in ("目", "录", "目次", "目录"):
                continue

            if page_no is None:
                # 无页码：要么是上一条的折行续接，要么是新条目的首行（印刷排版把页码放到折行上）
                looks_new = bool(L1_PAT.match(title) or L2_PAT.match(title) or L3_PAT.match(title))
                if pend is None:
                    pend = {"title": title, "x0": x0}
                elif looks_new and len(pend["title"]) >= 2:
                    # 上一条没有页码行，直接落盘（页码缺失）
                    entries.append(_mk_entry(pend, None, W, p["idx"]))
                    pend = {"title": title, "x0": x0}
                else:
                    pend["title"] += title
                continue

            # pend 可能是「上一条的折行续接」，也可能本身就是一条缺页码的完整条目
            # （如「第二节 基层僧官」的页码在 OCR 里丢了）。若 pend 已经匹配层级前缀、
            # 而当前行同样匹配层级前缀，则视为两条独立条目，不能拼成
            # 「第二节基层僧官第三节 尼僧僧官…」这种粘连标题。
            if pend and _looks_entry(pend["title"]) and _looks_entry(title):
                entries.append(_mk_entry(pend, None, W, p["idx"]))
                pend = None
            full_x0 = pend["x0"] if pend else x0
            full = (pend["title"] + title) if pend else title
            entries.append(_mk_entry({"title": full, "x0": full_x0}, page_no, W, p["idx"]))
            pend = None
        if pend is not None and len(pend["title"]) >= 2:
            entries.append(_mk_entry(pend, None, W, p["idx"]))
    return assign_levels(entries, W)


def _looks_entry(title):
    """该行是否像一条目录条目的开头（有层级前缀）。

    只把「第X章/节」「一、」「1.」这类前缀当作条目开头，避免把折行续接误判成新条目。
    """
    t = title.strip()
    return bool(L1_PAT.match(t) or L2_PAT.match(t) or L3_PAT.match(t))


def _mk_entry(pend, page_no, W, toc_page):
    return {"title": pend["title"], "page": page_no, "level": 0,
            "x0": pend["x0"], "toc_page": toc_page}


def _rank(t):
    for pat, r in RANKS:
        if pat.match(t.strip()):
            return r
    return None


def assign_levels(entries, W=None):
    """把目录条目映射成 1/2/3 级。

    W（页宽）保留在签名里只是为了兼容旧调用，定层级并不需要它——信息全在标题
    前缀和条目顺序里。早先 parse_toc 把 W 当循环变量用，一页目录都没有时这个
    局部变量没被赋值，于是抛 UnboundLocalError；给个默认值兜住这类调用。

    不能只看前缀本身：`第X章` 和 `第X节` 都命中 L1_PAT，直接按 L1_PAT 判会把
    节也标成一级，整本书的层级被拍平成一个列表（实测新书 36 个节全部变成一级，
    目录里章与节并列）。正确做法是先按前缀名次排序，再映射成本书**实际出现**
    的几档。这样「讲 / 一、 / 1.」和「章 / 节 / 一、」都能各自映射成 1/2/3。

    没有前缀的条目（折行残留、`（附说）…` 这类）按缩进就近归级——缩进是
    印刷目录里最忠实的层级信号，比任何正则都可靠。
    """
    ranks = sorted({r for e in entries for r in [_rank(e["title"])] if r})
    lvl_of_rank = {r: min(i + 1, 3) for i, r in enumerate(ranks)}
    # 各级的缩进样板：只用有前缀的条目，避免被无前缀的杂项带偏
    samples = {}
    for e in entries:
        r = _rank(e["title"])
        if r is None:
            continue
        lv = lvl_of_rank[r]
        e["level"] = lv
        samples.setdefault(lv, []).append(e["x0"])
    # 没有前缀的条目（折行残片 `（附说）…`、跑到右侧页码列的尾巴）按"跟随上一个
    # 有前缀的条目"来定级。缩进在这里不可靠：占位标题居中排版，x0 会与缩进的
    # 节标题重合（实测「（附说）」x0=401 同时落在二级 310~422 和三级 368~526
    # 两个区间里），按缩进判只能靠运气。目录本身是**顺序**结构，前一条就是它
    # 的父级，这个信号比任何几何量都稳。
    last = 1
    for e in entries:
        if e["level"]:
            last = e["level"]
        else:
            e["level"] = last
    return entries


def page_offset(pages):
    """估计「PDF 页序 → 印刷页码」的整体偏移，返回 offset 或 None。

    关系是 pdf_idx = printed + offset。这一本实测 297 页样本里 295 页吻合
    （99.3%），比任何"标题相似度"都硬：目录条目本身就带页码，拿它换算
    出来的位置直接就是章节起始页。

    只认 region == "number" 的行——那是版面分析标注的页码区，而不是正文里
    偶然出现的数字。样本少于 20 页时不返回（小书/版式特殊，宁可不猜），
    且要求主偏移覆盖 ≥80% 的样本，避免把一本页码乱跳的书按错误偏移对齐。
    """
    pairs = []
    for p in pages:
        for L in p["lines"]:
            if L.get("region") != "number":
                continue
            t = L["t"].strip()
            if re.fullmatch(r"\d{1,4}", t):
                pairs.append(p["idx"] - int(t))
    if len(pairs) < 20:
        return None
    off, n = Counter(pairs).most_common(1)[0]
    if n < 0.80 * len(pairs):
        return None
    return off


def match_entries(pages, cleaned, entries, toc_ids, bw, bh, offset=None):
    """顺序单调匹配：每条目录条目在正文中向后搜索最相似的行。

    offset 给出时（见 page_offset），带印刷页码的条目先在"页码换算出来的那一页"
    上找标题；找到就直接采信。这是必需的：本书每个部分扉页都把该部分的章名
    重列一遍，纯文本匹配会把「第一章 驯顺的肉体」错配到扉页上，于是三章的
    起始页全被算成同一页，正文被整段吞掉。
    """
    stream = []  # (page_idx, line_idx)
    for p in pages:
        if p["idx"] in toc_ids:
            continue
        for j, L in enumerate(cleaned[p["idx"]]):
            stream.append((p["idx"], j))
    pos_of = {pl: k for k, pl in enumerate(stream)}

    matched = []
    cursor = 0
    for ei, e in enumerate(entries):
        tgt = norm(e["title"])
        if len(tgt) < 2:
            continue
        best = None
        best_score = 0.0
        # ① 页码锚定：条目自带印刷页码时，换算出的那一页就是它的起始页。
        #    这是本书唯一可靠的信号——每个部分扉页都把该部分的章名重列一遍，
        #    纯文本搜索会让三章全撞到扉页上，正文被整段吞掉。
        #    要求同页高相似（≥0.80）才采信，不像就退回常规搜索。
        if offset is not None and e.get("page") is not None:
            aim = e["page"] + offset
            if 0 <= aim < len(pages):
                for li, L in enumerate(cleaned.get(aim, [])):
                    cand = norm(L["t"])
                    if not cand or abs(len(cand) - len(tgt)) > 10:
                        continue
                    if SequenceMatcher(None, cand, tgt).ratio() >= 0.80:
                        k = pos_of.get((aim, li))
                        if k is not None:
                            best, best_score = k, 2.0
                        break
        # ② 常规搜索：从上次命中往后 900 行（页码已经定住就不再搜）
        rng = () if best is not None else range(cursor, min(cursor + 900, len(stream)))
        for k in rng:
            pi, li = stream[k]
            L = cleaned[pi][li]
            cand = norm(L["t"])
            if not cand:
                continue
            # 标题在正文里可能折成两行（「第三节都司的机构设置与都僧统、」+
            # 「都教授的职权及其运转机制」），单行比值只有 0.70，会被门槛挡掉。
            # 所以先判长度时就要把「本行 + 下一行」的拼接长度算进去，
            # 再拿拼接后的串做相似度比较。
            cand2 = cand
            if k + 1 < len(stream):
                pj, lj = stream[k + 1]
                if pj == pi:
                    cand2 = cand + norm(cleaned[pj][lj]["t"])
            if (len(cand) > len(tgt) + 12 or len(cand) < len(tgt) - 10) and len(cand2) > len(cand):
                # 单行被长度门槛挡掉时，用拼接行再试一次
                if len(cand2) > len(tgt) + 12 or len(cand2) < len(tgt) - 10:
                    continue
                r = SequenceMatcher(None, cand2, tgt).ratio()
                if r >= 0.62:
                    cand = cand2
            elif len(cand) > len(tgt) + 12 or len(cand) < len(tgt) - 10:
                continue
            else:
                r = SequenceMatcher(None, cand, tgt).ratio()
                if r < 0.62 and len(cand2) > len(cand):
                    r2 = SequenceMatcher(None, cand2, tgt).ratio()
                    if r2 > r:
                        r, cand = r2, cand2
            if r < 0.62:
                continue
            hs = heading_score(L, bw, bh)
            # 精确一致（去掉标点空白后完全相同）优先，且不受"比当前最佳高 0.06"
            # 的抑制——否则第一条合理命中一旦占位，后面分数更低的真命中就再也选不上。
            if cand == tgt:
                best_score = max(best_score, r + 0.55 * hs + 0.45 * hs + 0.5)
                best = k
                break
            score = r + 0.55 * hs
            if e["level"] == 1:
                score += 0.45 * hs
            if score > best_score + 0.06:
                best_score = score
                best = k
        if best is None or best_score < 0.72:
            continue
        pi, li = stream[best]
        matched.append({
            "ei": ei,
            "title": e["title"],
            "level": e["level"],
            "printed_page": e["page"],
            "page": pi,
            "line": li,
            "score": round(best_score, 3),
            "body_text": cleaned[pi][li]["t"],
            "pos": best,
        })
        cursor = best + 1

    # 第二遍：未命中的条目在相邻已命中项之间的小窗口内补搜（允许倒退）
    done = {m["ei"] for m in matched}
    for ei, e in enumerate(entries):
        if ei in done:
            continue
        tgt = norm(e["title"])
        if len(tgt) < 2:
            continue
        lo = max((m["pos"] for m in matched if m["ei"] < ei), default=0)
        hi = min((m["pos"] for m in matched if m["ei"] > ei), default=len(stream) - 1)
        lo = max(0, lo - 60)
        hi = min(len(stream) - 1, hi + 60)
        best, best_score = None, 0.0
        for k in range(lo, hi + 1):
            pi, li = stream[k]
            L = cleaned[pi][li]
            cand = norm(L["t"])
            if not cand or len(cand) > len(tgt) + 12 or len(cand) < len(tgt) - 10:
                continue
            r = SequenceMatcher(None, cand, tgt).ratio()
            if r < 0.72:
                continue
            sc = r + 0.55 * heading_score(L, bw, bh)
            if sc > best_score + 0.06:
                best, best_score = k, sc
        if best is not None:
            pi, li = stream[best]
            matched.append({
                "ei": ei, "title": e["title"], "level": e["level"],
                "printed_page": e["page"], "page": pi, "line": li,
                "score": round(best_score, 3),
                "body_text": cleaned[pi][li]["t"], "pos": best,
            })
    matched.sort(key=lambda m: (m["pos"], -m["score"]))
    seen, uniq = set(), []
    for m in matched:
        if m["pos"] in seen:
            continue
        seen.add(m["pos"])
        uniq.append(m)
    return stream, uniq


def aligned_overrides(entries, overrides):
    """目录增删后，序号对不上时按原题名找回条目。"""
    items = overrides.get("items", []) if isinstance(overrides, dict) else overrides
    for item in items or []:
        ei, orig = item["ei"], item.get("orig_title")
        if 0 <= ei < len(entries) and (not orig or entries[ei]["title"] == orig):
            yield ei, item
        elif orig:
            hits = [i for i, e in enumerate(entries) if e["title"] == orig]
            if len(hits) == 1:
                yield hits[0], item


# 兼容旧调用名：三个重复实现统一收口到上面的共用 helper。
_file_page_of = file_page_of


def unmatched_entries(pages, cleaned, entries, matched, toc_ids, bw, bh, offset=None, overrides=None):
    """未落到正文的目录项及可供人工绑定的前三个位置。"""
    done = {m["ei"] for m in matched}
    if len(done) == len(entries):
        return []
    kept = {i for i, o in aligned_overrides(entries, overrides) if o["action"] == "keep_unmatched"}
    lines = []
    for p in pages:
        pi = p["idx"]
        if pi in toc_ids:
            continue
        texts = [norm(L["t"]) for L in cleaned.get(pi, [])]
        for li, text in enumerate(texts):
            if text:
                lines.append((pi, li, text, text + texts[li + 1] if li + 1 < len(texts) else ""))

    out = []
    for ei, e in enumerate(entries):
        if ei in done:
            continue
        tgt = norm(e["title"])
        core = norm(split_marker(e["title"])[1]) or tgt
        chars = set(tgt)
        printed = e.get("page")
        aim = printed + offset if printed is not None and offset is not None else None
        candidates = []
        matcher = SequenceMatcher(None, "", tgt)
        for pi, li, text, joined in lines:
            if chars.isdisjoint(text):
                continue  # 只有次行像标题时，不把上一行当作绑定位置
            ratio = 0.0
            for cand in (text, joined):
                if not cand:
                    continue
                matcher.set_seq1(cand)
                # 长正文与短标题的相似度上界不足时，只保留含题名核心的行。
                contains = len(core) >= 2 and core in cand
                if not contains and (matcher.real_quick_ratio() < 0.45 or matcher.quick_ratio() < 0.45):
                    continue
                r = matcher.ratio()
                if r >= 0.45 or contains:
                    ratio = max(ratio, r)
            if not ratio:
                continue
            L = cleaned[pi][li]
            titled = L.get("region") in _TITLE_REGIONS
            near = aim is not None and abs(pi - aim) <= 5
            sc = ratio + 0.2 * titled + 0.25 * heading_score(L, bw, bh) + 0.15 * near
            why = ("同名标题" if ratio == 1 else "标题区高度相似" if titled else
                   "印刷页码附近相似" if near else "正文标题相似")
            candidates.append({"page": file_page_of(pages, pi), "line": li, "y0": L.get("y0"),
                               "text": L["t"], "score": round(sc, 3), "why": why})
        candidates.sort(key=lambda c: -c["score"])
        out.append({"ei": ei, "title": e["title"], "level": e.get("level", 1),
                    "printed_page": printed, "status": "keep_unmatched" if ei in kept else "unmatched",
                    "candidates": candidates[:3]})
    return out


def apply_toc_overrides(pages, cleaned, entries, stream, matched, overrides, unapplied=None):
    """保留已命中标题的位置；允许同位置多级标题共存并记录未生效覆写。"""
    by_ei = {m["ei"]: m for m in matched}
    pos_of = {pl: k for k, pl in enumerate(stream)}
    items_raw = overrides.get("items", []) if isinstance(overrides, dict) else (overrides or [])
    for item in items_raw:
        if not isinstance(item, dict) or type(item.get("ei")) is not int:
            if unapplied is not None:
                unapplied.append({"kind": "toc", "reason": "目录覆写条目格式无效", "item": item})
            continue
        raw_ei, orig = item["ei"], item.get("orig_title")
        if 0 <= raw_ei < len(entries) and (not orig or entries[raw_ei]["title"] == orig):
            ei = raw_ei
        elif orig:
            hits = [i for i, ent in enumerate(entries) if ent["title"] == orig]
            if len(hits) != 1:
                if unapplied is not None:
                    unapplied.append({"kind": "toc", "ei": raw_ei, "title": orig,
                                      "reason": "目录条目已变动且无法按原题名唯一对齐"})
                continue
            ei = hits[0]
        else:
            if unapplied is not None:
                unapplied.append({"kind": "toc", "ei": raw_ei, "reason": "目录序号越界"})
            continue

        e = entries[ei]
        if item.get("action") == "keep_unmatched":
            continue
        title = item.get("title") or e["title"]
        level = item.get("level", e.get("level", 1))
        if item.get("action") == "rename":
            e.update(title=title, level=level)
            if ei in by_ei:
                by_ei[ei].update(title=title, level=level, authoritative=True)
            continue
        # 旧实现把非 bind 动作（缺 action 或未知 action）也当成 bind 落盘，
        # 现按显式动作分流：只有 bind 才需要 page；未知动作要留痕而不是静默当 bind。
        if item.get("action") != "bind":
            if unapplied is not None:
                unapplied.append({"kind": "toc", "ei": ei, "title": title,
                                  "action": item.get("action"),
                                  "reason": "目录覆写动作无效，未生效"})
            continue
        page_no = item.get("page")
        if type(page_no) is not int or page_no < 1:
            if unapplied is not None:
                unapplied.append({"kind": "toc", "ei": ei, "title": title,
                                  "page": page_no,
                                  "reason": "目录绑定缺少有效 page（必须为正整数），未生效"})
            continue
        pi, why_page = resolve_page_binding(pages, page_no, page_basis=item.get("page_basis"))
        if pi is None:
            if unapplied is not None:
                unapplied.append({"kind": "toc", "ei": ei, "title": title, "page": page_no,
                                  "reason": why_page})
            continue
        rows = cleaned.get(pi, [])
        y0 = item.get("y0")
        if not rows:
            pos = next((k for k, pl in enumerate(stream) if pl[0] >= pi), None)
        else:
            if y0 is not None:
                li = min(range(len(rows)), key=lambda j: abs(rows[j]["y0"] - y0))
            else:
                tgt = norm(title)
                li = max(range(len(rows)), key=lambda j: SequenceMatcher(None, norm(rows[j]["t"]), tgt).ratio())
            pos = pos_of.get((pi, li))
        if pos is None:
            if unapplied is not None:
                unapplied.append({"kind": "toc", "ei": ei, "title": title, "page": item.get("page"),
                                  "reason": "指定页未落入正文流，目录绑定未生效"})
            continue
        pi, li = stream[pos]
        e.update(title=title, level=level)
        by_ei[ei] = {"ei": ei, "title": title, "level": level, "printed_page": e.get("page"),
                     "page": pi, "line": li, "pos": pos, "body_text": cleaned[pi][li]["t"],
                     "authoritative": True, "manual": True, "score": 1.0}
    return sorted(by_ei.values(), key=lambda m: (m["pos"], m["ei"]))


# 旧导出名保留：layout/__init__.py 与既有调用方仍按 _page_file_no 引用。
_page_file_no = file_page_no


def outline_entries(pages, pdf):
    """PDF 书签 → 目录条目（页下标已经换算到 pages 里）。返回 (条目, 说明)。

    书签是**数字文本**，比 OCR 目录页可靠得多：标题一个字都不错，页码精确，
    层级就是嵌套深度。本地 111 个 PDF 实测 59 个带可用书签。

    换算不过来的条目（书签指向的页被去重/剥封底删掉了）直接丢掉，并计入
    说明——**不按比例类推**：猜出来的页码会把章节起点挪错几页，而那几页
    的正文会被静默并进上一章。
    """
    try:
        import outline
    except ImportError:
        return [], "outline 模块不可用"
    raw, why = outline.read_outline(pdf)
    if not raw:
        return [], why
    by_no = {}
    for p in pages:
        n = _page_file_no(p)
        if n is not None:
            by_no.setdefault(n, p["idx"])
    out, lost = [], 0
    for e in raw:
        idx = by_no.get(e["pdf_page"] + 1)
        if idx is None:
            lost += 1
            continue
        out.append({"title": e["title"], "page_idx": idx,
                    "pdf_page": e["pdf_page"], "level": e["level"],
                    "x0": 0.0, "toc_page": None})
    if lost:
        why += "；%d 条书签指向的页已不在正文里（去重/剥封底），跳过" % lost
    return out, why


def anchor_outline(pages, cleaned, entries, toc_ids, bw, bh):
    """把书签条目落到正文的**具体行**上，返回 matched 列表。

    书签只给"这一章从第几页开始"，不给行。要落到行上——因为 assemble 是按
    (页, 行) 切章的，落在页首会把该页页首那行正文吞掉。

    **一页之内按顺序匹配**，不是全页找最像的：同一页上「第1部分」是页首、
    「结构：异化与他者」是次行，两行都像标题；全页取最相似会把两条书签都
    吸到同一行，后一章的起点就丢了。

    匹配不上的（索引页把「索引」当成两次出现的词、封底简介占了整页）
    退回"页首第一行"：书签的页码本身是权威的，行只影响这一页丢不丢第一行。
    """
    stream = []
    for p in pages:
        if p["idx"] in toc_ids:
            continue
        for j, L in enumerate(cleaned[p["idx"]]):
            stream.append((p["idx"], j))
    pos_of = {pl: k for k, pl in enumerate(stream)}

    matched = []
    for ei, e in enumerate(entries):
        pi = e["page_idx"]
        rows = cleaned.get(pi) or []
        tgt = norm(e["title"])
        best_pos, best = None, 0.0
        if tgt:
            for li, L in enumerate(rows):
                k = pos_of.get((pi, li))
                if k is None:
                    continue
                cand = norm(L["t"])
                cands = [cand]
                if li + 1 < len(rows):
                    cands.append(cand + norm(rows[li + 1]["t"]))
                for c in cands:
                    if not c:
                        continue
                    r = SequenceMatcher(None, c, tgt).ratio()
                    if r > best:
                        best, best_pos = r, k
                        best_text = L["t"]
                if best_pos is not None and best >= 0.60:
                    break           # 一页之内命中即止（见 docstring）
        if best_pos is None:
            k = pos_of.get((pi, 0))
            if k is None:
                # 这页清洗后一行不剩（整页插图）。挂到紧随其后的第一行上，
                # 否则这一章在成书里根本没有起点。
                k = next((pos_of[pl] for pl in stream if pl[0] >= pi), None)
            if k is None:
                continue
            best_pos, best = k, 0.0
            best_text = ""
        matched.append({
            "ei": ei, "title": e["title"], "level": e["level"],
            "printed_page": None, "page": pi,
            "line": stream[best_pos][1],
            "score": round(best, 3),
            "body_text": best_text,
            "pos": best_pos,
            # 书签标题是出版方原文，assemble 要原样用它（见那里的注释）。
            "authoritative": True,
        })
    matched.sort(key=lambda m: m["pos"])
    return stream, matched
