"""第二版 OCR：Tesseract 5，多进程，每页一个行级 JSON（用于双引擎交叉比对）。

## 为什么要有第二版 OCR

`disagree.py` 的整个前提是「两个**独立**引擎很少在同一个位置同时犯同一个错」。
只有两边的字符错误**来源不同**，交叉比对才能把真正的识别错误挑出来，其余才算一致。
所以第二引擎必须是真正不同的识别实现：run_ocr.py 走 rapidocr（PP-OCRv6 / ONNX），
本文件走 Tesseract 5（LSTM + 自己的切行/连字算法），训练数据、切行逻辑、词典都不同。

## 为什么绝对不能拿 PDF 自带文字层冒充第二 OCR（本项目踩过的坑）

这是最省事、也最错的一条路，必须写死在这里：

1. **文字层不是「识别」出来的**。扫描版 PDF 压根没有文字层（纯图）；能抽到文字层的
   PDF，那层字是出版方排版时直接写进去的字符编码，`pdftotext -bbox` 只是把它读出来。
   它不存在「识别错误」这回事，只有「本来写的是什么」。
2. **比出来的是排版/编码差异，不是识别分歧**。文字层与 OCR 的差主要来自：断行位置
   （文字层按排版断、OCR 按像素断）、标点全半角、异体字与简繁映射、连字符与软换行、
   双图层重复框（见 textlayer.py 模块头）。这些进了 `disagree.py` 全都被算成
   「引擎 A 与引擎 B 不一致」推给人工，而人工逐条核几百条「其实两边都对」的记录，
   比重新 OCR 一遍还贵——信噪比低到不可用。
3. **最致命的是同源**：有文字层的页上，OCR 认的往往就是那几个字（同一份排版），
   两个「引擎」的错误**高度相关**，正是 `disagree.py` 想排除的情形。
   一旦同源，交叉比对就从「找错」退化成「找排版差异」，真正的错字反而漏网。

**结论**：文字层只能当**第三种参照**（bookflow.py 的 `--text-layer verify`，producer 是
`pdftotext`，见 textlayer.py），绝不能当第二 OCR 引擎。本文件的产物 producer 一律是
`tesseract`，并且把 lang / psm / tessdata 一并记进 `engine`，让下游一眼能判
「这份数据是不是真独立引擎产的、用的什么参数」。

## 输入输出

输入：`<work>/pages/p-012.png`（render 阶段 pdftoppm 渲出来的页图；本机实测 300dpi
灰度 A4 渲染成 2047×3246，不是 2480×3508——以 PNG 实际尺寸为准，所以宽高从文件头读）。
输出：`<dst>/p-012.png.json`——**文件名与 run_ocr.py 完全一致**（源 PNG 的 basename +
".json"），结构同样用 `pagedoc.stamp` 盖章，schema 与 ocr/ 下的产物相同：

    {"name": "p-012.png", "w": 2047, "h": 3246,
     "lines": [{"x0": 279, "y0": 395, "x1": 327, "y1": 443, "t": "亚的", "s": 0.8026}],
     "schema": "bookflow.pages", "schema_version": 1,
     "producer": {"name": "tesseract", "version": "5.4.0.20240606"},
     "engine": {"name": "tesseract", "version": "5.4.0.20240606", "lang": "chi_sim",
                "psm": 3, "tessdata": "<runtime>/tessdata"}}

页面宽高走 PNG 文件头的 IHDR（24 字节），不加载整张图：只为拿两个整数把每张约 6MB 的
灰度页图解码进内存是白花的（300 页 × 6MB 的峰值，在 5 个进程里更明显）。

**producer 登记**：新增 producer 需要在 `pagedoc.KNOWN_PRODUCERS` 登记，**本轮由 lead 处理**
（本文件不许改 pagedoc.py）。没登记不影响读写——KNOWN_PRODUCERS 只用于生成与展示，
不做白名单校验（见 pagedoc.py 的注释）。

## 按行聚合（为什么用 tsv，不用 txt / hocr）

tesseract 的 `txt` 只有文本没有坐标；`hocr` 要解析 XML，置信度藏在 x_wconf 属性里；
`tsv` 是唯一同时给出「词级坐标 + 置信度 + 块/段/行编号」的格式，且制表符分隔、
逐行可流式处理。所以：

- 只取 `level == 5` 的行（1=页 2=块 3=段 4=行 都是汇总行，丢掉）。只取词级、
  自己再按 block/par/line 分组，而不是信 4 级行汇总的 bbox：汇总行的 bbox 是把
  行内所有识别内容（含被丢掉的 conf=-1 词）一起框进去的，和我们最终写出的文本对不上。
- 分组键是 `page_num/block_num/par_num/line_num`。tesseract 自己切的块和行比我们
  再按像素聚一次准（它用的是 LSTM 的连通域，我们重聚只会引入 bug）。
  带上 page_num 是防御性的：单张页图里它恒为 1，将来若有人喂多页 TIFF 也不会串行。
- **词间拼接**：两侧边界字符**任一**是汉字（`[一-鿿]`）就不插空格，否则插一个
  半角空格。实测依据：一页正文 542 个词级框，平均 1.7 字/词，中文被切成
  「感觉」「，」「但」「同时」这样的碎词——按「统一补空格」会拼出
  「感觉 ， 但 同时 又 提供 了 一」，正文直接被撕碎；而拉丁词之间本来就是空格
  分隔的，不补又黏成 "thecat"。汉字只算 `[一-鿿]` 就够了：tesseract 把
  「，」「。」也切成独立词，而它们的左邻是汉字，按「任一边界是汉字」已经判成不插空格。
- **行 bbox** 取组内词的 left/top 最小、left+width / top+height 最大，**不是首词坐标**。
  实测同一行里首词经常不是最左/最上的那个（行首缩进、上标、行末标点），取首词会让
  行框缩水；下游 layout 按行框判分栏、居中、缩进，行框偏一点整页版面判断就偏。
- **置信度**取组内词 conf 的均值 / 100。`conf == -1` 表示该词无置信度
  （tesseract 对识别不出内容的小框给 -1），这种词直接**跳过**：既不进文本也不进均值。
  把它当 0 分算进去会把整行置信度拉低，disagree 那边的阈值判断就跟着失真。
- 空行/纯空白文本的行丢弃（否则下游会拿到一堆 t="" 的行，按行数做的统计全错）。

## 稳健性（项目硬规矩：单页失败不许拖垮整批，也绝不许「静默成功」）

- 单页 tesseract 非 0 退出 / 超时（PAGE_TIMEOUT=120 秒）/ 写不出 TSV → 打一行告警、
  跳过该页、计入 `failed`，继续下一页。整本 300 页不该因为某一页驱动抽风全废。
- 但 `failed` 超过 20%，或**一页都没成功** → `sys.exit` 非 0 并说明原因。
  静默「成功但没产物」是本项目的头号禁忌：上层看退出码决定是否继续，rc=0 会让它把
  空目录当成果继续往下跑，最后出一本缺页的书。
- 全部页都已存在且没给 `--force` → 打印「全部 N 页已存在结果，无需处理」并 rc=0
  （续跑不该重跑整本）。
- 源目录没有 PNG → 直接退出并提示先跑 render；找不到 tesseract → 退出并给
  `winget install UB-Mannheim.TesseractOCR`；找得到 tesseract 但没有语言包 →
  **启动就退出**（说清 chi_sim.traineddata 该放哪、--tessdata 怎么指），不能等它逐页
  报 "Failed loading language" 然后每页产出空 JSON——那正是最坏的静默出错。
- 所有产物写入走 `pagedoc.write`（原子写），中途被杀不会留下半个 JSON。

## 并发与 Windows spawn

Windows 上 multiprocessing 是 spawn：子进程重新 import 本模块，父进程的 patch/全局变量
都带不过去。所以 `work()` 把 exe/tessdata/lang/psm/version 全部作为**显式参数**收下，
父进程用 `functools.partial` 绑好再 imap_unordered（partial 在 spawn 下能 pickle）。
`--procs 1` 时不起进程池、直接串行跑：既省掉 spawn 开销，也让测试能在同进程里
mock 掉 `_run_tesseract`（spawn 出来的子进程看不见 patch，测试就没法验批处理逻辑）。

## CLI

    python run_ocr2.py --src <work>/pages --dst <work>/ocr_tess [--procs 5]
                       [--lang chi_sim] [--psm 3] [--tessdata <dir>] [--force]
                       [--limit-pages 2] [--exe <tesseract.exe>]

结束前一定打印一行 `SUMMARY {纯 ASCII JSON}`，供上层断言：
`{"pages", "ok", "failed", "skipped", "engine", "version", "lang", "psm", "elapsed"}`。
"""

import argparse
import atexit
import functools
import glob
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from multiprocessing import Pool

import pagedoc
import stdio

HERE = os.path.dirname(os.path.abspath(__file__))
# 默认值只为单机手搓时省事：流水线里 --src/--dst 都由 bookflow.py 显式传。
SRC_DEFAULT = os.path.join(HERE, "pages")
DST_DEFAULT = os.path.join(HERE, "ocr_tess")

ENGINE_CHOICES = ("auto", "winocr", "tesseract")
PROCS = 5
LANG = "chi_sim"
PSM = 3
# 单页超时。实测 300dpi 灰度 A4 一页约 1 秒（见模块头「实测」与真机冒烟）；
# 120 秒是给「机器同时在跑别的重活、tesseract 换语言包冷启动」留的两个数量级余量：
# 宁可某一页判超时重跑一次，也不要把整批挂在某一页上。
PAGE_TIMEOUT = 120.0
# 失败比例红线：超过就非 0 退出。20% 的依据是「坏页可以人工补跑，坏两成就说明
# 环境坏了（语言包/权限/磁盘）」——局部坏页与系统性失败的界线。
FAIL_RATIO_MAX = 0.2
PROGRESS_EVERY = 20

EXE_FALLBACK = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
TESSDATA_WORK = os.path.join(HERE, "runtime", "tessdata")
TESSDATA_PROGRAM_FILES = r"C:\Program Files\Tesseract-OCR\tessdata"

# 页级 JSON 的来由标记。
PRODUCER = "tesseract"
WINOCR_PRODUCER = "winocr"
WINOCR_DEFAULT_LANG = "zh-Hans-CN"
WINOCR_DEFAULT_CONF = 0.92
WINOCR_MAX_PROCS = 4

_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_CJK_PUNCT_RE = re.compile(r"[\u3000-\u303f\uff00-\uffef\u2014\u2026\u201c\u201d\u2018\u2019]")
_CJK_OPEN_PUNCT_RE = re.compile(r"[（《「『【“‘]")
_CJK_CLOSING_PUNCT_RE = re.compile(r"[。，、：；？！）》」』】”’]")
# TSV 的列数：level page_num block_num par_num line_num word_num
#               left top width height conf text
_TSV_COLS = 12


class TesseractError(RuntimeError):
    """单页 tesseract 不可用（超时 / 非 0 退出 / 写不出 TSV）。父进程捕获后跳过该页。"""


class WinOcrError(RuntimeError):
    """单页 Windows 原生 OCR 不可用（超时 / 解码失败 / 未就绪）。父进程捕获后跳过该页。"""


# ---------------------------------------------------------------------------
# 可执行文件 / 语言包定位（都在启动时做，不留到逐页失败）
# ---------------------------------------------------------------------------

def find_exe(explicit=""):
    """定位 tesseract 可执行文件；找不到返回 None（由 run() 报错退出）。

    PATH 上没有就退回本机安装的绝对路径：本机实测 `shutil.which` 返回 None
    （装的时候没加进 PATH），而 tesseract.exe 确实在 Program Files 下。不加这条退回，
    用户每次都得自己写 --exe。
    """
    if explicit:
        return explicit if os.path.exists(explicit) else None
    exe = shutil.which("tesseract")
    if exe:
        return exe
    if os.path.exists(EXE_FALLBACK):
        return EXE_FALLBACK
    return None


def tesseract_version(exe):
    """取版本号，如 "5.4.0.20240606"；取不到返回 None（producer.version 允许 null）。

    版本要真的去问二进制：升级 tesseract 会换切行/LSTM 权重，产物也因此不同，
    记下来的必须是**这次实际用的那个**版本，不能写死。
    """
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, timeout=30,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    blob = ((r.stdout or b"") + (r.stderr or b"")).decode("utf-8", "replace")
    m = re.search(r"tesseract\s+v?(\d+(?:\.\d+)+)", blob, re.I)
    return m.group(1) if m else None


def _langs(lang):
    """`chi_sim+eng` → ["chi_sim", "eng"]；空串 → []。"""
    return [p for p in (lang or "").split("+") if p]


def missing_traineddata(d, lang):
    """该目录下缺哪些语言包（有 traineddata 才算有）。"""
    return [w for w in _langs(lang)
            if not os.path.exists(os.path.join(d, w + ".traineddata"))]


def tessdata_candidates(explicit=""):
    r"""tessdata 的候选目录，按优先级排。

    优先级：--tessdata 显式指定 -> TESSDATA_PREFIX -> <sys.prefix>/tessdata ->
    <repo>/assets/tessdata -> TESSDATA_WORK -> TESSDATA_PROGRAM_FILES（去重保序）。
    """
    if explicit:
        return [explicit]
    raw = []
    env = os.environ.get("TESSDATA_PREFIX", "").strip()
    if env:
        raw.append(env)
    raw.append(os.path.join(sys.prefix, "tessdata"))
    raw.append(os.path.join(HERE, "assets", "tessdata"))
    raw.append(TESSDATA_WORK)
    raw.append(TESSDATA_PROGRAM_FILES)
    out = []
    seen = set()
    for d in raw:
        if not d:
            continue
        k = os.path.normcase(os.path.normpath(d))
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


def find_tessdata(explicit="", lang=LANG):
    """找到含所需语言包的 tessdata 目录；找不到返回 None。"""
    for d in tessdata_candidates(explicit):
        if d and os.path.isdir(d) and not missing_traineddata(d, lang):
            return d
    return None


def explain_no_tessdata(explicit="", lang=LANG):
    """启动阶段的语言包缺失说明：说清缺什么、放哪、怎么指。"""
    want = "、".join(w + ".traineddata" for w in _langs(lang)) or lang
    lines = ["缺语言包：tessdata 目录里没有找到 %s。" % want, "已检查："]
    for d in tessdata_candidates(explicit):
        if not d:
            continue
        if not os.path.isdir(d):
            lines.append("  %s —— 目录不存在" % d)
        else:
            miss = missing_traineddata(d, lang)
            lines.append("  %s —— 缺 %s" % (d, "、".join(m + ".traineddata" for m in miss)))
    lines += [
        "解决办法（任选其一）：",
        "  1. 把 %s 放到 %s（本机中文包就在那儿；注意 Program Files 下的 tessdata 只读，"
        "不要往那放）" % (want, TESSDATA_WORK),
        "  2. 用 --tessdata 指到含有 %s 的 tessdata 目录" % want,
        "  运行时会把 TESSDATA_PREFIX 指向该目录（见 _run_tesseract），不依赖环境变量。",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 跑 tesseract / 解析 TSV
# ---------------------------------------------------------------------------

def _run_tesseract(exe, tessdata, lang, psm, png, out_base, timeout=PAGE_TIMEOUT):
    """跑一页 tesseract，返回 TSV 文本；任何失败抛 TesseractError。

    **单独拆成函数是为了可测试**：测试里 patch 掉它、返回手写 TSV，聚合逻辑
    （parse_tsv_to_lines）与批处理逻辑（--force / 失败比例 / 退出码）就都不需要
    真机 tesseract。整页实测约 1 秒，几十个用例串起来就是几分钟，还依赖本机
    装了 tesseract、chi_sim 放在 E:\\ocr-venv\\tessdata——那种测试没人愿意跑。

    TESSDATA_PREFIX 显式塞进子进程环境：本机 tesseract 装完只有 eng/osd，
    chi_sim 在 E:\\ocr-venv\\tessdata。不设就会每页报
    "Failed loading language 'chi_sim'" 然后照旧退出 0——产物看着有、内容是空，
    正是最坏的那种静默出错。所以这里既设环境变量，又对「没有 TSV 文件」判错。
    """
    env = dict(os.environ)
    if tessdata:
        env["TESSDATA_PREFIX"] = tessdata
    cmd = [exe, png, out_base, "-l", lang, "--psm", str(int(psm)), "tsv"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, env=env)
    except subprocess.TimeoutExpired:
        raise TesseractError("tesseract 超时（%.0f 秒）" % timeout)
    except OSError as e:
        raise TesseractError("tesseract 启动失败：%s" % e)
    tsv_path = out_base + ".tsv"
    try:
        if r.returncode != 0:
            err = (r.stderr or b"").decode("utf-8", "replace").strip()
            tail = ("：" + err.splitlines()[-1]) if err else ""
            raise TesseractError("tesseract 失败（退出码 %d）%s" % (r.returncode, tail))
        try:
            with open(tsv_path, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            # 退出码 0 但没写 TSV（config 名不对 / 输出目录不可写）：同样算这页失败，
            # 不能返回空串——空串会变成「这一页没有文字」这种合法结论。
            err = (r.stderr or b"").decode("utf-8", "replace").strip()
            tail = ("：" + err.splitlines()[-1]) if err else ""
            raise TesseractError("tesseract 没写出 TSV%s" % tail)
    finally:
        try:
            os.remove(tsv_path)
        except OSError:
            pass


def _join_words(texts):
    """一行内的词按序拼接：汉字邻接、开标点后、闭标点前或同为中文标点时不插空格，否则插半角空格。

    注意：中文右括号与拉丁字母相邻时（如「（一） A」）仍保留半角空格。
    """
    if not texts:
        return ""
    out = texts[0]
    for t in texts[1:]:
        a, b = out[-1:], t[:1]
        if (_HAN_RE.match(a) or _HAN_RE.match(b)
                or _CJK_OPEN_PUNCT_RE.match(a) or _CJK_CLOSING_PUNCT_RE.match(b)
                or (_CJK_PUNCT_RE.match(a) and _CJK_PUNCT_RE.match(b))):
            out += t
        else:
            out += " " + t
    return out


def parse_tsv_to_lines(tsv):
    """tesseract TSV → [{x0,y0,x1,y1,t,s}]（像素坐标，按行聚合）。

    表头行、level != 5 的汇总行、字段不够的坏行一律跳过（`len(parts) < 12` 就是表头
    与坏行；tesseract 偶尔会在中文行里把制表符带进文本，那种行也是坏的）。
    `split("\t", 11)` 而不是 `split("\t")`：最后一列是识别文本，本身
    可能含制表符，naive split 会把多出来的字段算到 text 外面，整行丢字。
    """
    groups = {}
    order = []
    for raw in (tsv or "").splitlines():
        parts = raw.split("\t", _TSV_COLS - 1)
        if len(parts) < _TSV_COLS:
            continue
        if parts[0].strip() != "5":
            continue                      # 1=页 2=块 3=段 4=行：汇总行，不是词
        try:
            conf = float(parts[10])
            left = int(float(parts[6]))
            top = int(float(parts[7]))
            width = int(float(parts[8]))
            height = int(float(parts[9]))
            word_no = int(float(parts[5]))
        except ValueError:
            continue
        if conf < 0:
            continue                      # -1 = 无置信度：整词跳过，不进文本也不进均值
        text = (parts[11] or "").strip()
        if not text:
            continue                      # 纯空白文本的词丢掉
        key = (parts[1], parts[2], parts[3], parts[4])
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append((left, top, width, height, conf, text, word_no))

    lines = []
    for key in order:
        words = sorted(groups[key], key=lambda x: x[6])   # 词序按 word_num
        text = _join_words([w[5] for w in words])
        if not text.strip():
            continue
        lines.append({
            "x0": min(w[0] for w in words),
            "y0": min(w[1] for w in words),
            "x1": max(w[0] + w[2] for w in words),
            "y1": max(w[1] + w[3] for w in words),
            "t": text,
            "s": round(sum(w[4] for w in words) / len(words) / 100.0, 4),
        })
    # 行序与 run_ocr.py 保持一致（按 y0 分 10px 的带、带内按 x0）：
    # 两个引擎的行序若不一致，disagree 的对齐会把「同一行」判成两行，凭空制造分歧。
    lines.sort(key=lambda L: (round(L["y0"] / 10.0), L["x0"]))
    return lines


# ---------------------------------------------------------------------------
# Windows 原生 WinRT OCR（Windows 10/11 内置，零外部安装包）
# ---------------------------------------------------------------------------

_WINOCR_PS_FALLBACK = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

_WINOCR_WORKER_PS1 = r"""param([string]$LangTag = "zh-Hans-CN")
$ErrorActionPreference = "Stop"
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapTransform, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapAlphaMode, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.ExifOrientationMode, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.ColorManagementMode, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}

try {
    $langObj = [Windows.Globalization.Language]::new($LangTag)
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langObj)
    if ($null -eq $engine) {
        $err = @{ ready = $false; error = "Language not installed for WinRT OCR: $LangTag" } | ConvertTo-Json -Compress
        [Console]::Out.WriteLine($err)
        [Console]::Out.Flush()
        exit 2
    }
    $maxDim = [int][Windows.Media.Ocr.OcrEngine]::MaxImageDimension
    $ready = @{ ready = $true; max_dim = $maxDim; lang = $engine.RecognizerLanguage.LanguageTag } | ConvertTo-Json -Compress
    [Console]::Out.WriteLine($ready)
    [Console]::Out.Flush()
} catch {
    $err = @{ ready = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
    [Console]::Out.WriteLine($err)
    [Console]::Out.Flush()
    exit 2
}

while ($true) {
    $path = [Console]::In.ReadLine()
    if ($null -eq $path) { break }
    $path = $path.Trim()
    if ($path -eq "") { continue }
    if ($path -eq "__QUIT__") { break }
    $stream = $null
    $bitmap = $null
    try {
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $ow = [int]$decoder.PixelWidth
        $oh = [int]$decoder.PixelHeight
        $scale = 1.0
        if ($ow -gt $maxDim -or $oh -gt $maxDim) {
            $r = [Math]::Min($maxDim / [double]$ow, $maxDim / [double]$oh)
            $sw = [Math]::Max(1, [int][Math]::Floor($ow * $r))
            $sh = [Math]::Max(1, [int][Math]::Floor($oh * $r))
            $tr = [Windows.Graphics.Imaging.BitmapTransform]::new()
            $tr.ScaledWidth = [uint32]$sw
            $tr.ScaledHeight = [uint32]$sh
            $bitmap = Await ($decoder.GetSoftwareBitmapAsync(
                [Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8,
                [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied,
                $tr,
                [Windows.Graphics.Imaging.ExifOrientationMode]::IgnoreExifOrientation,
                [Windows.Graphics.Imaging.ColorManagementMode]::DoNotColorManage
            )) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $scale = [double]$ow / [double]$sw
        } else {
            $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        }
        $ocrRes = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $outLines = New-Object System.Collections.ArrayList
        foreach ($ln in $ocrRes.Lines) {
            $ws = New-Object System.Collections.ArrayList
            foreach ($wd in $ln.Words) {
                $rc = $wd.BoundingRect
                $null = $ws.Add(@{
                    t = [string]$wd.Text
                    x0 = [Math]::Round($rc.X * $scale, 1)
                    y0 = [Math]::Round($rc.Y * $scale, 1)
                    x1 = [Math]::Round(($rc.X + $rc.Width) * $scale, 1)
                    y1 = [Math]::Round(($rc.Y + $rc.Height) * $scale, 1)
                })
            }
            if ($ws.Count -gt 0) {
                $null = $outLines.Add(@{ words = $ws })
            }
        }
        $payload = @{ ok = $true; w = $ow; h = $oh; lines = $outLines } | ConvertTo-Json -Compress -Depth 6
        [Console]::Out.WriteLine($payload)
        [Console]::Out.Flush()
    } catch {
        $err = @{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
        [Console]::Out.WriteLine($err)
        [Console]::Out.Flush()
    } finally {
        if ($null -ne $bitmap) { $bitmap.Dispose() }
        if ($null -ne $stream) { $stream.Dispose() }
    }
}
"""


def _find_powershell():
    if os.name != "nt":
        return None
    exe = shutil.which("powershell")
    if exe:
        return exe
    if os.path.exists(_WINOCR_PS_FALLBACK):
        return _WINOCR_PS_FALLBACK
    return None


def winocr_lang(lang=""):
    """把常见语言参数（含 tesseract 的 chi_sim/eng）映成 WinRT BCP-47 语言标签。"""
    s = (lang or "").strip()
    if not s:
        return WINOCR_DEFAULT_LANG
    low = s.lower()
    mapping = {
        "chi_sim": "zh-Hans-CN",
        "chi_sim+eng": "zh-Hans-CN",
        "chi": "zh-Hans-CN",
        "zh": "zh-Hans-CN",
        "zh-cn": "zh-Hans-CN",
        "zh-hans": "zh-Hans-CN",
        "zh-hans-cn": "zh-Hans-CN",
        "chi_tra": "zh-Hant-TW",
        "chi_tra+eng": "zh-Hant-TW",
        "zh-tw": "zh-Hant-TW",
        "zh-hk": "zh-Hant-HK",
        "zh-hant": "zh-Hant-TW",
        "zh-hant-tw": "zh-Hant-TW",
        "eng": "en-US",
        "en": "en-US",
        "en-us": "en-US",
        "jpn": "ja-JP",
        "ja": "ja-JP",
    }
    if low in mapping:
        return mapping[low]
    return s.split("+")[0].strip() or WINOCR_DEFAULT_LANG


def winocr_available_languages():
    """查询本机 Windows 原生 OCR 已安装的语言标签列表；不可用返回 []。"""
    ps = _find_powershell()
    if not ps:
        return []
    cmd_text = (
        "$OutputEncoding=[Text.UTF8Encoding]::new($false);"
        "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime;"
        "$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime];"
        "$tags=@([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages|"
        "ForEach-Object{$_.LanguageTag});"
        "$tags|ConvertTo-Json -Compress"
    )
    try:
        r = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-Command", cmd_text],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if r.returncode != 0:
        return []
    raw = (r.stdout or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    if isinstance(data, str):
        return [data] if data else []
    if isinstance(data, list):
        return [str(x) for x in data if x]
    return []


def _match_winocr_lang(want, installed):
    """在已安装语言标签里匹配目标语言（精确或同语系前缀匹配）。"""
    if not installed:
        return None
    wlow = (want or "").lower()
    for tag in installed:
        if tag.lower() == wlow:
            return tag
    if wlow.startswith("zh-hans"):
        for tag in installed:
            if tag.lower().startswith("zh-hans"):
                return tag
    if wlow.startswith("zh-hant"):
        for tag in installed:
            if tag.lower().startswith("zh-hant"):
                return tag
    prefix = wlow.split("-")[0]
    for tag in installed:
        if tag.lower().split("-")[0] == prefix:
            return tag
    return None


def winocr_version():
    """Windows 版本号，用于 producer/engine 溯源。"""
    return platform.version() or platform.release() or "windows"


def parse_winocr_lines(raw_lines):
    """WinRT 行词结果 -> [{x0,y0,x1,y1,t,s}]，字间空格规则与行序同 tesseract 一致。"""
    lines = []
    for item in raw_lines or []:
        words = item.get("words") or []
        clean_words = []
        for w in words:
            t = str(w.get("t") or "").strip()
            if not t:
                continue
            try:
                x0 = float(w["x0"])
                y0 = float(w["y0"])
                x1 = float(w["x1"])
                y1 = float(w["y1"])
            except (KeyError, TypeError, ValueError):
                continue
            clean_words.append((x0, y0, x1, y1, t))
        if not clean_words:
            continue
        text = _join_words([w[4] for w in clean_words]).strip()
        if not text:
            continue
        lines.append({
            "x0": round(min(w[0] for w in clean_words), 1),
            "y0": round(min(w[1] for w in clean_words), 1),
            "x1": round(max(w[2] for w in clean_words), 1),
            "y1": round(max(w[3] for w in clean_words), 1),
            "t": text,
            "s": WINOCR_DEFAULT_CONF,
        })
    lines.sort(key=lambda L: (round(L["y0"] / 10.0), L["x0"]))
    return lines


class _WinOcrSession(object):
    """持久 PowerShell WinRT OCR 会话：避免逐页冷启动 PowerShell/.NET。"""

    def __init__(self, lang_tag, timeout=PAGE_TIMEOUT):
        self.lang_tag = lang_tag
        self.timeout = timeout
        self.ps = _find_powershell()
        if not self.ps:
            raise WinOcrError("找不到 powershell.exe")
        self._tmp = tempfile.mkdtemp(prefix="winocr-")
        self._ps1 = os.path.join(self._tmp, "worker.ps1")
        with open(self._ps1, "w", encoding="utf-8") as f:
            f.write(_WINOCR_WORKER_PS1)
        self.proc = None
        self._start()

    def _start(self):
        self.proc = subprocess.Popen(
            [self.ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", self._ps1, self.lang_tag],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        line = self._readline_timeout(30.0)
        if not line:
            err = ""
            try:
                if self.proc.poll() is not None and self.proc.stderr:
                    err = self.proc.stderr.read().strip()
            except Exception:
                pass
            self.close()
            raise WinOcrError("WinRT OCR 会话初始化失败%s" % ("：" + err if err else ""))
        try:
            info = json.loads(line)
        except ValueError as e:
            self.close()
            raise WinOcrError("WinRT OCR 握手输出非法：%s" % e)
        if not info.get("ready"):
            self.close()
            raise WinOcrError(info.get("error") or "WinRT OCR 不可用")

    def _readline_timeout(self, timeout):
        box = []
        def _read():
            try:
                box.append(self.proc.stdout.readline())
            except Exception:
                box.append("")
        t = threading.Thread(target=_read, daemon=True)
        t.start()
        t.join(timeout)
        if t.is_alive():
            return None
        return box[0] if box else ""

    def recognize(self, png_path):
        if self.proc is None or self.proc.poll() is not None:
            self._start()
        abs_p = os.path.abspath(png_path)
        try:
            self.proc.stdin.write(abs_p + "\n")
            self.proc.stdin.flush()
        except OSError as e:
            raise WinOcrError("WinRT OCR 写入路径失败：%s" % e)
        raw = self._readline_timeout(self.timeout)
        if raw is None:
            self._kill_proc()
            raise WinOcrError("WinRT OCR 超时（%.0f 秒）" % self.timeout)
        if not raw:
            self._kill_proc()
            raise WinOcrError("WinRT OCR 会话意外退出")
        try:
            res = json.loads(raw)
        except ValueError as e:
            raise WinOcrError("WinRT OCR 输出解析失败：%s" % e)
        if not res.get("ok"):
            raise WinOcrError(res.get("error") or "WinRT OCR 识别失败")
        return res

    def _kill_proc(self):
        if self.proc is not None:
            try:
                if self.proc.poll() is None:
                    self.proc.kill()
                self.proc.wait(timeout=3)
            except Exception:
                pass
            self.proc = None

    def close(self):
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.stdin.write("__QUIT__\n")
                self.proc.stdin.flush()
                self.proc.wait(timeout=3)
            except Exception:
                self._kill_proc()
        self.proc = None
        shutil.rmtree(self._tmp, ignore_errors=True)


_WINOCR_SESS = {}


def _close_all_winocr_sessions():
    for s in list(_WINOCR_SESS.values()):
        try:
            s.close()
        except Exception:
            pass
    _WINOCR_SESS.clear()


atexit.register(_close_all_winocr_sessions)


def _run_winocr(lang_tag, png_path, timeout=PAGE_TIMEOUT):
    """执行单页 WinRT OCR，返回 {"w", "h", "lines"}；异常时抛 WinOcrError。"""
    sess = _WINOCR_SESS.get(lang_tag)
    if sess is None:
        sess = _WinOcrSession(lang_tag, timeout=timeout)
        _WINOCR_SESS[lang_tag] = sess
    return sess.recognize(png_path)


def select_engine(engine="auto", lang="", exe="", tessdata=""):
    """选择第二 OCR 引擎：返回 'winocr' 或 'tesseract'。

    auto 模式：若显式传了 tesseract 专属参数（--exe / --tessdata），走 tesseract；
    否则 Windows 上若 WinRT 目标语言可用则优先 winocr，其余退回 tesseract。
    """
    eng = (engine or "auto").strip().lower()
    if eng == "winocr":
        return "winocr"
    if eng == "tesseract":
        return "tesseract"
    if exe or tessdata:
        return "tesseract"
    if os.name == "nt":
        installed = winocr_available_languages()
        if _match_winocr_lang(winocr_lang(lang), installed):
            return "winocr"
    return "tesseract"


def image_size(path):
    """取 PNG 宽高（像素）。只读 IHDR 的 24 字节，不解码整张图。

    实测本机页图 2047×3246、约 6MB；300 页 × 5 个进程都在解码大图只为拿两个整数
    不值当。非 PNG（理论上不会——我们只 glob *.png）才退回 PIL。
    """
    with open(path, "rb") as f:
        head = f.read(24)
    if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
        w, h = struct.unpack(">II", head[16:24])
        return int(w), int(h)
    from PIL import Image                  # 兜底：极少数情况（改名成 .png 的 jpg）
    with Image.open(path) as im:
        return im.size


# ---------------------------------------------------------------------------
# 单页工作单元
# ---------------------------------------------------------------------------

def work(exe, tessdata, lang, psm, version, job):
    """处理一页，返回 (页名, 是否成功, 行数, 错误描述)。

    所有异常都在这里吃掉并转成返回值：让异常穿过 imap_unordered 会把整个进程池
    拖死——某一页崩了，其余 299 页的成果也一起没了，正是要避免的「单页拖垮整批」。

    参数全部显式传入（不靠模块全局），因为 Windows 是 spawn：子进程重新 import
    本模块，父进程塞进去的全局变量它看不见。
    """
    png, dst_dir = job
    name = os.path.basename(png)
    tmpdir = tempfile.mkdtemp(prefix="ocr2-")
    try:
        tsv = _run_tesseract(exe, tessdata, lang, psm, png,
                             os.path.join(tmpdir, name), PAGE_TIMEOUT)
        lines = parse_tsv_to_lines(tsv)
        w, h = image_size(png)
        doc = pagedoc.stamp(
            {"name": name, "w": w, "h": h, "lines": lines},
            pagedoc.producer(PRODUCER, version),
            engine={"name": PRODUCER, "version": version, "lang": lang,
                    "psm": int(psm), "tessdata": tessdata},
        )
        pagedoc.write(os.path.join(dst_dir, name + ".json"), doc)
        return name, True, len(lines), ""
    except Exception as e:                  # noqa: BLE001 —— 故意兜住一切，见 docstring
        return name, False, 0, "%s: %s" % (type(e).__name__, e)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def work_winocr(lang_tag, version, job):
    """WinRT OCR 单页工作单元，返回 (页名, 是否成功, 行数, 错误描述)。"""
    png, dst_dir = job
    name = os.path.basename(png)
    try:
        res = _run_winocr(lang_tag, png, PAGE_TIMEOUT)
        lines = parse_winocr_lines(res.get("lines") or [])
        w = int(res.get("w") or 0)
        h = int(res.get("h") or 0)
        if not w or not h:
            w, h = image_size(png)
        doc = pagedoc.stamp(
            {"name": name, "w": w, "h": h, "lines": lines},
            pagedoc.producer(WINOCR_PRODUCER, version),
            engine={"name": WINOCR_PRODUCER, "version": version, "lang": lang_tag},
        )
        pagedoc.write(os.path.join(dst_dir, name + ".json"), doc)
        return name, True, len(lines), ""
    except Exception as e:                  # noqa: BLE001 —— 故意兜住一切
        return name, False, 0, "%s: %s" % (type(e).__name__, e)


# ---------------------------------------------------------------------------
# CLI / 主流程
# ---------------------------------------------------------------------------

def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="第二版 OCR：Windows 原生 WinRT OCR / Tesseract 5 → 每页行级 JSON")
    ap.add_argument("--src", default=SRC_DEFAULT, help="页图目录（pages/*.png）")
    ap.add_argument("--dst", default=DST_DEFAULT, help="输出目录（每页一个 JSON）")
    ap.add_argument("--engine", default="auto", choices=list(ENGINE_CHOICES),
                    help="第二 OCR 引擎：auto(Windows 原生优先，无则 tesseract) / winocr / tesseract")
    ap.add_argument("--procs", type=int, default=PROCS, help="进程数（1 = 不起进程池）")
    ap.add_argument("--lang", default=LANG, help="语言（tesseract 如 chi_sim；winocr 如 zh-Hans-CN 或 chi_sim）")
    ap.add_argument("--psm", type=int, default=PSM, help="tesseract 切页模式（3 = 自动）")
    ap.add_argument("--tessdata", default="",
                    help="tessdata 目录（默认自动探测 TESSDATA_PREFIX / <sys.prefix>/tessdata 等）")
    ap.add_argument("--exe", default="", help="tesseract 可执行文件（默认先找 PATH）")
    ap.add_argument("--force", action="store_true",
                    help="重跑已存在的页（换 --engine/--lang/--psm 重跑时必须加，"
                         "否则会被静默跳过，产物里的 engine 参数与实际不符）")
    ap.add_argument("--limit-pages", type=int, default=0,
                    help="只处理前 N 页（打样/调试用；0 = 全部）")
    return ap.parse_args(argv)


def run(a):
    """主流程，返回退出码；环境级错误直接 sys.exit（带人话说明）。

    检查顺序：引擎与语言包 → 源目录。前两个是环境问题，一次说清比
    让 300 页逐页失败强得多；源目录放最后，因为它是业务问题（先跑 render）。
    """
    chosen = select_engine(getattr(a, "engine", "auto"), a.lang, a.exe, a.tessdata)
    if chosen == "winocr":
        if os.name != "nt":
            sys.exit("winocr 仅支持 Windows 10/11；请改用 --engine tesseract。")
        want_tag = winocr_lang(a.lang)
        installed = winocr_available_languages()
        matched_tag = _match_winocr_lang(want_tag, installed)
        if not matched_tag:
            sys.exit(
                "Windows 原生 OCR 缺少语言 %s（已安装：%s）。\n"
                "  请在「Windows 设置 → 时间和语言 → 语言和区域」安装对应中文语言包（含 OCR 功能），\n"
                "  或改用 --engine tesseract。"
                % (want_tag, "、".join(installed) or "无")
            )
        version = winocr_version()
        wlang = matched_tag
    else:
        exe = find_exe(a.exe)
        if not exe:
            if a.exe:
                sys.exit("找不到 tesseract 可执行文件：--exe 指的 %s 不存在。\n"
                         "  装法：winget install UB-Mannheim.TesseractOCR" % a.exe)
            sys.exit("找不到 tesseract 可执行文件（PATH 上没有，默认位置 %s 也没有）。\n"
                     "  装法：winget install UB-Mannheim.TesseractOCR\n"
                     "  或用 --exe 指到 tesseract.exe。" % EXE_FALLBACK)
        version = tesseract_version(exe)
        tessdata = find_tessdata(a.tessdata, a.lang)
        if not tessdata:
            sys.exit(explain_no_tessdata(a.tessdata, a.lang))

    src, dst = a.src, a.dst
    procs = max(1, int(a.procs))
    files = sorted(glob.glob(os.path.join(src, "*.png")))
    if not files:
        sys.exit("源目录没有 PNG：%s（先跑 render 阶段）" % src)
    if a.limit_pages and a.limit_pages > 0:
        files = files[:a.limit_pages]      # 打样：只处理前 N 页
    os.makedirs(dst, exist_ok=True)

    if a.force:
        # 换了 engine/lang/psm/tessdata 重跑时旧产物必须作废：留着的话 todo 为空、
        # 什么都不做却报成功，而产物里的 engine 与实际参数不符（静默出错）。
        for f in files:
            out = os.path.join(dst, os.path.basename(f) + ".json")
            if os.path.exists(out):
                os.remove(out)
    todo = [f for f in files
            if not os.path.exists(os.path.join(dst, os.path.basename(f) + ".json"))]
    skipped = len(files) - len(todo)
    if not todo:
        print("全部 %d 页已存在结果，无需处理（--force 可重跑）" % len(files), flush=True)
        # 这条分支也要打 SUMMARY：上层（bookflow.py / 手工脚本）按这一行判结果，
        # 续跑时没有它就得去猜「是不是真的没活干」，只能拿退出码当唯一信号。
        sum_doc = (
            {"pages": 0, "ok": 0, "failed": 0, "skipped": len(files),
             "engine": WINOCR_PRODUCER, "version": version, "lang": wlang,
             "psm": None, "elapsed": 0.0}
            if chosen == "winocr"
            else {"pages": 0, "ok": 0, "failed": 0, "skipped": len(files),
                  "engine": PRODUCER, "version": version, "lang": a.lang,
                  "psm": int(a.psm), "elapsed": 0.0}
        )
        print("SUMMARY " + json.dumps(sum_doc, ensure_ascii=True), flush=True)
        return 0

    if chosen == "winocr":
        procs = min(procs, WINOCR_MAX_PROCS)
        print("总页 %d，待处理 %d，进程 %d，引擎 Windows 原生 OCR (%s)"
              % (len(files), len(todo), procs, wlang), flush=True)
    else:
        print("总页 %d，待处理 %d，进程 %d，引擎 tesseract，语言 %s，psm %d，tessdata %s"
              % (len(files), len(todo), procs, a.lang, int(a.psm), tessdata), flush=True)
    t0 = time.time()

    def consume(results):
        """收结果 + 打告警 + 每 20 页报进度。串行与进程池共用同一套统计。"""
        n_ok = n_bad = 0
        done = 0
        for name, good, n_lines, err in results:
            done += 1
            if good:
                n_ok += 1
            else:
                n_bad += 1
                # 一行告警就够：坏页的细节（哪一页、什么原因）全在行内，多了没人看。
                print("  告警：%s 识别失败，跳过这一页（%s）" % (name, err), flush=True)
            if done % PROGRESS_EVERY == 0 or done == len(todo):
                el = time.time() - t0
                print("  %d/%d  %.1fs  预计剩余 %.1fs"
                      % (done, len(todo), el, el / done * (len(todo) - done)), flush=True)
        return n_ok, n_bad

    jobs = [(f, dst) for f in todo]
    if chosen == "winocr":
        try:
            if procs <= 1:
                ok, failed = consume(work_winocr(wlang, version, job) for job in jobs)
            else:
                fn = functools.partial(work_winocr, wlang, version)
                with Pool(procs) as p:
                    ok, failed = consume(p.imap_unordered(fn, jobs, chunksize=2))
        finally:
            _close_all_winocr_sessions()
    else:
        if procs <= 1:
            # 串行：省掉 spawn 开销，也便于测试在同进程里 mock 掉 tesseract。
            ok, failed = consume(work(exe, tessdata, a.lang, a.psm, version, job)
                                 for job in jobs)
        else:
            fn = functools.partial(work, exe, tessdata, a.lang, a.psm, version)
            with Pool(procs) as p:
                ok, failed = consume(p.imap_unordered(fn, jobs, chunksize=2))

    elapsed = round(time.time() - t0, 1)
    summary = (
        {"pages": len(todo), "ok": ok, "failed": failed, "skipped": skipped,
         "engine": WINOCR_PRODUCER, "version": version, "lang": wlang,
         "psm": None, "elapsed": elapsed}
        if chosen == "winocr"
        else {"pages": len(todo), "ok": ok, "failed": failed, "skipped": skipped,
              "engine": PRODUCER, "version": version, "lang": a.lang,
              "psm": int(a.psm), "elapsed": elapsed}
    )
    # 机器可读的那一行强制 ASCII（与 textlayer.summary_line 同一条契约）：
    # 上层用 subprocess 捕获时，编码可能是 GBK，非 ASCII 会直接解码异常。
    print("SUMMARY " + json.dumps(summary, ensure_ascii=True), flush=True)

    if ok == 0:
        sys.exit("一页都没成功（%d 页全部失败）：不能当成「成功但没产物」收工，"
                 "先看上面的告警" % failed)
    if failed > FAIL_RATIO_MAX * len(todo):
        sys.exit("%d/%d 页识别失败（超过 %.0f%%），产物不可用：先看上面的告警"
                 % (failed, len(todo), FAIL_RATIO_MAX * 100))
    print("完成，用时 %.1f 秒（成功 %d 页，跳过已存在 %d 页）" % (elapsed, ok, skipped),
          flush=True)
    return 0


def main(argv=None):
    stdio.utf8_stdio()
    return run(parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
