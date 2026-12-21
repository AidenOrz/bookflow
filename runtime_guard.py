"""runtime_guard — 运行时契约守卫与严格模式（纯标准库，零运行期外部依赖）。

通过环境变量 `BOOKFLOW_STRICT=1` 开启严格模式：
- 测试期默认开启：写盘边界不变量违背直接抛出 `BookflowInvariantError`；
- 生产默认关闭：发出 `BookflowInvariantWarning` 留痕而不中断流水线。
"""
from __future__ import annotations

import os
import warnings
from typing import Any, Mapping

_STRICT_TRUE = ("1", "true", "yes", "on")
_STAGE_STATUSES = ("ok", "degraded", "failed", "skipped", "running")


class BookflowInvariantError(AssertionError):
    """`BOOKFLOW_STRICT=1` 下运行时契约违背。"""


class BookflowInvariantWarning(UserWarning):
    """非严格模式下的运行时契约告警，或异常兜底留痕。"""


def is_strict() -> bool:
    """是否处于严格模式（`BOOKFLOW_STRICT=1`）。"""
    return os.environ.get("BOOKFLOW_STRICT", "").strip().lower() in _STRICT_TRUE


def invariant(cond: bool, msg: str, *, context: str = "") -> bool:
    """检查运行时契约：严格模式抛 `BookflowInvariantError`，否则发告警并返回 False。"""
    if cond:
        return True
    full = f"[{context}] {msg}" if context else msg
    if is_strict():
        raise BookflowInvariantError(full)
    warnings.warn(full, BookflowInvariantWarning, stacklevel=2)
    return False


def warn_fallback(where: str, reason: str) -> None:
    """当非预期异常触发降级兜底路径时，统一发出可观测警告而不静默。"""
    warnings.warn(f"[{where}] 触发兜底路径：{reason}", BookflowInvariantWarning, stacklevel=2)


def check_manifest_doc(doc: Mapping[str, Any]) -> None:
    """写盘前校验 manifest 骨架与已记录 stage 状态枚举。"""
    invariant(doc.get("schema_version") == 1, f"manifest.schema_version 非法：{doc.get('schema_version')!r}", context="manifest.write")
    stages = doc.get("stages")
    if stages is None:
        return
    if not invariant(isinstance(stages, Mapping), f"manifest.stages 必须是对象：{type(stages).__name__}", context="manifest.write"):
        return
    for name, rec in stages.items():
        if not isinstance(rec, Mapping):
            invariant(False, f"manifest.stages[{name!r}] 必须是对象", context="manifest.write")
            continue
        st = rec.get("status")
        if st is not None:
            invariant(st in _STAGE_STATUSES, f"manifest.stages[{name!r}].status={st!r} 非法", context="manifest.write")


def check_review_item(kind: str, item: Mapping[str, Any]) -> None:
    """写盘前校验人工覆写件（`toc_overrides` / `note_bindings`）的文件页号基准标识。"""
    action = item.get("action")
    if kind == "toc_overrides":
        if action == "bind":
            invariant(item.get("page_basis") == "file", "toc_overrides bind 必须显式标明 page_basis='file'", context="review.toc")
            pg = item.get("page")
            invariant(type(pg) is int and pg >= 1, f"toc_overrides bind 的 page 非法：{pg!r}", context="review.toc")
    elif kind == "note_bindings":
        invariant(item.get("page_basis") == "file", "note_bindings bind 必须显式标明 page_basis='file'", context="review.notes")
        pg = item.get("body_page")
        invariant(type(pg) is int and pg >= 1, f"note_bindings bind 的 body_page 非法：{pg!r}", context="review.notes")
