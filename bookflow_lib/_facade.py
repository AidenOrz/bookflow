"""bookflow_lib._facade — 读取门面模块 bookflow 上可能被既有测试 patch 的入口钩子。

仅用于兼容历史测试通过 `mock.patch.object(bookflow, ...)` 注入的少量入口符号
（`sh` / `sh_capture` / `ocr_dir` / `pdf_page_count` / `check_dict` / `detect_mineru` /
`ensure_textlayer_coverage` / `stage_ocr2` / `stage_disagree` / `stage_decisions` /
`stage_layout` / `stage_md` / `stage_epub`）；其余内部调用一律直接引用，不再绕走反射。
"""
import sys


def facade(name, default):
    """优先从已加载的 bookflow 模块取同名属性，兼容 mock.patch(bookflow, ...)。"""
    mod = sys.modules.get("bookflow")
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return default
