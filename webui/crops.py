"""webui.crops — 路径安全解析与页图/行切片图裁剪。"""
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import decisions as dec  # noqa: E402
import jsonio            # noqa: E402
import paths             # noqa: E402


def _safe_rel(base, rel):
    """把相对路径解析到 base 之内；越界返回 None。"""
    if not rel:
        return None
    rel = str(rel).replace("\\", "/")
    if rel.startswith("/") or ":" in rel:
        return None
    p = os.path.abspath(os.path.join(base, rel))
    try:
        if os.path.commonpath([p, os.path.abspath(base)]) != os.path.abspath(base):
            return None
    except ValueError:
        return None
    return p


def crop_png(run_root, page, y0, height=None, pad=8, context=5, prefer_src=""):
    """按行 y0 从页图裁一条。找不到页图/页 JSON/行，返回 None + 原因。"""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None, "缺少 Pillow，无法裁图"
    work = paths.work_dir(run_root)
    pages = os.path.join(work, "pages")
    name = os.path.basename(str(page or ""))
    if not name.lower().endswith(".png"):
        name += ".png"
    img_p = _safe_rel(pages, name)
    if not img_p or not os.path.exists(img_p):
        m = re.search(r"(\d+)", name)
        cand = None
        if m and os.path.isdir(pages):
            want = int(m.group(1))
            for f in sorted(os.listdir(pages)):
                mm = re.search(r"(\d+)", f)
                if f.lower().endswith(".png") and mm and int(mm.group(1)) == want:
                    cand = os.path.join(pages, f)
                    break
        if not cand:
            return None, "找不到页图 %s" % name
        img_p = cand

    line = None
    lines = []
    search_dirs = []
    warn = ""
    args = None
    tl_mode = "verify"
    tl_dir = "ocr_text"
    try:
        import contextlib
        import bookflow
        from bookflow_lib.textlayer_ops import TEXTLAYER_DIR, active_dirs
        from webui.views import _bf_args
        tl_dir = TEXTLAYER_DIR
        # 选源参数必须与正文侧同源：views._bf_args 会读 manifest.params.text_layer，
        # 以前这里用 build_args() 固定 text_layer="verify"，--text-layer only 的书上
        # md 读 ocr_text、crop 却还能切出 ocr_layout 的行，证据栏与正文源分叉。
        args = _bf_args(run_root)
        tl_mode = getattr(args, "text_layer", "verify") or "verify"
        with contextlib.redirect_stdout(io.StringIO()):
            chosen = bookflow.ocr_dir(args)
        if chosen:
            search_dirs.append(os.path.basename(os.path.normpath(chosen)))
        search_dirs.extend(active_dirs(args))
    except (SystemExit, Exception) as e:
        # 选源失败绝不能静默：这条 except 以前是 pass，注入 ocr_dir 异常后 crop_png
        # 仍静默成功、why=""，等于退回硬编码顺序而无人知道。这里留痕（stderr 告警 +
        # 返回值 why 带原因），但仍用 textlayer_ops 的常量顺序兜底裁图，避免 WebUI
        # 切图直接 500。
        warn = "选源失败，已退回 textlayer_ops 常量顺序：%s" % (str(e).splitlines()[0] if str(e) else type(e).__name__)
        sys.stderr.write("警告：" + warn + "\n")
    # 兜底顺序只在选源失败（或未能得到任何候选目录）时启用：
    # 正常路径下 active_dirs(args) 已按 text_layer=only/off/verify 与 MinerU 引擎
    # 过滤出合法源，绝不能在后面无条件追加整份 OCR_DIRS 把隔离击穿。
    if warn or not search_dirs:
        try:
            from bookflow_lib.textlayer_ops import OCR_DIRS, MINERU_DIRS, uses_mineru
            fallback = MINERU_DIRS if (args is not None and uses_mineru(args)) else OCR_DIRS
        except (SystemExit, Exception):
            fallback = ("ocr_layout", "ocr_merged", "ocr_mineru", "ocr_text", "ocr_fix", "ocr")
        # 注意循环变量别复用上面的 name（页文件名）：否则后面 dec.page_path(d, name)
        # 会拿到目录名 "ocr" 而不是 "p-001.png"，直接报「页内 y0 附近没有行」。
        for dname in fallback:
            if dname not in search_dirs:
                search_dirs.append(dname)
    elif tl_mode != "only" and "ocr_mineru" not in search_dirs:
        # 历史 run 若 manifest 未记录 ocr_engine="mineru" 但用 ocr_mineru 生成了裁决，
        # 允许跨到非文字层引擎目录 ocr_mineru 查行，同时保持 --text-layer only/off 隔离。
        search_dirs.append("ocr_mineru")
    if prefer_src and os.path.basename(os.path.normpath(str(prefer_src))):
        ps = os.path.basename(os.path.normpath(str(prefer_src)))
        blocked = (not warn) and (
            (tl_mode == "only" and ps != tl_dir)
            or (tl_mode == "off" and ps == tl_dir)
        )
        if not blocked:
            search_dirs = [ps] + [s for s in search_dirs if s != ps]
    search_dirs = tuple(dict.fromkeys(search_dirs))
    best_match = None  # (dist, line, lines, doc)
    for src_dir in search_dirs:
        d = os.path.join(work, src_dir)
        if not os.path.isdir(d):
            continue
        try:
            lp = dec.page_path(d, name)
        except Exception:
            lp = None
        if not lp:
            continue
        try:
            cand_doc = jsonio.read(lp)
        except (ValueError, OSError):
            continue
        best, bestd = None, None
        for L in (cand_doc.get("lines") or []):
            try:
                d0 = abs(float(L.get("y0", 0)) - float(y0))
            except (TypeError, ValueError):
                continue
            if bestd is None or d0 < bestd:
                best, bestd = L, d0
        if best is not None and bestd is not None and bestd <= 2.0:
            if best_match is None or bestd < best_match[0]:
                best_match = (bestd, best, cand_doc.get("lines") or [], cand_doc)
            if bestd <= 0.05:
                break
    if best_match is None:
        return None, "页内 y0=%s 附近没有行" % y0
    _best_d, line, lines, doc = best_match

    try:
        im = Image.open(img_p)
    except OSError as e:
        return None, "打不开页图：%s" % e
    try:
        x0 = float(line.get("x0") or 0)
        x1 = float(line.get("x1") or im.width)
        ly0 = float(line.get("y0") or 0)
        ly1 = float(line.get("y1") or (ly0 + 40))
    except (TypeError, ValueError):
        return None, "行坐标不是数字"
    ordered = []
    for L in lines:
        try:
            ordered.append((float(L.get("y0") or 0), float(L.get("y1") or 0), L))
        except (TypeError, ValueError):
            continue
    ordered.sort(key=lambda t: t[0])
    try:
        idx = next(i for i, t in enumerate(ordered) if t[2] is line)
    except StopIteration:
        idx = None
    top, bot = ly0, ly1
    if idx is not None and context:
        lo = max(0, idx - context)
        hi = min(len(ordered) - 1, idx + context)
        top = min(top, ordered[lo][0])
        bot = max(bot, ordered[hi][1])

    im_w, im_h = im.size
    if (doc.get("producer") or {}).get("name") == "mineru":
        # 伪行是按块高等分的，目标字可能实际落在块内另一行。
        cx, cy = (x0 + x1) / 2, (ly0 + ly1) / 2
        boxes = (r for r in doc.get("regions") or []
                 if r["x0"] <= cx <= r["x1"] and r["y0"] <= cy <= r["y1"]
                 and r["y1"] - r["y0"] <= 0.45 * im_h)
        box = min(boxes, key=lambda r: (r["x1"] - r["x0"]) * (r["y1"] - r["y0"]), default=None)
        if box:
            top, bot = min(top, box["y0"]), max(bot, box["y1"])
    top = max(0, int(top) - pad)
    bot = min(im_h, int(bot) + pad)
    if height:
        try:
            h = max(20, int(float(height)))
            if h < bot - top:
                bot = top + h
        except (TypeError, ValueError):
            pass
    if idx is not None and context:
        left, right = 0, im_w
        for _a, _b, L in ordered[max(0, idx - context):idx + context + 1]:
            try:
                left = min(left, float(L.get("x0") or 0))
                right = max(right, float(L.get("x1") or im_w))
            except (TypeError, ValueError):
                continue
        left = max(0, int(left) - 40)
        right = min(im_w, int(right) + 40)
    else:
        left = max(0, int(x0) - 40)
        right = min(im_w, int(x1) + 40)
    if right <= left or bot <= top:
        return None, "裁剪区域为空"

    crop = im.crop((left, top, right, bot))
    try:
        draw = ImageDraw.Draw(crop)
        ry0 = int(ly0) - top - pad
        ry1 = int(ly1) - top + pad
        draw.rectangle([0, max(0, ry0), crop.width - 1, min(crop.height - 1, ry1)],
                       outline=(47, 107, 240), width=2)
    except Exception:
        pass
    scale = 2 if crop.width < 900 else 1
    if scale > 1:
        crop = crop.resize((crop.width * scale, crop.height * scale), Image.LANCZOS)
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    # 选源失败但兜底裁图成功时，why 仍带回告警文本：调用方可以据此提示/记录，
    # 不会被误当成「一切正常」。
    return buf.getvalue(), warn


def page_png(run_root, page, box=None):
    try:
        from PIL import Image
    except ImportError:
        return None, "缺少 Pillow"
    work = paths.work_dir(run_root)
    pages = os.path.join(work, "pages")
    name = os.path.basename(str(page or ""))
    p = _safe_rel(pages, name if name.lower().endswith(".png") else name + ".png")
    if not p or not os.path.exists(p):
        m = re.search(r"(\d+)", name)
        if m and os.path.isdir(pages):
            want = int(m.group(1))
            for f in sorted(os.listdir(pages)):
                mm = re.search(r"(\d+)", f)
                if f.lower().endswith(".png") and mm and int(mm.group(1)) == want:
                    p = os.path.join(pages, f)
                    break
    if not p or not os.path.exists(p):
        return None, "找不到页图"
    try:
        im = Image.open(p)
    except OSError as e:
        return None, "打不开页图：%s" % e
    if box:
        try:
            b = [int(float(x)) for x in str(box).split(",")]
            if len(b) == 4:
                im = im.crop((max(0, b[0]), max(0, b[1]),
                              min(im.width, b[2]), min(im.height, b[3])))
        except (TypeError, ValueError):
            pass
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue(), ""
