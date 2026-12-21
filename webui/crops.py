"""webui.crops — 路径安全解析与页图/行切片图裁剪（薄适配，实现已下沉至 imaging）。"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from imaging import (  # noqa: E402
    crop_png,
    find_line_for_crop,
    page_png,
    render_line_crop,
    resolve_crop_dirs,
    safe_rel as _safe_rel,
)

__all__ = [
    "_safe_rel",
    "crop_png",
    "find_line_for_crop",
    "page_png",
    "render_line_crop",
    "resolve_crop_dirs",
]
