"""decisions.py 适配层与 apply_decisions.py 配置化回填的回归测试。

用例全部对应"实测踩过的坑"，不是构造出来的假数据：

- test_from_disagree_real_repo：仓库里 out/disagree.json 196 条（A=37/B=27/?=132）
  转换后 verdict 分布必须不变——这份文件是 review_queue.json 的唯一上游。
- test_dry_run_does_not_touch_disk / test_dry_run_is_idempotent：旧版默认原地覆写、
  且对已回填目录再跑会刷出 6 条"未定位（原文已变？）"的假告警。
- test_apply_is_idempotent_via_status：旧版不幂等，跑第二遍分不清"没改"和"改错了"。
- test_multi_segment_is_applied：旧版把多差异段的裁决静默跳过（硬编码 #3/#18 从未生效）。
- test_require_single_segment_falls_back：显式打开时退回旧行为，但要报"跳过"而不是悄悄丢。
- test_backup_dir_only_touched_pages：旧版 .bak 只在首次创建、第二次运行不刷新。
- test_legacy_export：硬编码裁决一次性迁到 decisions.json，之后代码里不再留裁决。

运行：python -m unittest discover -s tests
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import apply_decisions as ap      # noqa: E402
import bookflow                   # noqa: E402
import decisions as dec           # noqa: E402
import jsonio                     # noqa: E402
from tests._tiers import slow     # noqa: E402


# ---------------------------------------------------------------------------
# 造数据的小工具
# ---------------------------------------------------------------------------

def page_json(name, lines):
    """一页 OCR 行级 JSON：lines 为 (y0, t) 列表。"""
    return {"name": name, "w": 2518, "h": 3535,
            "lines": [{"x0": 668.8, "y0": float(y0), "x1": 2108.5,
                       "y1": float(y0) + 60, "t": t, "s": 0.99}
                      for (y0, t) in lines]}


def read_bytes(p):
    """整份读成 bytes，用哈希以外最直接的方式判断"文件到底有没有动过"。"""
    with open(p, "rb") as f:
        return f.read()


def write_pages(d, pages):
    """把 {页名: page_json} 落盘到目录 d（页名带 .png，文件名再加 .json）。"""
    os.makedirs(d, exist_ok=True)
    for name, p in pages.items():
        jsonio.write(os.path.join(d, name + ".json"), p)


def run_ap(*args):
    """跑 apply_decisions.main()，返回 (退出码, 标准输出)。"""
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = ap.main(list(args))
    return rc, buf.getvalue()


def summary(out):
    """从输出里取机器可读的 SUMMARY 行，转成 dict。"""
    m = re.search(r"^SUMMARY (\{.*\})$", out, re.M)
    assert m, "输出里没有 SUMMARY 行：\n" + out
    return json.loads(m.group(1))


# ---------------------------------------------------------------------------
# decisions.py：三路来源 -> decisions
# ---------------------------------------------------------------------------

class TestFromDisagree(unittest.TestCase):
    def test_verdicts_carried_over(self):
        """verdict A/B 直接可用，? 保留成待裁决。"""
        src = [
            {"page": "p-001.png", "y0": 100.0, "A": "甲甲", "B": "甲乙",
             "verdict": "B", "why": "B 强"},
            {"page": "p-001.png", "y0": 200.0, "A": "丙丙", "B": "丙丙",
             "verdict": "?", "why": "判不出"},
        ]
        d = dec.from_disagree(src)
        self.assertEqual([e["verdict"] for e in d["decisions"]], ["B", "?"])
        self.assertEqual(d["decisions"][0]["status"], "pending")
        self.assertEqual(d["decisions"][0]["replacement"], None)
        self.assertEqual(dec.validate(d), [])

    def test_real_repo_disagree(self):
        """仓库现有 disagree.json：196 条，A=37 / B=27 / ?=132。

        分层布局后它在 runs/<book-id>/report/ 下（旧路径是仓库根的 out/）。
        两者都找一遍：目录被 .gitignore 排掉，换了机器就没有——缺失时跳过，不算失败。
        """
        p = None
        for cand in (os.path.join(ROOT, "runs", "hegel", "report", "disagree.json"),
                     os.path.join(ROOT, "out", "disagree.json")):
            if os.path.exists(cand):
                p = cand
                break
        if not p:
            self.skipTest("disagree.json 不存在（运行产物，未入库）")
        raw = jsonio.read(p)
        self.assertEqual(len(raw), 196)
        d = dec.from_disagree(raw)
        self.assertEqual(len(d["decisions"]), 196)
        self.assertEqual(dec.counts(d), {"A": 37, "B": 27, "?": 132})
        self.assertEqual(dec.validate(d), [])
        # key 必须在表内唯一，否则 merge/回写会互相覆盖
        keys = [e["key"] for e in d["decisions"]]
        self.assertEqual(len(keys), len(set(keys)))


class TestDisagreeSource(unittest.TestCase):
    """disagree 必须把「两侧是谁读的」写进候选文件，并跟着裁决表走。

    上一轮 lacan 的 2826 条队列拿 PDF 文字层冒充 A 侧，事后连产物里都查不出来
    （report 首行与 decisions 元数据各说各的）。来源必须随数据走。
    """

    def test_doc_shape_carries_source(self):
        doc = dec.from_disagree(
            [{"page": "p-001.png", "y0": 1.0, "A": "甲", "B": "乙", "verdict": "?"}],
            source={"a": "ocr_fix", "b": "ocr_tess",
                    "a_engine": {"producers": {"rapidocr 3.10": 8}},
                    "b_engine": {"producers": {"tesseract 5.4": 8}},
                    "pages_compared": 310})
        self.assertEqual(doc["source"]["a"], "ocr_fix")
        self.assertEqual(doc["source"]["b"], "ocr_tess")
        self.assertIn("a_engine", doc["source"])
        self.assertEqual(doc["source"]["queue_from"], "disagree")

    def test_load_any_reads_candidates_shape(self):
        """disagree.py 的输出是 {"source":…, "candidates":[…]}；load_any 要认。"""
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "disagree.json")
            jsonio.write(p, {"version": 1,
                             "source": {"a": "ocr_fix", "b": "ocr_tess",
                                        "a_engine": {"producers": {"rapidocr 3.10": 5}}},
                             "candidates": [{"page": "p-002.png", "y0": 5.0,
                                             "A": "甲乙", "B": "甲丙", "verdict": "B"}]})
            doc = dec.load_any(p)
            self.assertEqual(len(doc["decisions"]), 1)
            self.assertEqual(doc["decisions"][0]["verdict"], "B")
            self.assertEqual(doc["source"]["a"], "ocr_fix")
            self.assertEqual(doc["source"]["b"], "ocr_tess")

    def test_legacy_list_still_reads(self):
        """老的裸列表 disagree.json 必须照常读（三本既有工作目录里有）。"""
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "disagree.json")
            jsonio.write(p, [{"page": "p-001.png", "y0": 1.0, "A": "甲", "B": "乙",
                              "verdict": "?", "why": "w"}])
            doc = dec.load_any(p)
            self.assertEqual(doc["source"]["queue_from"], "disagree")
            self.assertEqual(len(doc["decisions"]), 1)

class TestFromQueue(unittest.TestCase):
    def test_queue_is_same_shape_as_disagree(self):
        """review_queue.json 就是 disagree 的人工筛选子集，字段完全一致。

        它没有任何生成脚本，所以只能靠 page@y0 主键、不能靠下标。
        """
        q = [{"page": "p-048.png", "y0": 2573.1, "A": "abc", "B": "abd",
              "verdict": "?"}]
        d = dec.from_queue(q)
        self.assertEqual(d["source"]["queue_from"], "queue")
        self.assertEqual(d["decisions"][0]["key"], "p-048.png@2573.1")


class TestFromAudit(unittest.TestCase):
    def _audit_dir(self, d):
        """造一份最小的 ocr 目录 + report.json（page_map 把 md 偏移映射到 PDF 页）。"""
        ocr = os.path.join(d, "ocr")
        write_pages(ocr, {
            "p-003.png": page_json("p-003.png", [
                (600.0, "上一行的正文内容。"),
                (659.5, "的结合，在刑罚的实施过程中，既使证据得到确认。"),
            ]),
        })
        report = os.path.join(d, "report.json")
        jsonio.write(report, {"layout": {"page_map": [[0, 3]]}})
        return ocr, report

    def test_hit_resolves_to_line(self):
        """反查链：pos -> page_map -> p-003.png.json -> 含 wrong 的行 -> y0 + 整行。"""
        with tempfile.TemporaryDirectory() as d:
            ocr, report = self._audit_dir(d)
            hits = [{"pos": 5, "len": 2, "wrong": "既使", "right": "即使",
                     "freq": 6462, "ctx": "…"}]
            doc = dec.from_audit(hits, report, ocr)
            e = doc["decisions"][0]
            self.assertEqual(e["verdict"], "B")
            self.assertEqual(e["page"], "p-003.png")
            self.assertEqual(e["y0"], 659.5)
            self.assertEqual(e["A"], "的结合，在刑罚的实施过程中，既使证据得到确认。")
            self.assertEqual(e["B"], "的结合，在刑罚的实施过程中，即使证据得到确认。")
            self.assertIn("既使", e["note"])
            self.assertEqual(dec.validate(doc), [])

    def test_hit_with_page_field_skips_page_map(self):
        """hit 自己带 page 时不该再走 pos 换算（老书 report.json 没有 page_map 也能用）。"""
        with tempfile.TemporaryDirectory() as d:
            ocr, _ = self._audit_dir(d)
            hits = [{"pos": 5, "len": 2, "wrong": "既使", "right": "即使",
                     "freq": 1, "page": 3, "ctx": "…"}]
            doc = dec.from_audit(hits, None, ocr)
            self.assertEqual(doc["decisions"][0]["page"], "p-003.png")
            self.assertEqual(doc["decisions"][0]["verdict"], "B")

    def test_unlocatable_hit_is_kept(self):
        """定位不到的 hit 不能丢：保留成 verdict=? + L3，note 写明未定位行。"""
        with tempfile.TemporaryDirectory() as d:
            ocr, report = self._audit_dir(d)
            hits = [
                # 页里没有这个词
                {"pos": 5, "len": 2, "wrong": "自白", "right": "白白",
                 "freq": 9, "ctx": "…"},
                # 完全没有页码信息（无 page、无 page_map）
                {"pos": 999, "len": 2, "wrong": "介人", "right": "介入",
                 "freq": 9, "ctx": "…"},
            ]
            doc = dec.from_audit(hits, report, ocr)
            self.assertEqual(len(doc["decisions"]), 2, "定位不到也必须留下证据")
            for e in doc["decisions"]:
                self.assertEqual(e["verdict"], "?")
                self.assertEqual(e["level"], "L3")
                self.assertIn("未定位行", e["note"])
            # 两条都在 p-003.png 上、y0 为 None，key 必须仍然互不相同
            self.assertNotEqual(doc["decisions"][0]["key"],
                                doc["decisions"][1]["key"])


class TestCrossLine(unittest.TestCase):
    """audit 定位不到的条目里，最常见的其实是"词被行长切断"。

    实测 run-guixun 的 20 条命中里有 2 条是这种；它们原先整条落成
    verdict=? + y0=None，人补的时候连改哪一行都不知道。
    """

    def _mk(self, lines):
        d = tempfile.mkdtemp(prefix="xl-")
        ocr = os.path.join(d, "ocr")
        os.makedirs(ocr)
        jsonio.write(os.path.join(ocr, "p-001.png.json"),
                     {"name": "p-001.png", "w": 2000, "h": 3000,
                      "lines": [{"x0": 100, "y0": float(y), "x1": 1800,
                                 "y1": float(y) + 60, "t": t, "s": 0.99}
                                for y, t in lines]})
        return d, ocr

    def test_cross_line_targets_the_right_line(self):
        """词被行长切断时，改上一行还是下一行取决于错字落在哪半。

        p-287 形态：「…刚刚人」+「狱还是…」，错的是本行末字；
        p-272 形态：「…言语介」+「人可怕…」，错的是下一行首字。
        判错的后果很重：整行覆盖会把两行内容互换。
        """
        d, ocr = self._mk([(640.9, "无论他是刚刚人"), (735.6, "狱还是即将出狱")])
        L, new = dec.find_cross_line(ocr, 1, "人狱", "入狱")
        self.assertEqual(L["y0"], 640.9)
        self.assertEqual(new, "无论他是刚刚入")

        d, ocr = self._mk([(1866.9, "人们的言语介"), (1959.9, "人可怕的沉默")])
        L, new = dec.find_cross_line(ocr, 1, "介人", "介入")
        self.assertEqual(L["y0"], 1959.9, "应改下一行，不能改上一行（整行覆盖会互换两行内容）")
        self.assertEqual(new, "入可怕的沉默")

    def test_cross_line_refuses_to_guess(self):
        """跨行是推断：命中不了、或有两个候选时不猜（猜错比不给更糟）。"""
        d, ocr = self._mk([(100.0, "完全无关的一行")])
        self.assertIsNone(dec.find_cross_line(ocr, 1, "介人", "介入"))

        d, ocr = self._mk([(100.0, "甲介"), (200.0, "人乙"),
                           (300.0, "丙介"), (400.0, "人丁")])
        self.assertIsNone(dec.find_cross_line(ocr, 1, "介人", "介入"))

    def test_from_audit_uses_cross_line_instead_of_giving_up(self):
        """接进 from_audit：跨行命中的 hit 必须变成可回填的 B，而不是 verdict=?。"""
        d, ocr = self._mk([(640.9, "无论他是刚刚人"), (735.6, "狱还是即将出狱")])
        doc = dec.from_audit([{"wrong": "人狱", "right": "入狱", "pos": 100,
                               "freq": 246, "page": 1}], None, ocr)
        e = doc["decisions"][0]
        self.assertEqual(e["verdict"], "B")
        self.assertEqual(e["y0"], 640.9)
        self.assertEqual(e["B"], "无论他是刚刚入")
        # note 里的词对必须是「人狱」→「入狱」（make_table 靠它分组）
        self.assertIn("「人狱」→「入狱」", e["note"])


class TestSameLineInlineAndCrossLine(unittest.TestCase):
    """P2：同一行既有行内错词、又有行尾跨行错词时，两份候选必须合成**一条**。

    实测复现（REVIEW-2026-11-18 §4）：页文本 y0=100「错误介人和刚刚人」、
    y0=180「狱开始」，audit 两项 介人→介入 / 人狱→入狱。旧版跨行命中直接 append，
    于是同一 key 出现两条，validate() 报「decisions[1] key 重复」拒绝整份文件。
    """

    def _mk(self):
        d = tempfile.mkdtemp(prefix="xl2-")
        self.addCleanup(shutil.rmtree, d, True)
        ocr = os.path.join(d, "ocr")
        os.makedirs(ocr)
        jsonio.write(os.path.join(ocr, "p-001.png.json"),
                     {"name": "p-001.png", "w": 2000, "h": 3000,
                      "lines": [{"x0": 100, "y0": 100.0, "x1": 1800, "y1": 160,
                                 "t": "错误介人和刚刚人", "s": 0.99},
                                {"x0": 100, "y0": 180.0, "x1": 1800, "y1": 240,
                                 "t": "狱开始", "s": 0.99}]})
        return ocr

    AUDIT = [{"wrong": "介人", "right": "介入", "pos": 3, "freq": 1, "page": 1},
             {"wrong": "人狱", "right": "入狱", "pos": 9, "freq": 1, "page": 1}]

    def test_same_line_conflicts_merge_into_one_entry(self):
        """同一行既有行内错词、又有行尾跨行错词时，两份候选必须合成**一条**。

        实测复现（REVIEW-2026-11-18 §4）：旧版跨行命中直接 append，同一 key
        出现两条，validate() 报「decisions[1] key 重复」拒绝整份文件。
        """
        doc = dec.from_audit(self.AUDIT, None, self._mk())
        keys = [e["key"] for e in doc["decisions"]]
        self.assertEqual(keys, ["p-001.png@100"], "同一行只能有一条裁决")
        self.assertEqual(dec.validate(doc), [])

        # 叠加后整行要同时含行内替换（介入）与跨行替换（入狱 -> 行尾入）
        e = doc["decisions"][0]
        self.assertEqual(e["verdict"], "B")
        self.assertEqual(e["A"], "错误介人和刚刚人")
        self.assertEqual(e["B"], "错误介入和刚刚入")
        # 两种说明都要在 note 里（人要知道这一条同时改了两个地方）
        self.assertIn("介人→介入", e["note"])
        self.assertIn("人狱", e["note"])

    def test_cross_line_only_and_unmergeable_conflict(self):
        """只有跨行候选时仍按 B 给出定位好的整行；两段改法叠加不上时合成 ?。"""
        doc = dec.from_audit([{"wrong": "人狱", "right": "入狱", "pos": 9,
                               "freq": 1, "page": 1}], None, self._mk())
        e = doc["decisions"][0]
        self.assertEqual(e["verdict"], "B")
        self.assertEqual(e["y0"], 100.0)
        self.assertEqual(e["B"], "错误介人和刚刚入")

        # 两段改法叠加不上（会互相破坏）-> 一条 verdict=?，而不是两条同 key
        d = tempfile.mkdtemp(prefix="xl3-")
        self.addCleanup(shutil.rmtree, d, True)
        ocr = os.path.join(d, "ocr")
        os.makedirs(ocr)
        jsonio.write(os.path.join(ocr, "p-001.png.json"),
                     {"name": "p-001.png", "w": 2000, "h": 3000,
                      "lines": [{"x0": 100, "y0": 100.0, "x1": 1800, "y1": 160,
                                 "t": "甲乙丙", "s": 0.99},
                                {"x0": 100, "y0": 180.0, "x1": 1800, "y1": 240,
                                 "t": "丁戊", "s": 0.99}]})
        doc = dec.from_audit([{"wrong": "乙丙", "right": "乙己", "pos": 1,
                               "freq": 1, "page": 1},
                              {"wrong": "丙丁", "right": "巳丁", "pos": 5,
                               "freq": 1, "page": 1}], None, ocr)
        self.assertEqual(len(doc["decisions"]), 1)
        e = doc["decisions"][0]
        self.assertEqual(e["verdict"], "?")
        self.assertIn("同一行有两种改法", e["note"])
        self.assertEqual(dec.validate(doc), [])


class TestSamePageSameWord(unittest.TestCase):
    """P2：同页出现多处同一个错词时，候选必须定位到**它自己那一处**。

    实测形态（lacan p-204）：一页里两处「分辩→分辨」、两处「归人→归入」。
    旧实现取该页第一个含错词的行、再在该行替换第一次出现的词，于是第二条候选
    被定位到前一个实例：裁决是 B（整行覆盖），显式回填时改掉的是本该保留的那
    一处，真正错的那一处反而没改——静默改坏正文。
    """

    def _mk(self, lines):
        d = tempfile.mkdtemp(prefix="sp-")
        self.addCleanup(shutil.rmtree, d, True)
        ocr = os.path.join(d, "ocr")
        os.makedirs(ocr)
        jsonio.write(os.path.join(ocr, "p-001.png.json"),
                     {"name": "p-001.png", "w": 2000, "h": 3000,
                      "lines": [{"x0": 100, "y0": float(y), "x1": 1800,
                                 "y1": float(y) + 60, "t": t, "s": 0.99}
                                for y, t in lines]})
        return ocr

    LINES = [(1012.4, "下的性别。（译按：这些词汇里面很好分辩，但要翻译成中文则"),
             (1155.7, "据语境来分辩所指，故译文并没有在每一处都严格标记出")]

    HITS = [{"wrong": "分辩", "right": "分辨", "pos": 100, "freq": 712, "page": 1,
             "ctx": "性别。（译按：这些词汇里面很好分辩，但要翻译成中文则 难免会给"},
            {"wrong": "分辩", "right": "分辨", "pos": 400, "freq": 712, "page": 1,
             "ctx": "义。但中文的一个特色也正是依 据语境来分辩所指，故译文并没有"}]

    def test_each_hit_targets_its_own_line(self):
        """两条候选各自落在**不同**的行上，且都改对了位置。"""
        doc = dec.from_audit(self.HITS, None, self._mk(self.LINES))
        keys = [e["key"] for e in doc["decisions"]]
        self.assertEqual(keys, ["p-001.png@1012.4", "p-001.png@1155.7"],
                         "两条候选被合并到同一行，说明定位退化成了取首行")
        self.assertEqual(doc["decisions"][0]["B"],
                         "下的性别。（译按：这些词汇里面很好分辨，但要翻译成中文则")
        self.assertEqual(doc["decisions"][1]["B"],
                         "据语境来分辨所指，故译文并没有在每一处都严格标记出")
        self.assertEqual(dec.validate(doc), [])

    def test_same_line_second_occurrence(self):
        """同一行里有**两处**同一个词时，只改候选指的那一处。

        行首留够 20 字，让 audit 的 ctx 窗口（命中点前 20 字 + 后 18 字）真的
        能把两处区分开——否则窗口会覆盖整行、两处看起来一模一样，那就该降级。
        """
        line = "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉" + "先看分辩甲，再看分辩乙"
        i2 = line.index("分辩", line.index("分辩") + 2)      # 第二处的偏移
        hit = {"wrong": "分辩", "right": "分辨", "pos": 40, "freq": 712, "page": 1,
               "ctx": line[max(0, i2 - 20):i2 + 2 + 18]}
        doc = dec.from_audit([hit], None, self._mk([(100.0, line)]))
        e = doc["decisions"][0]
        self.assertEqual(e["verdict"], "B")
        self.assertEqual(e["A"], line)
        # ctx 与第二处一致，应改后一个「分辩」，前一个保持原样
        self.assertEqual(e["B"], line.replace("分辩", "分辨", 1)
                                          .replace("分辩", "分辨", 1)
                                          if False else
                         line[:i2] + "分辨" + line[i2 + 2:])

    def test_ambiguous_context_falls_back_to_question(self):
        """上下文区分不出来时降级成 ?，**绝不猜一个位置**。"""
        lines = [(100.0, "分辩甲"), (200.0, "分辩乙")]
        hits = [{"wrong": "分辩", "right": "分辨", "pos": 5, "freq": 712, "page": 1,
                 "ctx": "完全对不上的另一段上下文"}]
        doc = dec.from_audit(hits, None, self._mk(lines))
        e = doc["decisions"][0]
        self.assertEqual(e["verdict"], "?", "猜不出位置时必须交人工，不能给 B")
        self.assertIn("未定位到具体实例", e["note"])
        self.assertEqual(dec.validate(doc), [])

    def test_legacy_hit_without_ctx_still_works_when_unique(self):
        """没有 ctx 的老数据：全页只此一处时仍能定位（不因缺字段而退化）。"""
        lines = [(100.0, "他引人了新方法。"), (200.0, "别的一行。")]
        hit = {"wrong": "引人", "right": "引入", "pos": 3, "freq": 1, "page": 1}
        doc = dec.from_audit([hit], None, self._mk(lines))
        self.assertEqual(doc["decisions"][0]["verdict"], "B")
        self.assertEqual(doc["decisions"][0]["B"], "他引入了新方法。")

    def test_duplicate_hits_on_same_instance_merge(self):
        """同一处被 2/3-gram 重复命中：仍只叠一次替换，key 唯一。"""
        lines = [(100.0, "很好分辩的地方")]
        hits = [{"wrong": "分辩", "right": "分辨", "pos": 3, "freq": 712, "page": 1,
                 "ctx": "很好分辩的地方"},
                {"wrong": "好分", "right": "好扮", "pos": 2, "freq": 1, "page": 1,
                 "ctx": "很好分辩的地方"}]
        doc = dec.from_audit(hits, None, self._mk(lines))
        self.assertEqual(len(doc["decisions"]), 1)
        self.assertEqual(dec.validate(doc), [])

class TestOccurrenceAndConfirm(unittest.TestCase):
    """audit 候选必须记住「行内第几处」，定位不稳时强制人工整行确认。

    audit.py 记了字符位置 pos，但 pos 是 book.md 的偏移，回填发生在 OCR 目录里，
    中间隔着合段/删页眉/裁图区，偏移对不上。真正可用的是候选自带的 ctx。
    """

    def _mk(self, lines):
        d = tempfile.mkdtemp(prefix="occ-")
        self.addCleanup(shutil.rmtree, d, True)
        ocr = os.path.join(d, "ocr")
        os.makedirs(ocr)
        jsonio.write(os.path.join(ocr, "p-001.png.json"),
                     {"name": "p-001.png", "w": 2000, "h": 3000,
                      "lines": [{"x0": 100, "y0": float(y), "x1": 1800,
                                 "y1": float(y) + 60, "t": t, "s": 0.99}
                                for y, t in lines]})
        return ocr

    def test_occ_records_line_and_ordinal(self):
        """定位成功时记录行号/行内偏移/第几处/共几处。"""
        line = "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉" + "先看分辩甲，再看分辩乙"
        i2 = line.index("分辩", line.index("分辩") + 2)
        hit = {"wrong": "分辩", "right": "分辨", "pos": 40, "freq": 712, "page": 1,
               "ctx": line[max(0, i2 - 20):i2 + 2 + 18]}
        doc = dec.from_audit([hit], None, self._mk([(100.0, line)]))
        occ = doc["decisions"][0]["occ"]
        self.assertEqual(occ["line"], 0)
        self.assertEqual(occ["col"], i2)
        self.assertEqual(occ["ordinal"], 2)
        self.assertEqual(occ["total"], 2)

    def test_undependable_location_requires_line_confirm(self):
        """同页多处同词、ctx 又区分不出来：必须标 need_line_confirm 且不给 B。"""
        lines = [(100.0, "分辩甲"), (200.0, "分辩乙")]
        hit = {"wrong": "分辩", "right": "分辨", "pos": 5, "freq": 712, "page": 1,
               "ctx": "完全对不上的另一段上下文"}
        doc = dec.from_audit([hit], None, self._mk(lines))
        e = doc["decisions"][0]
        self.assertEqual(e["verdict"], "?", "定位不可靠时不许给 B")
        self.assertTrue(e.get("need_line_confirm"), "必须标记「要人工整行确认」")
        self.assertIn("必须人工整行确认", e["note"])
        self.assertIsNone(e.get("occ"), "没定位成功就不该编一个 occ 出来")

    def test_unique_location_is_not_flagged(self):
        """全页只此一处时不该被标记成不可靠（否则每条都要人工确认）。"""
        hit = {"wrong": "引人", "right": "引入", "pos": 3, "freq": 1, "page": 1}
        doc = dec.from_audit([hit], None, self._mk([(100.0, "他引人了新方法。")]))
        e = doc["decisions"][0]
        self.assertEqual(e["verdict"], "B")
        self.assertFalse(e.get("need_line_confirm"))

    def test_occ_survives_roundtrip_and_old_entries_unchanged(self):
        """occ 必须能落盘读回；**老条目不带 occ 时不许补空字段**（会破坏逐字节幂等）。"""
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "decisions.json")
            e = dec.make_decision("p-001.png", 10.0, verdict="B",
                                  occ={"line": 2, "col": 17, "ordinal": 2, "total": 3})
            dec.write(p, dec._doc([e]))
            back = dec.read(p)["decisions"][0]
            self.assertEqual(back["occ"]["ordinal"], 2)
            legacy = dec.make_decision("p-002.png", 20.0, verdict="B")
            self.assertNotIn("occ", legacy)
            self.assertNotIn("need_line_confirm", legacy)
            self.assertEqual(dec.validate(dec._doc([legacy])), [])

class TestMergeAndIO(unittest.TestCase):
    def test_merge_semantics(self):
        """按 key 合并，后者覆盖前者（重新裁决时以新为准），且保序。"""
        a = dec.from_disagree([
            {"page": "p-001.png", "y0": 100.0, "A": "甲", "B": "乙", "verdict": "?"},
            {"page": "p-002.png", "y0": 200.0, "A": "丙", "B": "丁", "verdict": "?"},
        ])
        b = dec.from_disagree([
            {"page": "p-001.png", "y0": 100.0, "A": "甲", "B": "乙", "verdict": "B"},
        ])
        m = dec.merge(a, b)
        self.assertEqual(len(m["decisions"]), 2, "同 key 合并，不是追加")
        self.assertEqual([e["key"] for e in m["decisions"]],
                         ["p-001.png@100", "p-002.png@200"], "顺序不能变")
        self.assertEqual(m["decisions"][0]["verdict"], "B", "后来的覆盖先前的")
        self.assertEqual(m["decisions"][1]["verdict"], "?")
        # 裸列表（没有 decisions 外壳）同样接受，且后者赢
        m = dec.merge([dec.make_decision("p-001.png", 1.0, B="乙", verdict="B")],
                      {"version": 1, "source": {}, "match": {},
                       "decisions": [dec.make_decision("p-001.png", 1.0, B="丙",
                                                       verdict="B")]})
        self.assertEqual(len(m["decisions"]), 1)
        self.assertEqual(m["decisions"][0]["B"], "丙")

    def test_key_normalization(self):
        """主键必须归一：浮点尾差、数字页码与页名都要落在同一个空间。

        y0 的浮点尾差造出两个 key，status 回写与 merge 去重会全部失效；
        页码与页名不归一，audit 与 disagree 两条来源就永远对不上。
        """
        self.assertEqual(dec.key_of("p-001.png", 2109.6), "p-001.png@2109.6")
        self.assertEqual(dec.key_of("p-001.png", 2109.6000000000004),
                         "p-001.png@2109.6")
        self.assertEqual(dec.key_of("p-001.png", 2109.0), "p-001.png@2109")
        for raw in (53, "53", "p-053.png"):
            with self.subTest(page=raw):
                self.assertEqual(dec.page_name(raw), "p-053.png")

    def test_validate_rejects_bad_entries(self):
        """裁决表写错宁可报错停下，也不能像旧版那样静默跳过某条裁决。"""
        bad = {"version": 1, "source": {}, "match": {},
               "decisions": [
                   {"key": "a", "page": "p-001.png", "y0": 1.0, "A": "", "B": "",
                    "verdict": "X", "replacement": None, "level": "L1",
                    "note": "", "status": "pending"},
                   {"key": "b", "page": "p-001.png", "y0": 2.0, "A": "", "B": "",
                    "verdict": "C", "replacement": None, "level": "L1",
                    "note": "", "status": "pending"},
                   {"key": "a", "page": "p-001.png", "y0": 3.0, "A": "", "B": "",
                    "verdict": "A", "replacement": None, "level": "L1",
                    "note": "", "status": "pending"},
               ]}
        probs = dec.validate(bad)
        self.assertTrue(any("verdict 非法" in p for p in probs))
        self.assertTrue(any("缺 replacement" in p for p in probs))
        self.assertTrue(any("key 重复" in p for p in probs))

    def test_io_roundtrip_and_dispatch(self):
        """写盘/读回一致；load_any 按内容分派（audit 的 hit 有 wrong/right，
        disagree 有 A/B+why），定位不到的保留成 ?。"""
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "out", "decisions.json")
            src = dec.from_disagree([{"page": "p-001.png", "y0": 1.0,
                                      "A": "甲", "B": "乙", "verdict": "B"}])
            dec.write(p, src)
            self.assertTrue(os.path.exists(p))
            back = dec.read(p)
            self.assertEqual(back["decisions"][0]["key"], "p-001.png@1")
            self.assertEqual(back["decisions"][0]["B"], "乙")

            pa = os.path.join(d, "audit.json")
            jsonio.write(pa, [{"pos": 1, "len": 2, "wrong": "甲", "right": "乙"}])
            doc = dec.load_any(pa, ocr=os.path.join(d, "nope"))
            self.assertEqual(doc["source"]["queue_from"], "audit")
            self.assertEqual(doc["decisions"][0]["verdict"], "?")   # 定位不到 -> 保留

            pd = os.path.join(d, "disagree.json")
            jsonio.write(pd, [{"page": "p-001.png", "y0": 1.0, "A": "甲", "B": "乙",
                               "verdict": "B", "why": "w"}])
            self.assertEqual(dec.load_any(pd)["source"]["queue_from"], "disagree")


def _fixture(d, extra_lines=None):
    """造一份"两个多差异段"的 OCR 目录，返回 (ocr 目录, decisions 路径)。"""
    ocr = os.path.join(d, "ocr_merged")
    write_pages(ocr, {
        "p-048.png": page_json("p-048.png", extra_lines or [
            (100.0, "无关的上一行。"),
            (2573.1, "fang istTat,就是这个意思。"),
            (2600.0, "无关的下一行。"),
        ]),
        "p-303.png": page_json("p-303.png", [
            (1889.4, "mie Verlag，Berlin1964.(哥特弗利德"),
        ]),
    })
    decisions_path = os.path.join(d, "out", "decisions.json")
    dec.write(decisions_path, dec.from_disagree([
        {"page": "p-048.png", "y0": 2573.1,
         "A": "fang istTat,就是这个意思。", "B": "fang ist Tat，就是这个意思。",
         "verdict": "B", "why": "两处差异"},
        {"page": "p-303.png", "y0": 1889.4,
         "A": "mie Verlag，Berlin1964.(哥特弗利德",
         "B": "mie Verlag，Berlin 1964.（哥特弗利德",
         "verdict": "B", "why": "三处差异"},
    ]))
    return ocr, decisions_path


class TestDryRun(unittest.TestCase):
    def test_dry_run_does_not_touch_disk(self):
        """默认必须是 dry-run：旧版默认原地覆写，跑错一次就污染 OCR 结果。"""
        with tempfile.TemporaryDirectory() as d:
            ocr, dp = _fixture(d)
            before = {n: read_bytes(os.path.join(ocr, n))
                      for n in os.listdir(ocr)}
            rc, out = run_ap("--work", d, "--decisions", dp)
            self.assertEqual(rc, 0)
            after = {n: read_bytes(os.path.join(ocr, n))
                     for n in os.listdir(ocr)}
            self.assertEqual(before, after, "dry-run 绝不能改文件")
            # 备份不能落在被备份的目录内部（O10）：路径必须指向 <work>/.backup/
            self.assertFalse(os.path.exists(os.path.join(ocr, ".bak")))
            s = summary(out)
            self.assertTrue(s["dry_run"])
            self.assertEqual(s["will_apply"], 2)
            self.assertEqual(s["applied"], 0)

    def test_dry_run_is_idempotent(self):
        """同一目录连跑两次 dry-run，四个数字必须完全一致（旧版会刷假告警）。"""
        with tempfile.TemporaryDirectory() as d:
            ocr, dp = _fixture(d)
            _, out1 = run_ap("--work", d, "--decisions", dp)
            _, out2 = run_ap("--work", d, "--decisions", dp)
            self.assertEqual(summary(out1), summary(out2))


class TestApply(unittest.TestCase):
    def test_apply_writes_backup_and_status(self):
        """--apply：备份只含本次改的页、status 回写 applied、再跑一次将应用 0 处。"""
        with tempfile.TemporaryDirectory() as d:
            ocr, dp = _fixture(d)
            _, out = run_ap("--work", d, "--decisions", dp, "--apply")
            s = summary(out)
            self.assertEqual(s["applied"], 2)
            self.assertEqual(s["missing"], 0)

            # 文本真的改了（整行覆盖，两处/三处差异段都生效）
            got = jsonio.read(os.path.join(ocr, "p-048.png.json"))
            self.assertIn("fang ist Tat，就是这个意思。", [L["t"] for L in got["lines"]])
            got = jsonio.read(os.path.join(ocr, "p-303.png.json"))
            self.assertIn("mie Verlag，Berlin 1964.（哥特弗利德",
                          [L["t"] for L in got["lines"]])

            # 备份：一次运行一个时间戳目录，且只放本次真要改的页。
            # **位置**是 $(work)/.backup/<src名>/<ts>/，不再是 <src>/.bak/
            # （IO-CONVENTIONS §2 O10：备份落在数据目录内部会被 prune 连根删掉）。
            bakroot = os.path.join(d, ".backup", "ocr_merged")
            self.assertTrue(os.path.isdir(bakroot), bakroot)
            self.assertFalse(os.path.exists(os.path.join(ocr, ".bak")),
                             "备份不许留在被备份的目录里")
            subs = os.listdir(bakroot)
            self.assertEqual(len(subs), 1)
            files = sorted(os.listdir(os.path.join(bakroot, subs[0])))
            self.assertEqual(files, ["p-048.png.json", "p-303.png.json"])
            # 备份内容是改动前的原文
            old = jsonio.read(os.path.join(bakroot, subs[0], "p-048.png.json"))
            self.assertIn("fang istTat,就是这个意思。", [L["t"] for L in old["lines"]])

            # status 回写，让"落没落地"可观测
            doc = dec.read(dp)
            self.assertEqual({e["status"] for e in doc["decisions"]}, {"applied"})

            # 幂等：第二遍 将应用 0 处、此前已应用 2 处
            _, out2 = run_ap("--work", d, "--decisions", dp)
            s2 = summary(out2)
            self.assertEqual(s2["will_apply"], 0)
            self.assertEqual(s2["already_applied"], 2)
            self.assertEqual(s2["applied"], 0)

    def test_backup_can_be_disabled_or_redirected(self):
        """备份的两个开关：--no-backup 不留备份，--backup-dir 换位置。"""
        with tempfile.TemporaryDirectory() as d:
            ocr, dp = _fixture(d)
            run_ap("--work", d, "--decisions", dp, "--apply", "--no-backup")
            self.assertFalse(os.path.exists(os.path.join(d, ".backup")))
        with tempfile.TemporaryDirectory() as d:
            ocr, dp = _fixture(d)
            bak = os.path.join(d, "baks")
            run_ap("--work", d, "--decisions", dp, "--apply", "--backup-dir", bak)
            self.assertEqual(len(os.listdir(bak)), 1)

    def test_page_path_tolerates_padding_mismatch(self):
        """页名补零位数与磁盘不一致时也必须能回填。

        旧版 plan() 直接拼 page + ".json"，而 decisions.py 生成裁决时走的是带补零
        容错的 _page_path：裁决表是 p-001.png.json，回填却去找 p-1.png.json，
        结果"能生成裁决、回填时全部 missing"。
        """
        with tempfile.TemporaryDirectory() as d:
            ocr = os.path.join(d, "ocr_merged")
            # 磁盘上是 3 位补零，裁决里写的是不补零的页名
            write_pages(ocr, {"p-001.png": page_json("p-001.png",
                                                      [(10.0, "他引人了新方法。")])})
            doc = {"version": 1, "source": {"a": "t"}, "match": {"y_tol": 1.0},
                   "decisions": [
                       {"key": "p-1.png@10", "page": "p-1.png", "y0": 10.0,
                        "A": "他引人了新方法。", "B": "他引入了新方法。",
                        "verdict": "B", "replacement": None, "level": "L2",
                        "status": "pending"}]}
            dp = os.path.join(d, "decisions.json")
            dec.write(dp, doc)
            _, out = run_ap("--work", d, "--decisions", dp, "--apply")
            s = summary(out)
            self.assertEqual(s["missing"], 0, out)
            self.assertEqual(s["applied"], 1, out)
            got = jsonio.read(os.path.join(ocr, "p-001.png.json"))
            self.assertIn("他引入了新方法。", [L["t"] for L in got["lines"]])

    def test_missing_page_reports_not_crash(self):
        """页文件真的不存在时，page_path 返回 None，plan 必须报 missing 而不是抛 TypeError。"""
        with tempfile.TemporaryDirectory() as d:
            ocr = os.path.join(d, "ocr_merged")
            os.makedirs(ocr, exist_ok=True)
            doc = {"version": 1, "source": {"a": "t"}, "match": {"y_tol": 1.0},
                   "decisions": [
                       {"key": "p-999.png@10", "page": "p-999.png", "y0": 10.0,
                        "A": "甲", "B": "乙", "verdict": "B",
                        "replacement": None, "level": "L2", "status": "pending"}]}
            dp = os.path.join(d, "decisions.json")
            dec.write(dp, doc)
            items, _ = ap.plan(dec.read(dp), ocr)
            self.assertEqual([it["kind"] for it in items], ["missing"])
            self.assertIn("找不到页文件", items[0]["reason"])

    def test_verdict_c_overrides_whole_line(self):
        """verdict=C 用 replacement 整行覆盖（两者都不对时人工给的写法）。"""
        with tempfile.TemporaryDirectory() as d:
            ocr = os.path.join(d, "ocr_merged")
            write_pages(ocr, {"p-001.png": page_json("p-001.png",
                                                      [(10.0, "原行文本甲。")])})
            dp = os.path.join(d, "out", "decisions.json")
            dec.write(dp, {"version": 1, "source": {}, "match": {},
                           "decisions": [dec.make_decision(
                               "p-001.png", 10.0, A="原行文本甲。", B="原行文本乙。",
                               verdict="C", replacement="人工定的写法丙。")]})
            run_ap("--work", d, "--decisions", dp, "--apply")
            got = jsonio.read(os.path.join(ocr, "p-001.png.json"))
            self.assertEqual(got["lines"][0]["t"], "人工定的写法丙。")

    def test_require_single_segment_falls_back(self):
        """打开 require_single_segment 时退回旧行为：多差异段跳过，但要报出来而非静默。"""
        with tempfile.TemporaryDirectory() as d:
            ocr, dp = _fixture(d)
            doc = dec.read(dp)
            doc["match"]["require_single_segment"] = True
            dec.write(dp, doc)
            _, out = run_ap("--work", d, "--decisions", dp)
            s = summary(out)
            self.assertEqual(s["will_apply"], 0)
            self.assertEqual(s["skipped"], 2)
            self.assertIn("差异段", out)

    def test_missing_and_mismatch_are_counted(self):
        """定位不到 / 原文与 A 不符，必须分开计数，不能混成一句"未定位（原文已变？）"。"""
        with tempfile.TemporaryDirectory() as d:
            ocr = os.path.join(d, "ocr_merged")
            write_pages(ocr, {"p-001.png": page_json("p-001.png", [
                (10.0, "被告文本已被别的规则改过。"),
                (500.0, "别的一行。"),
            ])})
            dp = os.path.join(d, "out", "decisions.json")
            dec.write(dp, {"version": 1, "source": {}, "match": {}, "decisions": [
                dec.make_decision("p-001.png", 10.0, A="原行文本。", B="新行文本。",
                                  verdict="B"),
                dec.make_decision("p-001.png", 900.0, A="很远的一行。", B="新的。",
                                  verdict="B"),
                dec.make_decision("p-404.png", 10.0, A="缺页里的行。", B="新的。",
                                  verdict="B"),
            ]})
            _, out = run_ap("--work", d, "--decisions", dp)
            s = summary(out)
            self.assertEqual(s["missing"], 3)
            self.assertEqual(s["will_apply"], 0)

    def test_verdict_a_and_question_never_touch_page_files(self):
        """A（保留原样）/ ?（未裁决）只是登记：页文件不存在也不该报"未定位"。"""
        with tempfile.TemporaryDirectory() as d:
            ocr = os.path.join(d, "ocr_merged")
            write_pages(ocr, {"p-001.png": page_json("p-001.png", [(10.0, "甲。")])})
            dp = os.path.join(d, "out", "decisions.json")
            dec.write(dp, {"version": 1, "source": {}, "match": {}, "decisions": [
                dec.make_decision("p-999.png", 10.0, A="甲。", B="乙。", verdict="A"),
                dec.make_decision("p-998.png", 10.0, A="甲。", B="乙。", verdict="?"),
            ]})
            _, out = run_ap("--work", d, "--decisions", dp)
            s = summary(out)
            self.assertEqual(s["skipped"], 2)
            self.assertEqual(s["missing"], 0)

    def test_missing_decisions_file_exits(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit):
                run_ap("--work", d)

    def test_invalid_decisions_exits(self):
        with tempfile.TemporaryDirectory() as d:
            ocr = os.path.join(d, "ocr_merged")
            write_pages(ocr, {"p-001.png": page_json("p-001.png", [(10.0, "甲。")])})
            os.makedirs(os.path.join(d, "out"), exist_ok=True)
            dp = os.path.join(d, "out", "decisions.json")
            jsonio.write(dp, {"version": 1, "source": {}, "match": {},
                              "decisions": [{"key": "k", "page": "p-001.png",
                                             "y0": 10.0, "A": "甲。", "B": "乙。",
                                             "verdict": "C", "replacement": None,
                                             "level": "L1", "note": "",
                                             "status": "pending"}]})
            with self.assertRaises(SystemExit):
                run_ap("--work", d, "--decisions", dp)


class TestLegacyMigration(unittest.TestCase):
    """旧"硬编码裁决表"的迁移通道。

    表已经不写在源码里了（写在源码里 = 改一条裁决要改代码，也没法 diff 出改了哪条），
    改成一个数据文件；这里验证"按旧表的形状喂进来 -> 等价的 decisions.json"仍然成立。
    """

    QUEUE = [{"page": "p-%03d.png" % i, "y0": float(i * 100), "A": "A%d 行" % i,
              "B": "B%d 行" % i, "verdict": "?"} for i in range(1, 21)]

    # 形状与旧 DECISIONS 一致：{序号: (verdict, replacement, 说明)}
    LEGACY = {1: ("B", None, "第一处"), 2: ("B", None, "第二处"),
              3: ("B", None, "第三处（两个差异段）"), 4: ("A", None, "第四处"),
              5: ("B", None, ""), 6: ("A", None, ""), 7: ("?", None, "行尾破折号"),
              8: ("?", None, "上标脚注数字"), 9: ("A", None, ""),
              10: ("B", None, ""), 11: ("?", None, "仅空格差异"),
              12: ("B", None, ""), 13: ("A", None, ""), 14: ("B", None, ""),
              15: ("A", None, ""), 16: ("?", None, "仅空格差异"),
              17: ("A", None, ""), 18: ("B", None, "三个差异段"),
              19: ("A", None, ""), 20: ("A", None, "")}
    # {序号: (level, 说明)}
    NEEDS_HUMAN = {4: ("L3", "裴頠：原书印作颂"),
                   19: ("L3", "萧萣父：字形介于两者之间"),
                   20: ("L3", "萧萣父：同上"),
                   8: ("L3", "行末上标是脚注序号，应转成脚注")}

    def _table_file(self, d):
        p = os.path.join(d, "out", "legacy_decisions.json")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        jsonio.write(p, {
            "decisions": {str(k): list(v) for k, v in self.LEGACY.items()},
            "needs_human": {str(k): list(v) for k, v in self.NEEDS_HUMAN.items()},
        })
        return p

    def test_legacy_export_preserves_verdicts(self):
        """内置旧表 20 条 -> decisions.json：verdict 分布不变，下标 -> page@y0 主键。"""
        doc = ap.legacy_to_decisions(self.QUEUE, ap.LEGACY_DECISIONS,
                                     ap.LEGACY_NEEDS_HUMAN)
        self.assertEqual(len(doc["decisions"]), 20)
        self.assertEqual(dec.counts(doc), {"A": 8, "B": 8, "?": 4})
        self.assertEqual(doc["decisions"][0]["key"], "p-001.png@100")
        self.assertEqual(doc["decisions"][0]["verdict"], "B")
        self.assertEqual(doc["decisions"][2]["key"], "p-003.png@300")
        self.assertEqual(doc["source"]["queue_from"], "queue")
        self.assertEqual(dec.validate(doc), [])

    def test_legacy_marks_l3_entries(self):
        """留给人的条目迁成 level=L3 + 长 note，不能只剩一句终端打印（旧版打印完就丢了）。"""
        doc = ap.legacy_to_decisions(self.QUEUE, ap.LEGACY_DECISIONS,
                                     ap.LEGACY_NEEDS_HUMAN)
        l3 = [e for e in doc["decisions"] if e["level"] == "L3"]
        self.assertEqual(len(l3), 4)
        notes = " ".join(e["note"] for e in l3)
        for kw in ("裴頠", "萧萣父", "脚注"):
            self.assertIn(kw, notes, "留给人的条目必须带上判断依据，否则迁移后就丢了")

    def test_export_legacy_cli_uses_builtin_table(self):
        """CLI 不给 --legacy-table 时用内置旧表（部署目录里没有迁移数据文件也能跑）。"""
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "out")
            os.makedirs(out)
            jsonio.write(os.path.join(out, "review_queue.json"), self.QUEUE)
            dst = os.path.join(d, "legacy.json")
            rc, txt = run_ap("--work", d, "--export-legacy", dst)
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.exists(dst))
            self.assertIn("20 条", txt)
            self.assertEqual(len(dec.read(dst)["decisions"]), 20)

    def test_export_legacy_cli_reads_table_file(self):
        """显式给 --legacy-table 时以文件为准（换一本书的迁移不改代码）。"""
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "out")
            os.makedirs(out)
            jsonio.write(os.path.join(out, "review_queue.json"), self.QUEUE)
            self._table_file(d)
            dst = os.path.join(d, "legacy.json")
            rc, _ = run_ap("--work", d, "--export-legacy", dst,
                           "--legacy-table", "out/legacy_decisions.json")
            self.assertEqual(rc, 0)
            self.assertEqual(len(dec.read(dst)["decisions"]), 20)

    def test_export_legacy_missing_table_file_exits(self):
        """显式指定了不存在的表文件时必须报错，不能静默退回内置表。"""
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "out")
            os.makedirs(out)
            jsonio.write(os.path.join(out, "review_queue.json"), self.QUEUE)
            with self.assertRaises(SystemExit):
                run_ap("--work", d, "--export-legacy", os.path.join(d, "x.json"),
                       "--legacy-table", "out/nope.json")


class TestCliCompat(unittest.TestCase):
    def test_queue_flag_still_works(self):
        """--queue 保留向后兼容：能用旧队列跑（只是没有裁决，全是待裁决）。"""
        with tempfile.TemporaryDirectory() as d:
            ocr = os.path.join(d, "ocr_merged")
            write_pages(ocr, {"p-001.png": page_json("p-001.png", [(10.0, "甲。")])})
            q = os.path.join(d, "review_queue.json")
            jsonio.write(q, [{"page": "p-001.png", "y0": 10.0, "A": "甲。",
                              "B": "乙。", "verdict": "?"}])
            rc, out = run_ap("--work", d, "--queue", q)
            self.assertEqual(rc, 0)
            self.assertEqual(summary(out)["skipped"], 1)

    def test_dry_run_flag_still_works(self):
        """--dry-run 保留（旧脚本就带这个参数，被别处调用时不能报错）。"""
        with tempfile.TemporaryDirectory() as d:
            ocr, dp = _fixture(d)
            rc, out = run_ap("--work", d, "--decisions", dp, "--dry-run")
            self.assertEqual(rc, 0)
            self.assertTrue(summary(out)["dry_run"])

    @slow("cli")
    def test_cli_subprocess_default_dry_run(self):
        """进程级确认：不带 --apply 时退出码 0 且一个字节都没改。"""
        with tempfile.TemporaryDirectory() as d:
            ocr, dp = _fixture(d)
            p = os.path.join(ocr, "p-048.png.json")
            before = read_bytes(p)
            r = subprocess.run(
                [sys.executable, os.path.join(ROOT, "apply_decisions.py"),
                 "--work", d, "--decisions", dp],
                capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("SUMMARY", r.stdout)
            self.assertEqual(before, read_bytes(p))


class TestWritebackPrefersDisk(unittest.TestCase):
    """回填写 status 时必须**以磁盘为准**，不能拿内存快照整份覆盖。

    实测复现（修之前的形态）：`apply_decisions.writeback(doc, ...)` 里的 `doc` 是
    回填**开始时**读的那份；回填本身要改页 JSON、备份、落盘，期间 agent 可能已经
    提交了新裁决。用内存快照写回 = 把这段时间别人的改动静默抹掉，而裁决表是全项目
    唯一不可重建的产物。锁文件只保证"同一时刻只有一方在写"，不保证"你手里的快照还新"。
    """

    def _mk(self, d, n=3):
        import paths
        root = os.path.join(d, "run-wb")
        paths.ensure_tiered(root)
        dp = paths.decisions_path(root)
        ents = [dec.make_decision("p-%03d.png" % i, 100.0 * i,
                                  A="原文%d" % i, B="改后%d" % i, verdict="?")
                for i in range(1, n + 1)]
        dec.write(dp, dec.merge(ents))
        return root, dp

    def test_concurrent_submit_survives_writeback(self):
        with tempfile.TemporaryDirectory() as d:
            _root, dp = self._mk(d)
            stale = dec.read(dp)                 # 回填开始时读的快照
            rev = dec.revision_of(stale)
            # 回填进行中，另一边提交了一条裁决
            r = dec.submit(dp, [{"key": "p-002.png@200", "verdict": "B"}],
                           base_revision=rev, actor="agent:concurrent")
            self.assertTrue(r["ok"], r)
            # 现在回填收尾，手里还是那份 stale 快照
            items = [{"kind": "apply", "entry": {"key": "p-001.png@100"}}]
            ap.writeback(stale, items, dp)

            doc = dec.read(dp)
            by = {e["key"]: e for e in doc["decisions"]}
            self.assertEqual(by["p-001.png@100"]["status"], "applied",
                             "本次回填的 status 要落下去")
            self.assertEqual(by["p-002.png@200"]["verdict"], "B",
                             "回填期间别人提交的裁决**不许**被内存快照抹掉")
            self.assertEqual(by["p-002.png@200"]["by"], "agent:concurrent")

    def test_missing_disk_falls_back_to_doc(self):
        """裁决表读不出来时才退回调用方的 doc（总比什么都不写强）。"""
        with tempfile.TemporaryDirectory() as d:
            _root, dp = self._mk(d, n=1)
            doc = dec.read(dp)
            with open(dp, "w", encoding="utf-8") as f:
                f.write("{ 坏掉的 JSON")
            ap.writeback(doc, [{"kind": "apply",
                                "entry": {"key": "p-001.png@100"}}], dp)
            got = dec.read(dp)
            self.assertEqual(got["decisions"][0]["status"], "applied")


class TestSubmitAndLock(unittest.TestCase):
    """无头裁决提交、跨进程锁、改判历史与 L3 自动升级（PROMPTS.md 停止条件）。"""

    def _mk_doc(self, d, n=6):
        import paths
        root = os.path.join(d, "run-a")
        paths.ensure_tiered(root)
        ents = [dec.make_decision("p-%03d.png" % i, 100.0 * i,
                                  A="原文%d" % i, B="改后%d" % i, verdict="?")
                for i in range(1, n + 1)]
        dp = paths.decisions_path(root)
        dec.write(dp, dec.merge(ents))
        return root, dp

    def test_cross_process_lock_creates_and_cleans_lockfile(self):
        with tempfile.TemporaryDirectory() as d:
            _root, dp = self._mk_doc(d, n=1)
            lock_p = dp + ".lock"
            with dec.locked(dp):
                self.assertTrue(os.path.exists(lock_p))
            self.assertFalse(os.path.exists(lock_p))

    def test_stale_lockfile_is_recovered(self):
        import time
        with tempfile.TemporaryDirectory() as d:
            _root, dp = self._mk_doc(d, n=1)
            lock_p = dp + ".lock"
            with open(lock_p, "w", encoding="utf-8") as f:
                f.write("999999\n0\n")
            # 把锁文件 mtime 拨回 120 秒前，模拟被强杀进程的陈旧锁
            old_t = time.time() - 120
            os.utime(lock_p, (old_t, old_t))
            with dec.locked(dp, timeout=1.0, stale_seconds=10.0):
                self.assertTrue(os.path.exists(lock_p))
            self.assertFalse(os.path.exists(lock_p))

    @slow("cli")
    def test_submit_cli_and_bookflow_judge_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            root, dp = self._mk_doc(d, n=2)
            rev = dec.revision_of(dec.read(dp))
            inp = os.path.join(d, "ans.json")
            jsonio.write(inp, {
                "base_revision": rev,
                "actor": "agent:claude",
                "updates": [{"key": "p-001.png@100", "verdict": "B"}],
            })
            r = subprocess.run(
                [sys.executable, "-X", "utf8", os.path.join(ROOT, "bookflow.py"),
                 "judge", "--work", root, "--input", inp, "--json"],
                capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
            self.assertEqual(r.returncode, 0, r.stderr)
            got = json.loads(r.stdout)
            self.assertTrue(got["ok"])
            self.assertEqual(got["changed"], 1)
            self.assertEqual(got["revision"], rev + 1)
            doc = dec.read(dp)
            self.assertEqual(doc["decisions"][0]["verdict"], "B")
            self.assertEqual(doc["decisions"][0]["by"], "agent:claude")

    @slow("cli")
    def test_submit_cli_conflict_returns_exit_2(self):
        with tempfile.TemporaryDirectory() as d:
            root, dp = self._mk_doc(d, n=1)
            import lease
            res = lease.acquire(dp, "人:小王", role="human")
            self.assertTrue(res["ok"])
            inp = os.path.join(d, "ans.json")
            jsonio.write(inp, [{"key": "p-001.png@100", "verdict": "B"}])
            r = subprocess.run(
                [sys.executable, "-X", "utf8", os.path.join(ROOT, "decisions.py"),
                 "submit", "--work", root, "--input", inp,
                 "--base-revision", str(res["revision"]), "--json"],
                capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
            self.assertEqual(r.returncode, 2)
            got = json.loads(r.stdout)
            self.assertEqual(got["conflict"]["kind"], "lease")

    def test_repeated_edits_record_history_and_escalate_to_l3(self):
        """同一处被改两次 -> 记录 history，自动升 L3 并拦截 agent 再次覆盖。"""
        with tempfile.TemporaryDirectory() as d:
            _root, dp = self._mk_doc(d, n=1)
            rev = dec.revision_of(dec.read(dp))
            # 第 1 次判：agent 判 B（首次判，不写 history）
            r1 = dec.submit(dp, [{"key": "p-001.png@100", "verdict": "B"}],
                            base_revision=rev, actor="agent:a")
            self.assertEqual(r1["escalated_l3"], [])
            self.assertNotIn("history", dec.read(dp)["decisions"][0])

            # 第 2 次改判：人改为 A（history 记 1 条）
            r2 = dec.submit(dp, [{"key": "p-001.png@100", "verdict": "A"}],
                            base_revision=r1["revision"], actor="人:小王")
            self.assertEqual(r2["escalated_l3"], [])
            e2 = dec.read(dp)["decisions"][0]
            self.assertEqual(len(e2["history"]), 1)
            self.assertEqual(e2["history"][0]["verdict"], "B")

            # 第 3 次改判（即被改了两次）：agent 又改回 B -> 触发升级 L3 + 锁定
            r3 = dec.submit(dp, [{"key": "p-001.png@100", "verdict": "B"}],
                            base_revision=r2["revision"], actor="agent:b")
            self.assertEqual(r3["escalated_l3"], ["p-001.png@100"])
            e3 = dec.read(dp)["decisions"][0]
            self.assertEqual(e3["level"], "L3")
            self.assertTrue(e3["conflict_locked"])
            self.assertEqual(len(e3["history"]), 2)

            # 锁定后 agent 再提交同一条必须被拦
            r4 = dec.submit(dp, [{"key": "p-001.png@100", "verdict": "A"}],
                            base_revision=r3["revision"], actor="agent:c")
            self.assertFalse(r4["ok"])
            self.assertTrue(any("锁定为 L3" in er for er in r4["errors"]))

            # 人工仍可改判（不受 agent 锁限制）
            r5 = dec.submit(dp, [{"key": "p-001.png@100", "verdict": "A"}],
                            base_revision=r3["revision"], actor="人:小王")
            self.assertTrue(r5["ok"])

    def test_escalated_l3_reported_once_not_every_later_edit(self):
        """已锁定后继续改判，**不再重复上报** escalated_l3（升级是一次性事件）。

        实测复现（本函数上一版的 bug）：判定条件是 `len(hist) >= 2`，锁定之后
        history 只会越来越长，于是第 4、5 次改动仍在 `escalated_l3` 里重复出现，
        调用方会以为"又新锁了一批"。锁是状态，升级才是事件。
        """
        with tempfile.TemporaryDirectory() as d:
            _root, dp = self._mk_doc(d, n=1)
            rev = dec.revision_of(dec.read(dp))
            rev_step = rev
            locked_at = None
            for i, (who, v) in enumerate([("agent:a", "B"), ("人:小王", "A"),
                                          ("人:小王", "B"), ("人:小王", "A"),
                                          ("人:小王", "B")]):
                r = dec.submit(dp, [{"key": "p-001.png@100", "verdict": v}],
                               base_revision=rev_step, actor=who)
                self.assertTrue(r["ok"], r)
                rev_step = r["revision"]
                if r["escalated_l3"]:
                    self.assertIsNone(locked_at, "升级上报只该出现一次")
                    self.assertEqual(i, 2, "第 %d 次就上报了升级？" % (i + 1))
                    locked_at = i
            e = dec.read(dp)["decisions"][0]
            self.assertEqual(locked_at, 2, "第 3 次提交（改判两次）触发升级")
            self.assertTrue(e["conflict_locked"])
            self.assertEqual(len(e["history"]), 4)

    def test_apply_rule_requires_base_revision(self):
        """直接调库也必须有并发基线：缺省值不能静默变成"不设防"。

        CLI 与 WebUI 两个入口本来就强制 `--base-revision` / `base_revision`，
        所以过去缺省 `None` 只在"第三个调用方"（脚本、别的 agent 直接 import）
        身上才暴露——而那条路径没有参数校验，漏传就绕过闸门、退出码还是 0。
        """
        with tempfile.TemporaryDirectory() as d:
            _root, dp = self._mk_doc(d, n=2)
            before = dec.revision_of(dec.read(dp))
            r = dec.apply_rule(dp, "原文", "改后", None)
            self.assertFalse(r["ok"])
            self.assertTrue(any("base_revision" in er for er in r["errors"]))
            self.assertEqual(dec.revision_of(dec.read(dp)), before, "缺基线时一个字节都不许写")

    def test_default_cli_and_webui_actors_count_as_agent(self):
        """**默认 actor 也算 agent**：`cli` / `webui` 不许绕过 L3 锁。

        实测复现（本函数上一版的 bug）：`_is_agent_actor` 只认 `agent:` 前缀，
        于是同一份 conflict_locked 条目下 `agent:claude` 被拦住、而 CLI 默认的
        `cli` 与 WebUI 默认的 `webui` 却 `ok=True` 写进去了——不看名字就写的人
        恰好是不知道这层保护的人，防守线于是被默认值抵消。
        """
        with tempfile.TemporaryDirectory() as d:
            _root, dp = self._mk_doc(d, n=1)
            doc = dec.read(dp)
            doc["decisions"][0]["conflict_locked"] = True
            doc["decisions"][0]["level"] = "L3"
            dec.write(dp, doc)
            rev = dec.revision_of(dec.read(dp))
            for who, kw in (("agent:claude", {}),
                            ("cli", {"default_actor": "cli"}),
                            ("webui", {"default_actor": "webui"}),
                            ("rule:l2", {"default_actor": "rule:l2"}),
                            ("", {"default_actor": ""})):
                r = dec.submit(dp, [{"key": "p-001.png@100", "verdict": "A"}],
                               base_revision=rev, actor=who, **kw)
                self.assertFalse(r["ok"], "%r 不该能覆盖已锁条目" % (who or "<空>",))
                self.assertTrue(any("锁定为 L3" in er for er in r["errors"]),
                                "%r 的报错要说清是被 L3 锁挡住：%r"
                                % (who or "<空>", r["errors"]))
                self.assertEqual(dec.revision_of(dec.read(dp)), rev,
                                 "被拦下的提交一个字节都不许写")

            # 人（前缀白名单）与 --force-l3 仍可改
            r = dec.submit(dp, [{"key": "p-001.png@100", "verdict": "A"}],
                           base_revision=rev, actor="人:小王")
            self.assertTrue(r["ok"])
            rev = r["revision"]
            r = dec.submit(dp, [{"key": "p-001.png@100", "verdict": "B"}],
                           base_revision=rev, actor="cli", force_l3=True)
            self.assertTrue(r["ok"], "--force-l3 是显式确认，允许 agent 覆盖")

    def test_stop_hints_report_low_confirm_rate_and_low_remaining(self):
        with tempfile.TemporaryDirectory() as d:
            _root, dp = self._mk_doc(d, n=6)
            rev = dec.revision_of(dec.read(dp))
            # 5 条全判 ?（确认率 0% < 30%）
            ups = [{"key": "p-%03d.png@%d" % (i, 100 * i), "verdict": "?"}
                   for i in range(1, 6)]
            # 第 1 条原本就是 ?，加上 B 先改一条确保 changed > 0 且 5 条中 1 条 B (20% < 30%)
            ups[0]["verdict"] = "B"
            r = dec.submit(dp, ups, base_revision=rev, actor="agent:claude")
            self.assertTrue(r["ok"])
            self.assertAlmostEqual(r["confirm_rate"], 0.2, places=3)
            self.assertTrue(any("30%" in h for h in r["stop_hints"]))
            # 再改 3 条成 B，剩余待裁决 = 2 (<5)
            ups2 = [{"key": "p-%03d.png@%d" % (i, 100 * i), "verdict": "B"}
                    for i in range(2, 5)]
            r2 = dec.submit(dp, ups2, base_revision=r["revision"], actor="agent:claude")
            self.assertEqual(r2["remaining_pending"], 2)
            self.assertTrue(any("<5" in h for h in r2["stop_hints"]))

    def test_bad_base_revision_returns_error_not_crash(self):
        with tempfile.TemporaryDirectory() as d:
            _root, dp = self._mk_doc(d, n=1)
            r = dec.submit(dp, [{"key": "p-001.png@100", "verdict": "B"}],
                           base_revision="not-an-int")
            self.assertFalse(r["ok"])
            self.assertTrue(any("整数" in er for er in r["errors"]))


class TestCollabAndL2Rule(unittest.TestCase):
    """L2 正则规则预览/应用与协同分布统计（高频率错字对 + 排除守卫）。"""

    def _mk_freq_doc(self, tmp):
        root = os.path.join(tmp, "run-freq")
        os.makedirs(os.path.join(root, "review"), exist_ok=True)
        dp = os.path.join(root, "review", "decisions.json")
        ents = [
            dec.make_decision("p-001.png", 100.0, A="已经发生", B="己经发生", verdict="?"),
            dec.make_decision("p-002.png", 100.0, A="已经足够", B="己经足够", verdict="?"),
            dec.make_decision("p-003.png", 100.0, A="自己知道", B="自己知道", verdict="A"),
            dec.make_decision("p-004.png", 100.0, A="已经结束", B="己经结束", verdict="?"),
            dec.make_decision("p-005.png", 100.0, A="已经到达", B="己经到达", verdict="?"),
            dec.make_decision("p-006.png", 100.0, A="已经完成", B="其他表达", verdict="?"),
            dec.make_decision("p-007.png", 100.0, A="自己已经来了", B="自己己经来了", verdict="?"),
        ]
        ents[4]["need_line_confirm"] = True
        ents[5]["conflict_locked"] = True
        ents[5]["level"] = "L3"
        doc = dec.merge(ents)
        dec.write(dp, doc)
        return root, dp

    def test_collab_stats_counts_and_high_freq_groups(self):
        with tempfile.TemporaryDirectory(prefix=".tmp-dec-collab-") as d:
            _root, dp = self._mk_freq_doc(d)
            doc = dec.read(dp)
            st = dec.collab_stats(doc)
            self.assertEqual(st["actors"]["unjudged"], 6)
            self.assertEqual(st["actors"]["machine"], 1)
            self.assertEqual(st["l3_pending"], 1)
            self.assertEqual(st["escalated"], 1)
            self.assertEqual(st["need_line_confirm"], 1)
            self.assertEqual(len(st["high_freq_groups"]), 1)
            g = st["high_freq_groups"][0]
            self.assertEqual(g["group"], "已→己")
            self.assertEqual(g["total"], 5)
            self.assertEqual(g["pending"], 5)

    def test_preview_and_apply_rule_respects_exclude_and_guards(self):
        with tempfile.TemporaryDirectory(prefix=".tmp-dec-rule-") as d:
            root, dp = self._mk_freq_doc(d)
            doc = dec.read(dp)
            # 预览把「已经」替换为「己经」，排除「自己」；
            # ents[4] 有 need_line_confirm、ents[5] 有 conflict_locked 必须自动跳过，
            # ents[6] 含「自己」必须进 excluded，所以只命中 p-001, p-002, p-004 共 3 条。
            prev = dec.preview_rule(doc, r"已经", "己经", exclude=r"自己")
            self.assertTrue(prev["ok"])
            self.assertEqual(prev["matched"], 3)
            self.assertEqual(prev["excluded"], 1)
            self.assertEqual(prev["skipped_reasons"]["need_line_confirm"], 1)
            self.assertEqual(prev["skipped_reasons"]["conflict_locked"], 1)
            self.assertTrue(all(it["verdict"] == "B" for it in prev["items"]))

            # 应用并走 revision 保护
            res = dec.apply_rule(dp, r"已经", "己经", prev["revision"],
                                 exclude=r"自己", actor="rule:yi-ji")
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["changed"], 3)
            self.assertEqual(res["revision"], prev["revision"] + 1)
            after = dec.read(dp)
            by_key = {e["key"]: e for e in after["decisions"]}
            self.assertEqual(by_key["p-001.png@100"]["level"], "L2")
            self.assertEqual(by_key["p-001.png@100"]["by"], "rule:yi-ji")
            # 排除的与锁定的原样保持 ?
            self.assertEqual(by_key["p-005.png@100"]["verdict"], "?")
            self.assertEqual(by_key["p-006.png@100"]["verdict"], "?")
            self.assertEqual(by_key["p-007.png@100"]["verdict"], "?")


class TestMergeKeepStatus(unittest.TestCase):
    """裁决表合并（从 test_textlayer_cli.py 归位至 test_decisions.py）。"""

    def test_applied_status_survives_rerun(self):
        """重跑 verify 不能让已经 applied 的裁决打回 pending（否则下次又改一遍）。"""
        old = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "B",
                              "replacement": None, "level": "L1", "note": "",
                              "status": "applied"}]}
        new = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "B",
                              "replacement": None, "level": "L1", "note": "",
                              "status": "pending"}]}
        merged = bookflow._merge_keep_status(old, new)
        self.assertEqual(merged["decisions"][0]["status"], "applied")

    def test_human_verdict_c_survives_rerun(self):
        """人工填的 C 与替换整行不能被机器新候选(B)覆盖——这是唯一存人判断的地方。"""
        old = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "C",
                              "replacement": "人工确认", "level": "L1",
                              "note": "人看原书定的", "status": "applied"}]}
        new = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "B",
                              "replacement": None, "level": "L1", "note": "机器候选",
                              "status": "pending"}]}
        e = bookflow._merge_keep_status(old, new)["decisions"][0]
        self.assertEqual(e["verdict"], "C")
        self.assertEqual(e["replacement"], "人工确认")
        self.assertEqual(e["note"], "人看原书定的")
        self.assertEqual(e["status"], "applied")

    def test_changed_text_resets_status_to_pending(self):
        """A/B 变了 -> status 必须回 pending：旧 applied 说的是"这一行已经是 B 了"。"""
        old = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "C",
                              "replacement": "人工确认", "level": "L1", "note": "",
                              "status": "applied"}]}
        new = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲甲", "B": "丙丙", "verdict": "B",
                              "replacement": None, "level": "L1", "note": "",
                              "status": "pending"}]}
        e = bookflow._merge_keep_status(old, new)["decisions"][0]
        self.assertEqual(e["verdict"], "C", "原文变了也不能把人工裁决换掉")
        self.assertEqual(e["replacement"], "人工确认")
        self.assertEqual(e["status"], "pending", "旧 applied 不能挂到新内容上")
        self.assertEqual(e["A"], "甲甲")

    def test_changed_text_resets_ab_verdict_to_question(self):
        """A/B 文本对调或变化时，旧 A/B verdict 不能继续挂在新行上，必须重置为 ?。"""
        old = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "B",
                              "replacement": None, "level": "L1", "note": "旧判",
                              "status": "applied"}]}
        new = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "乙", "B": "甲", "verdict": "?",
                              "replacement": None, "level": "L1", "note": "",
                              "status": "pending"}]}
        e = bookflow._merge_keep_status(old, new)["decisions"][0]
        self.assertEqual(e["status"], "pending")
        self.assertEqual(e["verdict"], "?")

    def test_changed_text_resets_pending_human_verdict_too(self):
        """M12：人工刚判完、还没 apply 的条目（status 仍是 pending）也必须被重置。"""
        old = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "B",
                              "replacement": None, "level": "L1",
                              "note": "disagree；A「甲」最强词频 0 / B「乙」最强词频 90000",
                              "status": "pending", "by": "人:小王"}]}
        new = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "乙", "B": "甲", "verdict": "?",
                              "replacement": None, "level": "L1",
                              "note": "disagree；A「乙」最强词频 90000 / B「甲」最强词频 0",
                              "status": "pending"}]}
        e = bookflow._merge_keep_status(old, new)["decisions"][0]
        self.assertEqual(e["verdict"], "?", "pending 状态的人工 B 也必须重置")
        self.assertIsNone(e["replacement"])
        self.assertEqual(e["by"], "人:小王", "署名要保留，人才能认出这条曾被判过")
        self.assertIn("A「乙」最强词频 90000", e["note"],
                      "重置后必须保留新条目的 note，不能残留旧词频导致快采反转误判")

    def test_human_veto_survives_machine_question(self):
        """人工否决(A) + 机器这次判不出(?) -> 仍是 A，不能被降级成 ?。"""
        old = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "A",
                              "replacement": None, "level": "L1", "note": "人否决",
                              "status": "applied"}]}
        new = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "?",
                              "replacement": None, "level": "L1", "note": "",
                              "status": "pending"}]}
        e = bookflow._merge_keep_status(old, new)["decisions"][0]
        self.assertEqual(e["verdict"], "A")
        self.assertEqual(e["note"], "人否决")

    def test_human_attribution_by_at_survives_merge(self):
        """重跑 verify / decisions --merge 保留已有裁决时，by/at/history/L3 不能被抹掉。"""
        old = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "B",
                              "replacement": None, "level": "L3", "note": "人工确认",
                              "status": "applied", "by": "人:小王",
                              "at": "2026-11-28T22:00:00",
                              "history": [{"verdict": "A", "replacement": None,
                                           "by": "agent:test", "at": "2026-11-28T21:00:00"}]}]}
        new = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "?",
                              "replacement": None, "level": "L1", "note": "",
                              "status": "pending"}]}
        e = bookflow._merge_keep_status(old, new)["decisions"][0]
        self.assertEqual(e["by"], "人:小王")
        self.assertEqual(e["at"], "2026-11-28T22:00:00")
        self.assertEqual(e["level"], "L3")
        self.assertEqual(len(e["history"]), 1)

    def test_l3_lock_survives_merge_on_question_verdict(self):
        """`? + L3 + conflict_locked` 条目跑一次 verify 不能退回 L1、也不能丢锁。"""
        old = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "?", "replacement": None,
                              "level": "L3", "note": "多次改判（已转 L3 人工确认）",
                              "status": "pending", "by": "agent:claude",
                              "at": "2026-11-28T22:00:00", "conflict_locked": True,
                              "history": [{"verdict": "A", "replacement": None},
                                          {"verdict": "B", "replacement": None}]}]}
        new = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "B", "replacement": None,
                              "level": "L1", "note": "机器候选 B", "status": "pending"}]}
        e = bookflow._merge_keep_status(old, new)["decisions"][0]
        self.assertEqual(e["level"], "L3", "L3 不能被机器候选退回 L1")
        self.assertTrue(e["conflict_locked"], "锁被静默解封 = agent 又能覆盖了")
        self.assertEqual(e["verdict"], "?", "锁定条目的结论不许被机器候选改掉")
        self.assertEqual(e["by"], "agent:claude")
        self.assertEqual(len(e["history"]), 2)

    def test_unjudged_entry_takes_new_candidate(self):
        """旧的是 ? 且没跑过 -> 用新候选（不能因为"保留人工"把备料永远冻住）。"""
        old = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "?", "replacement": None,
                              "level": "L1", "note": "", "status": "pending"}]}
        new = {"version": 1, "source": {}, "match": {},
               "decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "A": "甲", "B": "乙", "verdict": "B", "replacement": None,
                              "level": "L1", "note": "机器判 B", "status": "pending"}]}
        e = bookflow._merge_keep_status(old, new)["decisions"][0]
        self.assertEqual(e["verdict"], "B")
        self.assertEqual(e["note"], "机器判 B")

    def test_stale_warning_lists_keys(self):
        """原文变了要在终端说清是哪几条（一行，最多 10 个 key），但不能 sys.exit。"""
        import io
        from contextlib import redirect_stdout
        ents_old = [{"key": "p-%03d.png@1" % i, "page": "p-%03d.png" % i, "y0": 1.0,
                     "A": "旧", "B": "旧乙", "verdict": "B", "replacement": None,
                     "level": "L1", "note": "", "status": "applied"}
                    for i in range(1, 13)]
        ents_new = [dict(e, A="新甲", B="新乙", status="pending") for e in ents_old]
        old = {"version": 1, "source": {}, "match": {}, "decisions": ents_old}
        new = {"version": 1, "source": {}, "match": {}, "decisions": ents_new}
        buf = io.StringIO()
        with redirect_stdout(buf):
            merged = bookflow._merge_keep_status(old, new)
        out = buf.getvalue()
        self.assertEqual(len(out.strip().splitlines()), 1, "告警必须只占一行")
        self.assertIn("等 2 条", out)
        self.assertIn("p-001.png@1", out)
        self.assertNotIn("p-012.png@1", out)
        self.assertEqual({e["status"] for e in merged["decisions"]}, {"pending"})

    def test_new_entries_kept(self):
        old = {"decisions": [{"key": "p-001.png@100", "page": "p-001.png", "y0": 100.0,
                              "verdict": "B", "status": "applied"}]}
        new = {"decisions": [{"key": "p-002.png@200", "page": "p-002.png", "y0": 200.0,
                              "verdict": "?", "status": "pending"}]}
        merged = bookflow._merge_keep_status(old, new)
        keys = {e["key"] for e in merged["decisions"]}
        self.assertEqual(keys, {"p-001.png@100", "p-002.png@200"})


class TestRuleInvalidAndConcurrencyFixes(unittest.TestCase):
    """P1 #9b (invalid 过滤) 与 P1 #10 (writeback 并发核对 / A,B 签名 / jsonio 并发写)。"""

    def test_preview_and_apply_rule_include_judged_skips_invalid(self):
        with tempfile.TemporaryDirectory(prefix=".tmp-dec-inv-") as d:
            dp = os.path.join(d, "decisions.json")
            ocr_d = os.path.join(d, "ocr")
            os.makedirs(ocr_d, exist_ok=True)
            jsonio.write(os.path.join(ocr_d, "p-001.png.json"), {
                "name": "p-001.png", "w": 800, "h": 1200,
                "lines": [
                    {"x0": 0, "y0": 100.0, "x1": 500, "y1": 130.0, "t": "这里已经失效", "s": 0.99},
                    {"x0": 0, "y0": 200.0, "x1": 500, "y1": 230.0, "t": "这里已经确认", "s": 0.99},
                ],
            })
            e_inv = dec.make_decision("p-001.png", 100.0, A="这里已经失效", B="这里己经失效",
                                      verdict="?", status="invalid")
            e_ok = dec.make_decision("p-001.png", 200.0, A="这里已经确认", B="这里己经确认",
                                     verdict="A", status="pending")
            doc = dec.write(dp, dec.merge([e_inv, e_ok]))
            rev = dec.revision_of(doc)

            for sc in ("decisions", "book"):
                with self.subTest(scope=sc):
                    prev = dec.preview_rule(dec.read(dp), r"已经", "己经",
                                            include_judged=True, scope=sc, ocr_dir=ocr_d)
                    self.assertTrue(prev["ok"], prev)
                    self.assertEqual(prev["skipped_reasons"].get("invalid"), 1)
                    self.assertEqual([it["key"] for it in prev["items"]], ["p-001.png@200"])

            res = dec.apply_rule(dp, r"已经", "己经", rev, include_judged=True,
                                 scope="decisions", actor="rule:l2")
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["changed"], 1)
            by_k = {e["key"]: e for e in dec.read(dp)["decisions"]}
            self.assertEqual(by_k["p-001.png@100"]["status"], "invalid")
            self.assertEqual(by_k["p-001.png@200"]["verdict"], "B")

    def test_writeback_skips_concurrently_rejudged_entry(self):
        import apply_decisions as ad

        with tempfile.TemporaryDirectory(prefix=".tmp-wb-race-") as d:
            dp = os.path.join(d, "decisions.json")
            e1 = dec.make_decision("p-001.png", 100.0, A="原文一", B="新文一", verdict="B", status="pending")
            e2 = dec.make_decision("p-001.png", 200.0, A="原文二", B="新文二", verdict="B", status="pending")
            snap = dec.write(dp, dec.merge([e1, e2]))

            # 模拟回填执行期间，磁盘上的 e1 被并发改判为 C（新 replacement）
            disk = dec.read(dp)
            disk["decisions"][0]["verdict"] = "C"
            disk["decisions"][0]["replacement"] = "人工终稿一"
            dec.write(dp, disk)

            items = [
                {"entry": snap["decisions"][0], "kind": "apply"},
                {"entry": snap["decisions"][1], "kind": "apply"},
            ]
            ad.writeback(snap, items, dp)
            after = {e["key"]: e for e in dec.read(dp)["decisions"]}
            self.assertEqual(after["p-001.png@100"]["verdict"], "C")
            self.assertEqual(after["p-001.png@100"]["replacement"], "人工终稿一")
            self.assertEqual(after["p-001.png@100"]["status"], "pending", "并发改判的条目不得被误标为 applied")
            self.assertEqual(after["p-001.png@200"]["status"], "applied")

    def test_decision_signature_tracks_ab_changes(self):
        with tempfile.TemporaryDirectory(prefix=".tmp-sig-ab-") as d:
            dp = os.path.join(d, "decisions.json")
            doc0 = dec.write(dp, dec.merge([
                dec.make_decision("p-001.png", 100.0, A="甲", B="乙", verdict="?"),
            ]))
            rev0 = dec.revision_of(doc0)
            # 仅变 note 不升 revision
            doc1 = dec.read(dp)
            doc1["decisions"][0]["note"] = "仅刷新说明"
            doc1 = dec.write(dp, doc1)
            self.assertEqual(dec.revision_of(doc1), rev0)
            # 变 A 或 B 必须升 revision
            doc2 = dec.read(dp)
            doc2["decisions"][0]["A"] = "甲新"
            doc2 = dec.write(dp, doc2)
            self.assertEqual(dec.revision_of(doc2), rev0 + 1)
            doc3 = dec.read(dp)
            doc3["decisions"][0]["B"] = "乙新"
            doc3 = dec.write(dp, doc3)
            self.assertEqual(dec.revision_of(doc3), rev0 + 2)

    def test_jsonio_write_concurrent_threads_no_collision(self):
        import threading

        with tempfile.TemporaryDirectory(prefix=".tmp-jsonio-mt-") as d:
            fp = os.path.join(d, "shared.json")
            errs = []

            def worker(tid):
                for i in range(25):
                    try:
                        jsonio.write(fp, {"tid": tid, "i": i}, indent=1)
                    except Exception as exc:  # noqa: BLE001
                        errs.append(exc)

            threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errs, [], "并发 jsonio.write 不得撞临时文件报错")
            got = jsonio.read(fp)
            self.assertIn("tid", got)
            self.assertEqual([f for f in os.listdir(d) if f.endswith(".tmp")], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
