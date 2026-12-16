"""decisions — 裁决表（review/decisions.json）的统一 schema、CLI 入口与兼容门面。

具体实现拆分在 `decisions_core/` 子包：
- `decisions_core.schema`  ：常量、主键、条目构造与页名路径映射
- `decisions_core.sources` ：disagree/audit/fix/qa/homoglyph/queue 导入与同页实例定位
- `decisions_core.store`   ：合并、校验、读写（幂等 revision）与跨进程文件锁
- `decisions_core.collab`  ：submit 事务、改判历史升级 L3、协同分布统计、快采/整组裁决
- `decisions_core.rules`   ：L2 正则规则预览、全书扫描应用与持久化
"""
import sys

import stdio

from decisions_core.collab import (
    _FREQ_NOTE_RE,
    _HUMAN_PREFIXES,
    _actor_kind,
    _apply_updates_in_memory,
    _confident_verdict_of,
    _is_agent_actor,
    _load_updates_payload,
    _resolve_decisions_path,
    accept_confident,
    apply_group_verdict,
    collab_stats,
    relocate,
    submit,
    submit_cli,
)
from decisions_core.rules import (
    _append_book_rule,
    _resolve_ocr_dir_for_decisions,
    apply_rule,
    preview_rule,
    rule_cli,
)
from decisions_core.schema import (
    DEFAULT_MATCH,
    DEFAULT_SOURCE,
    HUMAN_PROTECTED_STATUSES,
    INSTANCE_MARGIN,
    INSTANCE_MIN_SCORE,
    LEVELS,
    SCHEMA_VERSION,
    STATUSES,
    VERDICTS,
    _dedupe_keys,
    _doc,
    _norm_entry,
    _page_path,
    fmt_y,
    is_active_pending,
    is_human_protected,
    is_invalid,
    is_locatable,
    key_of,
    make_decision,
    page_name,
    page_path,
)
from decisions_core.sources import (
    _homo_key,
    _instance_ordinal,
    _lines_with,
    _load_page_map_helper,
    _occurrences,
    _overlay_line,
    _page_lines,
    _page_of_offset,
    _page_text,
    _pick_instance,
    _scan_ocr_page_for_ctx,
    find_cross_line,
    from_audit,
    from_disagree,
    from_fix_candidates,
    from_qa,
    from_queue,
    guess_kind,
    homoglyph_candidates,
    load_any,
)
from decisions_core.store import (
    _THREAD_LOCKS,
    _THREAD_LOCKS_GUARD,
    LockTimeout,
    _decision_signature,
    _thread_lock_for,
    bump,
    counts,
    load_any_list_as_queue,
    locked,
    merge,
    normalize,
    read,
    revision_of,
    validate,
    write,
)


def main(argv=None):
    stdio.utf8_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "submit":
        return submit_cli(argv[1:])
    if argv and argv[0] == "rule":
        return rule_cli(argv[1:])
    return submit_cli(argv)


if __name__ == "__main__":
    sys.exit(main())
