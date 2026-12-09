"""layout.text — 文本常量、视觉字宽、注号识别与基础度量。"""
import re
import statistics

CJK = re.compile(r"[\u4e00-\u9fff]")
PUNCT_END = "。！？；：…”』」）)】》!?.;:"
PAGE_NO = re.compile(r"^[（(\[【]?\s*[-—–]?\s*(\d{1,4})\s*[-—–]?\s*[)）\]】]?$")
TOC_HEAD = re.compile(r"^目\s*录$|^目\s*次$|^contents$", re.I)

# 版面分析（run_layout.py）标出的、不该进正文的区域类型
DROP_REGIONS = {"footnote", "vision_footnote", "footer", "header",
                "page_header", "page_footer", "number", "page_number"}

# 图片/插图区。既不在 DROP_REGIONS 里、也没有任何裁图代码——于是插图整块
# 消失，区域里的 OCR 行（图注、示意图上的标注字）被当普通正文流式输出。
#
# display_formula / chart 也归到这里，理由与插图完全相同、且实测更严重：
# 它们装的是示意图、公式、字母矩阵——**视觉本身就是全部内容**，OCR 只能
# 吐出一串残渣。《拉康式主体》实测 27 个 display_formula、3 个 chart，
# 它们行内的 OCR 结果是「二：L z 情 A」「tt+1 情况B」「~ î ~ ~」「飞丁a」
# 这种东西，混在正文里读者完全看不懂；而把这块像素裁出来，读者看到的就是
# 印在书上的那张图。**裁图不丢信息，留在正文里才丢。**
#
# 为什么不是加进 DROP_REGIONS 直接删：那样图还在页面上，成书里却凭空
# 空了一块，读者不知道该处原本有什么。
FIG_REGIONS = {"image", "figure", "display_formula", "chart"}
# 表格区。同样不在 DROP_REGIONS 里，于是每一行都独立成段：实测《中国僧官
# 制度史》4 个表格页产出 40 个 ≤6 字的碎片段（「共公僧」「池方僧官」「卜座」）。
TBL_REGIONS = {"table"}
# 表明「这一页确实有正文」的区域类型。图版页判定（见 plate_like）要用它：
# 一页若只有 header/footer/number 这类版式区、正文行全是噪声，那它多半是
# 整页插图/表格的照片，版面模型没认出来。
TEXTISH_REGIONS = {"text", "content", "paragraph_title", "doc_title",
                   "reference_content", "abstract", "figure_title", "algorithm"}

# 脚注区域：同样不进正文流，但要单独抽出来渲染成弹窗脚注
NOTE_REGIONS = {"footnote", "vision_footnote"}
# 扫描页底部的试用版水印，常被判成脚注区，必须剔掉
WATERMARK = re.compile(r"pdfFactory|fineprint|试用版本", re.I)
# 正文里的注号：①-⑳（U+2460..U+2473）最常见，㉑（U+3251..）起兼容，
# 另外兼容上标数字。它也会误伤正文里的 ① 列表符号——那种情况下注号数与
# 脚注条数对不上，plan_notes 会自动退化成页尾注释块，不会错配。
#
# 星号注（* / ** / ***）单独处理，见 extract_star_notes()：它的"编号"是
# 星号个数，而正文里 `*` 也可能出现在别的场合，所以不能并进 MARK_RE 一起
# 盲目配对，必须走那套更严的自校验。
MARK_RE = re.compile("[①-⑳㉑-㉟]|[⁰-ₜ]+")
STAR_RE = re.compile(r"\*{1,6}")

L1_PAT = re.compile(
    r"^(?:第\s*[零一二三四五六七八九十百千两0-9]+\s*[讲章节篇卷部编]"
    r"|(?:序|序言|自序|代序|前言|绪论|导论|引言|楔子|后记|跋|结语|结论|尾声"
    r"|附录|附表|索引|参考书目|参考文献|书目|致谢|译后记|出版说明)"
    r"|(?:chapter|part|lecture|book|section|preface|introduction|prologue|epilogue|appendix|index|bibliography)\b)", re.I)
L2_PAT = re.compile(r"^[零一二三四五六七八九十]+\s*[、，,．.:：·～~]")
L3_PAT = re.compile(r"^\d{1,2}\s*[、，,．.:：·～~]")

NOTE_HEAD = re.compile(
    r"^\s*(?:[（(]\s*\d{1,2}\s*[)）]|\d{1,2}\s*[.、．)）]|[ilI]\s*[.、．)）]"
    r"|[\u2460-\u2473\u3251-\u325f]|[\u2070-\u209c]+)\s*")

# 注号被 OCR 吃成「1《晋书》」「(1《晋书》」这种"数字 + 无分隔符"的样子。
# 单独一条规则而不是并进 NOTE_HEAD：并进去会让「1980年」这类正文开头也匹配，
# 所以这里额外要求数字后面紧跟书名号/括号，且后面不是数字。
NOTE_HEAD2 = re.compile(r"^\s*[（(]?\s*(\d{1,2}|[ilI])\s*[.、．，,:：)）]?\s*(?=[《〈（(])")

# 上标数字：U+2070 是 ⁰，其余 1~9 散在拉丁补充区（不是连续码位，不要按偏移算）。
# 用 dict 而不是 "".index(s)：后者的 s 不在表里就抛 ValueError，而 NOTE_HEAD 的
# 正则范围 [\u2070-\u209c] 远远宽于这十个数字——U+2081-2089 是**下标**、
# U+2071 是上标 i、U+207A-207E 是上标运算符，全都落在范围内却都不是数字。
# 实测出处：《拉康式主体》（上海文艺，2024）正文里有 S₁ S₂、∅、∀，OCR 成 ocr_layout
# 之后跑 md 直接崩在 mark_value('₁') → ValueError: substring not found，
# 整条 make_md 阶段失败、一本书一个字都出不来。
# 注号认不出只该"不是注号"，不该让整本书跑不出来。
_SUPERSCRIPT_DIGITS = {
    "\u2070": 0, "\u00b9": 1, "\u00b2": 2, "\u00b3": 3, "\u2074": 4,
    "\u2075": 5, "\u2076": 6, "\u2077": 7, "\u2078": 8, "\u2079": 9,
}


def elen(s):
    """视觉长度：中文 1，其余 0.55。"""
    n = 0.0
    for c in s:
        n += 1.0 if CJK.match(c) else 0.55
    return max(n, 0.6)


def norm(s):
    """归一化用于相似度比较：只留中文数字字母。"""
    return re.sub(r"[^\u4e00-\u9fff0-9a-zA-Z]", "", s)


def char_width(L):
    return L["w"] / elen(L["t"])


def metrics(pages):
    """估计版心字宽 bw 与行高 bh。"""
    bws, bhs = [], []
    for p in pages:
        W = p["w"]
        for L in p["lines"]:
            wpx = L["x1"] - L["x0"]
            hpx = L["y1"] - L["y0"]
            if wpx > 0.45 * W and len(L["t"]) >= 15:
                bws.append(wpx / elen(L["t"]))
                bhs.append(hpx)
    bw = statistics.median(bws) if bws else 20.0
    bh = statistics.median(bhs) if bhs else 30.0
    return bw, bh


def mark_value(s):
    """注号字符串 → 整数；认不出返回 None。

    **不允许抛异常**：这个函数在 plan_notes 里对每一行注文的开头调用一次，
    而"开头像注号、其实不是"是常态（S₁ 这种数学下标、⁺⁻ 运算符、ⁱ 上标 i）。
    认不出就是"这条不是注号"，返回 None 即可，让调用方走普通正文分支。
    """
    s = s.strip()
    if not s:
        return None
    if len(s) == 1:
        o = ord(s)
        if 0x2460 <= o <= 0x2473:
            return o - 0x2460 + 1
        if 0x3251 <= o <= 0x325F:
            return o - 0x3251 + 21
        if o in (0xB9, 0xB2, 0xB3) or 0x2070 <= o <= 0x209C:
            # 上标 1/2/3 不在 U+2070 区，而是复用拉丁补充区的 ¹²³（U+00B9/B2/B3）。
            # 原先的区间判断把它们挡在外面，于是「…movement）。²」这种真上标注号
            # 反而不被认出来——表里写了、判断走不到，是同一处 bug 的另一半。
            return _SUPERSCRIPT_DIGITS.get(s)
    # 数字注号可能带各种包裹/分隔符：「(1」「1)」「1.」「1、」「（12）」。
    # 前面已经处理过单字符（圈号/上标），到这里剩下的都是数字或 i/l 的形态。
    m = re.match(r"^[（(]?\s*(\d{1,2}|[iIl])\s*[.、．，,:：)）]?\s*$", s)
    if m:
        g = m.group(1)
        return 1 if g in "iIl" else int(g)
    return None


def split_note_head(t):
    """拆出注号：返回 (编号, 注号原文, 正文)。认不出返回 (None, "", t)。

    扫描件的注号常被叠字/串行污染，典型是「2、③《高僧传》…」——行首的 `2、`
    是上一行注文的尾巴，真正的注号是后面的 ③。判定顺序因此是：**先看圈号**
    （本书正文用的就是圈号），只有完全没有圈号时才认阿拉伯数字形态。
    反过来（见数字就用）会把 `2、` 当成注号，注文里就多出一个 `③` 前缀。
    """
    if not t:
        return None, "", t
    # ① 行首（可隔着 `2、` 这种垃圾前缀）的圈号优先
    m = re.search("[\u2460-\u2473\u3251-\u325f]", t[:6])
    if m and not re.search("[\u4e00-\u9fff]", t[:m.start()]):
        return mark_value(m.group(0)), m.group(0), t[m.end():]
    # ② 再认数字/字母形态
    for pat in (NOTE_HEAD, NOTE_HEAD2):
        mm = pat.match(t)
        if mm and len(t) > mm.end():
            n = mark_value(mm.group(0))
            if n is not None:
                return n, mm.group(0).strip(), t[mm.end():]
    return None, "", t
