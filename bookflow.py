#!/usr/bin/env python
"""bookflow — 扫描版 PDF → 电纸书 EPUB 的可复用工作流。

阶段各自可单独重跑：

  0. textlayer : PDF → 行级 JSON（直接取 PDF 自带文字层）(textlayer.py)
  1. render : PDF → 300dpi 灰度 PNG           (pdftoppm)
  2. ocr    : PNG  → 行级 JSON（框+文本+置信度）(RapidOCR / PP-OCRv6)
  3. layout : JSON → 版面区域标签（脚注/页眉/页码）(rapid_layout / PP-DocLayoutV3)
  4. md     : JSON → 结构化 Markdown + 目录树 + [^id] 脚注 (layout.py)
  5. epub   : Markdown → EPUB3（弹窗脚注）     (epub3.py，项目自带)
  +. verify : 文字层 × OCR 交叉验证，分歧进 decisions 候选 (disagree.py)
  +. table  : 裁决表 → 人填的 Markdown 表格（并可回读）  (make_table.py)

**文字层**（PDF 自带的 text layer）是 OCR 的一条捷径，但**质量参差不齐**，
所以有三种模式（--text-layer）：

  verify（默认） 抽文字层 → 与 OCR 交叉验证 → 正文用文字层（它没有识别错误）；
                 交叉验证的分歧走 decisions 闭环人工裁决
  only           只抽文字层，完全不跑 OCR（快 40 倍），给确认有完好文字层的书
  off            完全不碰文字层，行为与本功能上线前**逐字节一致**
                 （纯扫描书 / 想复现旧结果时用）

用法示例：
  python bookflow.py all --pdf "D:/books/x.pdf" --work ./run1 \
      --title "书名" --author "作者" --publisher "出版社"

  python bookflow.py md --work ./run1 --title "书名"     # 只重排版
  python bookflow.py epub --work ./run1 --title "书名" --author "作者"
"""
import os
import re
import sys
import io
import json
import shutil
import argparse
import contextlib
import subprocess
import difflib
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jsonio                       # noqa: E402  页级 JSON 统一读写（项目自带）
import paths                         # noqa: E402  工作目录分层布局（见 paths.py）
import manifest                      # noqa: E402  本次运行的事实源（manifest.json）
import stage_manifest                # noqa: E402  把阶段结果记进 manifest（旁路，不挡路）
PY = sys.executable

# 依赖自检。本机常见坑：PATH 上的 python 是 anaconda，而依赖装在另一个 venv 里，
# 于是子进程报一长串 CalledProcessError，完全看不出根因。这里提前自检并给人话提示。
#
# 按**阶段**列表而不是一个大元组：旧版对所有阶段都要求 rapidocr，导致
# 「md」阶段在没装 rapicocr 的解释器上被误拦——而 make_md.py 根本不 import 它。
# 同理 layout 阶段真正缺的是 rapid_layout，旧版没检查，于是用户看到的是
# run_layout.py 内部 ModuleNotFoundError 的 traceback。
BASE_PKGS = ("PIL", "numpy")          # cover / make_review / run_layout / repair 都用得上
STAGE_PKGS = {
    "render": (),
    "textlayer": (),                   # 只要 poppler 的 pdftotext，textlayer.py 自己会检查
    "verify": (),                      # 复用 disagree.py（需 jieba，单独用 check_dict 查）
    "ocr": ("rapidocr",),
    "repair": ("rapidocr",),
    "layout": ("rapid_layout",),
    "md": (),                          # layout/qa/fix 纯标准库 + difflib；
                                       # pypdf 是**可选增强**（有书签就用），单独 check_md_extra 查
    "audit": (),                       # 需要词典，单独检查
    "disagree": (),                    # 同上
    "decisions": (),
    "apply": (),                       # apply_decisions 纯标准库；--then 时按需查 rapid_layout
    "ocr2": (),                        # run_ocr2 自己检查 tesseract / tessdata
    "table": (),                       # make_table.py：纯标准库 + difflib
    "epub": (),                        # epub3.py 纯标准库
    "prune": (),
    "all": ("rapidocr", "rapid_layout"),
}


def _importable(mod):
    try:
        __import__(mod)
        return True
    except ImportError:
        return False


def check_env(stage, no_layout=False):
    """按阶段检查依赖；缺什么就说清楚缺什么、换哪个解释器。"""
    pkgs = list(BASE_PKGS) + list(STAGE_PKGS.get(stage, ()))
    if stage == "all" and no_layout:
        pkgs = [p for p in pkgs if p != "rapid_layout"]
    missing = [m for m in pkgs if not _importable(m)]
    if missing:
        # 用当前解释器的真实路径给提示，不写死某个 venv——换机器就失效了
        sys.exit("缺少依赖 %s（当前解释器：%s）。\n"
                 "请先安装依赖（pip install -r requirements.txt），或用装好依赖的\n"
                 "Python 解释器运行，例如：\n"
                 "  <装好依赖的 python> bookflow.py %s ..."
                 % (", ".join(missing), PY, stage))


def check_dict():
    """audit / disagree 需要 jieba 词典。

    旧版不检查，缺 jieba 时崩在 audit.py 的 load_dict：一行
    "TypeError: expected str, bytes or os.PathLike object, not NoneType"，
    完全看不出根因。
    """
    if os.path.exists(os.path.join(HERE, "dict.txt")):
        return
    try:
        import jieba  # noqa: F401
    except ImportError:
        sys.exit("审计/交叉验证阶段需要中文词表：pip install jieba，\n"
                 "或把 jieba 的 dict.txt 放到项目根目录 %s" % HERE)


def check_pdftoppm():
    if shutil.which("pdftoppm") is None:
        sys.exit("render 阶段需要 poppler 的 pdftoppm，请把它加进 PATH。")


def check_pdftotext():
    """文字层走 poppler 的 pdftotext（与 pdftoppm 同一个包，通常一起装好）。"""
    if shutil.which("pdftotext") is None:
        sys.exit("文字层（--text-layer）需要 poppler 的 pdftotext，请把它加进 PATH。\n"
                 "  只要 OCR 的话用 --text-layer off 即可跳过对它的依赖。")


# ---------------------------------------------------------------------------
# 文字层（PDF 自带 text layer）
#
# 三条实测事实决定了下面的阈值与模式设计（本机 poppler 26.09，300 dpi）：
#
#   1. 有文字层的书，一页正常正文是 **200~1400 个汉字**：桌面 111 个 PDF 里抽 24 个
#      测前 10 页，纸质书的典型值是 205 / 237 / 253 / 275 / 481 / 1072 汉字/页。
#   2. 纯扫描件是 **0 汉字/页**（pdftotext 返回空）。本机实测 7 个扫描书全是 0。
#   3. 介于两者之间的是「残缺文字层」：只有页眉/页码/水印的 10 汉字/页
#      （中国僧官制度史）、或只在少数几页有文字的 35~50 汉字/页。
#
# 所以把「每页 50 个汉字」当**下限**而不是上限：低于它，文字层要么完全没有、
# 要么只剩边角料，拿它当正文会让整本书变成弃品，必须落回 OCR。
# 用汉字数而不是字符数：英文/纯符号页在本项目里不是正文（书都是中文书）。
# ---------------------------------------------------------------------------

# 一页正文至少有这么多汉字才算「这页有可用文字层」。低于此值该页视为空页。
TEXTLAYER_MIN_CJK_PER_PAGE = 50
# 全书平均每页汉字数低于它 → 文字层不可用（纯扫描件实测 0，残缺文字层实测 10）。
TEXTLAYER_MIN_AVG_CJK = 50
# 「有正文的页」至少占这么大比例，否则即便平均值够也判不可用。
# 这一条防的是**平均值骗人**：实测《SOC-V8-CN》平均 86.9 汉字/页（过了均值线），
# 但只有 30% 的页有字——它是扫描件插了几页数字页，拿它当正文会让七成页消失。
#
# 定 0.95（"几乎整本都有文字层"）而不是一个宽松值，有两条理由：
#
#   ① 实测分布是**双峰**的，中间地带几乎为空（桌面 111 个 PDF 抽样，前 10 页/本）：
#      ≥ 95%：《主义主义》100%、《谢林解读》90%→实测 8/9 有字、《2020-ACG》90%；
#      < 50%：《中国国家治理》40%、《SOC-V8》30%、《杨继绳》10%、
#           《中国僧官制度史》0%（只有页眉页码）。
#      也就是说一本书要么"基本整本都是文本 PDF"，要么"基本是扫描件"，
#      界划在 0.5 还是 0.95 对大多数书没有区别。
#
#   ② 更关键的是**不混源**：文字层按 y 聚类分行（3pt 容差），RapidOCR 按检测框出行，
#      两套分行口径不同，行高/左边界/行距的分布都不一样。layout.py 要做**跨页合段**
#      （判断上一页末行和下一页首行是不是同一段），整本书混着两种口径时，
#      页边界正好落在混源处就会误合或漏合。整本同源则完全避开这个风险。
#      这也与项目既有结论一致：跨页判据只敢用标点、不敢引入缩进，就是因为
#      "左右边界逐页独立计算"这类似的口径漂移会把标题并进正文（见 docs/architecture.md）。
#
# 代价是"只有部分页有文字层"的书用不上文字层——它们本来就得跑 OCR，走的是
# 已经逐字节验证过的老路径，不会更差。
TEXTLAYER_MIN_PAGE_RATIO = 0.95

TEXTLAYER_MODES = ("verify", "only", "off")

# 文字层的两个目录：
#   ocr_text_raw : textlayer.py 的原样输出（页数守恒，没文字的页是空 lines）
#   ocr_text     : 按页筛过、只留"这页真有正文"的页 —— 只有它参与 ocr_dir 选源。
# 分成两份是因为两者语义不同：raw 用来诊断"哪几页没有文字层"，ocr_text 用来出书。
# 若让 ocr_text 直接放全量，含空页的书会被选中当正文源，没字的那几页直接消失。
TEXTLAYER_DIR = "ocr_text"
TEXTLAYER_RAW_DIR = "ocr_text_raw"

# 文字层运行的元数据（不是页级 JSON，所以故意不用 .json 后缀，免得被当成一页）。
TEXTLAYER_META = "_textlayer.meta"


def textlayer_meta(work):
    """读 <work>/ocr_text/_textlayer.meta；不存在或坏了返回 {}。"""
    p = os.path.join(paths.ocr_dir(work, TEXTLAYER_DIR), TEXTLAYER_META)
    if not os.path.exists(p):
        return {}
    try:
        return jsonio.read(p) or {}
    except (ValueError, OSError):
        return {}


# 汉字区间：基本区 + 扩展 A。用汉字数而不是字符数——英文/纯符号页在本项目里
# 不是正文（这几本都是中文书），而且中文字符密度才是判断"这页有没有正文"的稳定口径。
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def page_cjk(text):
    """一段文本里的汉字数。"""
    return len(_CJK.findall(text or ""))


def textlayer_stats(d):
    """扫 ocr_text/ 现算每页汉字数，返回 SUMMARY 形状的 dict。

    正常情况下用 textlayer.py 打印的 SUMMARY 行（契约固定），这里只是**兜底**：
    重跑时跳过了抽取（目录已存在）、或 SUMMARY 行没打出来，都不能让判定失明。
    """
    pages = with_text = empty = cjk_total = 0
    for f in _page_jsons(d):
        pages += 1
        try:
            doc = jsonio.read(os.path.join(d, f))
        except (ValueError, OSError):
            empty += 1
            continue
        n = page_cjk("".join((L.get("t") or "") for L in (doc.get("lines") or [])))
        cjk_total += n
        if n >= TEXTLAYER_MIN_CJK_PER_PAGE:
            with_text += 1
        elif n == 0:
            empty += 1
    return {"pages": pages, "with_text": with_text, "empty": empty,
            "cjk_total": cjk_total,
            "cjk_per_page": (cjk_total / pages) if pages else 0.0}


def page_image_index(work):
    """<work>/pages/ 下页图的 页号 -> 文件名 索引。

    必须按页图的实际名字给文字层产物命名：**pdftoppm 不补零**（17 页的书出
    p-01.png..p-17.png，300 页的书出 p-001..p-300），而 run_layout.py 是拿
    JSON 文件名去掉 .json 当页图名去 pages/ 找图的。两边对不上就整页跳过——
    实测 --text-layer only 跑第一本 17 页的书时，layout 17 页全部「跳过（缺页面图）」，
    region 一个都没打上，而且退出码 0（典型的静默出错）。
    """
    idx = {}
    d = os.path.join(work, "pages")
    if not os.path.isdir(d):
        return idx
    for f in sorted(os.listdir(d)):
        if not f.lower().endswith(".png"):
            continue
        m = re.search(r"(\d+)", f)
        if m:
            idx.setdefault(int(m.group(1)), f)
    return idx


def _page_no(name):
    m = re.search(r"(\d+)", name or "")
    return int(m.group(1)) if m else None


def _target_page_name(name, index):
    """按 pages/ 里的实际文件名给这一页命名；没有页图时退回 p-NNN.png。"""
    n = _page_no(name)
    if n is not None and n in index:
        return index[n]
    return _norm_page_name(name)


def _norm_page_name(name):
    """把页级 JSON 文件名归一到 p-NNN.png，用于跨目录对页。

    **这一条是实测踩出来的**：poppler 的 pdftoppm 不会补零（17 页的书出 p-01.png..
    p-17.png，300 页的书出 p-001..p-300），而 textlayer.py 统一按 p-001.png 输出。
    两边文件名对不上，页图就找不着——实测 --text-layer only 跑第一本 17 页的书时，
    layout 阶段 17 页全被"跳过（缺页面图）"，region 一个都没打上，且退出码 0。
    """
    m = re.search(r"p-0*(\d+)\.png", name or "")
    return ("p-%03d.png" % int(m.group(1))) if m else name


def page_has_text(doc):
    """一页的文字层是否有正文：汉字数达到 TEXTLAYER_MIN_CJK_PER_PAGE 才算。"""
    lines = (doc or {}).get("lines") or []
    return page_cjk("".join((L.get("t") or "") for L in lines)) >= TEXTLAYER_MIN_CJK_PER_PAGE


def copy_usable_pages(src, dst, overwrite=False, include_empty=False, index=None):
    """把 src 里"有正文"的页筛选到 dst，返回筛选出的页数。

    只复制有文字的页：没文字的页故意不写，让它在选源时落到下一顺位（ocr_fix/ocr），
    由 OCR 补上那一页的正文。**绝不写空页**——那等于用空白覆盖正文。

    include_empty=True 只给 --text-layer only 用：那条路没有任何 OCR 可补，
    不把空页写出去的话，页数会比原书少（下游按文件名对齐页图，缺页不会错位，
    但"少了一页"本身要能解释得清）。
    """
    os.makedirs(dst, exist_ok=True)
    index = page_image_index(os.path.dirname(os.path.abspath(dst))) if index is None else index
    keep = set()
    n = 0
    for f in _page_jsons(src):
        # 文件名与内层 name 都跟 pages/ 里的页图对齐：下游是拿 JSON 文件名去掉 .json
        # 去 pages/ 找图的，名字对不上那页就被跳过（实测整本 17 页全跳过、退出码 0）。
        name = _target_page_name(f, index)
        keep.add(name)
        out = os.path.join(dst, name + ".json")
        if not overwrite and os.path.exists(out):
            n += 1
            continue
        try:
            doc = jsonio.read(os.path.join(src, f))
        except (ValueError, OSError):
            continue
        if not include_empty and not page_has_text(doc):
            continue
        doc["name"] = name
        jsonio.write(out, doc)
        n += 1
    # 重跑时要清掉上一轮筛出来、这一轮已经不算有文字的页
    for f in _page_jsons(dst):
        if f[:-5] not in keep:
            os.remove(os.path.join(dst, f))
    return n


def complete_textlayer(work, ocr_src):
    """ocr_text 里还缺的页，从 OCR 结果补齐（**页数守恒是硬要求**）。

    缺页的后果不是"少一页图"，而是这本书少一段正文——下游 md 只读一个目录，
    目录里没有的页就等于不存在。文字的页用文字层、没文字的页用 OCR，
    每页 JSON 自带的 producer 字段会如实记录这一页是谁产的，不会含糊。
    返回补齐的页数；没有可补的来源时返回 -1（页数守恒做不到）。
    """
    dst = paths.ocr_dir(work, TEXTLAYER_DIR)
    raw = paths.ocr_dir(work, TEXTLAYER_RAW_DIR)
    if not (os.path.isdir(raw) and os.path.isdir(dst)):
        return -1
    index = page_image_index(work)
    # 按**页号**对齐，不按文件名：pages/ 里可能是 p-01.png，OCR 目录里可能叫 p-001.png.json，
    # 字符串相等在这里不可靠（实测踩过）。
    want = {_page_no(f) for f in _page_jsons(raw)} - {None}
    have = {_page_no(f) for f in _page_jsons(dst)} - {None}
    missing = sorted(want - have)
    if not missing:
        return 0
    for name in ("ocr_fix", "ocr_layout", "ocr_merged", "ocr"):
        src = paths.ocr_dir(work, name)
        if not (os.path.isdir(src) and _page_jsons(src)):
            continue
        by_no = {}
        for f in _page_jsons(src):
            n = _page_no(f)
            if n is not None:
                by_no.setdefault(n, f)
        n = 0
        for no in missing:
            f = by_no.get(no)
            if not f:
                continue
            doc = jsonio.read(os.path.join(src, f))
            dst_name = _target_page_name(f, index)
            doc["name"] = dst_name
            jsonio.write(os.path.join(dst, dst_name + ".json"), doc)
            n += 1
        if n:
            print("  %d 页没有文字层，用 %s 的识别结果补齐（页数守恒）" % (n, name))
            return n
    return -1


def ensure_textlayer_coverage(a):
    """verify 模式下，ocr_text 里缺的页从 OCR 补回来；补不齐就明确报错。

    **页数守恒是硬要求**：下游 md 只读一个目录，目录里没有的页等于这本书少了那段正文。
    文字的页用文字层、没文字的页用 OCR，补齐后每页 JSON 的 producer 会如实记录来源。
    """
    if getattr(a, "text_layer", "verify") != "verify":
        return
    if not os.path.isdir(paths.ocr_dir(a.work, TEXTLAYER_RAW_DIR)):
        return                                  # 这本书压根没跑过文字层
    ok, _ = textlayer_state(a.work)
    if not ok:
        # 文字层整体不可用：ocr_text 保持空，正文源会落到 OCR。
        # 这时**不要**用 OCR 去"补齐" ocr_text —— 那等于把 OCR 结果挂上文字层的名字，
        # 下次看目录的人会以为这本来是 PDF 自带的文字层。
        return
    if os.path.isdir(paths.ocr_dir(a.work, TEXTLAYER_DIR)):
        complete_textlayer(a.work, "ocr_fix")
    got, total = textlayer_coverage(a.work)
    if total and got < total:
        sys.exit("ocr_text 只有 %d/%d 页：缺的页既没有文字层也没有 OCR 结果可补。\n"
                 "  缺页会让成书直接少掉那些页的正文，这里停下而不是静默产出残书。\n"
                 "  先跑 bookflow.py ocr + repair，或加 --text-layer off。"
                 % (got, total))


def textlayer_coverage(work):
    """(已覆盖页数, 原书页数)：ocr_text 与 raw 的页数对比。"""
    raw = paths.ocr_dir(work, TEXTLAYER_RAW_DIR)
    dst = paths.ocr_dir(work, TEXTLAYER_DIR)
    return (len(_page_jsons(dst)) if os.path.isdir(dst) else 0,
            len(_page_jsons(raw)) if os.path.isdir(raw) else 0)


def textlayer_usable(st):
    """判定文字层能不能当正文用。返回 (是否可用, 人话理由)。

    三条判据都要过（理由见上面 TEXTLAYER_* 常量的实测注释）：
      ① 有页；
      ② 平均每页汉字数 ≥ TEXTLAYER_MIN_AVG_CJK（纯扫描件实测 0，只剩页眉页码的实测 10）；
      ③ 有正文的页占比 ≥ TEXTLAYER_MIN_PAGE_RATIO（防「平均值被少数满页拉高」：
         实测《SOC-V8》平均 86.9 汉字/页却只有 30% 的页有字，是扫描件插了数字页）。
    """
    if not st or not st.get("pages"):
        return False, "没有产出任何页（文字层为空或 pdftotext 失败）"
    per = float(st.get("cjk_per_page") or 0.0)
    pages = int(st.get("pages") or 1)
    ratio = float(st.get("with_text") or 0) / pages
    if per < TEXTLAYER_MIN_AVG_CJK:
        return False, ("每页平均只有 %.1f 个汉字（阈值 %d）：文字层要么是纯扫描件（实测 0），"
                       "要么只剩页眉/页码（实测 10 汉字/页）"
                       % (per, TEXTLAYER_MIN_AVG_CJK))
    if ratio < TEXTLAYER_MIN_PAGE_RATIO:
        return False, ("只有 %d/%d 页有正文（阈值 %.0f%%）：其余页是扫描图，"
                       "拿文字层当正文会让那些页整页消失"
                       % (st.get("with_text", 0), pages,
                          TEXTLAYER_MIN_PAGE_RATIO * 100))
    return True, ("%d/%d 页有文字，每页平均 %.1f 个汉字"
                  % (st.get("with_text", 0), pages, per))


def textlayer_state(work):
    """文字层现在能不能用：先看 marker，没有 marker 就现扫一遍目录。"""
    meta = textlayer_meta(work)
    if meta:
        return bool(meta.get("usable")), meta.get("reason") or ""
    for name in (TEXTLAYER_DIR, TEXTLAYER_RAW_DIR):
        d = paths.ocr_dir(work, name)
        if os.path.isdir(d) and _page_jsons(d):
            return textlayer_usable(textlayer_stats(d))
    return False, "还没有跑过 textlayer 阶段"


def active_dirs(a):
    """按 --text-layer 过滤选源候选目录。

    * off   ：完全排除 ocr_text —— 硬回归要求，产物必须与加功能之前逐字节一致；
    * only  ：只有文字层可读（没有 OCR 结果，也不该去读）；
    * verify：默认顺序；但文字层实测不可用时必须排除，否则会选到一堆空行，
              正文直接清空——这是本项目最怕的静默出错。
    """
    mode = getattr(a, "text_layer", "verify")
    if mode == "off":
        return tuple(d for d in OCR_DIRS if d != TEXTLAYER_DIR)
    if mode == "only":
        return (TEXTLAYER_DIR,)
    ok, _ = textlayer_state(a.work)
    if not ok:
        return tuple(d for d in OCR_DIRS if d != TEXTLAYER_DIR)
    return OCR_DIRS


def parse_summary(text):
    """从 textlayer.py 的 stdout 里取最后一行 SUMMARY {...}。没有/坏了解析返回 None。"""
    got = None
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("SUMMARY"):
            continue
        try:
            got = json.loads(line[len("SUMMARY"):].strip())
        except ValueError:
            continue
    return got if isinstance(got, dict) else None


def _script_name(cmd):
    """从命令行里挑出被跑的脚本名（报错时比整条命令好读）。"""
    for part in cmd:
        b = os.path.basename(str(part))
        if b.endswith(".py"):
            return b
    return "子进程"


# Ctrl+C 收尸时的时间上限。两个都不是"性能参数"，是**安全阀**：
# taskkill 在 RPC/WMI 受限的机器上会挂住，没上限等于把自己锁死在中断路径上。
TASKKILL_TIMEOUT = 10.0   # 等 taskkill 自己退出
KILL_WAIT = 3.0           # taskkill 报成功后，等目标进程真正消失


def _reap(proc):
    """兜底：直接 kill 一次，绝不抛。

    清理路径会被重复进入（kill_tree 收尾也会调它），所以 proc 可能已经退出，
    也可能已经被 wait 收过尸——两种都不能炸。
    """
    try:
        if proc.poll() is None:
            proc.kill()
    except (OSError, ValueError):
        pass


def _kill_tree_nt(proc):
    """Windows：taskkill /T /F 杀整棵树，但**不许把自己挂死**。

    这一版补了三个洞，每个都是真实环境里踩得到的：

    1. **taskkill 本身可能挂住**。原版 subprocess.run(...) 没给 timeout，
       taskkill 一旦卡在 WMI/RPC 上（安全软件拦截、远程会话、RPC 被裁剪的沙箱），
       调用方那条「Ctrl+C 收尸」路径就永远回不来——比子进程变孤儿更糟，
       用户既停不掉也退不出。这里给上限，超时连 taskkill 一起杀掉。
    2. **非 0 退出码原版静默吞掉**。check=False 且只有 OSError 进 except，
       等于「权限不足 / 找不到进程 / taskkill 不存在」时**什么都不做**，
       直接子进程照样活着。现在非 0 一律交给 _reap 兜底。
    3. **taskkill 返回 0 也要验一下**。它可能在树还没死透时就报成功，
       所以再给 proc 一个很短的等待窗口，等不到就兜底 kill。

    「先杀树、再兜底杀直接子进程」的顺序不能反：反了的话直接子进程先死，
    树结构断开，taskkill /T 就找不到孙进程了（pdftoppm 派生的正是孙进程）。
    """
    try:
        r = subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=False, timeout=TASKKILL_TIMEOUT)
        rc = r.returncode
    except subprocess.TimeoutExpired:
        rc = -1
    except (OSError, ValueError):
        rc = -1
    if rc != 0:
        _reap(proc)
        return
    try:
        proc.wait(timeout=KILL_WAIT)
    except subprocess.TimeoutExpired:
        _reap(proc)


def kill_tree(proc):
    """杀掉子进程**及其派生的所有进程**。

    为什么需要它（实测，不是理论）：本次开发中我中断了 all --text-pages 40-140，
    bookflow 进程退了，但 pdftoppm 没跟着死 —— 它又跑了 20 分钟、渲染了 425 页，
    一直占着文件句柄，导致 pages/ 删不掉（「另一个进程正在使用此文件」）、重跑报错。
    渲染 900 页的书要十几分钟，用户中途 Ctrl+C 是常态，这个坑一定会被踩到。

    Windows 上 terminate() 只杀直接子进程，pdftoppm 这类 poppler 工具会自己再拉
    子进程/线程，所以这里用 taskkill /T 杀整棵树；POSIX 上 terminate 后兜底 kill。
    """
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        _kill_tree_nt(proc)
    else:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _reap(proc)
        except (OSError, ValueError):
            _reap(proc)
    # 最后一道：不管上面走哪条路，直接子进程都不许活下来。
    # （_reap 里先 poll() 再 kill()，poll 顺带把已退出的进程收尸。）
    _reap(proc)


def sh(cmd, **kw):
    """跑子进程：失败给人话；被中断时**连同子进程一起收尸**。

    这里刻意不用 subprocess.run(check=True)，两个理由：

    1. 失败时不要吐 traceback。实测 all 流程里 audit 因缺页图崩了，用户看到的是
       subprocess.CalledProcessError + 一整段栈，栈帧里还显示 anaconda 的
       subprocess.py —— 那只是 **venv 复用了 base 解释器的标准库**
       （sys.prefix=ocr-venv、sys.base_prefix=anaconda3），不是"跑错解释器"。
       光凭那段谁都判断不出来。这里翻译成「哪个脚本、什么命令、退出码多少」。
    2. Ctrl+C 时子进程不能变孤儿（见 kill_tree 的实测记录）。
    """
    print("  $ " + " ".join(str(c) for c in cmd), flush=True)
    if sys.stdout is sys.stderr and "stdout" not in kw:
        kw["stdout"] = sys.stderr
    try:
        proc = subprocess.Popen(cmd, **kw)
    except OSError as e:
        sys.exit("%s 启动失败：%s\n  命令：%s"
                 % (_script_name(cmd), e, " ".join(str(c) for c in cmd)))
    try:
        rc = proc.wait()
    except KeyboardInterrupt:
        print("\n  收到中断，正在结束子进程…", flush=True)
        kill_tree(proc)
        sys.exit(130)
    if rc != 0:
        sys.exit("%s 失败（退出码 %d）。\n"
                 "  命令：%s\n"
                 "  上方是该脚本自己的输出；若看不懂，先单独跑这条命令看完整报错。"
                 % (_script_name(cmd), rc, " ".join(str(c) for c in cmd)))


def sh_capture(cmd, **kw):
    """跑子进程并收回 stdout（其余阶段都是一条管道透传到终端）。

    只有文字层这一步需要捕获：textlayer.py 的 SUMMARY 行是它契约的一部分，
    不带它就只能靠猜判可用性。stderr 仍然透传，失败时用户能看到真实原因。
    返回 (退出码, 完整 stdout)。
    """
    print("  $ " + " ".join(str(c) for c in cmd), flush=True)
    # errors="replace" 是刻意的加固：textlayer.py 的 SUMMARY 行现在保证纯 ASCII，
    # 但万一将来某行漏了这个保证，也只是变成 U+FFFD，不会抛 UnicodeDecodeError
    # 把整个阶段炸掉（Windows 上子进程默认 GBK，实测过这个崩溃）。
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace", **kw)
    except OSError as e:
        sys.exit("%s 启动失败：%s\n  命令：%s"
                 % (_script_name(cmd), e, " ".join(str(c) for c in cmd)))
    try:
        out, _ = proc.communicate()
    except KeyboardInterrupt:
        print("\n  收到中断，正在结束子进程…", flush=True)
        kill_tree(proc)
        sys.exit(130)
    out = out or ""
    for line in out.splitlines():
        print("  " + line, flush=True)
    return proc.returncode, out


def pdf_page_count(path):
    """PDF 的真实页数；读不到返回 None（**绝不 sys.exit**，pypdf 只是可选依赖）。

    依次试两条路：
      1. poppler 的 `pdfinfo`——与 pdftoppm 同源，能渲染就一定有它，解析 `Pages:` 行；
      2. pypdf（纯 Python，md 那一步抽书签也用它），没装就是 ImportError。
    两条都不行时返回 None：页数只用来**发现缺页**，拿不到页数不能因此让渲染阶段失败，
    调用方必须退回"非空即完成"的旧判断（见 _render_skippable）。
    """
    if not path or not os.path.isfile(path):
        return None
    exe = shutil.which("pdfinfo")
    if exe:
        try:
            r = subprocess.run([exe, path], capture_output=True, timeout=120,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            r = None
        if r is not None:
            m = re.search(rb"^Pages:\s+(\d+)", r.stdout or b"", re.M)
            if m:
                return int(m.group(1))
    try:
        from pypdf import PdfReader
        n = len(PdfReader(path).pages)
        return n or None
    except Exception:      # 没装 / 文件损坏 / 加密：都只是"读不到页数"
        return None


def _rendered_pages(pages):
    """pages/ 里已经渲染出来的页号集合（只认 PNG，按文件名里的数字取页号）。"""
    try:
        names = os.listdir(pages)
    except OSError:
        return set()
    return {_page_no(f) for f in names if f.lower().endswith(".png")} - {None}


def _render_skippable(a, pages):
    """pages/ 里的产物是不是**完整**的，完整才允许跳过。

    旧判断是 `os.listdir(pages)` 非空就跳过，这在**中断续跑**时是错的：pdftoppm
    渲到第 12 页被打断，目录里 12 个 PNG 非空，续跑直接跳过，后 288 页从未生成；
    下游 OCR / md 都按现存 PNG 枚举，于是整本书静默少掉 288 页正文
    （--text-layer off 时连文字层覆盖率检查都没有兜底）。

    这里改用 PDF 真实页数 + 实际页号集合判断；页数读不到时退回旧行为，并且
    **明确打一句**，免得用户以为这次真的核对过完整性。
    """
    if not os.listdir(pages):
        return False                       # 空目录：旧行为也是照常渲染
    n_pdf = pdf_page_count(getattr(a, "pdf", "") or "")
    if n_pdf is None:
        print("  无法读取 PDF 页数，按非空判断")
        return True
    # 打样模式（--limit-pages）只渲前 N 页，期望页集合必须跟着收窄，
    # 否则每次续跑都会认为"缺了后 280 页"、把打样重渲一遍（白白浪费几分钟）。
    limit = int(getattr(a, "limit_pages", 0) or 0)
    want = set(range(1, (min(int(n_pdf), limit) if limit > 0 else int(n_pdf)) + 1))
    missing = sorted(want - _rendered_pages(pages))
    if not missing:
        return True                        # 1..n_pdf 都在，渲染完整
    more = " 等 %d 页" % len(missing) if len(missing) > 10 else ""
    print("  pages 不完整：缺 %d/%d 页（%s%s），照常渲染补齐"
          % (len(missing), len(want),
             "、".join("%d" % n for n in missing[:10]), more))
    return False


def _clear_page_images(pages):
    """删掉 pages/ 里的旧页图（只删 PNG，不碰别的文件）。返回删掉的个数。"""
    n = 0
    try:
        names = os.listdir(pages)
    except OSError:
        return 0
    for f in names:
        if f.lower().endswith(".png"):
            try:
                os.remove(os.path.join(pages, f))
                n += 1
            except OSError:
                pass
    if n:
        print("  清掉 %d 张旧页图后重渲（页数可能变了）" % n)
    return n


def stage_render(a):
    pages = paths.pages_dir(a.work)
    os.makedirs(pages, exist_ok=True)
    if not a.force and _render_skippable(a, pages):
        print("  pages 已存在，跳过（--force 可重做）")
        return
    # 渲染前先把本目录的页图清空：pdftoppm 按页号写 p-001.png…，新书比旧书短时
    # 旧书多出来的尾页 PNG 会一直留着，下游按现存 PNG 枚举，成书就多出若干页
    # 别人的正文（换书守卫已经删过 pages/，这里兜住「绕过守卫直接跑 render」的路径）。
    _clear_page_images(pages)
    cmd = ["pdftoppm", "-r", str(a.dpi), "-gray", "-png", a.pdf, os.path.join(pages, "p")]
    limit = int(getattr(a, "limit_pages", 0) or 0)
    if limit > 0:
        # 打样模式：只渲染前 N 页。**这是一本残书**，日志里必须说清楚，
        # 否则"只有 20 页的书"会被当成程序坏了（--text-pages 的老坑同源）。
        cmd += ["-f", "1", "-l", str(limit)]
        print("  ！打样模式：只渲染前 %d 页，产出的是残书，不要拿去交付。" % limit)
    sh(cmd)
    print("  页数 %d" % len(os.listdir(pages)))


def stage_textlayer(a):
    """抽取 PDF 自带文字层 -> <work>/ocr_text/（不跑 OCR）。

    与 textlayer.py 的全部接口只有两个：**退出码**和 **stdout 末尾的 SUMMARY 行**。
    刻意不 import 它——它是并行开发的模块，CLI 契约才是稳定边界。

    PDF 换了必须重抽：页级 JSON 与页图一一对应，拿上一本书的文字层去配这一本的
    页图，下游会一本正经地排出别人的书（本项目最怕的静默出错）。
    """
    check_pdftotext()
    if not getattr(a, "pdf", ""):
        sys.exit("textlayer 阶段需要 --pdf")
    pdf = os.path.realpath(a.pdf)
    if not os.path.isfile(pdf):
        sys.exit("找不到 PDF：%s" % a.pdf)
    # textlayer.py 原样写到 ocr_text_raw/，我们再按页筛一份到 ocr_text/。
    # **不能让它直接写 ocr_text**：一旦目录里有残缺的页，「部分页有文字」的书就会被
    # ocr_dir 当成正文源，没文字的那半本书直接消失（实测《一页纸学习法》10 页里 4 页
    # 是纯图片，直接用会丢 40% 正文）。raw 目录留着是为了能按页诊断"哪几页没文字"。
    raw = paths.ocr_dir(a.work, TEXTLAYER_RAW_DIR)
    dst = paths.ocr_dir(a.work, TEXTLAYER_DIR)
    meta = textlayer_meta(a.work)
    same_pdf = bool(meta.get("pdf")) and os.path.realpath(meta["pdf"]) == pdf
    # 路径相同**不等于**内容相同：WebUI 上传会原地覆盖 input/<id>/source.pdf，
    # 同名不同版的 PDF 换进来时 realpath 一模一样，旧文字层就会被当成新的。
    # meta 里记了 sha256 就按内容比；老 meta 没有这个字段时退回路径比较（不因此报错，
    # 换书守卫已经在 main() 里按 manifest 的指纹拦过一道）。
    old_sha = str(meta.get("sha256") or "")
    new_sha = _pdf_sha(pdf)
    if same_pdf and old_sha and new_sha and old_sha != new_sha:
        print("  检测到 PDF 内容已变（%s -> %s），旧文字层作废"
              % (old_sha[:12], new_sha[:12]))
        same_pdf = False
    have = os.path.isdir(raw) and bool(_page_jsons(raw))

    if have and same_pdf and not a.force:
        st = meta.get("summary") or textlayer_stats(raw)
        print("  文字层已存在（%d 页），跳过（--force 可重做）" % (st.get("pages") or 0))
    else:
        if have and not same_pdf:
            # 换书：残留页会把页数搞错（旧书比新书长就多出若干页），直接清空重抽。
            print("  检测到 PDF 已更换（%s），清空旧文字层重抽" % meta.get("pdf"))
            shutil.rmtree(raw, ignore_errors=True)
        os.makedirs(raw, exist_ok=True)
        cmd = [PY, os.path.join(HERE, "textlayer.py"), "--pdf", a.pdf,
               "--out", raw, "--dpi", str(a.dpi)]
        pgs = getattr(a, "pages", "") or ""
        if pgs:
            cmd += ["--pages", pgs]
        rc, out = sh_capture(cmd)
        st = parse_summary(out)
        if st is None:
            # 契约没兑现（没打 SUMMARY）不能让判定失明：就地扫一遍产物自己算。
            # 扫的是 raw（textlayer.py 真正的输出目录），不是还没生成的 ocr_text。
            print("  警告：textlayer.py 没有打印 SUMMARY 行，改为直接扫描产物统计")
            st = textlayer_stats(raw)

        # 退出码是契约的一部分，必须分情况处理（与 textlayer-dev 敲定的语义）：
        #   0 = 成功
        #   2 = 整本一个可读字符都没有（纯扫描件；raw 目录页数守恒、全是空行）
        #   3 = pdftotext 本身失败（加密/坏文件/PATH 缺失，**一个文件都没写**）
        #   4 = 参数错（页码倒序、首页超界，同样的**一个文件都没写**）
        # 2 与 3/4 的区别很关键：2 的 raw 目录页数守恒、可以当"全是空行"继续判
        # （下面靠 PAGE_RATIO 判掉，不会拿去当正文）；3/4 的目录是空的，
        # 拿它当源等于正文清空。
        #
        # 文案区分靠 SUMMARY 里的 error_code（ASCII 稳定），不去匹配中文——中文文案
        # 随时可能被改写，匹配文案等于把两边的字符串绑死在一起。
        if rc not in (0, 2):
            code = (st or {}).get("error_code") or ""
            hint = {
                "NO_PDFTOTEXT": "PATH 上找不到 pdftotext（装 poppler 并加进 PATH）",
                "PDF_MISSING": "PDF 文件不存在（检查 --pdf 路径）",
                "BAD_ARGS": "参数不合法（检查 --text-pages 的页码范围/顺序）",
                "PDFTOTEXT_FAILED": "pdftotext 读不了这本 PDF（加密或文件损坏）",
                "TIMEOUT": "pdftotext 超时",
                "EMPTY_OUTPUT": "pdftotext 没有任何输出",
                "SPAWN_FAILED": "pdftotext 进程起不来",
            }.get(code)
            msg = ("文字层抽取失败（退出码 %d%s）%s"
                   % (rc, ("：" + code) if code else "",
                      ("；原因：" + hint) if hint else ""))
            explicit = getattr(a, "_explicit_textlayer", False)
            if a.text_layer in ("verify", "off") and not explicit:
                # 默认模式下文字层只是**加速通道**，不是必需品：抽不出来就老老实实跑 OCR，
                # 不能让一个可选增强把整本书的产出挡死（加密 PDF 是常态，不是异常）。
                print("  " + "!" * 68)
                print("  " + msg)
                print("  已自动退化：本轮直接跑 OCR（等价于 --text-layer off）。")
                print("  " + "!" * 68)
                return False, {"pages": 0}, msg
            # only / 用户显式点名 textlayer 阶段：没有任何退路，必须明确失败。
            sys.exit(msg + "\n  若这本是纯扫描件、只想跑 OCR，加 --text-layer off 跳过文字层。")
        if rc == 2 and not _page_jsons(raw):
            # 退出码 2 声称"raw 页数守恒"，但目录其实是空的（契约没兑现）：
            # 当成 0 页处理，让下面的可用性判定直接判死的，而不是拿着怪数据往下走。
            print("  警告：textlayer.py 返回 2（整本无字），但 %s 里没有页文件" % raw)
            st = dict(st or {})
            st.update({"pages": 0, "with_text": 0, "empty": 0, "cjk_per_page": 0.0})

    # 只有 PASS 级结论才允许进入 OCR_DIRS 竞争。
    # 「部分页有文字」本身是合法的（实测《一页纸学习法》10 页里 6 页有字），
    # 但它绝不能当正文：正文用部分页文字 = 另外一半的页直接消失；而且文字层按 y 聚类
    # 分行、OCR 按检测框出行，两套口径混在一本书里，layout 的跨页合段会在混源页边界误判。
    # 所以只有"几乎整本都有文字"（TEXTLAYER_MIN_PAGE_RATIO）的书才让 ocr_text 参与选源。
    ok, why = textlayer_usable(st)
    if ok and (st.get("empty") or 0) > 0:
        why += "；另有 %d 页没有文字" % (st.get("empty") or 0)

    # 按页筛：只拷贝"这页真的有正文"的页。剩下没文字的页**故意不写**，
    # 页码就会落到下一顺位（ocr_fix/ocr），那一页仍由 OCR 出正文。
    # 文件名按 pages/ 里的实际名字来（pdftoppm 不补零，见 page_image_index）。
    # force 时连文件内容也重写：raw 重抽过，旧的内层 name 可能还是旧名字。
    n_keep = copy_usable_pages(raw, dst, overwrite=a.force,
                               include_empty=(a.text_layer == "only"),
                               index=page_image_index(a.work))
    if n_keep:
        print("  按页筛出 %d/%d 页（有正文的页优先用文字层，其余页仍走 OCR）"
              % (n_keep, st.get("pages") or len(_page_jsons(raw))))

    jsonio.write(os.path.join(dst, TEXTLAYER_META), {
        "pdf": os.path.realpath(a.pdf),
        "sha256": new_sha,
        "dpi": a.dpi,
        "summary": st,
        "usable": ok,
        "reason": why,
        "kept_pages": n_keep,
        "thresholds": {"min_avg_cjk": TEXTLAYER_MIN_AVG_CJK,
                       "min_page_ratio": TEXTLAYER_MIN_PAGE_RATIO,
                       "min_cjk_per_page": TEXTLAYER_MIN_CJK_PER_PAGE},
    })
    print("  文字层：%d 页 / 有文字 %s 页 / 空页 %s / 汉字 %s / 每页 %.1f"
          % (st.get("pages", 0), st.get("with_text", 0), st.get("empty", 0),
             st.get("cjk_total", 0), float(st.get("cjk_per_page") or 0.0)))
    if ok:
        print("  文字层可用（%s）" % why)
    else:
        print("  " + "!" * 68)
        print("  文字层不可用：%s" % why)
        if a.text_layer == "only":
            print("  当前是 --text-layer only：没有任何 OCR 结果可退回，请改跑默认的")
            print("  --text-layer verify（或 off）让 OCR 当正文来源。")
        else:
            print("  已自动退化：本轮正文仍用 OCR 结果（与 --text-layer off 等价）。")
        print("  " + "!" * 68)
    if a.text_layer == "only" and not ok:
        sys.exit("文字层不可用，only 模式无法继续（见上方告警）")
    return ok, st, why


# 旧 status 里代表"这条已经被人处理过"的两种取值（apply_decisions 回写的）
_HUMAN_STATUSES = ("applied", "missing")
# "原文变了、需要重新核对"的告警里最多列几个 key（再多终端就没法看了）
_MERGE_WARN_MAX = 10


def _merge_keep_status(old_doc, new_doc):
    """合并两份裁决表时**保留旧条目上人工做过的判断**，并让 status 与时态一致。

    合并规则（每条都对应一次实测或一次明确的语义决定）：

    0. **协同元信息（by / at / history / level=L3 / conflict_locked）无条件继承**，
       与下面"保留 or 刷新 verdict"的分支**无关**。它们描述的是"谁判过、改判过几次、
       是否已锁给人工"，机器这一轮给出什么候选都不影响这些事实。上一版把它们塞在
       "旧 verdict != ?" 分支里，于是 `? + L3 + conflict_locked`（review --parse 对
       need_line_confirm 的降级产物）跑一次 verify 就退回 L1、锁被静默解封。
    1. **同 key 时，旧条目的 verdict / replacement / note 优先保留。**
       dec.merge 是「后者覆盖前者」，直接拿它合并会把人工填的 verdict=C +
       replacement 整条换成机器这次的新候选——那份文件是**唯一**保存人工裁决的地方，
       丢了就没有第二份。机器候选只是"备料"，没资格覆盖人做过的判断。
    2. **旧 status 是 applied/missing（说明已经落过盘）时，看原文 A/B 有没有变**：
       * 新旧 A/B 完全相同 -> 保留旧 status，继续幂等（重跑 verify 不该让
         apply 又"重新应用"一遍）；
       * A/B 有变化 -> status 重置成 pending。旧 applied 说的是"这一行已经是 B 了"，
         而 A/B 一变，这个断言就不再成立；把 applied 挂到新内容上等于宣称改过了、
         实际没改（比不记录更糟）。这些 key 收集到"需要重新核对"列表里打给人看。
    3. **旧 verdict 是人工判过的（!= "?")、新候选这次判不出（?）** -> 保留旧的
       verdict/replacement。机器这次判不出不是因为人判错了，不能因此把人工结论降级。
    4. 其余情况（旧的是 ? 且没跑过）-> 用新的候选，它至少不旧。

    只返回 merged 文档（签名不变），告警在函数内部打印：本函数被 stage_verify 和
    stage_decisions --merge 两处调用，任何一处 sys.exit 都会把整个阶段拦腰截断。
    """
    import decisions as dec
    before = {e.get("key"): e for e in (old_doc or {}).get("decisions") or []}
    merged = dec.merge(old_doc, new_doc)
    stale = []            # 原文变了、需要重新核对的 key
    for e in merged["decisions"]:
        old = before.get(e["key"])
        if not old:
            continue                          # 新增候选：没有旧判断可保留
        old_v = old.get("verdict") or "?"
        # 规则 0（先于下面所有规则）：**协同元信息无条件继承**。
        # by/at/history/level=L3/conflict_locked 记的是「谁判过、改判过几次、是否已锁给人工」，
        # 它们跟机器这一轮给出什么候选**无关**：旧条目上有，就必须原样带过来。
        # 实测踩过的坑（本函数上一版的 bug）：旧条目是 `? + L3 + conflict_locked`
        # ——正是 review --parse 对 need_line_confirm 自动降级出来的形态——时，只按
        # verdict 分支保留，会让 L3 整条退回 L1、conflict_locked 直接变成 None：
        # 于是「同一处改判两次就锁死给人工」这道防线，在跑一次 verify 之后自己解封。
        for meta_k in ("by", "at"):
            if old.get(meta_k):
                e[meta_k] = old[meta_k]
        if old.get("history"):
            e["history"] = list(old["history"])
        if old.get("level") == "L3" or old.get("conflict_locked"):
            e["level"] = "L3"
        if old.get("conflict_locked"):
            e["conflict_locked"] = True
        # 规则 1+3：旧条目**判过**（verdict != "?"）就整条保留人的判断——包括
        # 新候选这次退化成 "?" 的情况（机器判不出，不等于人判错了）。
        # 旧 status 是 applied/missing 也算"处理过"，同样不拿机器候选盖掉。
        # 已 conflict_locked 的条目同理按「人工领地」处理：机器重跑只是备料，
        # 没资格改一条已经锁给人工的判断（否则锁还在、结论却被换掉了）。
        # 规则 4：旧的是 "?" 且没跑过（pending），说明上一轮只是备料，用新候选刷新。
        if old_v != "?" or old.get("status") in _HUMAN_STATUSES or old.get("conflict_locked"):
            e["verdict"] = old_v
            e["replacement"] = old.get("replacement")
            e["note"] = old.get("note") or ""
        if e.get("verdict") == "C" and not e.get("replacement"):
            # 旧条目 verdict=C 却没有 replacement 是非法状态（validate 会拒绝整份），
            # 不能把它原样带过来——退回机器候选，至少它是一份自洽的条目。
            e["verdict"], e["replacement"] = "?", None
        # 规则 2：status 跟"原文有没有变"走
        if old.get("status") in _HUMAN_STATUSES:
            if (old.get("A") or "") == (e.get("A") or "") and \
                    (old.get("B") or "") == (e.get("B") or ""):
                e["status"] = old["status"]
            else:
                e["status"] = "pending"
                stale.append(e["key"])
    if stale:
        more = (" 等 %d 条" % (len(stale) - _MERGE_WARN_MAX)
                if len(stale) > _MERGE_WARN_MAX else "")
        print("  注意：%d 条裁决的原文 A/B 已变，status 已重置为 pending、需要重新核对："
              "%s%s" % (len(stale), "、".join(stale[:_MERGE_WARN_MAX]), more))
    return merged


def stage_verify_guarded(a):
    """all 流程里的交叉验证：**失败也不能挡住出书**。

    它是"给人工裁决备料"的可选环节，不是正文通路。缺 jieba 词表、disagree.py 崩、
    目录对不上，全都降级成一行告警——书照出，人想补验证再单独跑
    `bookflow.py verify --work <work>`。
    """
    try:
        stage_verify(a)
    except SystemExit as e:
        msg = e.code if isinstance(e.code, str) else str(e.code)
        print("  " + "!" * 68)
        print("  交叉验证跳过：%s" % msg)
        print("  成书不受影响（正文已用文字层出完）。补齐后可单独重跑：")
        print("    python bookflow.py verify --work %s" % a.work)
        print("  " + "!" * 68)
    except (subprocess.CalledProcessError, OSError) as e:
        print("  " + "!" * 68)
        print("  交叉验证失败（%s），本轮跳过；成书不受影响。" % e)
        print("  " + "!" * 68)


def stage_verify(a):
    """文字层 × OCR 交叉验证。

    **比对逻辑一行都不重写**：直接调 disagree.py 的 --a/--b。它本来就是"两版结果逐行比，
    词表判 A/B/?，差异段过滤标点"的通用实现，喂两版 OCR 和喂"文字层 vs OCR"是同一件事。

      A 侧 = ocr_text（PDF 自带的文字层：没有识别错误，是这一轮的事实基准）
      B 侧 = ocr_fix  （OCR 实际读出来的：错在识别过程本身）

    ## 为什么 A 侧必须是文字层（这条别改，改了 verdict 语义就反了）

    disagree.py 的判定是「词表倾向哪一侧更像真词」，输出 verdict：
        A = 倾向 A 侧对    B = 倾向 B 侧对    ? = 词表判不出，要人看图

    而 apply_decisions 对 verdict 的解释是：
        A = 保留 A 侧原文（只登记，**不动作**）
        B = 采用 B 侧整行覆盖

    把文字层放在 A 侧，这两套语义就正好咬合：
        verdict=A → 保留文字层（本来就是对的，无需动作）
        verdict=B → 采用 OCR 那版（文字层在这里丢了字/串行了，OCR 更好）
    反过来说，如果 A 侧放 OCR、B 侧放文字层，那 verdict=A 就变成"保留 OCR"——
    等于把文字层这个更准的来源判成"该被 OCR 覆盖"，语义彻底反了。

    **所以这里的 A 不是"OCR"，是文字层。** 下游任何按 verdict 处理的地方，
    都要按这个口径理解（decisions.json 的 note 里也已经写明「A 对/B 对」是相对哪两侧）。

    候选落进 out/verify.json，再由本阶段（或 decisions --from disagree）转成
    out/decisions.json（同一份 schema、同一套 page@y0 主键），之后就是既有的
    apply_decisions 闭环——人裁决、回填 ocr_merged、md 优先读它（ocr_merged 在
    OCR_DIRS 里排在 ocr_text 之前，见那里）。

    ## 为什么产物叫 verify.json 而不是 disagree.json

    本阶段和 stage_disagree 调的是同一个 disagree.py，上一版两处都往
    report/disagree.json 写。于是「这个文件在」被 runs._infer_stages 当成
    「verify 跑过」——实测 runs/hegel 的 verify 就这么显示成 ok：它根本没有
    ocr_text，跑的是双引擎 disagree。文件名是唯一能在事后区分这两件事的线索，
    所以产物名要跟着阶段走，不跟着被复用的那个脚本走。
    """
    check_dict()
    text_dir = paths.ocr_dir(a.work, TEXTLAYER_DIR)
    if not (os.path.isdir(text_dir) and _page_jsons(text_dir)):
        sys.exit("verify 需要先跑 textlayer 阶段：找不到文字层结果 %s" % text_dir)
    ocr_side = paths.ocr_dir(a.work, "ocr_fix")
    if not (os.path.isdir(ocr_side) and _page_jsons(ocr_side)):
        sys.exit("verify 需要 OCR 结果做对照：找不到 %s\n"
                 "  纯文字层不想跑 OCR 的话用 --text-layer only。" % ocr_side)
    out = paths.report_dir(a.work, create=True)
    cand = os.path.join(out, "verify.json")
    sh([PY, os.path.join(HERE, "disagree.py"),
        "--a", text_dir, "--b", ocr_side,
        "--out", cand,
        "--txt", os.path.join(out, "verify.txt")])

    import decisions as dec
    dst = a.out or paths.decisions_path(a.work)
    picked = dec.load_any(cand, kind="disagree",
                          report=os.path.join(out, "report.json"),
                          ocr=text_dir)
    if os.path.exists(dst):
        doc = _merge_keep_status(dec.read(dst), picked)
    else:
        doc = picked
    dec.write(dst, doc)
    n = len(doc["decisions"])
    print("  交叉验证候选 -> %s（共 %d 条：%s）"
          % (dst, n, ", ".join("%s=%d" % kv for kv in sorted(dec.counts(doc).items()))))
    # verdict 是相对 A/B 两侧的，这里把两侧是谁再喊一次——别让下一个人以为 A 还是 OCR。
    print("  口径：A 侧 = %s（文字层，没有识别错误）；B 侧 = %s（OCR 识别结果）。"
          "verdict=A 保留文字层、verdict=B 采用 OCR、? 要人看图"
          % (TEXTLAYER_DIR, os.path.basename(ocr_side)))
    print("  分歧明细 -> report/verify.json；裁决后回填："
          "python apply_decisions.py --work %s --apply" % a.work)


def stage_ocr(a):
    ocr = paths.ocr_dir(a.work, "ocr", create=True)
    env = dict(os.environ)
    cmd = [PY, os.path.join(HERE, "run_ocr.py"),
           "--src", paths.pages_dir(a.work), "--dst", ocr,
           "--procs", str(a.procs), "--device", a.device, "--model", a.model]
    if a.force:
        cmd.append("--force")
    sh(cmd, env=env)


def stage_repair(a):
    """OCR 查漏补缺：整页识别会让异常长的行退化成几个乱字，这里逐行补识别。"""
    src = paths.ocr_dir(a.work, "ocr")
    if not os.path.isdir(src):
        sys.exit("repair 需要先跑 ocr 阶段：找不到 %s" % src)
    dst = paths.ocr_dir(a.work, "ocr_fix")
    cmd = [PY, os.path.join(HERE, "repair.py"),
           "--src", src, "--pages", paths.pages_dir(a.work),
           "--dst", dst, "--device", a.device]
    if a.force:
        cmd.append("--force")
    sh(cmd)


# OCR 结果目录的优先级：越靠前越"加工过"。ocr_merged 是 disagree/apply_decisions
# 回填过的结果，包含第二模型交叉验证的收益；ocr_layout 又在其上加了 region 标签。
# 这个顺序本身是对的，但**必须配合新鲜度告警**（见 ocr_dir）：
# 先跑 layout 再从 ocr_fix 回填 ocr_merged，顺序没变，选中的还是那份旧的 ocr_layout，
# 裁决成果会被静默丢掉——实测踩过。
#
# ocr_text（文字层）插在 ocr_merged 之后、ocr_fix 之前，理由：
#   * 它必须**低于 ocr_merged**：ocr_merged 是人工裁决 / 双模型交叉验证**回填过**的结果，
#     那是最贵的信号（人看过的）。文字层再准也只是"机器读出来的原样"，
#     不能反过来压住人已经判过的结论——否则跑完 decisions --apply，md 还在读原始文字层，
#     人工裁决被静默丢弃（与上面 ocr_layout/ocr_merged 踩过的坑是同一类）。
#   * 它必须**高于 ocr_fix / ocr**：这两份是 OCR 识别结果，错字来自识别过程本身
#     （形近字、生僻字、标点），而文字层没有识别错误这一说。同一条流水线上两者都齐的时候，
#     文字层永远是更好的正文来源——这正是 --text-layer verify 的默认前提。
#   * 它**低于 ocr_layout**：ocr_layout 是"同一份文本 + region 标签"，标签才是下游要的东西
#     （脚注/页眉/页码分流）；文字层没有 region 标签，跑过 layout 的结果结构上更完整。
OCR_DIRS = ("ocr_layout", "ocr_merged", "ocr_text", "ocr_fix", "ocr")


def _dir_freshness(d):
    """目录里最新一个 json 的 mtime；空目录返回 None。"""
    try:
        ts = [os.path.getmtime(os.path.join(d, f))
              for f in os.listdir(d) if f.endswith(".json")]
    except OSError:
        return None
    return max(ts) if ts else None


def _describe_dirs(work, dirs=None):
    """把每个候选目录的状态列出来，失败时让人一眼看出缺哪一环。"""
    rows = []
    for name in (dirs or OCR_DIRS):
        d = os.path.join(work, name)
        if not os.path.isdir(d):
            rows.append("[缺失] %s" % name)
        else:
            n = len([f for f in os.listdir(d) if f.endswith(".json")])
            rows.append("[空]" if not n else "[%d json]" % n)
            rows[-1] = "%s %s" % (rows[-1], name)
    return "  ".join(rows)


def _page_jsons(d):
    """目录下的页级 JSON 文件名（按页序），不含任何非页文件。"""
    return sorted(f for f in os.listdir(d) if f.endswith(".png.json"))


def _same_text(d1, d2, sample=3):
    """两个页级目录的正文文本是否一致（抽样比 name 对应的行文本）。

    用来判断某个目录是不是"另一份目录加了 region 标签的派生物"——
    run_layout.py 只加字段不改文本，所以文本一致即同源。
    """
    if not (os.path.isdir(d1) and os.path.isdir(d2)):
        return False
    f1, f2 = _page_jsons(d1), _page_jsons(d2)
    if not f1 or not f2:
        return False
    by_no1 = {}
    for f in f1:
        n = _page_no(f)
        if n is not None:
            by_no1.setdefault(n, f)
    by_no2 = {}
    for f in f2:
        n = _page_no(f)
        if n is not None:
            by_no2.setdefault(n, f)
    common = sorted(set(by_no1) & set(by_no2))[:sample]
    if not common:
        return False
    for n in common:
        try:
            t1 = [L.get("t") for L in (jsonio.read(os.path.join(d1, by_no1[n])).get("lines") or [])]
            t2 = [L.get("t") for L in (jsonio.read(os.path.join(d2, by_no2[n])).get("lines") or [])]
        except (ValueError, OSError):
            return False
        if t1 != t2:
            return False
    return True


def _dir_coverage(d, want):
    """目录 d 对所需页集合 want 的覆盖率：返回 (比例, 命中的页数)。

    按**页号**比而不是文件名：pages/ 里可能是 p-01.png，OCR 目录里可能是
    p-001.png.json（pdftoppm 不补零，实测踩过），字符串相等在这里不可靠。
    """
    if not want:
        return 1.0, 0
    try:
        have = {_page_no(f) for f in os.listdir(d) if f.endswith(".png.json")} - {None}
    except OSError:
        return 0.0, 0
    n = len(want & have)
    return float(n) / len(want), n


def ocr_dir(a):
    """按优先级挑 OCR 结果目录；显式 --ocr-src 优先。

    除优先级外还做**新鲜度**检查：如果选中的目录比顺位更低的目录还旧，
    说明中间做过回填（disagree/apply_decisions 写 ocr_merged）却没重跑 layout，
    此时必须告警——否则用户以为裁决生效了，实际 md 还在读旧数据。
    """
    if getattr(a, "ocr_src", ""):
        d = os.path.join(paths.work_dir(a.work), a.ocr_src)
        if not os.path.isdir(d):
            sys.exit("--ocr-src 指定的目录不存在: %s" % d)
        print("  OCR 源: %s（--ocr-src 指定）" % d)
        return d
    # 选源前先按 --text-layer 过滤：off 模式下**一个字节都不碰文字层**（硬回归要求，
    # 产物必须与加功能之前逐字节一致）；only 模式没有 OCR 结果，只能读文字层。
    dirs = active_dirs(a)
    picked = None
    for name in dirs:
        d = os.path.join(paths.work_dir(a.work), name)
        if not os.path.isdir(d):
            continue
        jsons = [f for f in os.listdir(d) if f.endswith(".json")]
        if not jsons:
            print("  警告：%s 是空目录，跳过" % d)
            continue
        picked = (name, d)
        break
    if picked is None:
        sys.exit("work 目录下没有可用的 OCR 结果（需要 %s 之一）：%s\n  现状：%s"
                 % ("/".join(dirs), a.work, _describe_dirs(a.work, dirs)))

    name, d = picked

    # ---- 覆盖页检查：非空 != 完整 ----
    # 旧逻辑只问"目录里有没有 JSON"。版面分析遇到某张图会**跳过该页并正常退出**，
    # 于是 ocr_layout/ 可能只有 1 页却仍按优先级压住拥有全书的 ocr_fix/（实测复现）：
    # 下游 md 只读一个目录，缺的页就是整段正文消失，而终端一行提示都没有。
    # 这里按 <work>/pages/ 的页图算"这本书需要哪些页"，再算每个候选的页覆盖率。
    want = {_page_no(f) for f in os.listdir(paths.pages_dir(a.work))
            if f.lower().endswith(".png")} - {None} \
        if os.path.isdir(paths.pages_dir(a.work)) else set()
    if want:
        # TEXTLAYER_DIR 不参与换源判断：它按设计只放"有正文的页"，缺的页由
        # ensure_textlayer_coverage 用 OCR 结果补齐，覆盖率天然不到 1.0。
        # 拿它当"不完整"去降级，等于把 verify 模式的整套设计判成 bug。
        if name == TEXTLAYER_DIR:
            cov, _n = _dir_coverage(d, want)
            if cov < 1.0:
                print("  提示：%s 覆盖 %d/%d 页（文字层只放有正文的页，缺的页由 "
                      "ensure_textlayer_coverage 用 OCR 补齐，按设计不换源）"
                      % (TEXTLAYER_DIR, _n, len(want)))
        else:
            cov, have = _dir_coverage(d, want)
            if cov < 1.0:
                best = None
                for other in dirs[dirs.index(name) + 1:]:
                    od = os.path.join(paths.work_dir(a.work), other)
                    if not os.path.isdir(od):
                        continue
                    oc, oh = _dir_coverage(od, want)
                    if oc > cov:
                        best = (other, od, oc, oh)
                        break
                if best:
                    print("  换源：%s 只覆盖 %d/%d 页，顺位更低的 %s 覆盖 %d/%d 页，"
                          "改用后者" % (name, have, len(want), best[0], best[3], len(want)))
                    name, d, cov, have = best[0], best[1], best[2], best[3]
                if cov < 1.0:
                    # 一个完整的都没有：取**覆盖最高**的那份（不能因为谁都不完整就
                    # 按优先级随便挑，那会丢掉本来能拿到的页），并且醒目说出来。
                    ranked = [(name, d, cov, have)]
                    for other in dirs[dirs.index(name) + 1:]:
                        od = os.path.join(paths.work_dir(a.work), other)
                        if not os.path.isdir(od):
                            continue
                        oc, oh = _dir_coverage(od, want)
                        ranked.append((other, od, oc, oh))
                    ranked.sort(key=lambda x: -x[2])
                    if ranked[0][0] != name and ranked[0][2] > cov:
                        print("  换源：所有候选都不完整，改用覆盖最高的 %s（%d/%d 页）"
                              % (ranked[0][0], ranked[0][3], len(want)))
                        name, d, cov, have = ranked[0][0], ranked[0][1], ranked[0][2], ranked[0][3]
                    print("  " + "!" * 68)
                    print("  没有任何 OCR 结果覆盖整本书：%s 只有 %d/%d 页，"
                          "%d 页正文会从成书里消失" % (name, have, len(want), len(want) - have))
                    print("  现状：%s" % "  ".join("%s=%d/%d" % (n, h, len(want))
                                                  for n, _d, _c, h in ranked))
                    print("  先补跑 ocr / repair / layout，或加 --ocr-src 指定完整的那份。")
                    print("  " + "!" * 68)

    mine = _dir_freshness(d)
    for other in dirs[dirs.index(name) + 1:]:
        od = os.path.join(paths.work_dir(a.work), other)
        if not os.path.isdir(od):
            continue
        theirs = _dir_freshness(od)
        if mine and theirs and theirs > mine:
            import datetime
            fmt = lambda t: datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M")
            print("  警告：%s 比 %s 旧（%s < %s），仍按优先级选中 %s。\n"
                  "        若刚回填过裁决，请先重跑 layout，或用 --ocr-src %s"
                  % (name, other, fmt(mine), fmt(theirs), name, other))
            break
    # 文字层和 OCR 结果同名同格式（都是 p-001.png.json），选错了用户根本看不出来。
    # 实测踩过：拿没回填过的 ocr 当源，成书 232,904 汉字 vs 基准 233,812 —— 差 908 字
    # 完全是裁决没生效，但终端上一行提示都没有。所以选中文字层、或该用文字层却没用时，
    # 必须明确说选的是谁、为什么。
    if name == TEXTLAYER_DIR:
        why = []
        for lower in ("ocr_merged", "ocr_fix", "ocr"):
            od = os.path.join(paths.work_dir(a.work), lower)
            why.append("%s %s" % (lower, "存在" if os.path.isdir(od) else "未生成"))
        print("  正文源: %s（PDF 自带文字层；优先级高于 %s，且没有人工裁决过的 ocr_merged）"
              % (TEXTLAYER_DIR, "、".join(why)))
    elif (getattr(a, "text_layer", "verify") == "verify"
          and os.path.isdir(paths.ocr_dir(a.work, TEXTLAYER_DIR))
          and textlayer_state(a.work)[0]):
        # 选中的若是从文字层派生的目录，得说清楚"其实用的还是文字层的文本"，
        # 否则用户看到"正文源是 ocr_layout"会以为文字层没生效。
        same = _same_text(d, paths.ocr_dir(a.work, TEXTLAYER_DIR))
        if same:
            print("  正文源: %s（由文字层 %s 加 region 标签派生，正文文本仍是文字层的）"
                  % (name, TEXTLAYER_DIR))
        else:
            print("  提示：正文源是 %s，不是文字层 %s（文字层在优先级里低于人工裁决过的 "
                  "ocr_merged；要强制用文字层加 --ocr-src %s）"
                  % (name, TEXTLAYER_DIR, TEXTLAYER_DIR))
    print("  OCR 源: %s（按优先级）" % d)
    return d


# 正文有多少比例与文字层相同时，判定「这个目录的正文其实来自文字层」。
# 实测（四本书）：文字层派生的 ocr_layout 是 100.0%，独立 OCR 的 ocr_fix
# 是 53.6% / 62.6%——中间有一大段空白，0.95 取得很安全。
TEXTLAYER_OVERLAP_MAX = 0.95


def _sample_lines(d, max_files=80):
    """抽若干页取行文本（只读 lines[].t）。目录不可读/为空时返回 []。"""
    out = []
    try:
        names = [f for f in os.listdir(d) if f.endswith(".png.json")]
    except OSError:
        return out
    for f in sorted(names)[:max_files]:
        try:
            doc = jsonio.read(os.path.join(d, f))
        except (ValueError, OSError):
            continue
        out.extend((L.get("t") or "") for L in (doc.get("lines") or []))
    return out


def textlayer_overlap(work, name, max_files=80):
    """目录 name 的正文有多少来自 ocr_text（PDF 文字层）。返回 0..1 或 None。

    None 表示**判不了**（没有文字层目录 / 文字层是空的），调用方据此放行。

    ## 为什么需要它（实测，不是推演）

    ocr_dir() 的优先级 ocr_layout > ocr_merged > ocr_text > ocr_fix > ocr
    对「出正文」是对的（文字层没有识别错误），但 stage_disagree 需要的是
    **两个独立 OCR 来源**。lacan 有完好文字层，ocr_dir() 选中 ocr_layout，
    而 ocr_layout 是文字层加 region 标签派生出来的——正文一模一样。
    于是 disagree 实际比的是「文字层 vs OCR」，39.1% 的行不同，产出 2826 条，
    其中 45% 是断行错位噪音。hegel 没有文字层，比的是「OCR vs OCR」，只有 196 条。

    ## 为什么不能只看目录名或 producer 字段

    实测 ocr_layout 的 producer 是 pp_doc_layoutv3、upstream_producer 是
    rapidocr——**从元数据完全看不出正文来自文字层**（run_layout 从 ocr_text 打
    标签时没改这两个字段）。唯一可靠的是**正文内容本身**：

        lacan ocr_layout vs ocr_text = 100.0%   <- 派生
        lacan ocr_fix    vs ocr_text =  53.6%   <- 独立 OCR
        lacan ocr        vs ocr_text =  53.4%
        sengguan ocr_text 是空目录  -> 返回 None，守卫不适用
    """
    te = paths.ocr_dir(work, TEXTLAYER_DIR)
    dd = paths.ocr_dir(work, name)
    if not os.path.isdir(te) or not os.path.isdir(dd):
        return None
    et = _sample_lines(te, max_files)
    o = _sample_lines(dd, max_files)
    if not et or not o:
        return None
    sm = difflib.SequenceMatcher(None, et, o, autojunk=False)
    same = sum(b.size for b in sm.get_matching_blocks())
    return float(same) / len(o)


def guard_disagree_source(a, src):
    """disagree 阶段的源守卫：拒绝「正文其实来自文字层」的目录。

    返回 True 表示放行；拦下时本函数自己 sys.exit（不返回）。

    ## 三条放行路径（顺序即优先级）

    1. `--ocr-src` 显式指定：用户的明确意图，不替他改（与 ocr_dir 同一口径）。
    2. `--force`：本项目既有惯例——人说了"我知道，就是要跑"，工具不挡最后一关。
    3. 判据返回 None（没有文字层，或文字层是空的）：守卫自动不适用。

    ## 影响面（实测）

    hegel / guixun 没有 ocr_text、sengguan 的 ocr_text 是空目录，
    三者判据都是 None，守卫静默放行——只有 lacan 这种"有完好文字层"的书会被拦。
    """
    if getattr(a, "ocr_src", ""):
        return True                      # 用户点名了源，不拦
    name = os.path.basename(os.path.normpath(src))
    ov = textlayer_overlap(a.work, name)
    if ov is None or ov < TEXTLAYER_OVERLAP_MAX:
        return True
    if getattr(a, "force", False):
        print("  " + "!" * 68)
        print("  警告：%s 有 %.0f%% 的正文来自文字层 %s，--force 已放行。"
              % (name, 100 * ov, TEXTLAYER_DIR))
        print("        这样得到的分歧里会有大量断行/编码差异，不是识别错误。")
        print("  " + "!" * 68)
        return True
    sys.exit(
        "disagree 需要两个**独立**的 OCR 来源，但选中的 %s 有 %.0f%% 的正文\n"
        "来自 PDF 文字层 %s（它不是独立 OCR，是文字层加了 region 标签）。\n"
        "\n"
        "文字层与 OCR 之间的差异大部分是**断行和编码**差异，不是识别错误：\n"
        "实测这本书会产出 2826 条候选，其中 45%% 是断行错位、33%% 是非汉字差异，\n"
        "真正该人看的汉字错字只占 22%%。\n"
        "\n"
        "三条出路：\n"
        "  1) 用真正的 OCR 当 A 侧：  --ocr-src ocr_fix\n"
        "  2) 指定第二版 OCR：        --ocr-alt <目录>（当前是 %s）\n"
        "  3) 确认要硬跑（会产出大量噪音）：--force\n"
        % (name, 100 * ov, TEXTLAYER_DIR, getattr(a, "ocr_alt", "") or "未指定")
    )


def stage_layout_guarded(a):
    """all 流程里的版面分析：页图对不上就**不要让整轮白跑**。

    实测踩过：17 页的小册子 pages/ 里是 p-01.png..p-17.png，而别处的页级 JSON 是
    p-001.png.json —— run_layout.py 按 JSON 文件名去 pages/ 找图，于是 17 页全部
    「跳过（缺页面图）」，region 一个都没打上，**退出码仍是 0**。
    版面分析是可选增强，这里把它降级成告警而不是让 all 中断。
    """
    pages = paths.pages_dir(a.work)
    src = ocr_dir(a)
    have = set(os.listdir(pages)) if os.path.isdir(pages) else set()
    js = _page_jsons(src)
    # 比较**页号**，不是文件名：`_page_jsons` 给的是 "p-001.png.json"，而 pdftoppm
    # 按页数决定补零位数（9 页的书出 p-1.png，300 页的书出 p-001.png）。
    # 原来用 want & have 求文件名交集，在**页数 < 100 的书上永远是空集**，
    # 于是版面分析被整本跳过——而实测 9 页那本书退出码全程是 0，
    # 只有脚注因此降级成页尾注，从成书上完全看不出来。
    want_nos = {_page_no(f) for f in js} - {None}
    have_nos = {_page_no(f) for f in have if f.lower().endswith(".png")} - {None}
    if have_nos and want_nos and not (want_nos & have_nos):
        print("  " + "!" * 68)
        print("  版面分析跳过：%s 里的页级 JSON 与 pages/ 里的页图**页号对不上**"
              % os.path.basename(src))
        print("    JSON 页号例：%s" % min(want_nos))
        print("    页图页号例：%s" % min(have_nos))
        print("  版面分析只是可选增强（脚注/页眉/页码分流），本轮继续出书，只是没有 region。")
        print("  " + "!" * 68)
        return
    try:
        stage_layout(a)
    except subprocess.CalledProcessError as e:
        print("  " + "!" * 68)
        print("  版面分析失败（退出码 %s），本轮继续出书，只是没有 region 标签。" % e.returncode)
        print("  " + "!" * 68)


def stage_layout(a):
    """版面分析：给 OCR 结果补 region 标签（脚注/页眉/页码），让正文更干净。

    它是**可选增强**：不跑这一步也能出书，只是脚注会混进正文。
    输出到 ocr_layout/，因为它优先级最高，md 阶段会自动选中。
    """
    # 必须先把 ocr_text 补齐再打标签：版面分析的输出 ocr_layout 优先级最高，
    # 拿一份缺页的 ocr_text 去打标签，就会得到一份缺页的 ocr_layout，
    # md 选中它 → 那些页的正文直接从成书里消失（实测 17 页小册子会丢封面页）。
    ensure_textlayer_coverage(a)
    src = ocr_dir(a)
    # 源不能是 ocr_layout 自己：那是上一次本阶段的输出，读它等于原地空转，
    # 而且会让 ocr_layout 的 mtime 永远最新、永久压住更新的 ocr_merged。
    # 但显式 --ocr-src 是用户的明确意图（例如拿旧结果做重入实验），不替他改。
    if not getattr(a, "ocr_src", "") and os.path.basename(os.path.normpath(src)) == "ocr_layout":
        # 重选上游必须复用 active_dirs(a)，不能另写一套 OCR_DIRS[1:]：后者是**未过滤**的
        # 顺序，会把 --text-layer off 已经排除掉的 ocr_text 重新放回候选——用户要求
        # "回到 OCR 来源"，结果布局又把文字层写进 ocr_layout，后续出书仍用它（实测复现）。
        dirs = tuple(d for d in active_dirs(a) if d != "ocr_layout")
        for name in dirs:
            cand = os.path.join(paths.work_dir(a.work), name)
            if os.path.isdir(cand) and [f for f in os.listdir(cand) if f.endswith(".json")]:
                print("  布局源改用 %s（避免读自己上一次的输出）" % cand)
                src = cand
                break
    elif getattr(a, "ocr_src", "") and os.path.basename(os.path.normpath(src)) == "ocr_layout":
        print("  布局源按 --ocr-src 使用 %s（原地重跑，不自动换源）" % src)
    dst = paths.ocr_dir(a.work, "ocr_layout")
    if os.path.abspath(src) == os.path.abspath(dst) and not a.force:
        print("  提示：源与输出同为 ocr_layout，run_layout 会跳过已存在的页；"
              "要真正重跑请加 --force")
    cmd = [PY, os.path.join(HERE, "run_layout.py"),
           "--src", src, "--pages", paths.pages_dir(a.work),
           "--dst", dst, "--device", a.device]
    if a.force:
        cmd.append("--force")
    sh(cmd)


def stage_md(a):
    ensure_textlayer_coverage(a)
    src = ocr_dir(a)
    cmd = [PY, os.path.join(HERE, "make_md.py"),
           "--src", src, "--out", paths.report_dir(a.work, create=True),
           "--title", a.title, "--author", a.author, "--publisher", a.publisher]
    # conservative_fix 一直存在于 make_md.py，但 bookflow 从没往下传过：
    # docs/architecture.md 说「--conservative-fix 可让单字级只出候选」，
    # 而 CLI 上根本没有这个开关（这次为 WebUI 的 scan 预设补上）。
    if getattr(a, "conservative_fix", False):
        cmd.append("--conservative-fix")
    sh(cmd)


def stage_audit(a):
    """审核：列出"字数正常但字认错"的可疑处，并生成可批量核对的对照图。"""
    out = paths.report_dir(a.work)
    if not os.path.exists(os.path.join(out, "book.md")):
        sys.exit("audit 需要先跑 md 阶段：找不到 %s" % os.path.join(out, "book.md"))
    sh([PY, os.path.join(HERE, "audit.py"),
        "--md", os.path.join(out, "book.md"),
        "--out", os.path.join(out, "audit.txt"),
        "--json", os.path.join(out, "audit.json"),
        "--report", os.path.join(out, "report.json")])
    js = os.path.join(out, "audit.json")
    if os.path.exists(js) and os.path.getsize(js) > 2:
        sh([PY, os.path.join(HERE, "make_review.py"),
            "--audit", js, "--ocr", ocr_dir(a),
            "--pages", paths.pages_dir(a.work),
            "--out", os.path.join(out, "review.png"), "--n", "40"])
    print("  审核清单 -> out/audit.txt，对照图 -> out/review.png（不自动改，需人工/VLM 裁决）")


def _deliverable_name(title, ext=".epub"):
    """交付物文件名：<slug>__<YYYYMMDD><ext>。

    两段各有硬用途（IO-CONVENTIONS §4.2）：
      * slug 用**清洗过的书名**而不是拼音——拼音要引第三方依赖，违反零依赖约束，
        而且「章太炎」->「zhang-taiyan」对中文读者毫无可读性；
      * 日期段让「同一本书哪一版」在文件名里就能看出来。原来的名字只有 <title>.epub，
        两次运行直接覆盖，回滚只能靠回忆时间点（O2）。
    清洗只做**去掉文件系统敏感字符**，不改词：书名本身仍完整保存在 OPF 元数据里。
    """
    import datetime
    safe = re.sub(r'[\\/:*?"<>|\r\n\t]', "-", (title or "book").strip()) or "book"
    safe = re.sub(r"\s+", " ", safe).strip(" .-") or "book"
    return "%s__%s%s" % (safe[:60], datetime.date.today().strftime("%Y%m%d"), ext)

def stage_epub(a):
    """Markdown → EPUB3。用项目自带的 epub3.py，不用外部脚本。

    外部的 md-to-ebook / pandoc 也能出 EPUB，但两者都把脚注渲染成"章末列表"：
    正文里是 <sup>1</sup> 链接，注文排在章尾，读者要来回翻。EPUB3 有专门的
    弹窗语义（noteref → aside[epub:type=footnote]），Apple Books / Thorium /
    Kobo 会直接浮层显示，必须自己拼 XML 才能用上。
    """
    md = os.path.join(paths.report_dir(a.work), "book.md")
    if not os.path.exists(md) or os.path.getsize(md) == 0:
        sys.exit("epub 需要非空的 book.md：%s" % md)
    # 元数据回落：md 阶段已把 title/author/publisher 写进 report.json，
    # 这里在命令行没给的时候捡回来——重打包不必每次重新敲作者和出版社。
    book = {}
    rep_p = os.path.join(paths.report_dir(a.work), "report.json")
    if os.path.exists(rep_p):
        try:
            with open(rep_p, encoding="utf-8") as f:
                book = (json.load(f) or {}).get("book") or {}
        except (ValueError, OSError):
            book = {}
    title = a.title or book.get("title") or "未命名"
    author = a.author or book.get("author") or ""
    publisher = a.publisher or book.get("publisher") or ""
    # 交付物与中间产物分家（IO-CONVENTIONS §3 的四类边界）：
    #   flat   -> 仍出在 <work>/out/（四个旧目录的既有脚本不受影响）
    #   tiered -> 出到仓库级 dist/<book-id>/，且文件名带日期段
    # 两者都出的话会出现「两份 epub 谁是真的」，所以**只出一份**。
    if paths.layout_of(a.work) == paths.LAYOUT_TIERED:
        book_id = os.path.basename(os.path.abspath(a.work))
        out = os.path.join(paths.dist_dir(book_id, create=True), _deliverable_name(title))
    else:
        out = os.path.join(paths.report_dir(a.work), title + ".epub")

    # 封面先备好，再一次性交给 epub3.py 打包（避免二次改写 zip）
    cover_jpg = os.path.join(paths.report_dir(a.work), "cover.jpg")
    if a.cover and os.path.exists(a.cover):
        cover_jpg = a.cover
    elif not os.path.exists(cover_jpg):
        first = os.path.join(paths.pages_dir(a.work), "p-001.png")
        if os.path.exists(first):
            subprocess.run([PY, os.path.join(HERE, "cover.py"), "--page", first,
                            "--jpg", cover_jpg], check=False,
                           stdout=(sys.stderr if sys.stdout is sys.stderr else None))

    cmd = [PY, os.path.join(HERE, "make_epub.py"),
           "--md", md, "--out", out,
           "--title", title,
           "--toc-depth", str(a.toc_depth)]
    if author:
        cmd += ["--author", author]
    if publisher:
        cmd += ["--publisher", publisher]
    if os.path.exists(cover_jpg):
        cmd += ["--cover", cover_jpg]
    sh(cmd)
    print("  成品 %s (%.1f KB)" % (out, os.path.getsize(out) / 1024))


def stage_disagree(a):
    """双模型交叉比对：找出两版 OCR 不一致的地方（分歧点 ≈ 候选错误点）。

    **刻意不放进 all**：它需要第二版 OCR（ocr_alt），不是每本书都有；
    它带 --apply 会改写回填目录，塞进 all 会改变 md 的输入源、破坏回归基线；
    它还需要 jieba 词表，缺依赖时会让跑了半小时 OCR 的全流程死在最后一步。
    """
    check_dict()
    out = paths.report_dir(a.work, create=True)
    src = ocr_dir(a)
    # 源守卫：ocr_dir() 可能选中文字层派生的目录（ocr_layout 正文 100% 来自
    # ocr_text），而 disagree 要的是两个独立 OCR。见 guard_disagree_source()。
    guard_disagree_source(a, src)
    alt_name = getattr(a, "ocr_alt", "") or ""
    if not alt_name:
        for cand in ("ocr_win", "ocr_tess", "ocr_alt"):
            cd = paths.ocr_dir(a.work, cand)
            if os.path.isdir(cd) and _page_jsons(cd):
                alt_name = cand
                break
    alt = os.path.join(paths.work_dir(a.work), alt_name) if alt_name else ""
    if not alt or not os.path.isdir(alt):
        sys.exit("disagree 需要第二版 OCR 目录：先跑 ocr2，或用 --ocr-alt 指定子目录（相对 --work）。\n"
                 "  现状：%s" % _describe_dirs(a.work))
    sh([PY, os.path.join(HERE, "disagree.py"),
        "--a", src, "--b", alt,
        "--out", os.path.join(out, "disagree.json"),
        "--txt", os.path.join(out, "disagree.txt")])
    print("  分歧明细 -> out/disagree.json；用 bookflow.py decisions --from disagree 转成裁决表")


def _load_source_for_decisions(out, from_, rep_p, ocr):
    """按来源名称构造一份 decisions dict；缺失返回 (None, 提示)。"""
    import decisions as dec
    if from_ == "fix":
        if not os.path.exists(rep_p):
            return None, "找不到 %s（先跑 md 阶段）" % rep_p
        return dec.from_fix_candidates(rep_p, ocr), ""
    if from_ == "qa":
        if not os.path.exists(rep_p):
            return None, "找不到 %s（先跑 md 阶段）" % rep_p
        return dec.from_qa(rep_p, ocr), ""
    src_map = {
        "disagree": (os.path.join(out, "disagree.json"),
                     os.path.join(out, "disagree.dual.json"),
                     os.path.join(out, "verify.json")),
        "audit": (os.path.join(out, "audit.json"),),
        "queue": (os.path.join(out, "review_queue.json"),),
    }
    cands = src_map[from_]
    p = next((c for c in cands if os.path.exists(c)), cands[0])
    if not os.path.exists(p):
        return None, ("找不到候选来源 %s（先跑 %s 阶段；也找过 %s）"
                      % (p, from_, "、".join(os.path.basename(c) for c in cands[1:]) or "无备选"))
    return dec.load_any(p, kind=from_, report=rep_p, ocr=ocr), ""


def stage_decisions(a):
    """把各路候选（disagree / audit / queue / fix / qa / all）统一成 decisions.json。

    裁决表是 apply_decisions 的唯一输入。这里只做格式归一，**不做任何裁决**。
    """
    import decisions as dec
    out = paths.report_dir(a.work, create=True)
    dst = getattr(a, "out", "") or paths.decisions_path(a.work)
    rep_p = os.path.join(out, "report.json")
    from_ = getattr(a, "from_", "disagree") or "disagree"
    ocr = ocr_dir(a)

    if from_ == "all":
        parts = []
        disagree_src = None
        for sub in ("disagree", "audit", "fix", "qa"):
            doc_sub, _why = _load_source_for_decisions(out, sub, rep_p, ocr)
            if doc_sub is not None:
                if sub == "disagree":
                    disagree_src = dict(doc_sub.get("source") or {})
                parts.append(doc_sub)
        if not parts:
            sys.exit("找不到任何候选来源（disagree / verify / audit / report.json 都不存在）")
        picked = parts[0]
        for nxt in parts[1:]:
            picked = _merge_keep_status(picked, nxt)
        if disagree_src:
            for k in ("a", "b", "a_engine", "b_engine", "bucket", "buckets"):
                if k in disagree_src and disagree_src[k]:
                    picked["source"][k] = disagree_src[k]
        picked["source"]["queue_from"] = "all"
    else:
        picked, why = _load_source_for_decisions(out, from_, rep_p, ocr)
        if picked is None:
            sys.exit(why)

    if getattr(a, "merge", False) and os.path.exists(dst):
        # 用 _merge_keep_status 而不是裸 dec.merge：apply_decisions 会把 status 回写成
        # applied/missing，而 dec.merge 是「后者覆盖前者」，合并会把已应用的条目打回
        # pending —— 下次 apply 又"重新应用"一遍，幂等性从数据里被抹掉。
        old_doc = dec.read(dst)
        old_src = dict(old_doc.get("source") or {})
        picked = _merge_keep_status(old_doc, picked)
        if (old_src.get("a_engine") or old_src.get("b_engine")) and not (
                picked.get("source", {}).get("a_engine") or picked.get("source", {}).get("b_engine")):
            for k in ("a", "b", "a_engine", "b_engine", "bucket", "buckets"):
                if k in old_src and old_src[k]:
                    picked["source"][k] = old_src[k]
    dec.write(dst, picked)
    n = len(picked["decisions"])
    print("  裁决表 -> %s（%d 条，来源 %s）" % (dst, n, from_))
    print("  下一步：python bookflow.py apply --work %s --decisions %s [--apply]" % (a.work, dst))


def stage_decisions_guarded(a):
    """all 流程中 audit 后自动收敛候选到 review/decisions.json（失败仅告警，绝不阻塞 epub）。"""
    try:
        da = build_args(
            work=a.work,
            ocr_src=getattr(a, "ocr_src", ""),
            text_layer=getattr(a, "text_layer", "verify"),
            from_="all",
            merge=True,
        )
        stage_decisions(da)
    except SystemExit as e:
        msg = e.code if isinstance(e.code, str) else str(e.code)
        print("  警告：自动汇总校对清单跳过（%s），不影响出书。" % msg)
    except Exception as e:        # noqa: BLE001
        print("  警告：自动汇总校对清单失败（%s），不影响出书。" % e)


def stage_ocr2(a):
    """第二版 OCR（Windows 原生 WinRT OCR 优先 / Tesseract 5 兜底）：包装 run_ocr2.py。"""
    import run_ocr2
    pages = paths.pages_dir(a.work)
    if not (os.path.isdir(pages) and _rendered_pages(pages)):
        sys.exit("ocr2 需要先跑 render 阶段：找不到页图 %s" % pages)
    engine = getattr(a, "engine", "auto") or "auto"
    lang = str(getattr(a, "lang", "chi_sim") or "chi_sim")
    tessdata = getattr(a, "tessdata", "") or ""
    chosen = run_ocr2.select_engine(engine, lang, "", tessdata)
    dst_name = getattr(a, "dst", "") or ("ocr_win" if chosen == "winocr" else "ocr_tess")
    dst = dst_name if os.path.isabs(dst_name) else paths.ocr_dir(a.work, dst_name, create=True)
    os.makedirs(dst, exist_ok=True)
    cmd = [
        PY, os.path.join(HERE, "run_ocr2.py"),
        "--src", pages,
        "--dst", dst,
        "--engine", engine,
        "--procs", str(a.procs),
        "--lang", lang,
        "--psm", str(getattr(a, "psm", 3)),
    ]
    if tessdata:
        cmd += ["--tessdata", tessdata]
    if getattr(a, "force", False):
        cmd.append("--force")
    limit = int(getattr(a, "limit_pages", 0) or 0)
    if limit > 0:
        cmd += ["--limit-pages", str(limit)]
    sh(cmd)
    return dst


def _restore_apply_args(work, base_args):
    """从 manifest.params / manifest.input / report.json 恢复参数供 apply --then 使用。"""
    doc = manifest.read(work)
    mp = doc.get("params") or {}
    mi = doc.get("input") or {}
    rep_book = {}
    rep_p = os.path.join(paths.report_dir(work), "report.json")
    if os.path.isfile(rep_p):
        try:
            rep_book = (jsonio.read(rep_p) or {}).get("book") or {}
        except (ValueError, OSError):
            rep_book = {}
    return {
        "work": work,
        "title": getattr(base_args, "title", "") or mi.get("title") or rep_book.get("title") or "",
        "author": getattr(base_args, "author", "") or mi.get("author") or rep_book.get("author") or "",
        "publisher": getattr(base_args, "publisher", "") or mi.get("publisher") or rep_book.get("publisher") or "",
        "dpi": mp.get("dpi") or getattr(base_args, "dpi", 300),
        "procs": mp.get("procs") or getattr(base_args, "procs", 5),
        "device": mp.get("device") or getattr(base_args, "device", "auto"),
        "model": mp.get("model") or getattr(base_args, "model", "small"),
        "text_layer": mp.get("text_layer") or getattr(base_args, "text_layer", "verify"),
        "no_layout": bool(mp.get("no_layout")) or bool(getattr(base_args, "no_layout", False)),
        "conservative_fix": bool(mp.get("conservative_fix")) if "conservative_fix" in mp else bool(getattr(base_args, "conservative_fix", False)),
        "toc_depth": mp.get("toc_depth") or getattr(base_args, "toc_depth", 3),
    }


def _resolve_apply_src(a):
    """解析 apply 的目标 OCR 目录名（优先显式 --src/--ocr-src，否则取 ocr_dir）。"""
    explicit = getattr(a, "src", "") or getattr(a, "ocr_src", "") or ""
    if explicit:
        return explicit
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            d = ocr_dir(a)
        if d:
            return os.path.basename(os.path.normpath(d))
    except SystemExit:
        pass
    for name in ("ocr_merged", "ocr_fix", "ocr"):
        d = paths.ocr_dir(a.work, name)
        if os.path.isdir(d) and _page_jsons(d):
            return name
    return "ocr_merged"


def stage_apply(a):
    """回填裁决表并可选串联后续阶段（layout/md/epub）。默认 dry-run。"""
    work = a.work
    src_arg = _resolve_apply_src(a)
    src_base = os.path.basename(os.path.normpath(src_arg)) if src_arg else ""
    dec_path = getattr(a, "decisions", "") or getattr(a, "out", "") or ""
    do_apply = bool(getattr(a, "do_apply", False))
    as_json = bool(getattr(a, "as_json", False))

    cmd = [PY, os.path.join(HERE, "apply_decisions.py"), "--work", work]
    if src_arg:
        cmd += ["--src", src_arg]
    if dec_path:
        cmd += ["--decisions", dec_path]
    if do_apply:
        cmd.append("--apply")

    if as_json:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", stdin=subprocess.DEVNULL)
        rc, out = p.returncode, p.stdout or ""
        if p.stderr:
            sys.stderr.write(p.stderr)
    else:
        rc, out = sh_capture(cmd)

    summary = parse_summary(out)
    if rc != 0:
        if as_json:
            print(json.dumps({
                "schema": "bookflow.apply", "schema_version": 1, "ok": False,
                "rc": rc, "work": work, "src": src_arg,
                "decisions": dec_path or paths.decisions_path(work),
                "dry_run": not do_apply, "summary": summary,
                "error": "apply_decisions 失败（退出码 %d）" % rc,
            }, ensure_ascii=False, indent=1))
            return rc
        sys.exit("apply_decisions.py 失败（退出码 %d）" % rc)

    then_raw = (getattr(a, "then", "") or "").strip()
    then_stages = [s.strip() for s in then_raw.split(",") if s.strip()] if (do_apply and then_raw) else []
    then_results = []
    if then_stages:
        restored = _restore_apply_args(work, a)
        layout_rebuilt = False

        def _run_then():
            nonlocal layout_rebuilt
            for st_name in then_stages:
                if st_name == "layout":
                    if restored["no_layout"] or not _importable("rapid_layout"):
                        why = "--no-layout" if restored["no_layout"] else "缺少 rapid_layout 依赖"
                        print("  警告：跳过 layout（%s），继续执行后续阶段" % why, flush=True)
                        stage_manifest.note(work, "layout", "skipped", detail=why)
                        then_results.append({"stage": "layout", "status": "skipped", "detail": why})
                        continue
                    print("  -> 后继阶段：layout", flush=True)
                    la = build_args(**restored)
                    la.force = True
                    if src_base:
                        la.ocr_src = src_base
                    stage_manifest.stage(
                        work, "layout", lambda: stage_layout(la),
                        count_of=lambda _r: len(_page_jsons(paths.ocr_dir(work, "ocr_layout"))))
                    layout_rebuilt = True
                    then_results.append({"stage": "layout", "status": "ok"})
                elif st_name == "md":
                    print("  -> 后继阶段：md", flush=True)
                    ma = build_args(**restored)
                    if (not layout_rebuilt and src_base and src_base != "ocr_layout"
                            and os.path.isdir(paths.ocr_dir(work, "ocr_layout"))
                            and _page_jsons(paths.ocr_dir(work, "ocr_layout"))):
                        ma.ocr_src = src_arg
                    stage_manifest.stage(work, "md", lambda: stage_md(ma))
                    then_results.append({"stage": "md", "status": "ok"})
                elif st_name == "epub":
                    print("  -> 后继阶段：epub", flush=True)
                    ea = build_args(**restored)
                    stage_manifest.stage(work, "epub", lambda: stage_epub(ea))
                    then_results.append({"stage": "epub", "status": "ok"})
                elif st_name == "audit":
                    print("  -> 后继阶段：audit", flush=True)
                    aa = build_args(**restored)
                    stage_manifest.stage(work, "audit", lambda: stage_audit(aa))
                    then_results.append({"stage": "audit", "status": "ok"})
                else:
                    sys.exit("apply --then 不支持的阶段：%s（支持 layout/md/epub/audit）" % st_name)

        if as_json:
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    _run_then()
            except SystemExit as e:
                msg = e.code if isinstance(e.code, str) else str(e.code)
                print(json.dumps({
                    "schema": "bookflow.apply", "schema_version": 1, "ok": False,
                    "work": work, "src": src_arg,
                    "decisions": dec_path or paths.decisions_path(work),
                    "dry_run": not do_apply, "summary": summary,
                    "then": then_results, "error": msg,
                }, ensure_ascii=False, indent=1))
                return 1
        else:
            _run_then()

    if as_json:
        print(json.dumps({
            "schema": "bookflow.apply",
            "schema_version": 1,
            "ok": True,
            "work": work,
            "src": src_arg,
            "decisions": dec_path or paths.decisions_path(work),
            "dry_run": not do_apply,
            "summary": summary,
            "then": then_results,
        }, ensure_ascii=False, indent=1))
    return 0


def stage_table(a):
    """裁决表 <-> 人填的 Markdown 表格。

    为什么要这一步：decisions.json 是给机器读的协议——run-lacan 那份有 2825 条，
    1325 条含多个差异段，手写 verdict=B 时 B 必须是整行（写少一个字就整行覆盖错），
    而 key 重复 / C 缺 replacement 会让 validate() 拒绝整张表。人被逼着改 JSON，
    出错是必然的。这里把人要碰的面积压到两列。

    两个方向共用一个入口：
      python bookflow.py table --work run1                    # 渲染 out/decisions.md
      python bookflow.py table --work run1 --import           # 把表里填的判定合回 JSON
    """
    out = paths.report_dir(a.work, create=True)
    dec_path = a.out or paths.decisions_path(a.work)
    cmd = [PY, os.path.join(HERE, "make_table.py"),
           "--decisions", dec_path,
           "--out", os.path.join(out, "decisions.md"),
           "--title", a.title,
           "--only", a.only]
    if a.do_import:
        md = a.do_import
        if md is True or md == "":
            md = os.path.join(out, "decisions.md")   # --import 不带值时用默认位置
        cmd += ["--import", md]
    sh(cmd)          # 失败时 sh() 直接 sys.exit 并打印人话，不用在这里判返回码
    if a.do_import:
        # 回填以后**必须**重建 ocr_layout：它排在 OCR_DIRS 第一位，
        # 只要它存在，md 就永远读不到 ocr_merged 里的回填成果（实测静默丢 8 处）。
        print("  下一步：python apply_decisions.py --work %s --src ocr_merged --apply" % a.work)
        print("  然后必须重跑 layout（ocr_layout 存在时 md 不会读 ocr_merged）：")
        print("    python bookflow.py layout --work %s --force" % a.work)


def stage_prune(a):
    """删掉体积大、可重生成的中间产物（pages/ 占绝大部分）。

    一本 300 页的书 pages/ 就有 450 MB，五份 OCR 结果 8 MB。成书交付后
    中间产物没必要长期留着；但 md/epub 阶段重跑要靠它们，所以只清理指定项。
    """
    targets = {
        "pages": 450,
        "ocr": 2, "ocr_fix": 2, "ocr_alt": 2, "ocr_medium": 2, "ocr_merged": 2,
        "ocr_text": 2, "ocr_text_raw": 2,   # 文字层重抽只要几秒（不跑识别），删掉最划算
    }
    want = a.keep.split(",") if a.keep else []
    freed = 0.0
    for name, mb in targets.items():
        if name in want:
            continue
        d = os.path.join(paths.work_dir(a.work), name)
        if not os.path.isdir(d):
            continue
        size = sum(os.path.getsize(os.path.join(d, f))
                   for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)))
        shutil.rmtree(d)
        freed += size / 1024 / 1024
        print("  删除 %-12s %.1f MB" % (name, size / 1024 / 1024))
    print("  共释放 %.1f MB（保留：%s）" % (freed, ", ".join(want) or "无"))




# ---------------------------------------------------------------------------
# PDF 身份守卫：同名不同内容的 PDF 不许复用旧产物
# ---------------------------------------------------------------------------
#
# WebUI 的上传会覆盖 input/<book-id>/source.pdf，而 run 目录按 book-id 复用。
# 于是「换一本同名文件再跑一次」会走进两条静默通道：
#   1. stage_render 只比 pages/ 里的页号集合完不完整，页数相同就直接跳过；
#   2. stage_textlayer 只比 PDF 的 realpath，路径一模一样就认为没换书。
# 后果是拿旧书的页图 + 旧书的文字层，一本正经地排出别人的书，而每一行日志、
# 每一个退出码都是正常的。这与本项目头号风险（静默出错）是同一条。
#
# 判据只能来自**内容指纹**：路径相同 ≠ 内容相同（manifest.py 的 I1 已经记过这条，
# 但那条只到「提示一句」为止，说明它当时也没被当成硬错误）。
#
# 一处细节：守卫必须在 stage_manifest.inputs() **之前**跑，因为那一步会把
# manifest.input.sha256 直接改成新的，之后就再也比不出「变了」。


def _pdf_sha(path):
    """PDF 内容指纹；读不到返回空串（不能因为算不出哈希就挡住流水线）。"""
    return manifest.sha256_of(path) if path and os.path.isfile(path) else ""


# 换书时需要作废的派生产物：全部可从新 PDF 重建，删掉是安全的。
_PDF_DERIVED_DIRS = ("pages", "ocr", "ocr_fix", "ocr_alt", "ocr_medium",
                     "ocr_merged", "ocr_layout", "ocr_text", "ocr_text_raw")
_PDF_DERIVED_REPORTS = ("book.md", "report.json", "qa.txt", "review.png",
                        "audit.json", "audit.txt", "disagree.json", "disagree.txt",
                        "verify.json", "verify.txt",
                        "disagree.han.json", "disagree.symbol.json", "disagree.align.json")


def invalidate_for_new_pdf(work):
    """把换书后不再成立的所有派生产物作废，返回人话清单。

    **刻意不动 review/decisions.json**：它是全项目唯一不可重建的产物（人的裁决）。
   但它同样是按旧书定位的（page@y0），留着会被下一次 apply 当成新书的裁决去改正文，
    所以挪进 work/.backup/decisions/<ts>/——备份目录在数据目录**之外**（IO-CONVENTIONS
    §9.5），prune 删不掉它，人也能一次找回来。
    """
    done = []
    workdir = paths.work_dir(work)
    for name in _PDF_DERIVED_DIRS:
        d = os.path.join(workdir, name)
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)
            done.append(name + "/")
    rep = paths.report_dir(work)
    for name in _PDF_DERIVED_REPORTS:
        p = os.path.join(rep, name)
        if os.path.isfile(p):
            os.remove(p)
            done.append(name)
    images = paths.images_dir(work)
    if os.path.isdir(images):
        shutil.rmtree(images, ignore_errors=True)
        done.append("images/")
    dec_p = paths.decisions_path(work)
    if os.path.isfile(dec_p):
        ts = time.strftime("%Y%m%d-%H%M%S")
        bak = os.path.join(paths.backup_dir(work, create=True), "decisions", ts)
        os.makedirs(bak, exist_ok=True)
        shutil.move(dec_p, os.path.join(bak, os.path.basename(dec_p)))
        done.append("review/decisions.json → %s（旧书的裁决，未删除）"
                    % os.path.relpath(bak, work))
    # manifest 里的阶段状态说的是旧书：留着会让进度条显示「全跑完了」
    doc = manifest.read(work)
    if doc.get("stages"):
        doc["stages"] = {}
        manifest.write(work, doc)
    return done


def guard_pdf_identity(a):
    """换了 PDF 内容就不许复用旧产物。返回 True 表示可以继续。

    四种情形：
      * 记不到旧指纹（首次跑 / 老 run 没有 sha256）-> 放行，本次记下新指纹；
      * 指纹相同 -> 放行，什么都没发生；
      * 指纹不同 + `--new-run` -> **明确当作新的一本书**：作废全部派生产物再跑；
      * 指纹不同 -> **默认 sys.exit**，把三条出路写清楚；`--force` 也作废派生产物。

    为什么默认是拦而不是自动作废：自动删掉 pages/ 是几百 MB、十几分钟的渲染，
    而「同名不同版」既可能是真的换了书，也可能是要重跑同一本（只是 PDF 被重导出过一遍，
    内容其实等价）。这两种意图从代码里分不出来，交给用户点一下头比猜要好。

    `--new-run` 与 `--force` 的区别只在**语义**上（行为都是作废重跑）：
    `--force` 是「我知道这些产物旧了，重做一遍」，`--new-run` 是「PDF 换成了另一本，
    上一本的结论全部不适用」。后者会在作废时把「这是一次换书」写进 manifest，
    让后来的人能看出「这个 run 目录里曾经住过另一本书」。
    """
    pdf = getattr(a, "pdf", "") or ""
    if not pdf or not os.path.isfile(pdf):
        return True
    new_sha = _pdf_sha(pdf)
    if not new_sha:
        print("  提示：算不出 %s 的内容指纹（读不了？），跳过换书检查" % os.path.basename(pdf))
        return True
    old_sha = str((manifest.read(a.work).get("input") or {}).get("sha256") or "")
    if not old_sha or old_sha == new_sha:
        return True
    # 目录里还没产过任何东西时不算「换了书」：那是刚建好的 run，指纹差异只是
    # 上一次上传了别的文件但没跑成。
    derived = [n for n in _PDF_DERIVED_DIRS
               if os.path.isdir(os.path.join(paths.work_dir(a.work), n))]
    if not derived:
        print("  提示：PDF 内容与 manifest 记录的不同（%s -> %s），但还没有派生产物，继续"
              % (old_sha[:12], new_sha[:12]))
        return True
    new_run = bool(getattr(a, "new_run", False))
    if getattr(a, "force", False) or new_run:
        why = "--new-run（当作新的一本书）" if new_run else "--force"
        print("  " + "!" * 68)
        print("  PDF 内容已更换（%s -> %s），按 %s 作废旧派生产物"
              % (old_sha[:12], new_sha[:12], why))
        for line in invalidate_for_new_pdf(a.work):
            print("    作废 %s" % line)
        if new_run:
            # 换书是一次**输入身份变更**事件，必须在 manifest 里留痕：
            # 否则半年后看这个目录，只能看到一堆 createdAt 很新的产物，
            # 完全想不到它曾经住过另一本书。
            doc = manifest.read(a.work)
            hist = list(doc.get("input_history") or [])
            hist.append({"sha256": old_sha, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                         "reason": "new-run"})
            doc["input_history"] = hist
            manifest.write(a.work, doc)
        print("  " + "!" * 68)
        return True
    sys.exit(
        "PDF 内容与上次记录的不同（%s -> %s），但这本的工作目录里已有旧书的派生产物：\n"
        "  %s\n"
        "继续复用会拿旧书的页图/文字层排出别人的书，而每行日志、每个退出码都正常。\n"
        "\n"
        "三条出路：\n"
        "  1) 作废旧产物后重跑（推荐）：加 --force，pages/ 与各 OCR 目录会被清空重建\n"
        "  2) 换一个新书 ID：让两本书各自有工作目录，旧书产物一点不动\n"
        "  3) 确认就是同一本书（只是 PDF 被重导出过）：加 --force 即可\n"
        "\n"
        "注意：review/decisions.json 是唯一不可重建的产物，作废时会挪进 %s 而不会删除。\n"
        % (old_sha[:12], new_sha[:12], "、".join(derived),
           os.path.join(paths.work_dir(a.work), ".backup", "decisions")))


def _record_command(work, stage):
    """把本次真实命令行追加进 <work>/commands.jsonl（写不进去只告警）。

    与 WebUI 的 server.record_command 是同一个文件的同一种格式：两处都记，
    才能回答「同一次运行在界面里点和在命令行敲，参数是不是真的同一份」。
    """
    try:
        p = os.path.join(paths.work_dir(work), "commands.jsonl")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": "cli",
               "stage": stage, "argv": [str(x) for x in sys.argv],
               "cwd": os.getcwd()}
        with open(p, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:        # noqa: BLE001
        sys.stderr.write("  ！命令记录失败（不影响本次运行）：%s\n" % e)

def _agent_stage(a):
    """status / doctor / review 三个「给机器用」的阶段。

    为什么它们不进 `manifest.STAGES`、也不包 `stage_manifest.stage`：
    三者都**不产出成书**，只读文件或产出一张对照图。把它们记进 manifest 会让
    进度条从 9 步变 12 步，而一本书的"完成"仍然只由那 9 步决定——
    进度条多两步不表示更准，只表示要重新解释一遍。

    三个入口都遵同一个契约：`--json` 时 stdout 只有一份 JSON，人读信息走 stderr。
    """
    import status as _status

    if a.stage == "doctor":
        d = _status.doctor()
        if a.as_json:
            print(json.dumps(d, ensure_ascii=False, indent=1))
        else:
            print("Python %s ｜ %s" % (d["python_version"], d["python"]))
            for it in d["items"]:
                tag = "OK  " if it["ok"] else ("--  " if it.get("optional") else "MISS")
                tail = it.get("path") or it.get("fix") or ""
                print("   %s %-12s %-34s %s" % (tag, it["name"], it["why"], tail))
            if d["missing_required"]:
                print("\n缺必需项：%s" % ", ".join(d["missing_required"]))
                for s, names in sorted(d["blocked_stages"].items()):
                    print("   %-10s 跑不了（缺 %s）" % (s, ", ".join(names)))
            else:
                print("\n必需依赖齐全。")
        return 0 if d["ok"] else 3

    if a.stage == "status":
        # status 自己处理 --work 缺省与 --all-runs，所以这里只转发参数。
        argv = []
        if a.work:
            argv += ["--work", a.work]
        if a.all_runs or not a.work:
            argv += ["--all"]
        if a.as_json:
            argv += ["--json"]
        if a.check:
            argv += ["--check"]
        if getattr(a, "compare", ""):
            argv += ["--compare", a.compare]
        return _status.main(argv)

    if a.stage == "judge":
        import decisions as _dec
        dec_arg = a.out or getattr(a, "decisions", "") or ""
        if getattr(a, "accept_confident", False) or getattr(a, "group_verdict", ""):
            path = _dec._resolve_decisions_path(a.work, dec_arg)
            if not path or not os.path.exists(path):
                sys.stderr.write("参数错：找不到裁决表（需要有效的 --work 或 --decisions）\n")
                return 1
            dry_run = bool(getattr(a, "dry_run", False))
            base_rev = getattr(a, "base_revision", None)
            if not dry_run and base_rev is None and not getattr(a, "group_verdict", ""):
                sys.stderr.write("参数错：缺少 --base-revision（并发保护不允许省略）\n")
                return 1
            if getattr(a, "group_verdict", "") and base_rev is None:
                sys.stderr.write("参数错：缺少 --base-revision（并发保护不允许省略）\n")
                return 1
            try:
                if getattr(a, "accept_confident", False):
                    res = _dec.accept_confident(
                        path, base_rev,
                        min_ratio=getattr(a, "min_ratio", 10.0),
                        only=getattr(a, "only", "eyes") or "eyes",
                        dry_run=dry_run,
                        lease_token=getattr(a, "lease_token", "") or None,
                        actor=getattr(a, "actor", "") or "rule:confident",
                    )
                else:
                    res = _dec.apply_group_verdict(
                        path,
                        getattr(a, "group", ""),
                        getattr(a, "group_verdict", ""),
                        base_rev,
                        only=getattr(a, "only", "eyes") or "eyes",
                        lease_token=getattr(a, "lease_token", "") or None,
                        actor=getattr(a, "actor", "") or "",
                    )
            except _dec.LockTimeout as e:
                sys.stderr.write("  ！锁超时：%s\n" % e)
                return 2
            if res.get("conflict"):
                if a.as_json:
                    print(json.dumps(res, ensure_ascii=False, indent=1))
                sys.stderr.write("  ！冲突：%s\n" % res["conflict"].get("reason"))
                return 2
            if not res.get("ok"):
                if a.as_json:
                    print(json.dumps(res, ensure_ascii=False, indent=1))
                for err in res.get("errors") or []:
                    sys.stderr.write("  ！%s\n" % err)
                return 1
            if a.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=1))
            else:
                if dry_run:
                    print("高置信快采预览：命中 %d 条（ratio>=%s），revision=%s"
                          % (res.get("matched", 0), res.get("min_ratio"), res.get("revision")))
                else:
                    print("已写入 %d 条（跳过 %d 条），revision=%s，剩余待裁决 %s 条"
                          % (res.get("changed", 0), res.get("skipped", 0),
                             res.get("revision"), res.get("remaining_pending")))
            return 0

        argv = []
        if a.work:
            argv += ["--work", a.work]
        if dec_arg:
            argv += ["--decisions", dec_arg]
        if getattr(a, "input_file", ""):
            argv += ["--input", a.input_file]
        if getattr(a, "base_revision", None) is not None:
            argv += ["--base-revision", str(a.base_revision)]
        if getattr(a, "lease_token", ""):
            argv += ["--lease-token", a.lease_token]
        if getattr(a, "actor", ""):
            argv += ["--actor", a.actor]
        if getattr(a, "force_l3", False):
            argv += ["--force-l3"]
        if a.as_json:
            argv += ["--json"]
        return _dec.submit_cli(argv)

    # review：切片图与回复解析必须由 review_sheet.py 产出（它复用 server.crop_png 的裁图口径，
    # 本文件不该再抄一份）。这里只做参数翻译。
    import review_sheet
    if getattr(a, "parse", False):
        sheet = getattr(a, "sheet", "") or ""
        if not sheet:
            sys.exit("review --parse 需要 --sheet <review-XXXX.json>")
        argv = ["parse", "--sheet", sheet]
        if getattr(a, "input_file", ""):
            argv += ["--input", a.input_file]
        if a.out:
            argv += ["--out", a.out]
        if a.as_json:
            argv += ["--json"]
        return review_sheet.main(argv)

    if not a.work:
        sys.exit("review 阶段需要 --work（run id 或工作目录）")
    # run id 归一：`status` 已经能接受裸 id（`--work lacan`），review 不能例外——
    # 同一套命令行里两个命令对同一个参数要求两种写法，是纯粹的记忆负担。
    # 解析交给 status._resolve_any（它同时认 runs/<id>、绝对路径、.），失败就原样传下去，
    # 让 review_sheet 自己报「找不到工作目录」——那里的话更贴近它自己的用法。
    work = _status._resolve_any(a.work, paths.repo_root()) or a.work
    argv = ["--work", work, "--start", str(a.start), "--n", str(a.n),
            "--only", a.only]
    rfrom = getattr(a, "review_from", "") or ""
    if rfrom:
        argv += ["--from", rfrom]
    if getattr(a, "pending", False):
        argv += ["--pending"]
    if getattr(a, "group", ""):
        argv += ["--group", a.group]
    if getattr(a, "by", ""):
        argv += ["--by", a.by]
    if getattr(a, "tiles", False):
        argv += ["--tiles"]
    if a.as_json:
        argv += ["--json"]
    if a.list_only:
        argv += ["--list"]
    if a.out_dir:
        argv += ["--out-dir", a.out_dir]
    return review_sheet.main(argv)


def build_args(**kw):
    """造一个阶段函数认识的 args 命名空间（测试与 WebUI 共用）。

    为什么需要它：阶段函数读 `a.work / a.dpi / a.text_layer` 等十几个字段，
    而 argparse 是唯一的生产者。测试里手写 Namespace 会漏字段（漏一个就是
    AttributeError，且只在特定分支触发）；WebUI 里手写 Namespace 更危险——
    它会**猜**参数语义，猜错的表现是"选源悄悄变了"。

    这里直接复用 main() 的默认值，保证只有一处定义。
    """
    defaults = {
        "work": "", "pdf": "", "title": "", "author": "", "publisher": "",
        "cover": "", "dpi": 300, "procs": 5, "device": "auto", "model": "small",
        "toc_depth": 3, "ocr_src": "", "force": False, "new_run": False, "keep": "",
        "no_layout": False, "text_layer": "verify", "pages": "",
        "ocr_alt": "", "from_": "disagree", "out": "", "merge": False,
        "do_import": "", "only": "eyes", "conservative_fix": False,
        "limit_pages": 0, "port": 0, "no_open": False,
        # status / review / doctor 三个给 agent 用的阶段
        "as_json": False, "all_runs": False, "check": False, "compare": "",
        "start": 0, "n": 20, "list_only": False, "out_dir": "",
        "tiles": False, "review_from": "",
        "pending": False, "group": "", "by": "",
        "parse": False, "sheet": "",
        "input_file": "", "base_revision": None, "lease_token": "",
        "actor": "", "force_l3": False,
        "accept_confident": False, "min_ratio": 10.0, "dry_run": False,
        "group_verdict": "",
        # apply / ocr2 新增参数
        "src": "", "decisions": "", "do_apply": False, "then": "",
        "dst": "", "engine": "auto", "lang": "chi_sim", "psm": 3, "tessdata": "",
        "_explicit_textlayer": False, "stage": "",
    }
    defaults.update(kw)
    return argparse.Namespace(**defaults)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["render", "textlayer", "ocr", "ocr2", "repair", "layout",
                                      "md", "audit", "epub", "all", "prune", "disagree",
                                      "decisions", "apply", "table", "verify", "ui",
                                      # 下面四个是**给 agent 的入口**，不产出成书：
                                      #   status  一本书/全部书的机器可读状态汇总
                                      #   review  把待裁决候选切成「一屏 N 条」的对照图 + 索引
                                      #   judge   无头批量提交裁决（带 revision 与 lease 保护）
                                      #   doctor  只做环境自检（等价于 status --check 的缺省部分）
                                      "status", "review", "judge", "doctor"])
    ap.add_argument("--pdf", help="源 PDF")
    ap.add_argument("--work", default="", help="工作目录（ui 阶段可省略）")
    ap.add_argument("--title", default="")
    ap.add_argument("--author", default="")
    ap.add_argument("--publisher", default="")
    ap.add_argument("--cover", default="", help="封面图路径（留空则用书中图片）")
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--procs", type=int, default=5)
    ap.add_argument("--device", default="auto", choices=["auto", "cpu", "dml", "cuda"],
                    help="OCR 设备：auto(有 GPU 就用) / cpu / dml / cuda")
    ap.add_argument("--model", default="small", choices=["small", "medium", "server"],
                    help="识别模型档位；中文印刷书 small 实测优于 medium")
    ap.add_argument("--toc-depth", type=int, default=3)
    ap.add_argument("--ocr-src", default="",
                    help="指定 OCR 结果子目录（相对 --work）。留空则按 "
                         "ocr_layout > ocr_merged > ocr_text > ocr_fix > ocr 自动挑"
                         "（ocr_text 是文字层；--text-layer off 时它不参与选源）")
    ap.add_argument("--force", action="store_true",
                    help="重跑已完成的阶段（含 OCR：会重新识别已存在的页）")
    ap.add_argument("--new-run", dest="new_run", action="store_true",
                    help="把当前 --pdf 当作**新的一本书**：内容与 manifest 记录不同时"
                         "直接作废旧页图/OCR/报告（裁决表备份不删），并在 manifest 里留痕。"
                         "不指定时遇到指纹变化会停下并让你选（--force / 换书 ID / 确认同一本）")
    ap.add_argument("--keep", default="",
                    help="prune 阶段保留的中间目录，逗号分隔，如 pages,ocr_merged")
    ap.add_argument("--no-layout", action="store_true",
                    help="all 阶段跳过版面分析（脚注会混进正文，但速度快 1.8 分钟/350页）")
    ap.add_argument("--text-layer", dest="text_layer", default="verify",
                    choices=list(TEXTLAYER_MODES),
                    help="文字层（PDF 自带 text layer）的用法："
                         "verify=抽文字层并与 OCR 交叉验证，正文用文字层（默认，因为书的"
                         "文字层质量参差不齐，必须对账）；"
                         "only=只抽文字层、完全不跑 OCR（快 40 倍，给确认有完好文字层的书）；"
                         "off=不碰文字层，行为与本功能上线前逐字节一致（纯扫描书 / 复现旧结果）")
    ap.add_argument("--text-pages", dest="pages", default="",
                    help="textlayer 阶段只抽这些页，如 1-60（留空=整本）")
    ap.add_argument("--ocr-alt", default="",
                    help="第二版 OCR 结果子目录（相对 --work），disagree 阶段必需，如 ocr_alt。"
                         "它**不参与** OCR_DIRS 选源竞争，只作 --b 侧输入")
    ap.add_argument("--from", dest="from_", default=None,
                    choices=["disagree", "audit", "queue", "fix", "qa", "all", "decisions"],
                    help="decisions 阶段（disagree/audit/queue/fix/qa/all）或 review 阶段（decisions/audit/disagree）的候选来源")
    ap.add_argument("--out", default="", help="decisions 阶段的输出路径")
    ap.add_argument("--merge", action="store_true",
                    help="decisions 阶段合并进已有 decisions.json（按 page@y0 去重）")
    ap.add_argument("--import", dest="do_import", nargs="?", const=True, default="",
                    help="table 阶段：把表里填好的判定合回 decisions.json。"
                         "不带路径时读 <work>/out/decisions.md")
    ap.add_argument("--only", default="eyes", choices=["eyes", "noise", "all"],
                    help="table/judge 阶段处理哪些条目：eyes=差异含汉字（默认）/ noise=纯标点空白 / all=全部")
    ap.add_argument("--conservative-fix", action="store_true",
                    help="形近字一律只出候选、正文不动（make_md 的 --conservative-fix）")
    ap.add_argument("--limit-pages", dest="limit_pages", type=int, default=0,
                    help="只渲染前 N 页做打样（给 WebUI 的 sample 预设用）。"
                         "产出的是一本**残书**，只适合看排版，不要拿去交付")
    ap.add_argument("--port", type=int, default=0, help="ui 阶段：监听端口（0=自动挑）")
    ap.add_argument("--no-open", action="store_true", help="ui 阶段：不自动打开浏览器")
    # ---- status / review / judge / apply / ocr2 阶段的参数 ----
    ap.add_argument("--json", dest="as_json", action="store_true",
                    help="status/review/judge/apply 阶段：stdout 只输出 JSON（给程序读）")
    ap.add_argument("--all-runs", dest="all_runs", action="store_true",
                    help="status 阶段：汇总 runs/ 下全部书目")
    ap.add_argument("--check", action="store_true",
                    help="status 阶段：附带环境自检（依赖与外部命令，缺什么会让哪个阶段跑不了）")
    ap.add_argument("--compare", default="",
                    help="status 阶段：对比变更前的 status --json 快照文件，输出指标变化")
    ap.add_argument("--start", type=int, default=0,
                    help="review 阶段：从第几条候选开始（默认 0）")
    ap.add_argument("--n", type=int, default=20,
                    help="review 阶段：这一批切多少条（默认 20，对应 PROMPTS.md 的「一屏 20~40 条」）")
    ap.add_argument("--list-only", dest="list_only", action="store_true",
                    help="review 阶段：只列批次规划，不出图")
    ap.add_argument("--out-dir", default="",
                    help="review 阶段：切片图与索引的落地目录（默认 report/）")
    ap.add_argument("--tiles", action="store_true",
                    help="review 阶段：额外把每条单独导出成单条切片 PNG")
    ap.add_argument("--pending", action="store_true",
                    help="review 阶段：只切未裁决条目（verdict=='?' 且 status=='pending'）")
    ap.add_argument("--group", default="",
                    help="review/judge 阶段：错字对分组（如 已→己）")
    ap.add_argument("--by", default="",
                    help="review 阶段：按归属过滤（none / agent / rule / human / 具体名字）")
    ap.add_argument("--parse", action="store_true",
                    help="review 阶段：把 P1 文本/JSON 回复结合 --sheet 索引转成 judge 提交 JSON")
    ap.add_argument("--sheet", default="",
                    help="review --parse 阶段：review-XXXX.json 索引路径")
    ap.add_argument("--input", dest="input_file", default="",
                    help="judge / review --parse 阶段：输入文件路径（或 - 从 stdin 读）")
    ap.add_argument("--base-revision", dest="base_revision", default=None,
                    help="judge 阶段：并发保护基线 revision")
    ap.add_argument("--lease-token", dest="lease_token", default="",
                    help="judge 阶段：活跃租约 token")
    ap.add_argument("--actor", default="",
                    help="judge 阶段：提交者归属（如 agent:claude / 人:小王）")
    ap.add_argument("--force-l3", dest="force_l3", action="store_true",
                    help="judge 阶段：允许覆盖已锁定的 L3 条目")
    ap.add_argument("--accept-confident", dest="accept_confident", action="store_true",
                    help="judge 阶段：高置信快采")
    ap.add_argument("--min-ratio", dest="min_ratio", type=float, default=10.0,
                    help="judge --accept-confident：词频比阈值（默认 10）")
    ap.add_argument("--dry-run", dest="dry_run", action="store_true",
                    help="judge --accept-confident：只预览不写盘")
    ap.add_argument("--group-verdict", dest="group_verdict", default="", choices=["", "A", "B"],
                    help="judge 阶段：对 --group 指定分组整组设为 A 或 B")
    ap.add_argument("--src", default="", help="apply 阶段：回填目标 OCR 子目录")
    ap.add_argument("--decisions", default="", help="apply / judge 阶段：裁决表路径")
    ap.add_argument("--apply", dest="do_apply", action="store_true",
                    help="apply 阶段：真正写盘（默认 dry-run）")
    ap.add_argument("--then", default="",
                    help="apply --apply 后顺序执行的阶段，逗号分隔，如 layout,md,epub")
    ap.add_argument("--dst", default="", help="ocr2 阶段：输出 OCR 子目录（留空则 winocr 落 ocr_win，tesseract 落 ocr_tess）")
    ap.add_argument("--engine", default="auto", choices=["auto", "winocr", "tesseract"],
                    help="ocr2 阶段：第二 OCR 引擎（auto=Windows 原生优先，无则 tesseract）")
    ap.add_argument("--lang", default="chi_sim", help="ocr2 阶段：语言（chi_sim / zh-Hans-CN 等）")
    ap.add_argument("--psm", type=int, default=3, help="ocr2 阶段：tesseract psm 模式（默认 3）")
    ap.add_argument("--tessdata", default="", help="ocr2 阶段：tessdata 目录")
    a = ap.parse_args()
    if a.stage == "review":
        if a.from_ in ("queue", "fix", "qa", "all"):
            sys.exit("review 阶段 --from 只支持 decisions / audit / disagree")
        a.review_from = a.from_ or ""
        a.from_ = "disagree"
    else:
        if a.from_ == "decisions":
            sys.exit("decisions 阶段 --from 只支持 disagree / audit / queue / fix / qa / all")
        a.review_from = ""
        if a.from_ is None:
            a.from_ = "disagree"

    # 参数校验放在建目录之前：参数错了就一个字节都别写，
    # 否则用户看到的是"多了一个空工作目录 + 一条报错"，还得手工清。
    # ---- status / doctor / review / judge：给 agent 的四个入口 ----
    # 必须放在「--work 必填」「check_env 拦依赖」之前：
    #   * doctor 的用途就是在依赖缺失时也能跑完并说清缺什么，被 check_env 拦下就没意义了；
    #   * status 只读文件、不 import OCR 依赖（它按需 import bookflow）；
    #   * review 要 Pillow（裁图），但它自己会说缺什么，不该被 check_env 按 ocr 阶段拦；
    #   * judge 只读写 decisions.json，不跑 OCR/渲染。
    if a.stage in ("status", "doctor", "review", "judge"):
        return _agent_stage(a)

    # ui 阶段不需要 --work，也不需要 PDF：它起的是本地面板，工作目录从界面里选
    if a.stage == "ui":
        sys.path.insert(0, os.path.join(HERE, "webui"))
        import server as _webui
        try:
            return _webui.serve(port=a.port, open_browser=not a.no_open)
        except OSError as e:
            sys.exit("WebUI 起不来：%s\n  换个端口试试：--port 8800" % e)
    if a.stage in ("render", "ocr", "textlayer", "all") and not a.pdf:
        sys.exit("render/ocr/textlayer 阶段需要 --pdf")
    # --text-pages 只给 textlayer 单阶段做试跑用。**不能和 all / 下游阶段组合**：
    # 它只让文字层覆盖一部分页，而 render 渲染整本、audit/make_review 又按全书页名
    # 去 pages/ 找图 —— 实测 all --text-pages 40-140 会在 audit 崩在
    # FileNotFoundError: pages\p-082.png，且产出的"只有几十页的书"极易被误解成程序坏了。
    # 与其让它半路炸在一个看不懂的地方，不如在入口就拒绝并说清楚。
    if a.pages and a.stage != "textlayer":
        sys.exit("--text-pages 只能配合 textlayer 单阶段使用（试跑用），不能和 %s 组合。\n"
                 "  局部页跑全流程会产出一本残书，而且 audit/make_review 要按全书页名\n"
                 "  去 pages/ 找图，必然找不到。整本跑请留空 --text-pages。" % a.stage)

    # --work 校验放在 --text-pages 之后：两者都错时，先报出"这个参数组合本身就不成立"，
    # 那才是真正的原因；先报缺 --work 会让人以为是路径写错了（实测踩过）。
    if not a.work:
        sys.exit("%s 阶段需要 --work（ui 阶段除外）" % a.stage)

    os.makedirs(a.work, exist_ok=True)
    # 新工作目录一律建成分层布局；已有目录按原布局（paths.is_tiered 判），
    # 所以四个旧目录不会因为这一行被就地改造。
    if not os.listdir(a.work) or paths.is_tiered(a.work):
        paths.ensure_tiered(a.work)
    # 命令行直接跑的时候同样要留一条完整命令：manifest.params 是归一后的字段集合，
    # 看不出「这次到底带了 --force 还是 --new-run」。两处都记同一个文件、同一种格式，
    # 所以界面起的作业和命令行起的作业在记录里长得一样。
    #
    # **必须在 ensure_tiered 之后**：这一行会写文件，提前写会让新目录变成「非空」，
    # 于是上面那条 `not os.listdir(a.work)` 判据失效、整棵树被当成 flat
    # （与 is_tiered 不能看 manifest.json 是同一个坑，实测被 test_new_dir_gets_three_tiers 抓到）。
    _record_command(a.work, a.stage)
    # 用户显式点名 textlayer 阶段时，"抽不出来"必须报错而不是悄悄退化——
    # 他本来就是奔着文字层来的，静默降级等于骗他。all 流程里才允许退化（那是加速通道）。
    a._explicit_textlayer = (a.stage == "textlayer")
    # ---- manifest：这次是怎么跑出来的（不挡路，失败只告警）----
    if a.stage not in ("apply", "ocr2"):
        stage_manifest.params(a.work, dpi=a.dpi, procs=a.procs, device=a.device,
                              model=a.model, text_layer=a.text_layer,
                              no_layout=bool(a.no_layout),
                              conservative_fix=bool(a.conservative_fix),
                              toc_depth=a.toc_depth,
                              limit_pages=a.limit_pages or None)
    if a.pdf:
        # 守卫必须在 inputs() 之前：那一步会把 input.sha256 直接改成新的，
        # 之后就再也比不出「这次和上次不是同一个文件」了。
        guard_pdf_identity(a)
        stage_manifest.inputs(a.work, pdf=a.pdf, title=a.title, author=a.author,
                              publisher=a.publisher,
                              pages=pdf_page_count(a.pdf))
    if a.stage == "render":
        check_pdftoppm()
    check_env(a.stage, no_layout=a.no_layout)
    if a.stage == "all":
        # 每个阶段都过 stage_manifest.stage：它只做旁路记录（ok/degraded/failed + 耗时），
        # 失败时照常向上抛。没有这层，"跑到哪了"只能靠猜目录（IO-CONVENTIONS §2 O5）。
        stage_manifest.stage(a.work, "render", lambda: stage_render(a),
                             count_of=lambda _r: len(_rendered_pages(paths.pages_dir(a.work))))
        # 文字层：默认 verify（抽出来与 OCR 交叉验证）；off 时这一段一个字节都不碰。
        tl_ok = False
        if a.text_layer != "off":
            tl_ok, _st, _why = stage_manifest.stage(a.work, "textlayer",
                                                    lambda: stage_textlayer(a))
        if a.text_layer == "only":
            # 只抽文字层，完全不跑 OCR：这是"快 40 倍"的那条路。
            print("  --text-layer only：跳过 ocr / repair（不跑识别）")
            stage_manifest.note(a.work, "ocr", "skipped", detail="--text-layer only")
            stage_manifest.note(a.work, "repair", "skipped", detail="--text-layer only")
        else:
            if a.text_layer == "verify" and not tl_ok:
                print("  文字层不可用 → 本轮自动退化为跑 OCR（等价于 --text-layer off）")
            stage_manifest.stage(a.work, "ocr", lambda: stage_ocr(a),
                                 count_of=lambda _r: len(_page_jsons(paths.ocr_dir(a.work, "ocr"))))
            stage_manifest.stage(a.work, "repair", lambda: stage_repair(a),
                                 count_of=lambda _r: len(_page_jsons(paths.ocr_dir(a.work, "ocr_fix"))))
        if not a.no_layout:
            # 版面分析是可选增强，失败只告警（stage_layout_guarded 自己吞掉异常），
            # 所以这里不能用 stage_manifest.stage——它会把"没抛异常"记成 ok。
            # 改用"跑完再看产物"的方式记录：ocr_layout 里有页才算 ok。
            stage_layout_guarded(a)     # 可选增强：脚注/页眉/页码分流
            _n = len(_page_jsons(paths.ocr_dir(a.work, "ocr_layout")))
            stage_manifest.note(a.work, "layout", "ok" if _n else "skipped", count=_n,
                                detail="" if _n else "版面分析没有产出页（见上方告警）")
        else:
            stage_manifest.note(a.work, "layout", "skipped", detail="--no-layout")
        stage_manifest.stage(a.work, "md", lambda: stage_md(a))
        # 交叉验证要在 md 之后：md 已经能出，验证只是给人工裁决备料，不能让它挡住出书。
        # 因此这里**兜住所有失败**：缺 jieba、disagree.py 崩、页面对不齐……都只告警。
        # 默认模式把 verify 变成必跑项，一旦它能把整本书挡死，就把"默认安全"变成了
        # "默认更脆"——那正是本条需求最不能接受的方向。
        if a.text_layer == "verify" and tl_ok:
            stage_verify_guarded(a)
        else:
            stage_manifest.note(a.work, "verify", "skipped",
                                detail="--text-layer %s" % a.text_layer)
        stage_manifest.stage(a.work, "audit", lambda: stage_audit(a))      # 只出清单，不改文本
        stage_decisions_guarded(a)
        stage_manifest.stage(a.work, "epub", lambda: stage_epub(a))
        # disagree 不自动跑（需要第二版 OCR），但检出时提醒一声，否则这条通道等于不存在
        if os.path.isdir(os.path.join(paths.work_dir(a.work), "ocr_alt")):
            print("\n  提示：检出 ocr_alt，可跑双模型交叉验证：\n"
                  "    python bookflow.py disagree --work %s --ocr-alt ocr_alt" % a.work)
        return
    # 单阶段也记 manifest：重跑一个阶段同样要能在界面上看出"它跑过、跑成什么样"。
    #
    # 主干阶段必须**包在 stage_manifest.stage 里**，不能"跑完再补一条 ok"：
    # 那些阶段函数失败时是 sys.exit(...)，补 ok 那一行根本走不到，
    # 于是状态永远停在 running（实测：界面显示"正在跑"，日志早就报错退出了）。
    # prune/table/disagree/decisions 不是出书必经阶段，不包（它们不进进度条）。
    if a.stage == "apply":
        return stage_apply(a)
    if a.stage == "ocr2":
        stage_manifest.stage(
            a.work, "ocr2", lambda: stage_ocr2(a),
            count_of=lambda dst: len(_page_jsons(dst)))
        return 0
    fn = {"render": stage_render, "ocr": stage_ocr, "repair": stage_repair,
          "layout": stage_layout, "md": stage_md, "audit": stage_audit,
          "epub": stage_epub, "prune": stage_prune, "textlayer": stage_textlayer,
          "disagree": stage_disagree, "decisions": stage_decisions,
          "table": stage_table, "verify": stage_verify}[a.stage]
    if a.stage in manifest.STAGES:
        stage_manifest.stage(a.work, a.stage, lambda: fn(a))
    else:
        fn(a)


if __name__ == "__main__":
    # 退出码要走回调用方：status/doctor/review 三个给 agent 用的阶段是**用退出码说话**的
    # （0 成功 / 2 找不到 run 或没有可切条目 / 3 有阻塞项）。写死 main() 而不 sys.exit，
    # 这三种语义在 shell 里全部退化成 0，agent 就只能去 grep 中文输出——那正好是要消灭的事。
    # 其余阶段的 main() 返回 None，sys.exit(None) 即 0，行为一字不变。
    sys.exit(main())
