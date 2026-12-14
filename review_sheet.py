"""review_sheet — 待裁决队列 → 「一屏 N 条」竖拼对照图 + 索引 JSON（成对产物）。

## 为什么需要这个模块（实测，不是推演）

`runs/lacan/review/decisions.json` 里有 **1515 条**待裁决（verdict 分布：?716 / A505 / B294，
revision 2，source = ocr_fix(rapidocr-repair 3.10.0) vs ocr_tess(tesseract 5.4.0)），
但整本书**一张批量对照图都没有**。唯一的批量图生成器 make_review.py 只吃 audit.json
（list），喂 decisions.json 当场崩在 `hits[a.start:]`：

    KeyError: slice(0, None, None)

因为 decisions.json 顶层是 dict，`hits` 变成 dict 之后按下标切片就炸了（已实测复现）。
于是四本书的 report/review.png 全是从 audit 候选生成的——lacan 只有 27 条命中，
是**别人家的候选**，不是真正的待裁决队列。

单条切片（webui/server.py 的 crop_png，默认 context=5）实测 **2087x2452、168 KB/条**，
1515 条全拉约 250 MB；而且没有「第 N 张图第 k 条对应哪个 key」的映射文件，
模型答「3) B」之后无法安全回填。所以这里产出的**必须是成对产物**：

    <run>/report/review-0001.png   竖拼对照图（一屏 N 条，模型看图用）
    <run>/report/review-0001.json  索引（图上第 k 条 → 裁决 key 的唯一桥梁）

## 为什么 import webui/server.py 而不是复制一份裁图逻辑

裁图口径只能有一份：8px 横向、6px 纵向外扩，上下各带若干行上下文，目标行画一圈蓝框，
**而且它会按 y0 在 OCR 目录里重新找行、处理页图补零差异、竖屏窄条放大 2 倍**——
这些东西散落在 `webui/server.py:566 crop_png()` 的七十行里。复制一份的后果本项目已经
栽过两次（见 docs/MEMORY.md 里「抄一套顺序」的那几条）：两处口径一旦分叉，
WebUI 里看到的证据和拼图里的不是同一块，而退出码全程为 0。

`webui/server.py` 在 import 时没有副作用（只在 `__main__` 里 `serve()`），
所以 `sys.path.insert(0, webui/)` 后 `import server` 是安全的。

## 拼图参数是怎么定的（实测数字）

crop_png 默认 `context=5` 对拼图太大。用 lacan 的前 20 条实测（300dpi 页图 2087 宽）：

| 参数 | 单条尺寸 | 前 20 条拼成一张（1200 宽） |
|---|---|---|
| context=5 | 2087x2452 / 165 KB | **1200x14501**——一张图 1.4 万像素高，模型吃不下 |
| context=2 | 中位 2087x478（同上那条 2087x1796 / 114 KB） | 1200x7861 / 2758 KB |
| context=1 | 中位 2087x269（同上那条 2087x732 / 73 KB） | **1200x4878 / 1719 KB** |

所以本模块取 **context=1 + 统一缩放到 1200 宽**：

* context=1 给到目标行的上下各一行，判「己/已/巳」这类形近字时够看同段字形。
  再加就要按行数线性涨高度（实测 20 条 4878 → 7861 → 14501），而 lacan 全部 1515 条
  的行高实测 min/p50/p90/p99/max = 56/269/352/471/2728（p99 只有 471，最大那条是
  扉页横幅），多带的行基本是页面留白；
* 1200 宽是可读性与体积的折中：2087 宽的页图缩 ×0.575，单字从 60~80px 变 35~46px，
  靠出头与封口区分的字形仍然可辨；再窄就要牺牲字形了。

按 20 条一批，1515 条切成 **76 批**，实测**中位批次 1200x3801**、最小 2804、最大 4946
（第一段实测是 1200x4878，因为前 20 条正好含扉页那张横幅）。
模型一次看一张 1200x3800 的图、答 20 行，比逐条拉 20 次 165 KB 省 20 倍流量。

**索引里刻意不写生成时间**：同样的输入重跑要得到逐字节相同的索引，这样才能用
「文件没变」判断幂等（与 decisions.write() 同一个思路），回归测试也才好断言。

## 索引 schema（稳定；改动必须同步 README/docs/AGENT_CONTRACT.md 与 tests/test_review_sheet.py）

    {"schema": "bookflow.review_sheet", "schema_version": 1,
     "run": "runs/lacan",              # 相对仓库根的 run 路径
     "source": "decisions",            # decisions|audit|disagree（CLI 的 --from）
     "source_path": "review/decisions.json",
     "source_detail": {...},           # decisions.json 自己的 source 块（a/b 引擎身份）
     "revision": 2,                    # 裁决表被改过几次；非 decisions 来源为 null
     "only": "eyes", "batch": 1, "start": 0, "n": 20,
     "total": 1515,                    # **过滤后**总条数（--only 之后）
     "count": 20,                      # 本批真正画上图的条数
     "filter": {"kept": 1515, "dropped": {"same": 0, "unlocated": 0}},
     "sheet": {"path": "report/review-0001.png", "width": 1200, "height": 4878, "bytes": 1760142},
     "tiles": [{"no": 1, "key": "p-004.png@1775.1", "page": "p-004.png", "y0": 1775.1,
                "A": "...", "B": "...", "verdict": "?", "status": "pending",
                "crop": {"x0": 0, "y0": 40, "x1": 1200, "y1": 461}, "png": null}],
     "skipped": [{"at": 3, "key": "...", "page": "...", "y0": ..., "why": "..."}],
     "tile_png": {"exported": false, "reason": "..."}}

* `tiles[].no` 从 **1** 开始、**与图上画的红色编号一致**、顺序与裁决表一致；
  模型答「3) B」就是 `tiles[2].key`。编号连续（切不出来的不占号，进 skipped）。
* `tiles[].crop` 是这一条**在拼图上的像素位置**（左闭右开，sheet 坐标系）——
  要从大图里再单独裁出来时用它；它**不是**原始页图坐标（页图坐标由 page+y0 表达）。
* `skipped[].why` **必须非空**：定位不到就写清为什么，绝不像旧 make_review 那样静默
  continue（那是丢证据，本项目的头号禁忌）。`skipped[].at` 是它在本批窗口里的 1 基序号；
  skipped 的条目**没有图上编号**，所以刻意不叫 no。
* 索引里所有路径（`source_path` / `sheet.path` / `tiles[].png` / `out_dir`）都是
  **相对 run 根、正斜杠**：整个 run 目录搬走之后索引依然指得对。用 `--out-dir`
  指到 run 外面时会出现 `../` 开头的相对路径——那是如实记录，不是 bug。

## 用法

    python review_sheet.py --work runs/lacan --n 20 --json
    python review_sheet.py --work runs/lacan --list          # 只规划，不出图
    python review_sheet.py --work runs/lacan --start 20 --n 20
    python review_sheet.py --work runs/lacan --only noise
    python review_sheet.py --work runs/lacan --from audit --n 10

退出码：

* `0` 成功（文件已写）；
* `2` **切不出来**：没有可切的条目（空表 / --only 过滤后为 0 / start 越界）、
  找不到候选文件、坏 JSON、缺 Pillow——一律在 stderr 说清是哪一种，
  stdout 一个字节都不写（不让 agent 把半句话当 JSON 解析）；
* `1` **参数错**：--n/--start 非法、--work 目录不存在、argparse 自己不认的参数。

为什么 1 和 2 要分开：agent 看到 1 应当改命令，看到 2 应当去补环境或补数据。
混成一个码，这两种完全不同的处置就分不出来了。

`bookflow.py review` 只是本模块的参数翻译层（含 --list/--json 转发），不要在那里
再实现一遍批次计算。
"""
import argparse
import io
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import decisions as dec          # noqa: E402  裁决表读取/schema（唯一实现）
import jsonio                    # noqa: E402
import make_table as mt          # noqa: E402  classify()：需看字/噪声分类的唯一实现
import paths                     # noqa: E402
import runs                      # noqa: E402
import stdio                     # noqa: E402

SCHEMA = "bookflow.review_sheet"
SCHEMA_VERSION = 1

# 拼图宽度。1200 由实测定：2087 宽的 300dpi 页图缩到 0.575，单字仍有 35~46px
# （原图 60~80px），己/已/巳 这类靠出头与封口的差异在缩略后仍可辨；再窄就不行了。
SHEET_W = 1200
# crop_png 的上下文行数。1 = 目标行上下各一行，够参考同段字形；2 会让同一批 20 条的
# 拼图总高从 4781 涨到 7941（实测），多出来的基本是页面留白。
CONTEXT = 1

LABEL_H = 30      # 每条编号占的高度（22px 字 + 留白）。不画 A/B 正文：索引里有，别撑高拼图
PAD = 10          # 拼图上下留白


def _pillow():
    """取 PIL 三件套。缺 Pillow 时返回 (None, None, None)，由调用方给人话。

    不能 import 时就炸：`--list` 只是读 JSON 做规划，在没有 Pillow 的机器上
    （bookflow.py review 的规划分支）必须跑得通；直接抛 traceback 会把
    「缺一个可选图形依赖」变成「这个命令坏了」。
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None, None, None
    return Image, ImageDraw, ImageFont


_SERVER = None


def _server():
    """取 webui/server.py 模块（裁图规则的唯一实现，见模块头「为什么 import」）。"""
    global _SERVER
    if _SERVER is None:
        wd = os.path.join(HERE, "webui")
        if wd not in sys.path:
            sys.path.insert(0, wd)
        import server as _s
        _SERVER = _s
    return _SERVER


def _rel(root, path):
    """产物路径统一记成「相对 run 根、正斜杠」——索引要能跟着 run 目录一起搬走。"""
    try:
        r = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    except ValueError:            # Windows 跨盘符时 relpath 会抛，退回绝对路径（不猜）
        return os.path.abspath(path).replace("\\", "/")
    return r.replace("\\", "/")


def _run_id(root):
    """run 的人读标识：仓库内写 runs/<id>，仓库外写绝对路径（不猜）。"""
    repo = paths.repo_root()
    try:
        r = os.path.relpath(os.path.abspath(root), repo)
    except ValueError:
        return os.path.abspath(root).replace("\\", "/")
    if r.startswith(".."):
        return os.path.abspath(root).replace("\\", "/")
    return r.replace("\\", "/")


def _short(s, n=60):
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------------------------------------------------------------------------
# 输入来源
# ---------------------------------------------------------------------------

def _ocr_dir(root):
    """定位用的 OCR 目录：交给 server._apply_target 回答（它复用 bookflow.ocr_dir）。

    **不能自己按 ocr_fix/ocr_merged 硬排**：实测 run-lacan 没有 ocr_merged，
    layout 的真实正文源是 ocr_layout；顺序猜错就会出现「图取自一份目录、回填目标却是
    另一份」，而两边退出码都是 0。这里直接用那个「唯一有权回答正文源是谁」的函数。
    """
    # 必须同时接住 SystemExit：bookflow.ocr_dir() 找不到可用目录时是 sys.exit()，
    # 而它继承 BaseException，只写 except Exception 会让「选源失败」直接掀掉本进程。
    # 还要吞掉 stdout：ocr_dir 会打印「OCR 源: ...」，在 --json 模式下那就是往
    # 机器可读的 stdout 里掺中文行（实测 bookflow.py status 就踩过同样的坑）。
    import contextlib
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            d = _server()._apply_target(root)[0]
    except (SystemExit, Exception):   # 选源链路任何失败都退化成「不知道」，绝不猜
        return ""
    return d or ""


def _candidate_path(root, source):
    """按来源找候选文件：decisions.json / report/audit.json / report/disagree*.json。

    disagree 优先取 dual（两引擎对打的完整输出），没有才退到单文件；
    两个都没有时返回默认路径，交由 load_doc 报「找不到」而不是在这里猜。
    """
    if source == "decisions":
        return paths.decisions_path(root)
    rep = paths.report_dir(root)
    if source == "audit":
        return os.path.join(rep, "audit.json")
    # 三份候选都可能是 "--from disagree" 想要的，按「证据强度」排：
    #   disagree.dual.json = 两个独立引擎对打（最强的识别错误证据）
    #   disagree.json      = stage_disagree 的单次输出
    #   verify.json        = 文字层 × OCR 对账（stage_verify 的产物）
    for n in ("disagree.dual.json", "disagree.json", "verify.json"):
        p = os.path.join(rep, n)
        if os.path.exists(p):
            return p
    return os.path.join(rep, "disagree.json")


def load_doc(root, source):
    """读一份候选来源并归一成 decisions 文档。返回 (doc, path, err)。

    **一律走项目的读取层**：decisions 走 `dec.read()`（内部走 jsonio，并处理「文件里
    直接是队列列表」的老格式）；audit/disagree 走 `dec.load_any()`——那是三路候选归一成
    同一 schema 的唯一实现，自己 json.load + 拼字段等于再抄一份。

    坏 JSON / 权限失败都退化成 (None, path, 人话)，**不吞成空列表**：
    空列表会被上层当成「这本书没有待裁决」，那正是静默出错。
    """
    p = _candidate_path(root, source)
    if not p or not os.path.exists(p):
        return None, p, ("找不到候选文件 %s（来源 %s）。"
                         "decisions 来源要先跑：python bookflow.py decisions --work <run>"
                         % (_rel(root, p) if p else "（无）", source))
    try:
        if source == "decisions":
            doc = dec.read(p)
        elif source == "audit":
            rs = os.path.join(paths.report_dir(root), "report.json")
            doc = dec.load_any(p, kind="audit",
                               report=rs if os.path.exists(rs) else None,
                               ocr_dir=_ocr_dir(root))
        else:
            doc = dec.load_any(p, kind="disagree")
    except (OSError, ValueError) as e:
        return None, p, "读不出 %s：%s（坏 JSON 或没有读权限，不做任何猜测）" \
            % (_rel(root, p), e)
    except Exception as e:       # from_audit 会碰 jieba / 页文件，任何异常都要给人话
        return None, p, "归一 %s 时出错：%s: %s" % (_rel(root, p), type(e).__name__, e)
    if not isinstance(doc, dict) or not isinstance(doc.get("decisions"), list):
        return None, p, "%s 归一后不是裁决表（缺 decisions 列表）" % _rel(root, p)
    return doc, p, ""


def _match_by(entry, spec):
    """按归属过滤条目：none / agent / rule / human / 精确值。"""
    eb = (entry.get("by") or "").strip()
    if spec == "none":
        return not eb
    if spec == "agent":
        return eb.startswith("agent:") or eb.startswith("agent/")
    if spec == "rule":
        return eb.startswith("rule:")
    if spec == "human":
        return bool(eb) and not (eb.startswith("agent:") or eb.startswith("agent/") or eb.startswith("rule:"))
    return eb == spec


def filter_entries(doc, only, pending=False, group="", by=""):
    """按 --only / --pending / --group / --by 过滤，返回 (kept, dropped)。

    分类口径**只能有一份**：`make_table.classify()`——它区分 eyes（差异含汉字，必须看
    原图）/ noise（纯标点空白）/ unlocated（没有 A/B 或没有 y0）/ same（没有差异）。
    实测 lacan 1515 条全是 eyes；audit 来源则会有 noise 与 unlocated。

    被过滤掉的条数**必须报出来**（index.filter.dropped）：静默丢掉条目是最坏的形态，
    而 --only eyes 本来就该让人知道「有几条 noise 没进去」，而不是假装世界只有 eyes。
    注意 unlocated 在 make_table 里「不受 --only 过滤」，但**这里必须过滤掉**：
    没有 y0 的条目根本切不出图，留着只会变成一堆 skipped 把真条目挤出一屏。
    """
    kept, dropped = [], {}
    want_group = (group or "").strip()
    want_by = (by or "").strip()
    for e in doc.get("decisions") or []:
        kind = mt.classify(e)
        if kind == "same":
            dropped["same"] = dropped.get("same", 0) + 1
            continue
        if only != "all" and kind != only:
            dropped[kind] = dropped.get(kind, 0) + 1
            continue
        if pending and not ((e.get("verdict") or "?") == "?" and (e.get("status") or "pending") == "pending"):
            dropped["judged"] = dropped.get("judged", 0) + 1
            continue
        if want_group and mt.group_of(e) != want_group:
            dropped["other_group"] = dropped.get("other_group", 0) + 1
            continue
        if want_by and not _match_by(e, want_by):
            dropped["other_by"] = dropped.get("other_by", 0) + 1
            continue
        kept.append(e)
    return kept, dropped


# ---------------------------------------------------------------------------
# 单条切片
# ---------------------------------------------------------------------------

def _key_of(e):
    """条目的稳定主键：优先用表里的 key（含 #n 去重后缀），没有才现算。"""
    k = e.get("key")
    if k:
        return k
    return dec.key_of(e.get("page"), e.get("y0"))


def crop_tile(root, e, prefer_src=""):
    """切一条，返回 (PIL.Image, "") 或 (None, why)。

    y0 缺失是最常见的定位失败（audit 跨行词、以及 --only all 里的 unlocated 条目）。
    先判 y0 再调 crop_png：直接调也能失败，但理由会变成「页内 y0=None 附近没有行」，
    看不出根因是「这条压根没有坐标」——那正是本项目最怕的「原因说不清」。
    """
    page = e.get("page")
    y0 = e.get("y0")
    if not page:
        return None, "条目没有 page 字段"
    if y0 is None:
        return None, "没有 y0（定位不到这一行，note=%s）" % _short(e.get("note") or "无")
    png, why = _server().crop_png(root, page, y0, height=None, context=CONTEXT,
                                  prefer_src=prefer_src)
    if not png:
        return None, why or "crop_png 没给原因"
    Image = _pillow()[0]
    try:
        return Image.open(io.BytesIO(png)).convert("RGB"), ""
    except Exception as ex:       # 坏 PNG 头 / 截断文件
        return None, "切片图解不开：%s: %s" % (type(ex).__name__, ex)


def _font(ImageFont):
    """编号字体：优先用带 size 参数的默认字体，老版 Pillow 退化为点阵默认字体。

    编号是 ASCII（"12)"），点阵默认字体也画得出来，所以**不去找系统里的中文字体**——
    少一个「这台机器上有没有 msyh.ttc」的环境依赖，跨平台也不会画出豆腐块。
    """
    try:
        return ImageFont.load_default(size=22)
    except (TypeError, AttributeError):
        try:
            return ImageFont.load_default()
        except Exception:
            return None


def _save_png(path, img):
    """PNG 也走「先落 .tmp 再 rename」：中途崩溃不留半张图给模型看。"""
    tmp = path + ".tmp"
    img.save(tmp, format="PNG", optimize=True)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# 出图 + 索引
# ---------------------------------------------------------------------------

def build_sheet(root, kept, start, n, only, source, doc, src_path, out_dir,
                export_tiles=False):
    """切一批并出图，返回 (index, err)。err 非空表示这一批一条都没切出来。

    **顺序即编号**：tiles 的顺序 = kept 的顺序 = decisions.json 的顺序，
    切不出来的不占号（进 skipped），所以「图上第 k 个红色编号」永远等于 tiles[k-1]。
    """
    total = len(kept)
    if start < 0:
        return None, "参数错：--start 不能为负（%d）" % start
    if n < 1:
        return None, "参数错：--n 必须 >= 1（%d）" % n
    if start >= total:
        return None, ("start=%d 超出可切条目总数 %d（--only %s 过滤后），"
                      "没有可切的条目" % (start, total, only))
    window = kept[start:start + n]

    Image, ImageDraw, ImageFont = _pillow()
    if Image is None:
        return None, "缺少 Pillow，无法出图（pip install Pillow）"

    prefer_src = ((doc.get("source") or {}).get("a") or "") if isinstance(doc, dict) else ""
    skipped, imgs = [], []
    for i, e in enumerate(window):
        img, why = crop_tile(root, e, prefer_src=prefer_src)
        if img is None:
            skipped.append({"at": i + 1, "key": _key_of(e), "page": e.get("page"),
                            "y0": e.get("y0"), "why": why})
            continue
        imgs.append((e, img))

    if not imgs:
        return None, ("这一批 %d 条一条都没切出来：%s"
                      % (len(window),
                         "；".join(s["why"] for s in skipped[:3]) or "未知原因"))

    batch = start // n + 1
    # 逐条缩到同一宽度：宽度统一模型才好按「第几条」数行；高度按比例，绝不拉伸字形
    scaled = []
    for e, img in imgs:
        w = img.width or 1
        h = max(1, int(round(img.height * SHEET_W / float(w))))
        scaled.append((e, img.resize((SHEET_W, h), Image.LANCZOS)))

    height = PAD * 2 + sum(LABEL_H + s.height for _e, s in scaled)
    canvas = Image.new("RGB", (SHEET_W, height), "white")
    dr = ImageDraw.Draw(canvas)
    font = _font(ImageFont)
    y = PAD
    tiles = []
    for i, (e, s) in enumerate(scaled):
        dr.text((8, y + 4), "%d)" % (i + 1), fill=(200, 0, 0), font=font)
        y += LABEL_H
        # 分隔线：相邻两条的裁图都是白底，不画线时边界只能靠肉眼猜
        dr.line([(0, y), (SHEET_W, y)], fill=(210, 210, 210), width=1)
        canvas.paste(s, (0, y))
        tile = {
            "no": i + 1,
            "key": _key_of(e),
            "page": e.get("page"),
            "y0": e.get("y0"),
            "A": e.get("A") or "",
            "B": e.get("B") or "",
            "verdict": e.get("verdict") or "?",
            "status": e.get("status") or "pending",
            "group": mt.group_of(e),
            "level": e.get("level") or "L1",
            "need_line_confirm": bool(e.get("need_line_confirm")),
            "occ": e.get("occ"),
            "by": e.get("by"),
            "note": e.get("note") or "",
            "crop": {"x0": 0, "y0": y, "x1": SHEET_W, "y1": y + s.height},
            "png": None,
        }
        tiles.append(tile)
        y += s.height

    os.makedirs(out_dir, exist_ok=True)
    png_path = os.path.join(out_dir, "review-%04d.png" % batch)
    _save_png(png_path, canvas)
    size = os.path.getsize(png_path)

    tile_png = {"exported": False,
                "reason": "默认不导出单条切片：1515 条 × 73 KB（原生 2087 宽）≈ 110 MB，"
                          "而一批拼图才约 1.1 MB。要看单条高清用 --tiles，"
                          "或 GET /api/runs/{id}/crop?context=1"}
    if export_tiles:
        tdir = os.path.join(out_dir, "review-%04d-tiles" % batch)
        os.makedirs(tdir, exist_ok=True)
        for t in tiles:
            c = t["crop"]
            node = canvas.crop((c["x0"], c["y0"], c["x1"], c["y1"]))
            _save_png(os.path.join(tdir, "%02d.png" % t["no"]), node)
            t["png"] = _rel(root, os.path.join(tdir, "%02d.png" % t["no"]))
        tile_png = {"exported": True}

    index = {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "run": _run_id(root),
        "source": source,
        "source_path": _rel(root, src_path),
        "source_detail": (doc.get("source") if isinstance(doc.get("source"), dict) else None),
        "revision": dec.revision_of(doc) if source == "decisions" else None,
        "only": only,
        "batch": batch,
        "start": start,
        "n": n,
        "total": total,
        "count": len(tiles),
        "sheet": {"path": _rel(root, png_path), "width": canvas.width,
                  "height": canvas.height, "bytes": size},
        "tiles": tiles,
        "skipped": skipped,
        "tile_png": tile_png,
    }
    return index, ""


def plan(root, kept, n, only, source, out_dir, doc, src_path):
    """--list 的规划结果（不出图、不建目录）：总条数 / 批数 / 每批起止 key / 已出几批。"""
    total = len(kept)
    batches = []
    for s in range(0, total, n):
        chunk = kept[s:s + n]
        png = os.path.join(out_dir, "review-%04d.png" % (s // n + 1))
        batches.append({"batch": s // n + 1, "start": s, "n": len(chunk),
                        "first": _key_of(chunk[0]), "last": _key_of(chunk[-1]),
                        "png_exists": os.path.exists(png)})
    return {
        "schema": SCHEMA + ".plan",
        "schema_version": SCHEMA_VERSION,
        "run": _run_id(root),
        "source": source,
        "source_path": _rel(root, src_path),
        "revision": dec.revision_of(doc) if source == "decisions" else None,
        "only": only,
        "n": n,
        "total": total,
        "batches": batches,
        "existing": sum(1 for b in batches if b["png_exists"]),
        "out_dir": _rel(root, out_dir),
    }


# ---------------------------------------------------------------------------
# P1 回复解析（文本/JSON + 索引 JSON -> judge 可直接吃的 updates JSON）
# ---------------------------------------------------------------------------

_REPLY_LINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(\d+)\s*[)\].:：、]\s*(A|B|C|\?|待定|跳过|skip)\b(.*)$",
    re.IGNORECASE,
)


def _extract_c_replacement(tail):
    """从 `3) C 原字是「…」` 或 `3) C 整行文本` 提取替换整行与备注。"""
    s = (tail or "").strip().lstrip(":：=-—").strip()
    if not s:
        return "", ""
    m = re.match(r"^(?:原字[是为]?|替换为|整行(?:[是为]|内容)?)\s*[：:=]?\s*(.+)$", s)
    if m:
        s = m.group(1).strip()
    q = re.match(r"^[「『\"']([^」』\"']+)[」』\"'](.*)$", s)
    if q:
        return q.group(1).strip(), q.group(2).strip(" ；;，,。.")
    return s.strip(), ""


def parse_replies(sheet_index, raw_text):
    """把 PROMPTS.md P1 风格文本或 JSON 回复解析成 judge/POST /decisions 可消费的结构。

    强守卫：
    - need_line_confirm=True 的条目不允许靠 A/B 直接通过，自动降级为 ? + level=L3 并警告；
    - verdict=C 时若替换文本长度不足原行 A 的一半（且 A>=6），发出词片段警告；
    - 序号越界、重复且冲突、verdict=C 缺替换文本一律进 errors（ok=False）。
    """
    tiles = (sheet_index or {}).get("tiles") or []
    by_no = {}
    by_key = {}
    for t in tiles:
        if isinstance(t, dict):
            if "no" in t:
                by_no[int(t["no"])] = t
            if t.get("key"):
                by_key[t["key"]] = t

    updates_map = {}
    order = []
    errors = []
    warnings = []
    unparsed = []

    def _record(t, no_label, verdict_raw, repl_raw, note_raw):
        v_up = str(verdict_raw or "").strip().upper()
        if v_up in ("?", "待定", "跳过", "SKIP"):
            v = "?"
        elif v_up in ("A", "B", "C"):
            v = v_up
        else:
            errors.append("第 %s 条（%s）：不支持的判定 %r" % (no_label, t["key"], verdict_raw))
            return

        repl = (repl_raw or "").strip() if v == "C" else None
        note = (note_raw or "").strip()
        level = None

        if v in ("A", "B") and t.get("need_line_confirm"):
            v = "?"
            level = "L3"
            msg = "第 %s 条（%s）标记了 need_line_confirm，禁止 A/B 自动选边，已降级为 ? + L3" % (
                t.get("no", no_label), t["key"])
            warnings.append(msg)
            note = ("整行替换待确认（已降级 L3）" + ("；" + note if note else ""))

        if v == "C":
            if not repl:
                errors.append("第 %s 条（%s）：判定 C 但缺少替换整行内容" % (t.get("no", no_label), t["key"]))
                return
            a_text = t.get("A") or ""
            if len(a_text) >= 6 and len(repl) < max(2, int(len(a_text) * 0.5)):
                warnings.append(
                    "第 %s 条（%s）：C 替换文本较短（%d 字 vs 原行 %d 字），请确认是整行而非词片段"
                    % (t.get("no", no_label), t["key"], len(repl), len(a_text)))

        upd = {"key": t["key"], "verdict": v}
        if repl is not None:
            upd["replacement"] = repl
        if level:
            upd["level"] = level
        if note:
            upd["note"] = note

        prev = updates_map.get(t["key"])
        if prev is not None:
            if prev.get("verdict") != upd.get("verdict") or prev.get("replacement") != upd.get("replacement"):
                errors.append("第 %s 条（%s）：重复回复且判定不一致" % (t.get("no", no_label), t["key"]))
            return
        updates_map[t["key"]] = upd
        order.append(t["key"])

    stripped = (raw_text or "").lstrip()
    parsed_json = False
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            obj = json.loads(raw_text)
            parsed_json = True
        except json.JSONDecodeError:
            parsed_json = False
        if parsed_json:
            items = obj if isinstance(obj, list) else (
                obj.get("updates") if isinstance(obj, dict) and isinstance(obj.get("updates"), list)
                else (obj.get("items") if isinstance(obj, dict) and isinstance(obj.get("items"), list) else None)
            )
            if items is None:
                errors.append("JSON 输入必须是数组，或含 updates/items 列表的对象")
            else:
                for idx_i, it in enumerate(items, 1):
                    if not isinstance(it, dict):
                        errors.append("JSON 第 %d 项不是对象" % idx_i)
                        continue
                    t = None
                    if "no" in it and it["no"] is not None:
                        try:
                            t = by_no.get(int(it["no"]))
                        except (TypeError, ValueError):
                            t = None
                    if t is None and it.get("key"):
                        t = by_key.get(it["key"])
                    if t is None:
                        errors.append("找不到对应切片条目：no=%r key=%r" % (it.get("no"), it.get("key")))
                        continue
                    _record(t, it.get("no", t.get("no")), it.get("verdict"),
                            it.get("replacement"), it.get("note") or it.get("reason") or "")

    if not parsed_json:
        for line in (raw_text or "").splitlines():
            s = line.strip()
            if not s or s.startswith("```") or s.startswith("#") or s == "---":
                continue
            m = _REPLY_LINE_RE.match(s)
            if not m:
                unparsed.append(s)
                continue
            no = int(m.group(1))
            t = by_no.get(no)
            if t is None:
                errors.append("序号越界：图索引里没有第 %d 条（共 %d 条）" % (no, len(tiles)))
                continue
            v_raw = m.group(2)
            tail = (m.group(3) or "").strip()
            if v_raw.upper() == "C":
                repl, extra = _extract_c_replacement(tail)
                _record(t, no, v_raw, repl, extra)
            else:
                _record(t, no, v_raw, None, tail.lstrip(":：=-— ").strip())

    if unparsed:
        warnings.append("有 %d 行回复未能匹配 `序号) A/B/C/待定` 格式" % len(unparsed))

    return {
        "schema": SCHEMA + ".replies",
        "schema_version": SCHEMA_VERSION,
        "run": (sheet_index or {}).get("run"),
        "revision": (sheet_index or {}).get("revision"),
        "base_revision": (sheet_index or {}).get("revision"),
        "updates": [updates_map[k] for k in order],
        "count": len(order),
        "warnings": warnings,
        "errors": errors,
        "unparsed": unparsed,
        "ok": len(errors) == 0,
    }


def parse_cli(argv=None):
    """解析 P1 回复并输出 judge 可消费的 JSON。退出码：0 成功 / 1 参数或解析错。"""
    stdio.utf8_stdio()
    ap = argparse.ArgumentParser(
        prog="review_sheet.py parse",
        description="把模型 P1 回复文本/JSON 结合 review-XXXX.json 索引转成 judge 提交 JSON")
    ap.add_argument("--sheet", required=True, help="review-XXXX.json 索引文件路径")
    ap.add_argument("--input", dest="input_file", default="-",
                    help="模型回复文本或 JSON 路径（默认 - 从 stdin 读）")
    ap.add_argument("--out", default="", help="输出 JSON 路径（留空输出到 stdout）")
    ap.add_argument("--json", dest="as_json", action="store_true",
                    help="仅输出 JSON（与默认等价，兼容统一参数习惯）")
    try:
        a = ap.parse_args(argv)
    except SystemExit as ex:
        return 0 if ex.code in (0, None) else 1

    try:
        sheet_index = jsonio.read(a.sheet)
    except (OSError, ValueError) as e:
        sys.stderr.write("读不出索引文件 %s：%s\n" % (a.sheet, e))
        return 1
    if not isinstance(sheet_index, dict) or not isinstance(sheet_index.get("tiles"), list):
        sys.stderr.write("%s 不是有效的 review_sheet 索引（缺 tiles 列表）\n" % a.sheet)
        return 1

    try:
        if a.input_file == "-":
            raw = sys.stdin.read()
        else:
            with open(a.input_file, "r", encoding="utf-8") as f:
                raw = f.read()
    except OSError as e:
        sys.stderr.write("读不出回复文件 %s：%s\n" % (a.input_file, e))
        return 1

    res = parse_replies(sheet_index, raw)
    for w in res["warnings"]:
        sys.stderr.write("  ！%s\n" % w)
    for err in res["errors"]:
        sys.stderr.write("  ！错误：%s\n" % err)

    if a.out:
        jsonio.write(a.out, res, indent=1)
        if a.as_json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            print("已解析 %d 条判定 -> %s（warnings=%d, errors=%d）"
                  % (res["count"], a.out, len(res["warnings"]), len(res["errors"])))
    else:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["ok"] else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    """返回退出码：0 成功 / 2 没有可切的条目 / 1 参数错。"""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "parse":
        return parse_cli(raw_argv[1:])

    stdio.utf8_stdio()
    ap = argparse.ArgumentParser(
        prog="review_sheet.py",
        description="待裁决队列 -> 一屏 N 条的竖拼对照图 + 索引 JSON（成对产物）")
    ap.add_argument("--work", default="", help="工作目录（run id 或目录路径）")
    ap.add_argument("--from", dest="source", default="decisions",
                    choices=["decisions", "audit", "disagree"],
                    help="候选来源：decisions=裁决表（默认）/ audit=词表候选 / disagree=分歧")
    ap.add_argument("--only", default="eyes", choices=["eyes", "noise", "all"],
                    help="按差异类型过滤（口径来自 make_table.classify）")
    ap.add_argument("--pending", action="store_true",
                    help="只保留未裁决条目（verdict=='?' 且 status=='pending'）")
    ap.add_argument("--group", default="",
                    help="只保留指定错字对分组（如 已→己）")
    ap.add_argument("--by", default="",
                    help="按归属过滤（none / agent / rule / human / 具体名字）")
    ap.add_argument("--start", type=int, default=0, help="从第几条开始（0 基）")
    ap.add_argument("--n", type=int, default=20, help="这一批切多少条（默认 20）")
    ap.add_argument("--out-dir", default="", help="产物目录（默认 <run>/report）")
    ap.add_argument("--json", dest="as_json", action="store_true",
                    help="stdout 只输出索引 JSON（进度走 stderr）")
    ap.add_argument("--list", dest="list_only", action="store_true",
                    help="只打印批次规划，不出图（agent 用来规划）")
    ap.add_argument("--tiles", action="store_true",
                    help="额外把每条单独导出成 png（体积约翻倍，见 tile_png.reason）")
    # argparse 参数错时默认 exit(2)，会和本文件的「2=没有可切的条目」撞语义，
    # 所以接住 SystemExit 一律映射成 1（用法错误）；说明已由 argparse 打到 stderr。
    try:
        a = ap.parse_args(raw_argv)
    except SystemExit as ex:
        # 只有「用法错误」才映射成 1；--help 是正常退出（code 0），不能也给 1，
        # 否则脚本里 `review_sheet.py --help` 会被当成失败。
        return 0 if ex.code in (0, None) else 1

    if a.n < 1:
        sys.stderr.write("参数错：--n 必须 >= 1（现在是 %d）\n" % a.n)
        return 1
    if a.start < 0:
        sys.stderr.write("参数错：--start 不能为负（现在是 %d）\n" % a.start)
        return 1

    root = a.work
    if not os.path.isdir(root):
        # 兼容裸书名（如 lacan -> runs/lacan），与 status.py / lease.py 同口径：
        # 先按 run id 解析，找不到且不含路径分隔符时再补 runs/ 前缀。
        cand = runs.resolve(a.work) or ""
        if (not cand or not os.path.isdir(cand)) and "/" not in a.work and "\\" not in a.work:
            cand = runs.resolve("runs/" + a.work) or ""
        root = cand
    if not root or not os.path.isdir(root):
        sys.stderr.write("参数错：找不到工作目录 %r（--work 给 run id 或目录路径，"
                         "如 runs/lacan；run id 是相对仓库根的路径，不是书名）\n" % a.work)
        return 1
    root = os.path.abspath(root)

    if not a.list_only and _pillow()[0] is None:
        sys.stderr.write("缺少 Pillow，无法出图（pip install Pillow）。"
                         "只想看批次规划可以加 --list（它不需要 Pillow）。\n")
        return 2

    doc, src_path, err = load_doc(root, a.source)
    if err:
        sys.stderr.write(err + "\n")
        return 2

    kept, dropped = filter_entries(doc, a.only, pending=a.pending, group=a.group, by=a.by)
    filt = {"kept": len(kept), "dropped": dropped}
    filters_meta = {"only": a.only, "pending": bool(a.pending),
                    "group": a.group or "", "by": a.by or ""}
    if not kept:
        sys.stderr.write("没有可切的条目：%s 里 --only %s 过滤后为 0 条"
                         "（原始 %d 条，被过滤：%s）\n"
                         % (_rel(root, src_path), a.only,
                            len(doc.get("decisions") or []),
                            "、".join("%s=%d" % (k, v) for k, v in sorted(dropped.items()))
                            or "无"))
        return 2

    # --list 只规划就**不建目录、不写文件**：它可能被 agent 高频调用（每轮问一次
    # 「还剩几批」），顺手建一堆空 report/ 目录等于给这本书留下假象。
    out_dir = (a.out_dir or paths.report_dir(root, create=not a.list_only))
    if a.out_dir and not a.list_only:
        os.makedirs(out_dir, exist_ok=True)

    if a.list_only:
        p = plan(root, kept, a.n, a.only, a.source, out_dir, doc, src_path)
        p["filter"] = filt
        p["filters"] = filters_meta
        if a.as_json:
            print(json.dumps(p, ensure_ascii=False))
        else:
            print("run       : %s（%s 布局）" % (p["run"], paths.layout_of(root)))
            print("来源      : %s  %s  revision=%s"
                  % (p["source"], p["source_path"], p["revision"]))
            print("总条数    : %d（--only %s 过滤后；被过滤 %s）"
                  % (p["total"], p["only"],
                     "、".join("%s=%d" % (k, v) for k, v in sorted(dropped.items())) or "无"))
            print("每批      : %d 条 → 共 %d 批（已生成 %d 批）"
                  % (p["n"], len(p["batches"]), p["existing"]))
            print("产物目录  : %s" % p["out_dir"])
            for b in p["batches"]:
                print("  第 %2d 批  start %-6d n %-3d %s .. %s%s"
                      % (b["batch"], b["start"], b["n"], b["first"], b["last"],
                         "  [已存在]" if b["png_exists"] else ""))
        return 0

    index, err = build_sheet(root, kept, a.start, a.n, a.only, a.source, doc,
                             src_path, out_dir, export_tiles=a.tiles)
    if err:
        sys.stderr.write(err + "\n")
        return 2
    index["filter"] = filt
    index["filters"] = filters_meta
    # 索引**最后**落盘：索引里记了 png 的字节数，反过来先写索引会让
    # 「索引存在但图没有」成为可能，agent 按索引去读图就会炸。
    idx_path = os.path.join(out_dir, "review-%04d.json" % index["batch"])
    jsonio.write(idx_path, index, indent=1)

    if a.as_json:
        print(json.dumps(index, ensure_ascii=False))
    else:
        print("写出 %s（第 %d 批，%d 条，%dx%d，%.0f KB）"
              % (index["sheet"]["path"], index["batch"], index["count"],
                 index["sheet"]["width"], index["sheet"]["height"],
                 index["sheet"]["bytes"] / 1024.0))
        print("索引 %s" % _rel(root, idx_path))
        for t in index["tiles"]:
            print("  %2d) [%s] %s  %s | %s"
                  % (t["no"], t["verdict"], t["key"],
                     _short(t["A"], 28), _short(t["B"], 28)))
        for s in index["skipped"]:
            sys.stderr.write("  ！第 %d 条没切出来：%s —— %s\n"
                             % (s["at"], s["key"], s["why"]))
        if a.start + a.n < len(kept):
            print("下一批：--start %d --n %d" % (a.start + a.n, a.n))
    return 0


if __name__ == "__main__":
    sys.exit(main())
