"""layout.heads — 书眉学习、目录页探测、页面清洗、同行合并与标题编号统一。"""
import re
from collections import defaultdict

from .text import DROP_REGIONS, PAGE_NO, TOC_HEAD, elen, norm


def learn_running_heads(pages, bh):
    """跨页重复的页眉/页脚/水印文本：在 ≥5 页的顶部/底部出现即判为版式元素。

    长度上限放宽到 60：扫描件常带整行水印（如
    「PDF 文件使用 "pdfFactory" 试用版本创建 www.fineprint.com.cn」约 40 字），
    旧上限 30 会把它们漏掉，于是水印漏进正文。

    顶部扫描窗口从 0.11H 放宽到 0.18H：书眉坐得多低因书而异，《规训与惩罚》
    的章节书眉 y1 最高到 13.4% 页高，0.11H 只学到「书名」那一条，11 条章节
    书眉漏掉 9 条——它们在 head_band 那条 0.09 硬上限之下也无处可拦，于是
    「第二章 断头台的场面第一章」这种残片会拼进正文。

    但顶部这 0.18H 里绝大多数行是**正文**（正文首行常落在 8%~18%），所以顶部
    必须配「窄行」守门：书眉实测占 0.23~0.44 页宽，正文整行占 0.67~0.75。
    这个守门不能省——学到的文本在 clean_page 里是**不看位置一律删**的
    （norm(t) in heads 那条），误学一个正文长句就是全书丢句。
    页脚 0.90H 以下不加宽度守门：水印本来就是整行宽的。
    """
    seen = defaultdict(set)
    for p in pages:
        H, W = p["h"], p["w"]
        for L in p["lines"]:
            top = L["y1"] < 0.18 * H
            bot = L["y0"] > 0.90 * H
            if not (top or bot):
                continue
            if top and not bot and L["x1"] - L["x0"] > 0.55 * W:
                continue
            t = L["t"].strip()
            k = norm(t)
            # 纯符号/单字的归一化结果不可靠，跳过
            if 2 <= len(k) <= 60 and len(t) <= 80:
                seen[k].add(p["idx"])
    return {k for k, s in seen.items() if len(s) >= 5}


def detect_toc_pages(pages, bh, scan=30):
    """在原始行上判定印刷目录页（清洗前，避免页码被删）。

    命中「目录/目次」标题的页直接算。否则先挑出"有 ≥6 行以页码结尾"的候选页，
    再要求它满足下面任一条：

      A. 行尾页码**严格递增** —— 目录的页码是章节起始页，必然升序；
      B. 前后还有一页也是候选 —— 目录通常连续好几页。

    为什么两条都要：只靠 A，多页目录里某页 OCR 丢了几个页码就不再严格递增，
    会被漏掉；只靠 B，**只有一页目录的书**永远判不出来（实测《规训与惩罚》
    整本只有 1 页目录，老规则返回空集，目录解析跟着抛异常）。

    误判的代价很高：被误判的页会被 match_entries/assemble 整页跳过，正文会
    静默消失。所以候选门槛（≥6 行行尾页码）不能放松，版权页也有 7 个行尾
    数字，是靠 A 的严格递增把它排除掉的。
    """
    def tails(p):
        """行尾页码，按纵坐标自上而下排好返回。"""
        out = []
        for L in p["lines"]:
            t = L["t"].strip()
            m = re.search(r"[（(\[【]?\s*(\d{1,4})\s*[)）\]】]?\s*$", t)
            if m and elen(t) <= 40:
                out.append((L["y0"], int(m.group(1))))
        out.sort()
        return [v for _, v in out]

    def monotone(p):
        """该页行尾页码是否严格递增。

        单页目录（本书只有一页「目 录」）拿不到"相邻页也是目录"这条证据；只看
        "行尾数字 ≥6" 又会把版权页算进来——版权页也有 7 个行尾数字。区别在于
        目录的页码是**章节起始页**，自上而下严格递增；版权页的是一堆年份/开本/
        版次，顺序是乱的。实测：本书目录页 12 个数严格递增，版权页 7 个数只有
        一半升序。用这条信号把「单页目录」和「版权页」分开。
        """
        v = tails(p)
        return len(v) >= 6 and all(b > a for a, b in zip(v, v[1:]))

    def looks_toc(p):
        texts = [L["t"].strip() for L in p["lines"]]
        if any(TOC_HEAD.match(t.replace(" ", "")) for t in texts):
            return True
        return len(tails(p)) >= 6

    ids = set()
    cand = [p for p in pages[:scan] if looks_toc(p)]
    for i, p in enumerate(cand):
        # 标题命中的，单页即可认定
        texts = [L["t"].strip() for L in p["lines"]]
        if any(TOC_HEAD.match(t.replace(" ", "")) for t in texts):
            ids.add(p["idx"])
            continue
        # 页码严格递增也是够强的单页证据：版权页/正文页凑不出这种序列。
        # 少了这一条，只有一页目录的书（本书）会被"需要相邻目录页"的要求挡掉。
        if monotone(p):
            ids.add(p["idx"])
            continue
        # 靠"行尾页码"判定的，要求前后至少还有一页也像目录（连续 2 页）
        prev_ok = i > 0 and cand[i - 1]["idx"] == p["idx"] - 1
        next_ok = i + 1 < len(cand) and cand[i + 1]["idx"] == p["idx"] + 1
        if prev_ok or next_ok:
            ids.add(p["idx"])
    return ids


def head_band(pages, heads, bh):
    """从实际数据估计「页眉/页脚带状区」的上下边界（占页高比例）。

    书眉的位置因书而异：本书书眉止于 7.76% 页高，而正文首行最低到 9.98%，
    它们的间隙只有 2 个百分点。任何写死的常数（如 10.5%）迟早会切到正文。
    这里改为从数据里学：取所有命中书眉的行的 y 上界，再留一点余量。

    返回 (band_top, band_bot)，都是 0~1 的比例。
    """
    tops, bots = [], []
    for p in pages:
        H = p["h"]
        for L in p["lines"]:
            if norm(L["t"]) not in heads:
                continue
            if L["y1"] < 0.25 * H:
                tops.append(L["y1"] / H)
            elif L["y0"] > 0.75 * H:
                bots.append(L["y0"] / H)
    # 书眉下沿的实测上界，留 1 个百分点的余量（吸收扫描倾斜/OCR 框抖动）。
    # 上限压到 9%：本书正文首行实测最低到 9.98%，再高就会开始吃正文。
    if tops:
        band_top = min(max(tops) + 0.01, 0.09)
    else:
        band_top = 0.085
    if bots:
        band_bot = max(min(bots) - 0.01, 0.94)
    else:
        band_bot = 0.93
    return band_top, band_bot


def clean_page(p, bw, bh, heads, keep_nums=False, band_top=0.085, band_bot=0.93):
    W, H = p["w"], p["h"]
    # 版心左右边界：取整行（宽度 > 60% 页宽）的中位位置，比固定百分比稳
    full = [L for L in p["lines"] if L["x1"] - L["x0"] > 0.60 * W]
    if full:
        bl = sorted(L["x0"] for L in full)[len(full) // 2]
        br = sorted(L["x1"] for L in full)[len(full) // 2]
    else:
        bl, br = 0.12 * W, 0.88 * W
    out = []
    for L in p["lines"]:
        t = L["t"].strip()
        if not t:
            continue
        wpx = L["x1"] - L["x0"]
        hpx = L["y1"] - L["y0"]
        # 版面分析给出的区域标签：脚注/页脚/页码/页眉一律不进正文流。
        # 这是**可选增强**——没有 region 字段的老 JSON 行为完全不变，
        # 所以历史产物和未跑 run_layout.py 的工作目录都照旧。
        #
        # 例外：被标成 header 却**明显在页眉带以下**的行。版面模型会把居中
        # 大字的章标题误判成 header（本书「参考书目」y=20.4% 页高、左右居中，
        # 而真正的书眉都在 10~13%），照标签丢会把这个唯一的标题扔掉，
        # 该章在成书里就凭空消失。位置证据优先于区域标签。
        if L.get("region") in DROP_REGIONS:
            if not (L.get("region") == "header" and not keep_nums
                    and L["y0"] > max(band_top, 0.14) * H):
                continue
        # 边缘竖排字（书脊）：细高且贴边
        if hpx > 2.0 * max(wpx, 1) and (L["x1"] < 0.16 * W or L["x0"] > 0.84 * W):
            continue
        # 边栏单字（书脊竖排书名逐字识别）：按**版心边界**判断，不用固定比例。
        # 固定 0.85W 会在书脊字刚好压线时漏网（本书 2169 vs 2176，差 7px）。
        # 但目录页上"1 位数页码"长得和边栏单字一模一样（本书页码「3」x0=1827
        # 越过 br-0.5bw=1802），keep_nums 时不能删——删掉这一行，那条目录条目
        # 就拿不到页码，正文匹配只能靠猜。
        if (not keep_nums and elen(t) <= 2
                and (L["x1"] < bl - 0.5 * bw or L["x0"] > br - 0.5 * bw)):
            continue
        # 页码：只在版心上下边缘处丢弃（目录页保留）
        if not keep_nums and PAGE_NO.match(t) and (L["y1"] < 0.12 * H or L["y0"] > 0.88 * H):
            continue
        # 页面中部的纯数字短行只可能是页边页码，必须落在版心外才丢；
        # 否则居中引文的年份（「1985」）这类正文会被误删。
        if (not keep_nums and PAGE_NO.match(t) and len(t) <= 6
                and (L["x1"] < bl or L["x0"] > br)):
            continue
        # 跨页重复的版式文本（书眉、水印、出版社名）：命中即删，**不看页内行数**。
        # 旧代码把它放在位置判断之后，且整段受 len(p["lines"]) > 3 保护，于是
        # "整页只剩水印"的空白页（实测 p054）会把水印留下并输出成正文。
        #
        # 但**章首页的标题本身也常常就是那一章的书眉文字**（「附录2 追踪原因」
        # 「索引」），跨页重复学下来就成了书眉文本，于是这一章唯一的标题被删掉，
        # 成书里该章凭空消失。实测《拉康式主体》p266（附录2）、p288（索引）
        # 两章的标题都这样丢了，而它在《规训与惩罚》《中国僧官制度史》上
        # 一次都没出现（那两本的书眉是书名，不是章名）。
        # 判据与上面的 header 例外同源：**位置证据优先于文本证据**——书眉在
        # 页眉带里，章标题不在。区域标签再确认一次是标题区，三条同时成立才留。
        if norm(t) in heads:
            titled = L.get("region") in ("paragraph_title", "doc_title")
            low_enough = L["y0"] > max(band_top, 0.14) * H
            if not (titled and low_enough):
                continue
        # 但"位置带"判断不能在页行数很少时生效：只有标题/副标题的章节扉页
        # （如「黑格尔哲学与中国传统思维」独占页首）位于顶部带内，是正文的一部分。
        small_page = len(p["lines"]) <= 3
        # 页眉页脚：版心上下带状区域内的行（书名/章名/页码）一律视为版式元素。
        # 阈值不能硬编码：本书书眉实测只到 7.76% 页高，而正文首行最低可到 9.98%，
        # 固定 10.5% 会切在正文行中间（曾丢 5 行正文）。这里由 band_top/band_bot
        # 两个自适应参数给入（见 head_band()）。
        if (L["y1"] < band_top * H or L["y0"] > band_bot * H) and not small_page:
            continue
        out.append(dict(L, t=t, w=wpx, h=hpx))

    # 同一视觉行合并
    out.sort(key=lambda L: (L["y0"], L["x0"]))
    merged = []
    for L in out:
        placed = False
        # 回看窗口不能写死成 merged[-4:]：同一行被切成 5+ 个片段、或中间夹了别的行时，
        # 会"饥饿"到把本该合并的片段拆开。这里回看所有中心线够近的块（按 cy 过滤）。
        cy2 = (L["y0"] + L["y1"]) / 2
        for M in reversed(merged):
            cy1 = (M["y0"] + M["y1"]) / 2
            if cy1 < cy2 - bh:      # 已经回看到更早的行，不可能再匹配
                break
            if abs(cy1 - cy2) < 0.45 * bh:
                gap = L["x0"] - M["x1"]
                # 只合并右侧紧邻的片段；相隔很远（目录标题与页码）或左侧片段不合并
                if -0.4 * bw <= gap < 1.6 * bw:
                    sep = "　" if gap > 0.5 * bw else ""
                    M["t"] = M["t"] + sep + L["t"]
                    M["x1"] = max(M["x1"], L["x1"])
                    M["y1"] = max(M["y1"], L["y1"])
                    M["x0"] = min(M["x0"], L["x0"])
                    M["w"] = M["x1"] - M["x0"]
                    M["h"] = M["y1"] - M["y0"]
                    # 置信度取两段的最小值：否则低置信片段被高置信片段掩盖，
                    # qa 的 LOW_SCORE 永远报不出来
                    if "s" in M and "s" in L:
                        M["s"] = min(M["s"], L["s"])
                    placed = True
                    break
        if not placed:
            merged.append(L)
    merged.sort(key=lambda L: (L["y0"], L["x0"]))
    return merged


NUM_MARK = re.compile(r"^(第\s*[零一二三四五六七八九十百千两0-9]+\s*[讲章节篇卷部编]|[零一二三四五六七八九十]+|\d{1,2})")
PUNCT_TAIL = re.compile(r"^[\s、，,．.:：·～~\-\u3000]*")


def split_marker(s):
    """拆出标题的前导编号（第X讲 / 一 / 1）与其后正文。"""
    t = s.strip()
    m = NUM_MARK.match(t)
    if not m:
        return None, PUNCT_TAIL.sub("", t)
    rest = PUNCT_TAIL.sub("", t[m.end():])
    return re.sub(r"\s", "", m.group(1)), rest


def unify_title(toc, body):
    """合并目录条目与正文命中行：取更完整者，编号以目录为准。"""
    nt, nb = norm(toc), norm(body)
    if not nb:
        return toc
    if not nt:
        return body
    if nb == nt:
        return body
    # 一侧是另一侧的子串：取更长的
    if nb in nt and len(nt) > len(nb):
        return toc
    if nt in nb and len(nb) > len(nt):
        return body
    mt, rt = split_marker(toc)
    mb, rb = split_marker(body)
    if mt and mb and mt != mb:
        # 编号不一致：编号取目录（层级语义更可靠），正文取正文
        return (mt + ("、" if not re.match(r"^第", mt) else "　") + rb) if rb else toc
    if mt and not mb:
        return toc if len(nt) > len(nb) - 2 else body
    return body if len(nb) >= len(nt) else toc
