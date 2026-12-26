"""status.py 的回归测试：一条命令回答「这本书到哪一步、卡在哪、下一步做什么」。

这里验的不是"能不能打印出一堆字"，而是四件**实测会误导人**的事：

1. **report.json 的清单是截断的**：`qa.para_issues` 最多 60 条、`short_lines`/`low_score`
   各 40 条（qa.py:179-184）。实测 lacan 的 report.json 里 60 条，重算 book.md 得 619 条。
   状态命令必须把两个数都报出来，并把差值标成 truncated——只报 60 就是静默漏报 559 个问题。
2. **段落异常只有 book.md 行号，没有 PDF 页码**。行号翻不回原书页就等于没有。
   这里验 `page_map` 的二分换算真的把行号映射到了页码（与 audit.page_of 同口径）。
3. **「下一步」不能给假待办**：把 textlayer/layout/verify 算成必经，会让一本已经出完的书
   永远显示"下一步：跑 textlayer"（实测四本里三本都是这种）。这里用两个方向钉住：
   必经阶段都完成时必须说"可以交付/去裁决"，缺必经阶段时才指那个阶段。
4. **`--json` 的 stdout 必须是纯 JSON**。混进一行进度，agent 的 `json.loads` 当场失败。

运行：python -X utf8 -m unittest discover -s tests -q
"""
import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import unittest.mock as mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import decisions as dec        # noqa: E402
import jsonio                  # noqa: E402
import manifest as mf          # noqa: E402
import paths                   # noqa: E402
import status as st            # noqa: E402
from tests._tiers import slow  # noqa: E402


def _mk_run(base, name="book-a", pages=2):
    """造一棵 tiered 工作目录：pages/ + ocr_fix/ + report/book.md + report.json。

    造的是**最小可判定集**：状态命令对每一段都要有东西可看，缺哪一段就变成
    "该段分支没被测过"。OCR 页 JSON 与页图都造真文件，不 mock 文件系统。
    """
    root = os.path.join(base, name)
    paths.ensure_tiered(root)
    pdir = paths.pages_dir(root, create=True)
    odir = paths.ocr_dir(root, "ocr_fix", create=True)
    for i in range(1, pages + 1):
        pn = "p-%03d.png" % i
        # 8 字节的假 PNG 头就够：状态命令只数文件，不解码图像
        with open(os.path.join(pdir, pn), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")
        jsonio.write(os.path.join(odir, pn + ".json"), {
            "name": pn, "w": 1000, "h": 1400,
            "producer": {"name": "rapidocr-repair", "version": "3.10.0"},
            "lines": [{"x0": 10, "y0": 100.0 * i, "x1": 900,
                       "y1": 100.0 * i + 40, "t": "第%d行正文。" % i, "s": 0.9}]},
            indent=1)
    return root


def _write_report(root, md="", qa=None, page_map=None):
    """造 report.json。qa 里**故意不带 issues 键**——真实 make_md.py 写的就是这个形状。

    实测四本书的 report.json 的 qa 块键是
    cjk_chars/cross_page_breaks/cross_page_sample/issue_counts/low_score/notes/
    pages/para_issues/short_lines/sparse_pages/total_chars，**没有 issues**。
    测试里造出 issues 就等于测一个生产上不存在的数据形状。
    """
    rep = {"book": {"title": "测试书", "author": "", "publisher": ""},
           "fix": {}, "fix_detail": [], "fix_candidates": [],
           "layout": {"pages": 2, "page_map": page_map or []},
           "entries": [], "matched": [], "qa": qa or {}}
    p = paths.report_dir(root, create=True)
    jsonio.write(os.path.join(p, "report.json"), rep, indent=1)
    jsonio.write_text(os.path.join(p, "book.md"), md)
    return rep


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix=".tmp-status-")
        self.addCleanup(shutil.rmtree, self.d, True)


class TestQaTruncation(_Tmp):
    """report.json 的清单有上限，状态命令必须报「存了几条 / 真实几条」。"""

    def test_recount_exceeds_stored_and_marks_truncated(self):
        """造 3 条超短段落：report.json 里写 1 条，重算必须是 3 条且标 truncated。

        这条防的是「把 60 当成真实数量」。上限是 60，这里用 3 条把同一段逻辑拉到
        可断言的小规模——判据与真书完全同一条（kept 与 recount 比较）。
        """
        root = _mk_run(self.d)
        md = "\n\n".join(["短", "也短", "还短", "这是一行足够长的正文内容用于对照。"])
        _write_report(root, md=md, qa={
            "pages": 2, "cjk_chars": 100, "total_chars": 120,
            "issue_counts": {"SHORT_LINE": 3},
            "para_issues": [["SHORT_PARA", 0, "短"]],   # 只存 1 条
            "short_lines": [], "low_score": [], "sparse_pages": [],
            "cross_page_sample": []})
        q = st._qa(root)
        self.assertTrue(q["recount"]["available"])
        self.assertGreater(q["recount"]["para_total"], 1)
        self.assertTrue(q["delta"]["truncated"])
        self.assertEqual(q["delta"]["para_report"], 1)
        self.assertEqual(q["delta"]["para_recount"], q["recount"]["para_total"])

    def test_caps_reported_even_when_list_is_empty(self):
        """上限本身要报出来（人得知道 60 是上限不是真相）。

        用例价值在于：caps 与 TRUNCATED_LISTS 是两处独立的数据，
        改了一处忘了另一处，界面就会说"存了 60 条（上限 0）"。
        """
        root = _mk_run(self.d)
        _write_report(root, md="正文。", qa={"issue_counts": {}, "para_issues": []})
        q = st._qa(root)
        for k, cap in st.TRUNCATED_LISTS.items():
            self.assertEqual(q["stored"]["lists"][k]["cap"], cap, k)

    def test_missing_book_md_says_why_not_crash(self):
        """没有 book.md 时给「为什么」而不是抛异常：prune 之后重跑 md 前就是这种状态。"""
        root = _mk_run(self.d)
        _write_report(root, md="正文。")
        os.remove(paths.book_md(root))
        q = st._qa(root)
        self.assertFalse(q["recount"]["available"])
        self.assertIn("book.md", q["recount"]["why"])


class TestPageMapping(_Tmp):
    """段落异常的行号必须能换成 PDF 页码（否则拿到手也没法翻原书）。"""

    def test_line_maps_to_pdf_page(self):
        """page_map 是 [(md 字符偏移, PDF 页)]：行号要先转成偏移再二分。

        直接拿行号当偏移会整体偏移——这正是 audit.py 历史上踩过的坑
        （"校对页码因漏算换行符整体偏移"），所以这里断言的是**换页处**的条目，
        不是第一页：第一页在错的实现下也会"碰巧"对。
        """
        root = _mk_run(self.d)
        # 每行都短到触发 SHORT_PARA（<8 字），这样必定出现在 para_sample 里
        lines = ["甲页一", "甲页二", "乙页一", "乙页二"]
        md = "\n".join(lines)
        # 第三行（0 基 2）起属于 PDF 第 2 页（1 基）
        off = sum(len(x) + 1 for x in lines[:2])
        _write_report(root, md=md, qa={"issue_counts": {}},
                      page_map=[[0, 1], [off, 2]])
        q = st._qa(root)
        pages = {it["line"]: it["page"] for it in q["recount"]["para_sample"]}
        self.assertIn(2, pages, "第三行应当出现在段落异常样本里")
        self.assertEqual(pages[2], 2)

    def test_no_page_map_leaves_page_none(self):
        """没有 page_map（旧版 report.json 就是这种）时 page 必须是 None，不能瞎猜。

        实测旧书的 report.json 没有 page_map（IMPROVEMENT-PLAN §7 记着这条：
        "旧书的 audit 页码链路目前是断的"）。那时候给一个假页码比给 None 危险得多。
        """
        root = _mk_run(self.d)
        _write_report(root, md="短\n\n也短", qa={"issue_counts": {}})
        q = st._qa(root)
        self.assertTrue(q["recount"]["available"])
        for it in q["recount"]["para_sample"]:
            self.assertIsNone(it["page"])


class TestNextAction(_Tmp):
    """下一步只能有一个，且不能给假待办。"""

    def _stages(self, **over):
        base = {"render": "ok", "textlayer": "missing", "ocr": "ok", "repair": "ok",
                "layout": "ok", "md": "ok", "verify": "missing", "audit": "ok",
                "epub": "ok"}
        base.update(over)
        out = []
        for name in mf.STAGES:
            out.append({"stage": name, "status": base.get(name, "missing"),
                        "can_run": True, "why_not": ""})
        return out

    def test_optional_stages_missing_does_not_block_delivery(self):
        """textlayer/layout/verify 缺失不算「这本书没做完」。

        实测四本里三本的 textlayer 不可用、hegel 的 layout 一条页 JSON 都没有，
        但四本都已经出了 EPUB。把它们算成必经，命令就会永远说"下一步：跑 textlayer"。
        """
        nxt = st._next_action(self._stages(), {"present": False, "pending": 0})
        self.assertIn("交付", nxt["say"])
        self.assertEqual(nxt["stage"], "")

    def test_pending_decisions_point_to_review_after_delivery(self):
        """书已出完但还有待裁决 -> 下一步是裁决，不是"重跑某阶段"。"""
        nxt = st._next_action(self._stages(), {"present": True, "pending": 716,
                                               "total": 1515})
        self.assertEqual(nxt["stage"], "decisions")
        self.assertIn("716", nxt["say"])

    def test_missing_essential_stage_is_named(self):
        """缺必经阶段时指名道姓，并把 can_run=false 的理由原样带出来。"""
        stages = self._stages(md="missing")
        for s2 in stages:
            if s2["stage"] == "md":
                s2["can_run"] = False
                s2["why_not"] = "没有任何 OCR 结果目录里有页 JSON：先跑「OCR」"
        nxt = st._next_action(stages, {"present": False, "pending": 0})
        self.assertEqual(nxt["stage"], "md")
        self.assertFalse(nxt["can_run"])
        self.assertIn("先跑「OCR」", nxt["say"])

    def test_failed_stage_wins_over_everything(self):
        """有 failed 时先说它——那是唯一真正的"走不动"。"""
        stages = self._stages(ocr="failed")
        for s2 in stages:
            if s2["stage"] == "ocr":
                s2["detail"] = "识别到第 12 页崩了"
        nxt = st._next_action(stages, {"present": True, "pending": 3, "total": 9})
        self.assertEqual(nxt["stage"], "ocr")
        self.assertEqual(nxt["status"], "failed")
        self.assertIn("第 12 页", nxt["say"])

    def test_optional_stage_failure_does_not_block(self):
        """可选阶段（verify/layout/textlayer）failed 不许抢 next、不许置 blocked。

        实测复现：runs/lacan 的 EPUB 3.1 MB 早就出了、716 条待裁决等着人，
        只因为缺 jieba 让 verify 记了一条 failed，`status --json` 就退出码 3、
        next 指向 verify、problems 里一条 error「先修 verify」。而 stage_verify_guarded
        的 docstring 与 ESSENTIAL 的注释都写死了「失败也不能挡住出书」——
        防线被自己的状态汇总判成故障，正好是本项目最怕的那类误导。
        """
        stages = self._stages(verify="failed")
        for s2 in stages:
            if s2["stage"] == "verify":
                s2["detail"] = "审计/交叉验证阶段需要中文词表：pip install jieba"
        nxt = st._next_action(stages, {"present": True, "pending": 716, "total": 1515})
        self.assertEqual(nxt["stage"], "decisions", "可选阶段失败不该抢下一步")
        self.assertIn("716", nxt["say"])

    def test_optional_stage_failure_still_reported_as_warn(self):
        """不挡路 ≠ 不报：verify 失败要出现在 problems 里，但只能是 warn。

        只说「不挡路」就等于把这条信息吞掉，那本书就少了一道保险却没人知道。
        """
        root = _mk_run(self.d)
        _write_report(root, md="正文足够长的一行。", qa={"issue_counts": {}})
        mf.set_stage(root, "verify", "failed", detail="缺 jieba 词表")
        for name in ("render", "ocr", "md", "audit", "epub"):
            mf.set_stage(root, name, "ok")
        got = st.collect(root)
        self.assertFalse(got["blocked"], "可选阶段失败不该让整本书判成走不动")
        kinds = {p["kind"]: p for p in got["problems"]}
        self.assertIn("optional_stage_failed", kinds)
        self.assertEqual(kinds["optional_stage_failed"]["level"], "warn")
        self.assertIn("成书不受影响", kinds["optional_stage_failed"]["say"])
        self.assertNotIn("stage_failed", kinds, "可选阶段的失败不许走 error 那条口")

    def test_scan_book_gets_verify_not_applicable_hint(self):
        """纯扫描书要说清「核对跑不了不是故障」，并指出候选的两条真出路。

        实测 runs/sengguan：文字层 10.0 汉字/页、ocr_text 里只有一个 meta。
        只说「先跑文字层」会让人反复重跑一个**永远**跑不出东西的阶段；
        而它的 93 条候选其实来自 audit（形近字），另有三本走的是 disagree。
        """
        root = _mk_run(self.d)
        _write_report(root, md="正文足够长的一行。", qa={"issue_counts": {}})
        jsonio.write(os.path.join(paths.ocr_dir(root, "ocr_text", create=True),
                                  "_textlayer.meta"),
                     {"usable": False,
                      "reason": "每页平均只有 10.0 个汉字（阈值 50）：文字层要么是纯扫描件"},
                     indent=1)
        got = st.collect(root)
        kinds = {p["kind"]: p for p in got["problems"]}
        self.assertIn("verify_not_applicable", kinds)
        say = kinds["verify_not_applicable"]["say"]
        self.assertIn("不是故障", say)
        self.assertIn("disagree", say)
        self.assertIn("audit", say)
        self.assertEqual(kinds["verify_not_applicable"]["level"], "info")

    def test_empty_textlayer_dir_is_not_a_coverage_alarm_on_scan_books(self):
        """文字层判定不可用时，空的 ocr_text 不许报「覆盖 0/350、会缺正文」。

        实测 runs/sengguan 原来同时报两条互相矛盾的提示：
        「ocr_text 只覆盖 0/350 页，用它出书会缺 350 页正文」+「核对跑不了」。
        而它的正文其实来自 ocr_layout、一页不缺——文字层目录空着是**正常**的
        （active_dirs 只在文字层可用时才让它参与选源）。
        判据必须是 _textlayer.meta 的 usable=false，不是「目录里没文件」。
        """
        root = _mk_run(self.d, pages=3)
        _write_report(root, md="正文足够长的一行。", qa={"issue_counts": {}})
        jsonio.write(os.path.join(paths.ocr_dir(root, "ocr_text", create=True),
                                  "_textlayer.meta"),
                     {"usable": False, "reason": "每页平均只有 10.0 个汉字（阈值 50）"},
                     indent=1)
        kinds = [p["kind"] for p in st.collect(root)["problems"]]
        self.assertNotIn("ocr_coverage", kinds,
                         "文字层不可用时，空的 ocr_text 不该报覆盖率告警")

    def test_real_coverage_gap_still_reported(self):
        """反过来：真的缺页时必须照报（别为了消一个假警报关掉真警报）。

        实测踩过：ocr_layout 只有 1 页却按优先级压住有全书的 ocr_fix，
        缺的页就是整段正文消失而退出码仍是 0。
        """
        root = _mk_run(self.d, pages=3)
        _write_report(root, md="正文足够长的一行。", qa={"issue_counts": {}})
        os.remove(os.path.join(paths.ocr_dir(root, "ocr_fix"), "p-002.png.json"))
        kinds = [p["kind"] for p in st.collect(root)["problems"]]
        self.assertIn("ocr_coverage", kinds, "真的缺页必须照报")

    def test_stage_labels_match_webui(self):
        """命令行的阶段中文名必须与 webui/static/js/ui.js 的 STAGE_LABELS 同词。

        两处不共用数据源（一边 Python 一边 JS），只能靠断言钉住：
        一旦分叉，界面与命令行会对同一个阶段叫两个名字。
        """
        js = os.path.join(ROOT, "webui", "static", "js", "ui.js")
        if not os.path.exists(js):
            self.skipTest("前端源码不在（只装后端的环境）")
        with open(js, encoding="utf-8") as f:
            src = f.read()
        m = re.search(r"STAGE_LABELS\s*=\s*(?:translatedMap\s*\(\s*)?\{([^}]*)\}", src)
        self.assertIsNotNone(m, "webui/static/js/ui.js 找不到 STAGE_LABELS 定义")
        block = m.group(1)
        pai = dict(re.findall(r"(\w+)\s*:\s*\"([^\"]+)\"", block))
        self.assertEqual(set(pai), set(st.STAGE_CN), "阶段集合必须一致")
        for k, cn in pai.items():
            self.assertEqual(st.STAGE_CN[k].split("（")[0], cn,
                             "阶段 %s 的中文名两边不一致" % k)


class TestOcrDirs(_Tmp):
    """OCR 目录状态：目录存在 ≠ 覆盖全书。"""

    def test_coverage_reported_per_dir(self):
        """两个目录页数一样但覆盖不同时，覆盖率必须各自算。

        实测踩过：ocr_layout 只有 1 页却按优先级压住有全书的 ocr_fix，
        下游 md 只读一个目录，缺的页就是整段正文消失且退出码 0。
        """
        root = _mk_run(self.d, pages=3)
        odir = paths.ocr_dir(root, "ocr_fix", create=True)
        # 删掉一页，覆盖率变 2/3
        os.remove(os.path.join(odir, "p-002.png.json"))
        got = {d["name"]: d for d in st._ocr_dirs(root)}
        self.assertIn("ocr_fix", got)
        self.assertEqual(got["ocr_fix"]["pages"], 2)
        self.assertEqual(got["ocr_fix"]["want"], 3)
        self.assertAlmostEqual(got["ocr_fix"]["coverage"], 2 / 3.0, places=3)

    def test_producer_is_read_not_guessed(self):
        """producer 从页 JSON 里真读，读不到就是「未知来源」而不是空字符串。

        它决定了人能不能回答「这份 OCR 是谁产的」——而"文字层冒充独立 OCR"
        正是上一轮踩过的坑（guard_disagree_source）。
        """
        root = _mk_run(self.d)
        got = {d["name"]: d for d in st._ocr_dirs(root)}
        prod = got["ocr_fix"]["producers"]
        self.assertTrue(prod, "应当读到一个 producer")
        self.assertTrue(any("rapidocr-repair" in k for k in prod), prod)

    def test_mixed_producer_dir_is_counted_over_whole_dir(self):
        """混血目录必须**逐页**统计，不许抽样前几页（实测把身份说反了）。

        真实的 `ocr_text` 就是混血：正文来自 PDF 文字层（pdftotext），没有文字层的
        那几页由 ensure_textlayer_coverage 拿 OCR 补齐（rapidocr-repair）。
        实测 runs/lacan 是 286 页 pdftotext + 24 页 rapidocr-repair，但排序后的
        **前 8 页恰好 5 页是补齐页**，抽样于是报成「以 rapidocr-repair 为主」——
        刚好把「A 侧是文字层」这个口径说反，而 verify 的全部语义都建立在它之上。

        这里照那个形状造：前几页是补齐页、后面多数是文字层。
        统计若是抽样，就会只看到补齐页。
        """
        root = _mk_run(self.d, pages=12)
        tdir = paths.ocr_dir(root, "ocr_text", create=True)
        for i in range(1, 13):
            pn = "p-%03d.png" % i
            # 前 5 页是 OCR 补齐页，后 7 页才是真文字层——多数派在后面
            prod = ("rapidocr-repair", "3.10.0") if i <= 5 else ("pdftotext", "26.09.0")
            jsonio.write(os.path.join(tdir, pn + ".json"), {
                "name": pn, "w": 1000, "h": 1400,
                "producer": {"name": prod[0], "version": prod[1]},
                "lines": [{"x0": 10, "y0": 100.0, "x1": 900,
                           "y1": 140.0, "t": "正文", "s": 0.9}]}, indent=1)
        got = {d["name"]: d for d in st._ocr_dirs(root)}
        prod = got["ocr_text"]["producers"]
        self.assertEqual(prod.get("pdftotext 26.09.0"), 7,
                         "文字层页数必须如实统计，实测前几页全是补齐页时抽样会漏：%s" % prod)
        self.assertEqual(prod.get("rapidocr-repair 3.10.0"), 5,
                         "补齐页也要如实计数，不许只报多数派：%s" % prod)


@slow("env")
class TestDoctor(_Tmp):
    """环境自检：不 sys.exit，缺什么一次说清，可选件不冒充"跑不了"。"""

    def test_doctor_never_raises_and_lists_items(self):
        d = st.doctor()
        self.assertIn("items", d)
        self.assertTrue(d["items"])
        self.assertIsInstance(d["blocked_stages"], dict)

    def test_optional_missing_does_not_block_stage(self):
        """pypdf / tesseract 缺失不许把 epub / textlayer 报成「跑不了」。

        实测这台机器的 anaconda 解释器没装 pypdf，第一版自检于是说
        "epub 跑不了"——而 epub3.py 是纯标准库，它跟 pypdf 一点关系都没有。
        自检说一次假话，人就再也不看它了。
        """
        d = st.doctor()
        optional = {x["name"] for x in d["items"] if x.get("optional")}
        self.assertIn("pypdf", optional)
        for name in optional:
            for stage, names in d["blocked_stages"].items():
                self.assertNotIn(name, names,
                                 "可选件 %s 不该让阶段 %s 判成跑不了" % (name, stage))

    def test_doctor_reports_which_interpreter_it_used(self):
        """自检必须自报解释器路径，否则「某依赖没装」这个结论无法核对。

        实测事故：只查了 PATH 上的 anaconda 就断言「本机没装 jieba」，进而
        `pip install` 进那个环境——而项目真环境里 jieba 两周前就装好了。
        一台机器上有多个 Python 时，「缺依赖」永远要连解释器一起说。
        """
        d = st.doctor()
        self.assertTrue(d.get("python"), "doctor 必须报出它用的解释器路径")
        self.assertTrue(os.path.isabs(d["python"]), d["python"])
        self.assertTrue(d.get("python_version"), "版本也要报，换解释器时人才能对上")
        self.assertRegex(d["python_version"], r"^\d+\.\d+\.\d+$")


class TestEnvironmentDoc(_Tmp):
    """docs/ENVIRONMENT.md 是依赖的唯一事实源，它必须跟着代码走。

    这份文档最容易烂掉的方式不是写错，而是**没人知道该改它**：
    依赖散在 README / requirements.txt / MEMORY / doctor 四处时，
    改了代码却只更新其中一处，两份说法就会分叉（本文件头两条就是分叉的产物）。
    """

    def _doc(self):
        p = os.path.join(ROOT, "docs", "ENVIRONMENT.md")
        self.assertTrue(os.path.exists(p), "依赖必须有专门文档：docs/ENVIRONMENT.md")
        with io.open(p, encoding="utf-8") as f:
            return f.read()

    def test_every_doctor_item_is_documented(self):
        """doctor 认的每一项，文档里都必须提到（新增依赖不许只改代码）。"""
        text = self._doc()
        for x in st.doctor()["items"]:
            self.assertIn(x["name"], text,
                          "doctor 检查 %s，但 docs/ENVIRONMENT.md 没写它" % x["name"])

    def test_doc_points_at_doctor_as_the_authority(self):
        """文档必须告诉人用 `doctor` 验证，而不是让人信任一张会过期的表。"""
        text = self._doc()
        self.assertIn("doctor", text)
        self.assertIn("bookflow.py doctor", text.replace("\\", "/"))

    def test_doc_warns_about_interpreter_choice(self):
        """必须写明「PATH 上的 python 未必装好依赖」——这是实际踩过的坑。"""
        text = self._doc()
        self.assertIn("解释器", text)
        self.assertTrue("PATH" in text, "要说清 PATH 上的解释器未必可用")

    def test_doctor_handles_missing_gpu_vram_none(self):
        """无 GPU / nvidia-smi 环境（vram_mib=None）时 doctor 不得崩溃。"""
        with mock.patch(
            "bookflow_lib.env.detect_mineru",
            return_value={"available": False, "gpu_ok": False, "kit": "",
                          "vram_mib": None, "reason": "未检测到 nvidia-smi"},
        ):
            rep = st.doctor()
        mineru_items = [x for x in rep["items"] if x["name"] == "mineru"]
        self.assertEqual(len(mineru_items), 1)
        self.assertFalse(mineru_items[0]["ok"])
        self.assertIn("未检测到显存", mineru_items[0]["why"])

    def test_doctor_rapidocr_optional_matrix_by_mineru_readiness(self):
        """2x2 矩阵：MinerU 就绪时缺 rapidocr/rapid_layout 不阻断；未就绪时必须阻断。"""
        orig_import = __import__

        def fake_import(name, *args, **kwargs):
            if name in ("rapidocr", "rapid_layout"):
                raise ImportError(name)
            return orig_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            with mock.patch(
                "bookflow_lib.env.detect_mineru",
                return_value={"available": True, "gpu_ok": True, "kit": "mineru-kit.exe",
                              "vram_mib": 6144, "reason": ""},
            ):
                d_mu = st.doctor()
            by_name_mu = {x["name"]: x for x in d_mu["items"]}
            self.assertTrue(by_name_mu["rapidocr"]["optional"])
            self.assertTrue(by_name_mu["rapid_layout"]["optional"])
            self.assertNotIn("ocr", d_mu["blocked_stages"])
            self.assertNotIn("layout", d_mu["blocked_stages"])

            with mock.patch(
                "bookflow_lib.env.detect_mineru",
                return_value={"available": False, "gpu_ok": False, "kit": "",
                              "vram_mib": None, "reason": "未安装"},
            ):
                d_no = st.doctor()
            by_name_no = {x["name"]: x for x in d_no["items"]}
            self.assertFalse(by_name_no["rapidocr"]["optional"])
            self.assertFalse(by_name_no["rapid_layout"]["optional"])
            self.assertIn("ocr", d_no["blocked_stages"])
            self.assertIn("layout", d_no["blocked_stages"])
            self.assertIn("BOOKFLOW_PYTHON", by_name_no["rapidocr"]["fix"])


class TestCollect(_Tmp):
    """整份汇总：形状稳定、决策块能读、JSON 干净。"""

    def test_collect_shape(self):
        root = _mk_run(self.d)
        _write_report(root, md="正文足够长的一行。", qa={"issue_counts": {}})
        dec.write(paths.decisions_path(root), dec.merge([
            dec.make_decision("p-001.png", 100.0, A="甲乙", B="甲丙", verdict="?"),
            dec.make_decision("p-002.png", 200.0, A="丁戊", B="丁己", verdict="B")]))
        got = st.collect(root)
        self.assertIsNotNone(got)
        for k in ("run", "stages", "ocr", "decisions", "qa", "artifacts",
                  "next", "blocked", "problems"):
            self.assertIn(k, got)
        self.assertEqual(got["decisions"]["total"], 2)
        self.assertEqual(got["decisions"]["pending"], 1)
        self.assertEqual(got["decisions"]["locatable"], 2)

    def test_unlocatable_decisions_counted(self):
        """缺 y0 的条目要单独计数：它既不能切片，也不能回填。

        apply 端对缺 y0 的 B/C 是整份拒绝的（decisions.submit → apply_decisions），
        所以"可切片条数"与"总条数"不是一回事，必须分开报。
        """
        root = _mk_run(self.d)
        _write_report(root, md="正文足够长的一行。", qa={"issue_counts": {}})
        dec.write(paths.decisions_path(root), dec.merge([
            dec.make_decision("p-001.png", 100.0, A="甲乙", B="甲丙", verdict="?"),
            dec.make_decision("p-002.png", None, A="丁戊", B="丁己",
                              verdict="?", tag="7")]))
        got = st.collect(root)
        self.assertEqual(got["decisions"]["total"], 2)
        self.assertEqual(got["decisions"]["locatable"], 1)
        self.assertEqual(got["decisions"]["unlocatable"], 1)

    def test_missing_run_returns_none_and_cli_exit_2(self):
        """run 不存在 -> 退出码 2 + stderr 说清楚 runs/ 下有什么（不是空报错）。"""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = st.main(["--work", "no-such-run-xyz", "--repo", self.d])
        self.assertEqual(rc, 2)
        self.assertIn("no-such-run-xyz", err.getvalue())

    def test_cli_json_stdout_is_pure(self):
        """--json 时 stdout 必须是纯 JSON：混一行进度，agent 的 json.loads 就废了。

        这一条是给 agent 用的硬契约，所以用**真的去解析 stdout** 来验，
        而不是看返回值里有什么。
        """
        root = _mk_run(self.d)
        _write_report(root, md="正文足够长的一行。", qa={"issue_counts": {}})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = st.main(["--work", root, "--json", "--repo", self.d])
        self.assertEqual(rc, 0)
        got = json.loads(buf.getvalue())        # 解析失败即用例失败
        self.assertEqual(got["schema"], "bookflow.status")
        self.assertEqual(got["run"]["pages"], 2)

    def test_blocked_only_on_error_level(self):
        """blocked 只在有 error 级问题时为真；warning 不该让退出码变 3。

        否则一本"脚注弹窗率偏低但已经出书"的书会被判成走不动。
        """
        root = _mk_run(self.d)
        _write_report(root, md="正文足够长的一行。", qa={"issue_counts": {}})
        got = st.collect(root)
        self.assertFalse(got["blocked"])
        # 退出码语义：只在 blocked 时为 3（实测这条最容易写成"有问题就 3"，
        # 那样一本脚注弹窗率偏低但已出书的书会被判成走不动）
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = st.main(["--work", root, "--repo", self.d])
        self.assertEqual(rc, 0)

    def test_blocked_true_and_exit_3_when_next_cannot_run(self):
        """下一步必经阶段 can_run=false 时，blocked 必须为真且退出码为 3（docs/AGENT_CONTRACT.md §2.1）。"""
        root = os.path.join(self.d, "empty-run")
        paths.ensure_tiered(root)
        got = st.collect(root, self.d)
        self.assertFalse(got["next"]["can_run"])
        self.assertTrue(got["blocked"])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = st.main(["--work", root, "--repo", self.d, "--json"])
        self.assertEqual(rc, 3)
        self.assertTrue(json.loads(buf.getvalue())["blocked"])

    def test_work_accepts_bare_run_id(self):
        """--work lacan 与 --work runs/lacan 都要能认（人手敲的是前者）。

        实测第一版只认 runs.list_ids() 返回的带前缀 id，于是 --work lacan
        报「找不到 run」，而它明明就在 runs/lacan。
        """
        root = _mk_run(self.d, name="bare")
        _write_report(root, md="正文足够长的一行。", qa={"issue_counts": {}})
        got = st.collect("bare", self.d)
        self.assertIsNotNone(got)
        self.assertEqual(got["run"]["id"], "bare")


@slow("cli")
class TestCliStages(_Tmp):
    """bookflow.py 的三个 agent 阶段：参数翻译、退出码、以及「不许被 check_env 拦下」。

    这三个阶段的意义是「机器能一条命令拿到结果」，所以被测的是**契约**：
    --json 时 stdout 是纯 JSON、退出码按语义走、依赖缺失时 doctor 仍能跑完。
    """

    def test_status_stage_json_stdout_is_pure(self):
        """`bookflow.py status --json` 的 stdout 必须是纯 JSON（真起子进程验）。

        实测第一版忘了把 --json 转发给 status.main()，于是 agent 拿到的是人读的
        中文表格，json.loads 报 "Expecting value: line 1 column 1"——
        完全看不出根因是漏了一个参数。所以这里用**子进程真跑**并解析 stdout，
        而不是 mock 掉任何一层。
        """
        import subprocess
        root = _mk_run(self.d, name="cli-a")
        _write_report(root, md="正文足够长的一行。", qa={"issue_counts": {}})
        p = subprocess.run(
            [sys.executable, "-X", "utf8", os.path.join(ROOT, "bookflow.py"),
             "status", "--work", root, "--json"],
            capture_output=True, text=True, encoding="utf-8", timeout=120,
            cwd=ROOT)
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        got = json.loads(p.stdout)      # 混一行进度就抛
        self.assertEqual(got["schema"], "bookflow.status")

    def test_doctor_stage_never_requires_work(self):
        """doctor 不需要 --work：它的用途就是在"什么都还没建"时告诉你缺什么。

        实测第一版把 --work 校验放在分派之前，于是 `bookflow.py doctor` 报
        "doctor 阶段需要 --work"——把一个环境自检命令变成为难人的命令。
        """
        import bookflow
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = bookflow._agent_stage(bookflow.build_args(stage="doctor", as_json=True))
        self.assertIn(rc, (0, 3))
        # stdout 必须仍是纯 JSON（doctor --json 也一样给机器读）
        self.assertEqual(json.loads(buf.getvalue())["items"][0]["kind"], "python")

    def test_main_returns_exit_code_not_none(self):
        """main() 必须返回整数退出码，`__main__` 才能 sys.exit 出去。

        实测第一版 `__main__` 里直接 main() 不 sys.exit，于是 status 的
        "2=找不到 run / 3=有阻塞" 在 shell 里全部退化成 0，agent 只能去 grep 中文。
        """
        import bookflow
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = bookflow._agent_stage(bookflow.build_args(
                stage="status", work="no-such-run-xyz", as_json=True))
        self.assertEqual(rc, 2)


class TestStatusCollabAndCompare(unittest.TestCase):
    """status 新增协同分布（levels/collab/high_freq_groups）与 --compare 前后对比。"""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix=".tmp-status-cmp-")
        self.addCleanup(shutil.rmtree, self.d, True)

    def test_status_exposes_collab_and_compare_diff(self):
        root = _mk_run(self.d, name="cmp-book")
        _write_report(root, md="正文第一段。", qa={"issue_counts": {"SHORT_PARA": 1}, "cjk_chars": 100})
        ents = [dec.make_decision("p-001.png", float(100 * i),
                                  A="已经这样%d" % i, B="己经这样%d" % i, verdict="?")
                for i in range(1, 6)]
        ents[0]["verdict"] = "B"
        ents[0]["by"] = "agent:claude"
        ents[1]["level"] = "L3"
        dp = paths.decisions_path(root)
        dec.write(dp, dec.merge(ents))

        st1 = st.collect(root, repo=self.d)
        self.assertEqual(st1["decisions"]["collab"]["agent"], 1)
        self.assertEqual(st1["decisions"]["l3_pending"], 1)
        self.assertEqual(st1["decisions"]["high_freq_groups"][0]["group"], "已→己")

        snap = os.path.join(self.d, "before.json")
        jsonio.write(snap, st1)

        # 改写一条待定与正文指标后再比
        dec.submit(dp, [{"key": "p-001.png@300", "verdict": "B"}],
                   base_revision=st1["decisions"]["revision"], actor="人:小王")
        _write_report(root, md="正文第一段，补充了几字。", qa={"issue_counts": {}, "cjk_chars": 108})

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = st.main(["--work", root, "--repo", self.d, "--compare", snap, "--json"])
        self.assertEqual(rc, 0)
        st2 = json.loads(buf.getvalue())
        cmp = st2["compare"]
        self.assertEqual(cmp["metrics"]["pending"]["delta"], -1)
        self.assertEqual(cmp["metrics"]["cjk_chars"]["delta"], 8)
        self.assertEqual(cmp["metrics"]["para_total"]["delta"], -1)

    def test_note_broken_untruncated_and_invalid_partition(self):
        root = _mk_run(self.d, name="broken-inv")
        defs = "\n\n".join("[^fn%d]: 注文%d" % (i, i) for i in range(1, 26))
        _write_report(root, md="正文段落。\n\n" + defs,
                      qa={"issue_counts": {}, "notes": {"refs": 0, "defs": 25,
                          "issues": [["FN_NO_REF", 0, "fn%d" % i] for i in range(1, 26)]}})
        dec.write(paths.decisions_path(root), dec.merge([
            dec.make_decision("p-001.png", 100.0, A="甲", B="乙", verdict="?", status="invalid"),
            dec.make_decision("p-002.png", 200.0, A="丙", B="丁", verdict="?"),
            dec.make_decision("p-003.png", None, A="戊", B="己", verdict="?", tag="t3"),
        ]))
        got = st.collect(root, repo=self.d)
        d_st = got["decisions"]
        self.assertEqual((d_st["total"], d_st["locatable"], d_st["unlocatable"], d_st["invalid"]),
                         (3, 1, 1, 1))
        self.assertEqual(got["qa"]["recount"]["notes"]["broken"], 25)
        self.assertTrue(got["qa"]["recount"]["notes"]["truncated"])
        nb = [p for p in got["problems"] if p["kind"] == "note_broken"]
        self.assertTrue(nb and "25 处" in nb[0]["say"])
        self.assertEqual(st.qa_snapshot(got)["note_broken"], 25)

    def test_qa_snapshot_reads_nested_para_issues_without_book_md(self):
        """P2 #16.5: 无 book.md 时 qa_snapshot 必须从 stored.lists.para_issues.kept 读取真实条数。"""
        root = _mk_run(self.d, name="no-md-para")
        jsonio.write(os.path.join(paths.report_dir(root, create=True), "report.json"), {
            "qa": {"issue_counts": {}, "para_issues": [["P", 1, "x"], ["P", 2, "y"], ["P", 3, "z"]]},
        })
        got = st.collect(root, repo=self.d)
        self.assertFalse(got["qa"]["recount"]["available"])
        self.assertEqual(st.qa_snapshot(got)["para_total"], 3)

    def test_mineru_verify_does_not_emit_false_stale_source(self):
        """P2 #16.6: MinerU+verify 下 ocr_text 比 ocr_mineru 新不得报 stale_source；RapidOCR 仍正常报。"""
        import time as _time
        import runs
        from bookflow_lib import sources as bf_sources

        root_m = _mk_run(self.d, name="mineru-stale")
        shutil.rmtree(paths.ocr_dir(root_m, "ocr_fix"), ignore_errors=True)
        _write_report(root_m, md="正文。", qa={"issue_counts": {}})
        d_min = paths.ocr_dir(root_m, "ocr_mineru", create=True)
        d_txt = paths.ocr_dir(root_m, "ocr_text", create=True)
        t_old = _time.time() - 600
        t_new = _time.time() - 10
        for i in (1, 2):
            fn = "p-%03d.png" % i
            p_m = os.path.join(d_min, fn + ".json")
            p_t = os.path.join(d_txt, fn + ".json")
            jsonio.write(p_m, {
                "name": fn, "w": 800, "h": 1200, "lines": [{"t": "正文"}],
                "engine": {"name": "mineru"}, "producer": {"name": "mineru"},
            })
            jsonio.write(p_t, {
                "name": fn, "w": 800, "h": 1200, "lines": [{"t": "正文"}],
                "producer": {"name": "pdftotext"},
            })
            os.utime(p_m, (t_old, t_old))
            os.utime(p_t, (t_new, t_new))
        mf.set_params(root_m, ocr_engine="mineru", text_layer="verify")
        runs.clear_summary_cache()

        res_m = bf_sources.resolve_ocr_source(root_m, ocr_engine="mineru", text_layer="verify")
        self.assertEqual(res_m.chosen_name, "ocr_mineru")
        self.assertFalse(any("旧" in w for w in res_m.warnings), res_m.warnings)
        st_m = st.collect(root_m, repo=self.d)
        self.assertFalse(any(p.get("kind") == "stale_source" for p in st_m["problems"]), st_m["problems"])

        # 负向/常规：RapidOCR 下 ocr_merged 比 ocr_layout 新仍应报 stale_source
        root_r = _mk_run(self.d, name="rapid-stale")
        _write_report(root_r, md="正文。", qa={"issue_counts": {}})
        d_lay = paths.ocr_dir(root_r, "ocr_layout", create=True)
        d_mrg = paths.ocr_dir(root_r, "ocr_merged", create=True)
        for i in (1, 2):
            fn = "p-%03d.png" % i
            p_l = os.path.join(d_lay, fn + ".json")
            p_g = os.path.join(d_mrg, fn + ".json")
            jsonio.write(p_l, {"name": fn, "w": 800, "h": 1200, "lines": [{"t": "正文"}]})
            jsonio.write(p_g, {"name": fn, "w": 800, "h": 1200, "lines": [{"t": "正文"}]})
            os.utime(p_l, (t_old, t_old))
            os.utime(p_g, (t_new, t_new))
        mf.set_params(root_r, ocr_engine="rapidocr", text_layer="off")
        runs.clear_summary_cache()
        st_r = st.collect(root_r, repo=self.d)
        self.assertTrue(any(p.get("kind") == "stale_source" for p in st_r["problems"]), st_r["problems"])


if __name__ == "__main__":
    unittest.main()
