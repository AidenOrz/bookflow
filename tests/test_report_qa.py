"""report_view 的 qa 投影：report.json 的 qa 块里**没有** issues 键。

这条曾经是一个静默漏报：旧版 `report_view()` 直接 `qa.get("issues") or []`，而
`make_md.py` 写进 report.json 的 qa 块只有 para_issues / short_lines / low_score /
sparse_pages / cross_page_sample 加 issue_counts。实测四本书 `GET /api/runs/*/report`
的 `qa.issues` **全是 0 条**，成品页永远显示「没有质检问题」，而 lacan 的真实段落异常
是 **619 条**（清单只存前 60 条）——越有问题的书，界面越干净。

运行：python -X utf8 -m unittest discover -s tests
"""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import jsonio                # noqa: E402
import paths                 # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "webui"))
import server as ws          # noqa: E402


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix=".tmp-qa-")
        self.addCleanup(shutil.rmtree, self.base, True)
        self.root = os.path.join(self.base, "run-a")
        paths.ensure_tiered(self.root)


class TestReportQa(_Tmp):
    def _write_report(self, qa_block):
        rep = os.path.join(paths.report_dir(self.root), "report.json")
        jsonio.write(rep, {"book": {"title": "某书"}, "layout": {"pages": 310},
                           "qa": qa_block}, indent=1)
        return rep

    def test_issues_are_projected_from_the_real_keys(self):
        """report.json 的 qa 块**没有** issues 键。旧版直接读它，于是四本书的
        GET /report 全都返回 0 条，成品页永远显示「没有质检问题」，而实测 lacan
        的真实段落异常是 619 条（清单只存前 60）。这是最坏的一类静默漏报：
        越有问题的书，界面越干净。"""
        self._write_report({
            "issue_counts": {"EMPTY_PAGE": 9, "SPARSE_PAGE": 6, "SHORT_LINE": 70,
                             "LOW_SCORE": 5},
            "sparse_pages": [["EMPTY_PAGE", 2, "整页无文字"]],
            "short_lines": [["SHORT_LINE", 5, "目录"]],
            "low_score": [["LOW_SCORE", 0, "0.78 特神分析先峰源丛"]],
            "para_issues": [["SHORT_PARA", 4, "雅克·拉康"]],
            "cross_page_sample": [[3, "断句被切开", "甲行", "乙行"]],
            "cross_page_breaks": 58,
        })
        view = ws.report_view(self.root)
        qa = view["qa"]
        self.assertTrue(qa["issues"], "qa.issues 不许再是空的")
        kinds = [i["kind"] for i in qa["issues"]]
        self.assertIn("EMPTY_PAGE", kinds)
        self.assertIn("断句被切开", kinds)
        by = {i["kind"]: i for i in qa["issues"]}
        # 1 基 PDF 页号：qa 里存的是 0 基页下标
        self.assertEqual(by["EMPTY_PAGE"]["page"], 3)
        self.assertEqual(by["SHORT_LINE"]["page"], 6)
        self.assertEqual(by["EMPTY_PAGE"]["level"], "error")
        self.assertEqual(by["SPARSE_PAGE"]["level"] if "SPARSE_PAGE" in by else "error",
                         "error")
        self.assertEqual(by["LOW_SCORE"]["level"], "warn")
        self.assertEqual(by["SHORT_LINE"]["level"], "warn")
        self.assertEqual(by["断句被切开"]["level"], "warn")
        # 段落异常只有 book.md 行号，**不许冒充页码**
        self.assertIsNone(by["SHORT_PARA"]["page"])
        self.assertEqual(by["SHORT_PARA"]["level"], "info")
        # counts 是全量真数，不是清单长度
        self.assertEqual(qa["counts"]["SHORT_LINE"], 70)
        self.assertEqual(qa["counts"]["EMPTY_PAGE"], 9)
        self.assertIn("SHORT_PARA", qa["lower_bound"])
        # total 是下界：逐页类取 issue_counts 全量，跨页按 CROSS_PAGE 只算一次
        # total = counts 求和（与前端 kindTotal 同一口径）。注意 counts 是一个**划分**：
        # 跨页只靠「断句被切开 / 疑似连读」两个 kind 计，不再额外加一个 CROSS_PAGE，
        # 否则前端"检出 N 条"那张汇总会翻倍。
        self.assertEqual(qa["total"], sum(qa["counts"].values()))
        self.assertNotIn("CROSS_PAGE", qa["counts"])
        # 这里的四份清单都只有 1 条，远没到上限：不该谎报 truncated
        self.assertFalse(qa["truncated"])

        # 清单顶到上限（para_issues 上限 60）时必须标 truncated：real lacan 就是
        # 60 条而真值 619 条，标不出来就等于把 619 报成 60。
        self._write_report({"issue_counts": {"SHORT_LINE": 70},
                            "para_issues": [["SHORT_PARA", i, "第%d段" % i]
                                            for i in range(60)]})
        self.assertTrue(ws.report_view(self.root)["qa"]["truncated"])

    def test_real_lacan_report_has_issues(self):
        """真实数据兜底：runs/lacan/report/report.json 里 60 条段落异常不许再被报成 0。"""
        p = os.path.join(ROOT, "runs", "lacan", "report", "report.json")
        if not os.path.exists(p):
            self.skipTest("runs/lacan 未入库（运行产物）")
        qa = ws.report_view(os.path.join(ROOT, "runs", "lacan"))["qa"]
        self.assertGreater(len(qa["issues"]), 100)
        self.assertIn("SHORT_PARA", qa["counts"])
        self.assertGreater(qa["counts"]["SHORT_LINE"], 0)

    def test_missing_report_gives_empty_qa_not_500(self):
        """产物缺失时给空骨架，不许 500（报告页在没有 report.json 时也要能打开）。"""
        qa = ws.report_view(self.root)["qa"]
        self.assertEqual(qa["issues"], [])
        self.assertEqual(qa["counts"], {})
        self.assertEqual(qa["total"], 0)
        self.assertFalse(qa["truncated"])

    def test_broken_qa_shapes_do_not_crash(self):
        """report.json 是可被外部编辑的文件：坏形状只该少报，不该让整页 500。"""
        self._write_report({"sparse_pages": ["不是三元组"],
                            "short_lines": [["SHORT_LINE"]],
                            "cross_page_sample": [[1]],
                            "issue_counts": {"SHORT_LINE": "十条"},
                            "para_issues": None})
        qa = ws.report_view(self.root)["qa"]
        self.assertIsInstance(qa["issues"], list)
        self.assertIsInstance(qa["counts"], dict)


