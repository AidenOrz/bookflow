"""测试快慢分级标记：默认归 fast，显式标 @slow 的类或方法归 slow。

这样新加普通单元测试时无需额外登记就能自动进入日常快速回归（--fast）；
只有起真实 HTTP 服务、拉 CLI 子进程或做重型图像处理的用例才标 @slow。
"""
import unittest

FAST = "fast"
SLOW = "slow"
TIERS = (FAST, SLOW)


def slow(reason=""):
    """标记一个 TestCase 类或测试方法属于慢速（HTTP / CLI / 图像）层级。"""
    def decorator(obj):
        obj._test_tier = SLOW
        if reason:
            obj._slow_reason = str(reason)
        return obj
    return decorator


def tier_of(test):
    """返回单条 TestCase 实例的层级（'fast' 或 'slow'）。"""
    method_name = getattr(test, "_testMethodName", "")
    if method_name:
        method = getattr(test, method_name, None)
        t = getattr(method, "_test_tier", None)
        if t in TIERS:
            return t
    cls_t = getattr(test.__class__, "_test_tier", None)
    if cls_t in TIERS:
        return cls_t
    return FAST


def slow_reason(test):
    """返回 slow 原因说明（空串表示 fast 或未写理由）。"""
    method_name = getattr(test, "_testMethodName", "")
    if method_name:
        method = getattr(test, method_name, None)
        r = getattr(method, "_slow_reason", None)
        if r:
            return r
    return str(getattr(test.__class__, "_slow_reason", "") or "")


def iter_tests(suite):
    """把嵌套 TestSuite 展平为逐条 TestCase 实例。"""
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from iter_tests(item)
        else:
            yield item
