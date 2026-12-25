#!/usr/bin/env python
"""bookflow — 扫描版 PDF → 电纸书 EPUB 的可复用工作流（CLI 编排与兼容门面）。

内部实现按职责拆在 `bookflow_lib/` 子包：
- `bookflow_lib.env`          ：依赖自检、子进程执行、进程树清理、页数探测与命令记录
- `bookflow_lib.textlayer_ops`：文字层统计、页数守恒补齐、可用性判定与选源目录列表
- `bookflow_lib.sources`      ：OCR 目录选源、覆盖率/新鲜度告警、分歧源守卫与换书守卫
- `bookflow_lib.stages`       ：各阶段执行器与 `build_args()`
- `bookflow_lib.agent_cli`    ：面向 agent/无头脚本的 status / doctor / review / judge
"""
import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import jsonio                       # noqa: E402
import manifest                      # noqa: E402
import paths                         # noqa: E402
import stage_manifest                # noqa: E402

from bookflow_lib.agent_cli import _agent_stage
from bookflow_lib.env import (
    BASE_PKGS,
    KILL_WAIT,
    PY,
    STAGE_PKGS,
    TASKKILL_TIMEOUT,
    _importable,
    _kill_tree_nt,
    _reap,
    _record_command,
    _script_name,
    check_dict,
    check_env,
    check_pdftoppm,
    check_pdftotext,
    detect_mineru,
    kill_tree,
    pdf_page_count,
    sh,
    sh_capture,
)
from bookflow_lib.sources import (
    TEXTLAYER_OVERLAP_MAX,
    SourceResolution,
    _PDF_DERIVED_DIRS,
    _PDF_DERIVED_REPORTS,
    _describe_dirs,
    _dir_coverage,
    _dir_freshness,
    _pdf_sha,
    _same_text,
    _sample_lines,
    guard_disagree_source,
    guard_pdf_identity,
    invalidate_for_new_pdf,
    ocr_dir,
    resolve_for_run,
    resolve_ocr_source,
    textlayer_overlap,
)
from bookflow_lib.stages import (
    MINERU_LAYOUT_DETAIL,
    _HUMAN_STATUSES,
    _MERGE_WARN_MAX,
    _clear_page_images,
    _deliverable_name,
    _load_source_for_decisions,
    _merge_keep_status,
    _render_skippable,
    _rendered_pages,
    _resolve_apply_src,
    _restore_apply_args,
    build_args,
    resolve_ocr_engine,
    stage_apply,
    stage_audit,
    stage_decisions,
    stage_decisions_guarded,
    stage_disagree,
    stage_epub,
    stage_layout,
    stage_layout_guarded,
    stage_md,
    stage_ocr,
    stage_ocr2,
    stage_prune,
    stage_render,
    stage_repair,
    stage_table,
    stage_textlayer,
    stage_verify,
    stage_verify_guarded,
)
from bookflow_lib.textlayer_ops import (
    OCR_DIRS,
    TEXTLAYER_DIR,
    TEXTLAYER_META,
    TEXTLAYER_MIN_AVG_CJK,
    TEXTLAYER_MIN_CJK_PER_PAGE,
    TEXTLAYER_MIN_PAGE_RATIO,
    TEXTLAYER_MODES,
    TEXTLAYER_RAW_DIR,
    _CJK,
    _norm_page_name,
    _page_jsons,
    _page_no,
    _target_page_name,
    active_dirs,
    complete_textlayer,
    copy_usable_pages,
    ensure_textlayer_coverage,
    page_cjk,
    page_has_text,
    page_image_index,
    parse_summary,
    textlayer_coverage,
    textlayer_meta,
    textlayer_state,
    textlayer_stats,
    textlayer_usable,
)


def build_parser():
    """构造命令行解析器（同时作为 build_args() 默认值的唯一事实源）。"""
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["render", "textlayer", "ocr", "ocr2", "repair", "layout",
                                      "md", "audit", "epub", "all", "prune", "disagree",
                                      "decisions", "apply", "table", "verify", "ui",
                                      "status", "review", "judge", "doctor"])
    ap.add_argument("--pdf", help="源 PDF")
    ap.add_argument("--work", default="", help="工作目录（ui 阶段可省略）")
    ap.add_argument("--title", default="")
    ap.add_argument("--author", default="")
    ap.add_argument("--publisher", default="")
    ap.add_argument("--cover", default="", help="封面图路径（留空则用书中图片）")
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--procs", type=int, default=5)
    ap.add_argument("--device", default="auto", choices=["auto", "cpu", "dml", "cuda"],
                    help="OCR 设备：auto(有 GPU 就用) / cpu / dml / cuda")
    ap.add_argument("--model", default="small", choices=["small", "medium", "server"],
                    help="识别模型档位；中文印刷书 small 实测优于 medium")
    ap.add_argument("--toc-depth", type=int, default=3)
    ap.add_argument("--ocr-engine", choices=["auto", "mineru", "rapidocr"], default="auto",
                    help="auto 沿用原书引擎；新书全本在 MinerU standard 可用且显存足够时优先使用它")
    ap.add_argument("--mineru-tier", dest="mineru_tier",
                    choices=["flash", "basic", "standard", "advanced"], default="standard",
                    help="MinerU 解析档位：standard=1.2B VLM 帕累托最优（推荐默认）；"
                         "flash/basic=纯 ONNX 省显存（<6GB 可跑）；advanced=两阶段 VLM（慢且丢原生目录块）")
    ap.add_argument("--mineru-ocr-mode", dest="mineru_ocr_mode",
                    choices=["auto", "terms", "ocr"], default="terms",
                    help="MinerU 识别模式：terms=有文字层核对时仅对含外文/学术术语页强制视觉 OCR（默认）；"
                         "ocr=全本强制视觉 OCR；auto=MinerU 默认模式")
    ap.add_argument("--align", choices=["line", "page"], help="disagree 对齐方式，MinerU 默认按页，其余按行")
    ap.add_argument("--ocr-src", default="",
                    help="指定 OCR 结果子目录（相对 --work）。MinerU 优先 ocr_merged > ocr_mineru，其他按 "
                         "ocr_layout > ocr_merged > ocr_text > ocr_fix > ocr 自动挑"
                         "（ocr_text 是文字层；--text-layer off 时它不参与选源）")
    ap.add_argument("--force", action="store_true",
                    help="重跑已完成的阶段（含 OCR：会重新识别已存在的页）")
    ap.add_argument("--new-run", dest="new_run", action="store_true",
                    help="把当前 --pdf 当作**新的一本书**：内容与 manifest 记录不同时"
                         "直接作废旧页图/OCR/报告（裁决表备份不删），并在 manifest 里留痕。"
                         "不指定时遇到指纹变化会停下并让你选（--force / 换书 ID / 确认同一本）")
    ap.add_argument("--keep", default="",
                    help="prune 阶段保留的中间目录，逗号分隔，如 pages,ocr_merged")
    ap.add_argument("--no-layout", action="store_true",
                    help="all 阶段跳过版面分析（脚注会混进正文，但速度快 1.8 分钟/350页）")
    ap.add_argument("--text-layer", dest="text_layer", default="verify",
                    choices=list(TEXTLAYER_MODES),
                    help="文字层（PDF 自带 text layer）的用法："
                         "verify=抽文字层并与 OCR 交叉验证，正文用文字层（默认，因为书的"
                         "文字层质量参差不齐，必须对账）；"
                         "only=只抽文字层、完全不跑 OCR（快 40 倍，给确认有完好文字层的书）；"
                         "off=不碰文字层，行为与本功能上线前逐字节一致（纯扫描书 / 复现旧结果）")
    ap.add_argument("--text-pages", dest="pages", default="",
                    help="textlayer 阶段只抽这些页，如 1-60（留空=整本）")
    ap.add_argument("--ocr-alt", default="",
                    help="第二版 OCR 结果子目录（相对 --work），disagree 阶段必需，如 ocr_alt。"
                         "它**不参与** OCR_DIRS 选源竞争，只作 --b 侧输入")
    ap.add_argument("--from", dest="from_", default=None,
                    choices=["disagree", "audit", "queue", "fix", "qa", "all", "decisions"],
                    help="decisions 阶段（disagree/audit/queue/fix/qa/all）或 review 阶段（decisions/audit/disagree）的候选来源")
    ap.add_argument("--out", default="", help="decisions 阶段的输出路径")
    ap.add_argument("--merge", action="store_true",
                    help="decisions 阶段合并进已有 decisions.json（按 page@y0 去重）")
    ap.add_argument("--with-dual", action="store_true",
                    help="decisions 阶段先补跑 ocr2（跳过已识别页）与 disagree，再汇总生成/合并校对清单")
    ap.add_argument("--import", dest="do_import", nargs="?", const=True, default="",
                    help="table 阶段：把表里填好的判定合回 decisions.json。"
                         "不带路径时读 <work>/out/decisions.md")
    ap.add_argument("--only", default="eyes", choices=["eyes", "noise", "all"],
                    help="table/judge 阶段处理哪些条目：eyes=差异含汉字（默认）/ noise=纯标点空白 / all=全部")
    ap.add_argument("--conservative-fix", action="store_true",
                    help="形近字一律只出候选、正文不动（make_md 的 --conservative-fix）")
    ap.add_argument("--no-clean-typography", dest="clean_typography",
                    action="store_false", default=True,
                    help="关闭无损中文排版清洗（默认开启：自动清理正文汉字间多余单空格、中文半角冒号/逗号/分号及混用括号）")
    ap.add_argument("--limit-pages", dest="limit_pages", type=int, default=0,
                    help="只渲染前 N 页做打样（给 WebUI 的 sample 预设用）。"
                         "产出的是一本**残书**，只适合看排版，不要拿去交付")
    ap.add_argument("--port", type=int, default=0, help="ui 阶段：监听端口（0=自动挑）")
    ap.add_argument("--no-open", action="store_true", help="ui 阶段：不自动打开浏览器")
    ap.add_argument("--app", action="store_true",
                    help="ui 阶段：以 Edge/Chrome 独立应用窗口打开（不可用时退回默认浏览器）")
    ap.add_argument("--json", dest="as_json", action="store_true",
                    help="status/review/judge/apply 阶段：stdout 只输出 JSON（给程序读）")
    ap.add_argument("--all-runs", dest="all_runs", action="store_true",
                    help="status 阶段：汇总 runs/ 下全部书目")
    ap.add_argument("--check", action="store_true",
                    help="status 阶段：附带环境自检（依赖与外部命令，缺什么会让哪个阶段跑不了）")
    ap.add_argument("--compare", default="",
                    help="status 阶段：对比变更前的 status --json 快照文件，输出指标变化")
    ap.add_argument("--start", type=int, default=0,
                    help="review 阶段：从第几条候选开始（默认 0）")
    ap.add_argument("--n", type=int, default=20,
                    help="review 阶段：这一批切多少条（默认 20，对应 PROMPTS.md 的「一屏 20~40 条」）")
    ap.add_argument("--list-only", dest="list_only", action="store_true",
                    help="review 阶段：只列批次规划，不出图")
    ap.add_argument("--out-dir", default="",
                    help="review 阶段：切片图与索引的落地目录（默认 report/）")
    ap.add_argument("--tiles", action="store_true",
                    help="review 阶段：额外把每条单独导出成单条切片 PNG")
    ap.add_argument("--pending", action="store_true",
                    help="review 阶段：只切未裁决条目（verdict=='?' 且 status=='pending'）")
    ap.add_argument("--group", default="",
                    help="review/judge 阶段：错字对分组（如 已→己）")
    ap.add_argument("--by", default="",
                    help="review 阶段：按归属过滤（none / agent / rule / human / 具体名字）")
    ap.add_argument("--parse", action="store_true",
                    help="review 阶段：把 P1 文本/JSON 回复结合 --sheet 索引转成 judge 提交 JSON")
    ap.add_argument("--sheet", default="",
                    help="review --parse 阶段：review-XXXX.json 索引路径")
    ap.add_argument("--input", dest="input_file", default="",
                    help="judge / review --parse 阶段：输入文件路径（或 - 从 stdin 读）")
    ap.add_argument("--base-revision", dest="base_revision", default=None,
                    help="judge 阶段：并发保护基线 revision")
    ap.add_argument("--lease-token", dest="lease_token", default="",
                    help="judge 阶段：活跃租约 token")
    ap.add_argument("--actor", default="",
                    help="judge 阶段：提交者归属（如 agent:claude / 人:小王）")
    ap.add_argument("--force-l3", dest="force_l3", action="store_true",
                    help="judge 阶段：允许覆盖已锁定的 L3 条目")
    ap.add_argument("--accept-confident", dest="accept_confident", action="store_true",
                    help="judge 阶段：高置信快采")
    ap.add_argument("--min-ratio", dest="min_ratio", type=float, default=10.0,
                    help="judge --accept-confident：词频比阈值（默认 10）")
    ap.add_argument("--dry-run", dest="dry_run", action="store_true",
                    help="judge --accept-confident：只预览不写盘")
    ap.add_argument("--group-verdict", dest="group_verdict", default="", choices=["", "A", "B"],
                    help="judge 阶段：对 --group 指定分组整组设为 A 或 B")
    ap.add_argument("--src", default="", help="apply 阶段：回填目标 OCR 子目录")
    ap.add_argument("--decisions", default="", help="apply / judge 阶段：裁决表路径")
    ap.add_argument("--apply", dest="do_apply", action="store_true",
                    help="apply 阶段：真正写盘（默认 dry-run）")
    ap.add_argument("--then", default="",
                    help="apply --apply 后顺序执行的阶段，逗号分隔，如 layout,md,epub")
    ap.add_argument("--dst", default="", help="ocr2 阶段：输出 OCR 子目录（留空则 winocr 落 ocr_win，tesseract 落 ocr_tess）")
    ap.add_argument("--engine", default="auto", choices=["auto", "winocr", "tesseract"],
                    help="ocr2 阶段：第二 OCR 引擎（auto=Windows 原生优先，无则 tesseract）")
    ap.add_argument("--lang", default="chi_sim", help="ocr2 阶段：语言（chi_sim / zh-Hans-CN 等）")
    ap.add_argument("--psm", type=int, default=3, help="ocr2 阶段：tesseract psm 模式（默认 3）")
    ap.add_argument("--tessdata", default="", help="ocr2 阶段：tessdata 目录")
    return ap


def main():
    paths.load_local_env()
    ap = build_parser()
    a = ap.parse_args()
    if a.stage == "review":
        if a.from_ in ("queue", "fix", "qa", "all"):
            sys.exit("review 阶段 --from 只支持 decisions / audit / disagree")
        a.review_from = a.from_ or ""
        a.from_ = "disagree"
    else:
        if a.from_ == "decisions":
            sys.exit("decisions 阶段 --from 只支持 disagree / audit / queue / fix / qa / all")
        a.review_from = ""
        if a.from_ is None:
            a.from_ = "disagree"

    if a.stage in ("status", "doctor", "review", "judge"):
        return _agent_stage(a)

    if a.stage == "ui":
        sys.path.insert(0, os.path.join(HERE, "webui"))
        import server as _webui
        try:
            return _webui.serve(port=a.port, open_browser=not a.no_open, app_window=a.app)
        except OSError as e:
            sys.exit("WebUI 起不来：%s\n  换个端口试试：--port 8800" % e)
    if a.stage in ("render", "ocr", "textlayer", "all") and not a.pdf:
        sys.exit("render/ocr/textlayer 阶段需要 --pdf")
    if a.pages and a.stage != "textlayer":
        sys.exit("--text-pages 只能配合 textlayer 单阶段使用（试跑用），不能和 %s 组合。\n"
                 "  局部页跑全流程会产出一本残书，而且 audit/make_review 要按全书页名\n"
                 "  去 pages/ 找图，必然找不到。整本跑请留空 --text-pages。" % a.stage)

    if not a.work:
        sys.exit("%s 阶段需要 --work（ui 阶段除外）" % a.stage)

    os.makedirs(a.work, exist_ok=True)
    if not os.listdir(a.work) or paths.is_tiered(a.work):
        paths.ensure_tiered(a.work)
    _record_command(a.work, a.stage)
    a._explicit_textlayer = (a.stage == "textlayer")
    if a.stage not in ("apply", "ocr2"):
        stage_manifest.params(a.work, dpi=a.dpi, procs=a.procs, device=a.device,
                              model=a.model, text_layer=a.text_layer,
                              no_layout=bool(a.no_layout),
                              conservative_fix=bool(a.conservative_fix),
                              clean_typography=bool(a.clean_typography),
                              mineru_tier=a.mineru_tier,
                              mineru_ocr_mode=a.mineru_ocr_mode,
                              toc_depth=a.toc_depth,
                              limit_pages=a.limit_pages or None)
    if a.pdf:
        guard_pdf_identity(a)
        stage_manifest.inputs(a.work, pdf=a.pdf, title=a.title, author=a.author,
                              publisher=a.publisher,
                              pages=pdf_page_count(a.pdf))
    if a.stage == "render":
        check_pdftoppm()
    if a.stage in ("ocr", "all"):
        a.ocr_engine = resolve_ocr_engine(a)
    check_env(a.stage, no_layout=a.no_layout, ocr_engine=a.ocr_engine, mineru_tier=a.mineru_tier)
    if a.stage == "all":
        stage_manifest.stage(a.work, "render", lambda: stage_render(a),
                             count_of=lambda _r: len(_rendered_pages(paths.pages_dir(a.work))))
        tl_ok = False
        if a.text_layer != "off":
            tl_ok, _st, _why = stage_manifest.stage(
                a.work, "textlayer",
                lambda: stage_textlayer(a),
                count_of=lambda _r: len(_page_jsons(paths.ocr_dir(a.work, "ocr_text"))) or None)
        else:
            stage_manifest.note(a.work, "textlayer", "skipped", detail="--text-layer off")
        mineru = a.ocr_engine == "mineru" and a.text_layer != "only"
        if a.text_layer == "only":
            print("  --text-layer only：跳过 ocr / repair（不跑识别）")
            stage_manifest.note(a.work, "ocr", "skipped", detail="--text-layer only")
            stage_manifest.note(a.work, "repair", "skipped", detail="--text-layer only")
        else:
            if a.text_layer == "verify" and not tl_ok:
                print("  文字层不可用 → 本轮自动退化为跑 OCR（等价于 --text-layer off）")
            stage_manifest.stage(a.work, "ocr", lambda: stage_ocr(a),
                                 count_of=lambda dst: len(_page_jsons(dst)))
            if not mineru:
                stage_manifest.stage(a.work, "repair", lambda: stage_repair(a),
                                     count_of=lambda _r: len(_page_jsons(paths.ocr_dir(a.work, "ocr_fix"))))
        if mineru:
            for stage in ("repair", "layout"):
                stage_manifest.note(a.work, stage, "skipped", detail=MINERU_LAYOUT_DETAIL)
        elif not a.no_layout:
            stage_layout_guarded(a)
            _n = len(_page_jsons(paths.ocr_dir(a.work, "ocr_layout")))
            stage_manifest.note(a.work, "layout", "ok" if _n else "skipped", count=_n,
                                detail="" if _n else "版面分析没有产出页（见上方告警）")
        else:
            stage_manifest.note(a.work, "layout", "skipped", detail="--no-layout")
        stage_manifest.stage(a.work, "md", lambda: stage_md(a))
        if a.text_layer == "verify" and tl_ok:
            stage_verify_guarded(a)
        else:
            stage_manifest.note(a.work, "verify", "skipped",
                                detail="--text-layer %s" % a.text_layer)
        stage_manifest.stage(a.work, "audit", lambda: stage_audit(a))
        stage_decisions_guarded(a)
        stage_manifest.stage(a.work, "epub", lambda: stage_epub(a))
        if os.path.isdir(os.path.join(paths.work_dir(a.work), "ocr_alt")):
            print("\n  提示：检出 ocr_alt，可跑双模型交叉验证：\n"
                  "    python bookflow.py disagree --work %s --ocr-alt ocr_alt" % a.work)
        return
    if a.stage == "apply":
        return stage_apply(a)
    if a.stage == "ocr2":
        stage_manifest.stage(
            a.work, "ocr2", lambda: stage_ocr2(a),
            count_of=lambda dst: len(_page_jsons(dst)))
        return 0
    fn = {"render": stage_render, "ocr": stage_ocr, "repair": stage_repair,
          "layout": stage_layout, "md": stage_md, "audit": stage_audit,
          "epub": stage_epub, "prune": stage_prune, "textlayer": stage_textlayer,
          "disagree": stage_disagree, "decisions": stage_decisions,
          "table": stage_table, "verify": stage_verify}[a.stage]
    if a.stage in manifest.STAGES:
        _cnt_fn = None
        if a.stage == "render":
            _cnt_fn = lambda _r: len(_rendered_pages(paths.pages_dir(a.work))) or None
        elif a.stage == "textlayer":
            _cnt_fn = lambda _r: len(_page_jsons(paths.ocr_dir(a.work, "ocr_text"))) or None
        elif a.stage == "ocr":
            _cnt_fn = lambda dst: (
                len(_page_jsons(dst)) if (dst and os.path.isdir(dst))
                else len(_page_jsons(paths.ocr_dir(a.work, "ocr_mineru")))
                or len(_page_jsons(paths.ocr_dir(a.work, "ocr")))
            ) or None
        elif a.stage == "repair":
            _cnt_fn = lambda _r: len(_page_jsons(paths.ocr_dir(a.work, "ocr_fix"))) or None
        elif a.stage == "layout":
            _cnt_fn = lambda _r: len(_page_jsons(paths.ocr_dir(a.work, "ocr_layout"))) or None
        stage_manifest.stage(a.work, a.stage, lambda: fn(a), count_of=_cnt_fn)
    else:
        fn(a)


if __name__ == "__main__":
    sys.exit(main())
