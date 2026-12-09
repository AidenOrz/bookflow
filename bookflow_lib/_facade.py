"""bookflow_lib._facade — 读取门面模块 bookflow 上可能被测试 patch 的符号。"""
import sys


def facade(name, default):
    """优先从已加载的 bookflow 模块取同名属性，兼容 mock.patch(bookflow, ...)。"""
    mod = sys.modules.get("bookflow")
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return default
