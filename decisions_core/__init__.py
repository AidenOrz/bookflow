"""decisions_core — decisions 裁决表内部子包。"""
import sys


def facade_attr(mod_name, attr, default):
    """读取门面模块（如 decisions）上的同名属性，确保测试 mock.patch 生效。"""
    mod = sys.modules.get(mod_name)
    if mod is not None and hasattr(mod, attr):
        return getattr(mod, attr)
    return default
