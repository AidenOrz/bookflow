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
import page_id           # noqa: E402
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
    raw_page = str(page or "").replace("\\", "/")
    if "/" in raw_page or ":" in raw_page:
        return None, "找不到页图 %s" % raw_page
    name = os.path.basename(raw_page)
    if not name.lower().endswith(".png"):
        name += ".png"
    if not _safe_rel(pages, name):
        return None, "找不到页图 %s" % name
    img_p = page_id.page_image_path(pages, name)
    if not img_p:
        return None, "找不到页图 %s" % name

    line = None
    lines = []
    search_dirs = []
    warn = ""
    tl_mode = "verify"
    tl_dir = "ocr_text"
    try:
        from bookflow_lib.sources import resolve_for_run
        from bookflow_lib.textlayer_ops import MINERU_DIRS, OCR_DIRS, TEXTLAYER_DIR
        tl_dir = TEXTLAYER_DIR
        res = resolve_for_run(run_root)
        tl_mode = res.text_layer_mode
        if res.ok:
            if res.chosen_name:
                search_dirs.append(res.chosen_name)
            search_dirs.extend(res.candidates)
            if tl_mode != "only" and "ocr_mineru" not in search_dirs:
                search_dirs.append("ocr_mineru")
        elif res.is_error_fallback:
            warn = "选源失败，已退回 textlayer_ops 常量顺序：%s" % (res.error.splitlines()[0] if res.error else "选源失败")
            sys.stderr.write("警告：" + warn + "\n")
            fallback = MINERU_DIRS if res.uses_mineru else OCR_DIRS
            for dname in fallback:
                if dname not in search_dirs:
                    search_dirs.append(dname)
        else:
            search_dirs.extend(res.candidates)
            if tl_mode != "only" and "ocr_mineru" not in search_dirs:
                search_dirs.append("ocr_mineru")
    except (SystemExit, Exception) as e:
        warn = "选源失败，已退回 textlayer_ops 常量顺序：%s" % (str(e).splitlines()[0] if str(e) else type(e).__name__)
        sys.stderr.write("警告：" + warn + "\n")
        for dname in ("ocr_layout", "ocr_merged", "ocr_mineru", "ocr_text", "ocr_fix", "ocr"):
            if dname not in search_dirs:
                search_dirs.append(dname)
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
    raw_page = str(page or "").replace("\\", "/")
    if "/" in raw_page or ":" in raw_page:
        return None, "找不到页图"
    name = os.path.basename(raw_page)
    rel_name = name if name.lower().endswith(".png") else (name + ".png")
    p = _safe_rel(pages, rel_name)
    if not p:
        return None, "找不到页图"
    p = page_id.page_image_path(pages, rel_name)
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
