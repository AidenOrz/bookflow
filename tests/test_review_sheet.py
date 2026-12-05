"""review_sheet.py（批量切片图）与 make_review.py 的 dict 输入的回归测试。

每条用例都对应一个**真实踩过的坑**，造的数据尽量小但形状与真书一致：

## 索引 / 编号 / 顺序

- test_no_matches_sheet_order：索引 tiles[].no 必须与图上编号一一对应。没有这条，
  模型答「3) B」会被回填到第 3 条**之外**的条目上——静默改错正文，退出码还是 0。
- test_order_follows_decisions：顺序必须等于 decisions.json 的顺序。agent 靠它回填，
  顺序一乱，一批 20 条判定全部错位。
- test_unlocatable_goes_to_skipped：定位不到的条目必须进 skipped 且原因非空，
  且**不占图上编号**。旧 make_review 是静默 continue（丢证据，本项目明令禁止）。

## 切片边界

- test_start_beyond_total：start 超总数 → 退出码 2，不许出一张 0 条的空图
  （空图会被 agent 当成「这批都判完了」）。
- test_n_larger_than_remaining：n 大于剩余时只切剩下的。
- test_batch_number_and_overwrite：批号 = start//n+1，重跑同名覆盖、不越跑越多文件。

## --only 过滤（口径来自 make_table.classify）

- test_only_eyes_drops_noise / test_only_noise_picks_the_other_side：--only 真的减少条目，
  并把被过滤的条数写进 filter.dropped（静默丢条目是最坏的形态）。
- test_unlocated_dropped_not_skipped：本模块刻意与 make_table.render 分道——
  render 让 unlocated「不受 --only 过滤」，拼图则必须过滤掉（没有坐标画不出来）。
- test_only_all_keeps_unlocated_as_skipped：--only all 时它们进 skipped 且原因非空。

## 拼图几何

- test_tiles_share_one_width / test_aspect_ratio_preserved：每条缩到同宽、高度按比例
  （不按比例就会把字形压扁，而「己/已/巳」正是靠出头比例区分的）。
- test_default_context_is_one：context 必须是 1（实测同批 20 条总高 14501/7861/4878）。

## 契约 / 坏输入 / 退出码

- test_list_outputs_no_image / test_list_json_is_pure：--list 只规划，一个字节的图都不写。
- test_json_stdout_is_pure：--json 时 stdout 必须是纯 JSON（进度走 stderr）。
- test_missing_pillow_says_so：缺 Pillow 要给「缺少 Pillow」+ 退出码 2，不是 traceback；
  而 --list 在没有 Pillow 时仍要跑通（它只是读 JSON 做规划）。
- test_bad_json_and_missing_file：坏 JSON / 缺文件要给「不知道 + 原因」，不许吞成空列表
  （空列表会被当成「这本书没有待裁决」，那是静默出错）。
- test_empty_decisions_returns_2：空裁决表返回 2（不是 0）。
- test_bad_args_return_1 / test_help_exits_zero：参数错 1、--help 0，
  不能与「2=没有可切的条目」撞语义。
- test_index_paths_are_relative_to_run：索引里的路径相对 run 根、正斜杠，整棵目录可搬走。
- test_regenerate_is_byte_identical：同输入重跑，png 与 json 逐字节相同（索引不带时间戳）
  实测两次产物哈希一致。

## make_review.py 的 dict 输入

- test_make_review_eats_decisions_json：喂 decisions.json 不再崩。
  旧代码崩在 hits[a.start:]，异常是 KeyError: slice(0, None, None)——因为顶层是 dict。
- test_make_review_audit_output_unchanged：audit.json 老用法的**输出逐行不变**。
  golden 文本是在改 make_review.py 之前用同一份 fixture 跑出来的。
- test_make_review_reports_unlocated：decisions.json 里定位不到的要报到 stderr，
  不许静默 continue。

运行：python -X utf8 -m unittest discover -s tests -q
"""
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import decisions as dec          # noqa: E402
import contextlib
import jsonio                    # noqa: E402
import paths                     # noqa: E402
import review_sheet              # noqa: E402
from tests._tiers import slow  # noqa: E402

try:
    from PIL import Image
    HAVE_PIL = True
except ImportError:              # 没装 Pillow 的机器上只跳过「要出图」的用例
    HAVE_PIL = False

need_pil = unittest.skipUnless(HAVE_PIL, "需要 Pillow 才能造页图/出拼图")

PY = sys.executable


# ---------------------------------------------------------------------------
# 造数据：一棵 tiered 工作目录 + 几页页图 + 几页 OCR 行 JSON + 裁决表
# ---------------------------------------------------------------------------

# 每页三行，y0 固定。行高 40，页图 400x300——够小、够快，形状与真书同构。
LINES = [(100.0, 140.0), (200.0, 240.0)]     # (y0, y1)


def _mk_page(png_path):
    """造一张 400x300 的页图，每行画一个空框（白底黑框，裁出来才有非白像素）。"""
    from PIL import ImageDraw
    im = Image.new("L", (400, 300), "white")
    dr = ImageDraw.Draw(im)
    for y0, y1 in LINES:
        dr.rectangle([20, int(y0), 380, int(y1)], outline="black")
    im.save(png_path)


def _mk_run(base, name="run-a", entries=None, pages=2):
    """造 tiered 工作目录：work/pages + work/ocr_fix + review/decisions.json。

    entries 不传时造 4 条（2 页 × 2 行）差异含汉字的条目（classify 判 eyes）。
    """
    root = os.path.join(base, name)
    paths.ensure_tiered(root)
    pdir = paths.pages_dir(root, create=True)
    odir = paths.ocr_dir(root, "ocr_fix", create=True)
    for i in range(1, pages + 1):
        pn = "p-%03d.png" % i
        _mk_page(os.path.join(pdir, pn))
        jsonio.write(os.path.join(odir, pn + ".json"), {
            "name": pn, "w": 400, "h": 300,
            "lines": [{"x0": 20, "y0": y0, "x1": 380, "y1": y1,
                       "t": "第%d页第%d行" % (i, k + 1), "s": 0.9}
                      for k, (y0, y1) in enumerate(LINES)]}, indent=1)
    if entries is None:
        entries = []
        for i in range(1, pages + 1):
            pn = "p-%03d.png" % i
            for k, (y0, _y1) in enumerate(LINES):
                entries.append(dec.make_decision(
                    pn, y0, A="第%d页第%d行" % (i, k + 1),
                    B="第%d页第%d改" % (i, k + 1), verdict="?"))
    dec.write(paths.decisions_path(root), dec.merge(entries))
    return root


@slow("pil+cli")
class _TmpCase(unittest.TestCase):
    """公共的临时目录与 --work 解析。"""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix=".tmp-sheet-")
        self.addCleanup(shutil.rmtree, self.d, True)

    def run_main(self, argv):
        """跑 review_sheet.main()，返回 (rc, stdout, stderr)。"""
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = review_sheet.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def read_index(self, root, batch=1):
        p = os.path.join(paths.report_dir(root), "review-%04d.json" % batch)
        self.assertTrue(os.path.exists(p), "索引没生成：%s" % p)
        return jsonio.read(p)


# ---------------------------------------------------------------------------
# 索引 / 编号 / 顺序
# ---------------------------------------------------------------------------

@need_pil
class TestIndexMapping(_TmpCase):
    """索引是「模型答案 -> 裁决 key」的唯一桥梁，错一位就是静默改错正文。"""

    def test_no_matches_sheet_order(self):
        """tiles[].no 必须 1 基连续、与图上画的编号一致，且 crop 沿 y 递增不重叠。

        这是给多模态模型的**唯一**回填依据：图上写「3」，索引里就必须是 tiles[2]。
        没有这条，模型答「3) B」可能被写到别的条目上，而所有退出码都是 0。
        """
        root = _mk_run(self.d)
        rc, out, err = self.run_main(["--work", root, "--n", "4"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root)
        self.assertEqual([t["no"] for t in idx["tiles"]], [1, 2, 3, 4])
        # 编号连续且等于下标 +1
        for i, t in enumerate(idx["tiles"]):
            self.assertEqual(t["no"], i + 1)
        # crop 在拼图上按 y 递增、互不重叠：否则「第 3 条」在图上指不到一块唯一区域
        last = -1
        for t in idx["tiles"]:
            c = t["crop"]
            self.assertGreaterEqual(c["y0"], last)
            self.assertGreater(c["y1"], c["y0"])
            self.assertLessEqual(c["y1"], idx["sheet"]["height"])
            last = c["y1"]
        self.assertEqual(idx["count"], len(idx["tiles"]))
        self.assertEqual(idx["skipped"], [])

    def test_order_follows_decisions(self):
        """tiles 顺序必须与 decisions.json 里的顺序一致——agent 靠它一批批回填。

        实测过的坑：任何「按页重排」或「按 verdict 重排」的念头都会让一批 20 条判定
        整体错位，而图看上去完全正常。
        """
        root = _mk_run(self.d)
        doc = dec.read(paths.decisions_path(root))
        want = [e["key"] for e in doc["decisions"]]
        rc, _o, err = self.run_main(["--work", root, "--n", "3", "--start", "1"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root)
        self.assertEqual([t["key"] for t in idx["tiles"]], want[1:4])
        self.assertEqual(idx["start"], 1)
        # A/B 也必须逐字一致：模型看的是索引里的文字，串了就是看错证据
        self.assertEqual([t["A"] for t in idx["tiles"]],
                         [e["A"] for e in doc["decisions"][1:4]])

    def test_unlocatable_goes_to_skipped(self):
        """定位不到的条目必须进 skipped 且 why 非空，且**不占图上编号**。

        旧 make_review.py 在这种情况是静默 continue：条目消失、图上少一条、
        索引里也没有——丢证据，本项目明令禁止。这里同时验「编号连续」：
        skipped 的条目不占号，所以后面的条目编号要往前顶，否则图与索引对不上。
        """
        good = [dec.make_decision("p-001.png", 100.0, A="甲行", B="乙行", verdict="?"),
                dec.make_decision("p-001.png", 200.0, A="丙行", B="丁行", verdict="?")]
        # y0=9000 在页里没有对应的行：crop_png 会回「页内 y0=9000.0 附近没有行」
        bad = dec.make_decision("p-002.png", 9000.0, A="戊行", B="己行", verdict="?")
        tail = [dec.make_decision("p-002.png", 100.0, A="庚行", B="辛行", verdict="?")]
        root = _mk_run(self.d, entries=good + [bad] + tail)
        rc, _o, err = self.run_main(["--work", root, "--n", "10"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root)
        self.assertEqual(len(idx["tiles"]), 3)
        self.assertEqual([t["no"] for t in idx["tiles"]], [1, 2, 3])
        self.assertEqual(len(idx["skipped"]), 1)
        sk = idx["skipped"][0]
        self.assertTrue(sk["why"], "skipped 必须带非空原因（不许静默丢）")
        self.assertEqual(sk["at"], 3)             # 它在窗口里的 1 基序号
        self.assertEqual(sk["key"], bad["key"])
        # 后面那条要顶上来，不能因为前面跳过就出现空号
        self.assertEqual(idx["tiles"][2]["key"], tail[0]["key"])
        self.assertIn("没切出来", err)            # 人读路径也要喊一声

    def test_index_records_schema_and_source(self):
        """索引要自证「这份图是从哪来的」：schema/来源/裁决表 revision。

        没有 revision，人无法判断这批图是不是基于旧裁决表切的——而模型刚答完，
        apply 却按新 revision 的 key 去找，就会有一批条目对不上。
        """
        root = _mk_run(self.d)
        rc, _o, err = self.run_main(["--work", root, "--n", "2"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root)
        self.assertEqual(idx["schema"], "bookflow.review_sheet")
        self.assertEqual(idx["schema_version"], 1)
        self.assertEqual(idx["source"], "decisions")
        self.assertEqual(idx["source_path"], "review/decisions.json")
        # 这份裁决表是刚写出来的：decisions.write 的语义是「内容变了才 +1」，
        # 新文件的第一次落盘就是 revision=1（实测，不是 2）。
        self.assertEqual(idx["revision"], 1)
        self.assertEqual(idx["only"], "eyes")
        self.assertEqual(idx["batch"], 1)
        self.assertEqual(idx["total"], 4)
        self.assertEqual(idx["sheet"]["path"], "report/review-0001.png")
        self.assertTrue(idx["sheet"]["bytes"] > 0)
        self.assertNotIn("generated_at", idx, "索引刻意不带时间戳：同输入要逐字节可复现")


# ---------------------------------------------------------------------------
# 切片边界
# ---------------------------------------------------------------------------

@need_pil
class TestSliceBounds(_TmpCase):

    def test_start_beyond_total(self):
        """start 超过总数：退出码 2 + 说清原因，绝不能出一张空图。

        出一张 0 条的图比报错更糟：agent 会把「没有条目」当成「这批都判完了」。
        """
        root = _mk_run(self.d)
        rc, out, err = self.run_main(["--work", root, "--n", "2", "--start", "99"])
        self.assertEqual(rc, 2)
        self.assertIn("超出可切条目总数", err)
        self.assertFalse(os.path.exists(
            os.path.join(paths.report_dir(root), "review-0001.png")))

    def test_n_larger_than_remaining(self):
        """n 大于剩余条数：只切剩下的，不多也不少，批号仍按 start//n+1 算。"""
        root = _mk_run(self.d)
        rc, _o, err = self.run_main(["--work", root, "--n", "3", "--start", "2"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root)
        self.assertEqual(idx["count"], 2)         # 4 条里剩 2 条
        self.assertEqual(idx["batch"], 1)         # 2//3+1 = 1
        self.assertEqual(idx["total"], 4)

    def test_batch_number_and_overwrite(self):
        """批号 = start//n+1，同名文件覆盖（重跑同一批要幂等，不能越跑越多文件）。"""
        root = _mk_run(self.d)
        rc, _o, err = self.run_main(["--work", root, "--n", "2", "--start", "2"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root, batch=2)
        self.assertEqual(idx["batch"], 2)
        self.assertEqual(idx["start"], 2)
        # 重跑同一批：仍然只有这两个文件，不多出 review-0003
        rc, _o, err = self.run_main(["--work", root, "--n", "2", "--start", "2"])
        self.assertEqual(rc, 0, err)
        names = [n for n in os.listdir(paths.report_dir(root))
                 if n.startswith("review-") and n.endswith(".png")]
        self.assertEqual(sorted(names), ["review-0002.png"])


# ---------------------------------------------------------------------------
# --only 过滤
# ---------------------------------------------------------------------------

@need_pil
class TestOnlyFilter(_TmpCase):
    """--only 的口径必须来自 make_table.classify，不许自造第二套。"""

    def _mixed(self):
        """造 2 条 eyes + 2 条 noise。noise 的差异必须是**纯标点**（不含汉字）。

        classify 的判据是「差异段里有没有 CJK」：逗号换成全角逗号 =
        noise；「行」换成「形」= eyes。造数据必须真的踩到这条判据，
        否则用例测不出「过滤有没有生效」。
        """
        eyes = [dec.make_decision("p-001.png", 100.0, A="第1页第1行", B="第1页第1形",
                                  verdict="?"),
                dec.make_decision("p-001.png", 200.0, A="第1页第2行", B="第1页第2形",
                                  verdict="?")]
        noise = [dec.make_decision("p-002.png", 100.0, A="第2页第1行,一", B="第2页第1行，一",
                                   verdict="?"),
                 dec.make_decision("p-002.png", 200.0, A="第2页第2行,一", B="第2页第2行，一",
                                   verdict="?")]
        import make_table as mt
        self.assertEqual([mt.classify(e) for e in eyes], ["eyes", "eyes"])
        self.assertEqual([mt.classify(e) for e in noise], ["noise", "noise"])
        return eyes + noise

    def test_only_eyes_drops_noise(self):
        """--only eyes 真的减少条目，并把被过滤的条数写进 filter.dropped。

        静默丢条目是最坏的形态：人要能看到「有 2 条纯标点差异没进这一屏」。
        """
        root = _mk_run(self.d, entries=self._mixed())
        rc, _o, err = self.run_main(["--work", root, "--n", "10", "--only", "eyes"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root)
        self.assertEqual(idx["total"], 2)
        self.assertEqual(idx["count"], 2)
        self.assertEqual(idx["filter"]["dropped"], {"noise": 2})

    def test_unlocated_dropped_not_skipped(self):
        """没有 A/B（或没有 y0）的条目在 --only eyes 下要**计入 dropped**，不进 skipped。

        这是本模块与 make_table.render 的一处**刻意偏离**，必须锁住：
        render 让 unlocated 「不受 --only 过滤、永远排最前」（那张表是给人逐条补的），
        而拼图是给多模态模型看的——它没有坐标，画不出来，留着只会变成一堆 skipped
        把真条目挤出一屏。偏离要有据可查，所以这里连 dropped 的计数一起断言。
        """
        eyes = [dec.make_decision("p-001.png", 100.0, A="第1页第1行", B="第1页第1形",
                                  verdict="?")]
        # A/B 都空 = 定位不到（audit 的跨行词在 make_table.classify 里判 unlocated）
        unloc = [dec.make_decision("p-001.png", None, A="", B="", verdict="?")]
        import make_table as mt
        self.assertEqual([mt.classify(e) for e in unloc], ["unlocated"])
        root = _mk_run(self.d, entries=eyes + unloc)
        rc, _o, err = self.run_main(["--work", root, "--n", "10", "--only", "eyes"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root)
        self.assertEqual(idx["count"], 1)
        self.assertEqual(idx["skipped"], [])
        self.assertEqual(idx["filter"]["dropped"], {"unlocated": 1})

    def test_only_all_keeps_unlocated_as_skipped(self):
        """--only all 把定位不到的条目也收进来，它们必须**进 skipped 且原因说清**。

        这是「定位失败的条目必须进 skipped 并带 why」的直接回归：旧 make_review 在这
        是静默 continue（条目凭空消失）。而 --only all 时不能像 eyes 那样直接过滤掉——
        全部都要，只是画不出来的要说清楚为什么，让人能去翻原书。
        """
        eyes = [dec.make_decision("p-001.png", 100.0, A="第1页第1行", B="第1页第1形",
                                  verdict="?")]
        unloc = [dec.make_decision("p-001.png", None, A="", B="", verdict="?")]
        root = _mk_run(self.d, entries=eyes + unloc)
        rc, _o, _e = self.run_main(["--work", root, "--n", "10", "--only", "all"])
        self.assertEqual(rc, 0)
        idx = self.read_index(root)
        self.assertEqual(idx["count"], 1)
        self.assertEqual(len(idx["skipped"]), 1)
        self.assertIn("没有 y0", idx["skipped"][0]["why"])

    def test_from_audit_source(self):
        """--from audit 读 report/audit.json 并归一：source/source_path 要如实记录。

        这条路径是 make_review.py 原来唯一能走的路（audit 的 list 形态）。改成
        review_sheet 之后不能反而丢掉它——audit 是「词表候选」，与裁决表不同源，
        agent 领任务时要能分辨手上这一屏是从哪来的。
        """
        root = _mk_run(self.d)
        # 造一份最小 audit.json：一条能定位（页里有这行）、一条不能
        jsonio.write(os.path.join(paths.report_dir(root, create=True), "audit.json"), [
            {"pos": 1, "len": 2, "wrong": "第1页第1行", "right": "第1页第1形",
             "freq": 100, "page": 1, "ctx": ""},
        ], indent=1)
        rc, out, err = self.run_main(["--work", root, "--from", "audit",
                                      "--n", "5", "--json"])
        self.assertEqual(rc, 0, err)
        idx = json.loads(out)
        self.assertEqual(idx["source"], "audit")
        self.assertEqual(idx["source_path"], "report/audit.json")
        self.assertIsNone(idx["revision"])   # 非 decisions 来源没有 revision 可言
        self.assertEqual(idx["count"], 1)

    def test_only_noise_picks_the_other_side(self):
        """--only noise 取到的是另一组；--only all 一条不落（4 条）。"""
        root = _mk_run(self.d, entries=self._mixed())
        rc, _o, err = self.run_main(["--work", root, "--n", "10", "--only", "noise"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root)
        self.assertEqual(idx["total"], 2)
        self.assertTrue(all("，" in t["B"] for t in idx["tiles"]))

        rc, _o, err = self.run_main(["--work", root, "--n", "10", "--only", "all"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root)
        self.assertEqual(idx["count"], 4)
        self.assertEqual(idx["only"], "all")


# ---------------------------------------------------------------------------
# 拼图尺寸
# ---------------------------------------------------------------------------

@need_pil
class TestSheetGeometry(_TmpCase):

    def test_tiles_share_one_width(self):
        """图宽 = SHEET_W，每条都缩到同一宽度；高度按比例缩放（不许拉伸字形）。

        宽度不统一，模型就没法按「第几条」数行；高度不按比例，字形会被压扁——
        而「己/已/巳」正是靠出头比例区分的。
        """
        root = _mk_run(self.d)
        rc, _o, err = self.run_main(["--work", root, "--n", "4"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root)
        png = os.path.join(root, idx["sheet"]["path"].replace("/", os.sep))
        self.assertTrue(os.path.exists(png))
        with Image.open(png) as im:
            self.assertEqual(im.size, (review_sheet.SHEET_W, idx["sheet"]["height"]))
            self.assertLessEqual(im.width, review_sheet.SHEET_W)
        for t in idx["tiles"]:
            c = t["crop"]
            self.assertEqual(c["x0"], 0)
            self.assertEqual(c["x1"], review_sheet.SHEET_W)   # 每条都铺满同宽

    def test_aspect_ratio_preserved(self):
        """每条的高度必须按原裁图比例缩放，容差内不许变形。

        原裁图 400x300 页、x 从 12 到 388、y 从 y0-6 到 y1+6，再被 crop_png 放大 2 倍
        （宽度 < 900 时它会放大，见 server.py）；这里只验「高/宽 比值」与原始一致，
        不写死绝对像素——写死像素等于把 crop_png 的参数抄进测试，一改就假红。
        """
        root = _mk_run(self.d)
        rc, _o, err = self.run_main(["--work", root, "--n", "2"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root)
        doc = dec.read(paths.decisions_path(root))
        for t, e in zip(idx["tiles"], doc["decisions"]):
            img, why = review_sheet.crop_tile(root, e)
            self.assertIsNotNone(img, why)
            want = img.height / float(img.width)
            got = (t["crop"]["y1"] - t["crop"]["y0"]) / float(
                t["crop"]["x1"] - t["crop"]["x0"])
            self.assertAlmostEqual(got, want, places=2)

    def test_default_context_is_one(self):
        """context 必须取 1。实测同一批 20 条（1200 宽）的总高：
        context=5 → 14501（模型吃不下）、context=2 → 7861、context=1 → 4878。"""
        self.assertEqual(review_sheet.CONTEXT, 1)
        self.assertEqual(review_sheet.SHEET_W, 1200)


# ---------------------------------------------------------------------------
# --list / --json / 缺依赖 / 坏输入 / 退出码
# ---------------------------------------------------------------------------

@need_pil
class TestCliContract(_TmpCase):

    def test_list_outputs_no_image(self):
        """--list 只做规划：一个字节的图都不许写，但要说清总条数与每批起止 key。"""
        root = _mk_run(self.d)
        rc, out, err = self.run_main(["--work", root, "--list", "--n", "3"])
        self.assertEqual(rc, 0, err)
        rep = paths.report_dir(root)
        self.assertEqual([n for n in os.listdir(rep) if n.startswith("review-")], [])
        self.assertIn("总条数    : 4", out)
        self.assertIn("共 2 批", out)
        self.assertIn("p-001.png@100", out)       # 第一批起始 key
        self.assertIn("p-002.png@100", out)       # 第二批起始 key

    def test_list_json_is_pure(self):
        """--list --json 的 stdout 必须是纯 JSON（agent 直接 json.loads）。"""
        root = _mk_run(self.d)
        rc, out, err = self.run_main(["--work", root, "--list", "--n", "3", "--json"])
        self.assertEqual(rc, 0, err)
        got = json.loads(out)
        self.assertEqual(got["schema"], "bookflow.review_sheet.plan")
        self.assertEqual(got["total"], 4)
        self.assertEqual([b["start"] for b in got["batches"]], [0, 3])

    def test_json_stdout_is_pure(self):
        """--json 出图时 stdout 也只有一份索引 JSON，进度一律走 stderr。

        实测过的同款坑：bookflow.py status 忘了把 --json 转发，agent 拿到中文表格，
        json.loads 报 "Expecting value: line 1 column 1"，完全看不出根因。
        """
        root = _mk_run(self.d)
        rc, out, err = self.run_main(["--work", root, "--n", "2", "--json"])
        self.assertEqual(rc, 0, err)
        idx = json.loads(out)                     # 混一行中文就抛
        self.assertEqual(idx["count"], 2)
        self.assertEqual(idx["sheet"]["path"], "report/review-0001.png")

    def test_missing_pillow_says_so(self):
        """缺 Pillow：给「缺少 Pillow」+ 退出码 2，**不是 traceback**。

        而且 --list 在缺 Pillow 时必须照常跑通——那只是读 JSON 做规划。
        """
        root = _mk_run(self.d)
        with mock.patch.object(review_sheet, "_pillow",
                               return_value=(None, None, None)):
            rc, out, err = self.run_main(["--work", root, "--n", "2"])
            self.assertEqual(rc, 2)
            self.assertIn("缺少 Pillow", err)
            self.assertNotIn("Traceback", err)
            # 规划分支不依赖 Pillow
            rc, out, err = self.run_main(["--work", root, "--list"])
            self.assertEqual(rc, 0, err)
            self.assertIn("总条数", out)

    def test_bad_json_and_missing_file(self):
        """坏 JSON / 缺文件要「不知道 + 原因」，不许吞成空列表。

        吞成空列表会退化成「没有可切的条目」，而真实原因是「这个文件读不出来」——
        两者在 stderr 上长得一样，人就再也不会去看第二眼。
        """
        root = _mk_run(self.d)
        dp = paths.decisions_path(root)
        with open(dp, "w", encoding="utf-8") as f:
            f.write('{"decisions": [ 坏掉的 JSON')
        rc, _o, err = self.run_main(["--work", root])
        self.assertEqual(rc, 2)
        self.assertIn("读不出", err)
        self.assertNotIn("Traceback", err)

        os.remove(dp)
        rc, _o, err = self.run_main(["--work", root])
        self.assertEqual(rc, 2)
        self.assertIn("找不到候选文件", err)
        self.assertIn("bookflow.py decisions", err)    # 要给出「怎么把它造出来」

    def test_empty_decisions_returns_2(self):
        """空裁决表返回 2（不是 0）：0 会让 agent 以为「领到手了，只是没条目」。"""
        root = _mk_run(self.d, entries=[])
        rc, _o, err = self.run_main(["--work", root])
        self.assertEqual(rc, 2)
        self.assertIn("没有可切的条目", err)

    def test_index_paths_are_relative_to_run(self):
        """索引里的路径一律相对 run 根：整棵 run 目录搬走之后仍然指得对。

        绝对路径会让索引绑死在这台机器的一个位置，而 run 目录是要能拷给别人/搬盘的；
        反斜杠同理——JSON 里写 `report\\review-0001.png` 在非 Windows 上就是坏路径。
        """
        root = _mk_run(self.d)
        rc, _o, err = self.run_main(["--work", root, "--n", "2"])
        self.assertEqual(rc, 0, err)
        idx = self.read_index(root)
        self.assertEqual(idx["sheet"]["path"], "report/review-0001.png")
        self.assertNotIn("\\", idx["sheet"]["path"])
        self.assertNotIn(self.d, json.dumps(idx, ensure_ascii=False))
        # 索引里写的路径必须真的能打开（相对 run 根解析）
        p = os.path.join(root, idx["sheet"]["path"].replace("/", os.sep))
        self.assertTrue(os.path.exists(p))

    def test_regenerate_is_byte_identical(self):
        """同一批重跑必须**逐字节**相同（图与索引都要）。

        索引里刻意不写时间戳就是为了这条：agent 会反复问「这批还在不在」，
        如果每次重跑都变新字节，人就无法用「文件没变」判断它是否被重新生成过，
        回归测试也没法钉住产物形状（实测两次生成的 png 与 json 哈希一致）。
        """
        root = _mk_run(self.d)
        rep = paths.report_dir(root)
        png = os.path.join(rep, "review-0001.png")
        js = os.path.join(rep, "review-0001.json")
        rc, _o, err = self.run_main(["--work", root, "--n", "3"])
        self.assertEqual(rc, 0, err)
        with open(png, "rb") as f:
            a_png = f.read()
        with open(js, "rb") as f:
            a_js = f.read()
        rc, _o, err = self.run_main(["--work", root, "--n", "3"])
        self.assertEqual(rc, 0, err)
        with open(png, "rb") as f:
            self.assertEqual(f.read(), a_png)
        with open(js, "rb") as f:
            self.assertEqual(f.read(), a_js)

    def test_help_exits_zero(self):
        """--help 必须是「成功」：argparse 的 exit(0) 不能被映射成 1。

        第一版把 SystemExit 一律映射成 1，于是 review_sheet.py --help 在脚本里
        被当成失败——而它只是把用法打给人看。这条同样钉住 argparse 的默认 exit(2)
        （参数错）**没有**漏过去：那是真的用法错误，必须是 1。
        """
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = review_sheet.main(["--help"])
        self.assertEqual(rc, 0)
        self.assertIn("--only", out.getvalue())
        # argparse 自己的参数错（choices 不匹配）走 exit(2)，这里必须是 1
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = review_sheet.main(["--only", "nope"])
        self.assertEqual(rc, 1)

    def test_bad_args_return_1(self):
        """参数错返回 1；不能与「2=没有可切的条目」撞语义。

        argparse 自己出错时默认 exit(2)，而 2 在本模块是「没东西可切」——
        两者在脚本里无法区分，所以这里把 SystemExit 一律映射成 1。
        """
        root = _mk_run(self.d)
        for argv in ([ "--work", root, "--n", "0"],
                     ["--work", root, "--start", "-1"],
                     ["--work", root, "--only", "nope"],
                     ["--work", os.path.join(self.d, "nope-not-here")]):
            with self.subTest(argv=argv):
                rc, _o, err = self.run_main(argv)
                self.assertEqual(rc, 1, err)


# ---------------------------------------------------------------------------
# make_review.py：dict 输入不再崩 + audit 老用法逐行不变
# ---------------------------------------------------------------------------

# golden：**改 make_review.py 之前**用下面这份 fixture 跑出来的 stdout（已实测）。
# 它锁的是「audit.json 老用法一个字符都不许变」——make_review 是四本书 review.png
# 的现役生成器，它的输出被人反复看过，悄悄变了没人会发现。
GOLDEN_AUDIT_STDOUT = [
    "写出 %(out)s（4 条，496x360）",
    "   1) 落人    →落入      p-001.png",
    "   2) 约且    →约旦      p-002.png",
    "   3) 儿时    →几时      p-003.png",
    "   4) 第二行文字 →第二行改    p-001.png",
]


class TestMakeReviewCompat(_TmpCase):
    """make_review.py 吃 dict（decisions.json）不再崩，且 audit 老用法输出不变。"""

    def _fixture(self):
        """造 make_review 的 fixture：3 页页图 + 行 JSON + 一份 audit.json。

        audit 的命中方式与真书一致：按 wrong 文本在行索引里找行（它没有 y0，
        只能靠文本定位），所以这里的 t 必须真的等于 audit 的 wrong。
        """
        from PIL import ImageDraw
        base = os.path.join(self.d, "mr")
        pdir, odir = os.path.join(base, "pages"), os.path.join(base, "ocr_fix")
        os.makedirs(pdir)
        os.makedirs(odir)
        rows = {1: [("落人", 100), ("第二行文字", 200)],
                2: [("约且", 120), ("另一行", 220)],
                3: [("儿时", 140)]}
        for pno, items in rows.items():
            pn = "p-%03d.png" % pno
            im = Image.new("L", (400, 300), "white")
            dr = ImageDraw.Draw(im)
            for _t, y in items:
                dr.rectangle([20, y, 380, y + 40], outline="black")
            im.save(os.path.join(pdir, pn))
            jsonio.write(os.path.join(odir, pn + ".json"), {
                "name": pn, "w": 400, "h": 300,
                "lines": [{"x0": 20, "y0": float(y), "x1": 380, "y1": float(y + 40),
                           "t": t, "s": 0.9} for t, y in items]}, indent=1)
        audit = [
            {"pos": 1, "len": 2, "wrong": "落人", "right": "落入", "freq": 279,
             "page": 1, "ctx": ""},
            {"pos": 2, "len": 2, "wrong": "约且", "right": "约旦", "freq": 100,
             "page": 2, "ctx": ""},
            {"pos": 3, "len": 2, "wrong": "儿时", "right": "几时", "freq": 50,
             "page": 3, "ctx": ""},
            # 定位不到：页里没有含这个词的行（真书里跨行词就是这样）
            {"pos": 4, "len": 2, "wrong": "找不到的词", "right": "X", "freq": 5,
             "page": 3, "ctx": ""},
            {"pos": 5, "len": 2, "wrong": "第二行文字", "right": "第二行改", "freq": 3,
             "page": 1, "ctx": ""},
        ]
        ap = os.path.join(base, "audit.json")
        jsonio.write(ap, audit, indent=1)
        return base, pdir, odir, ap

    def _run(self, argv):
        p = subprocess.run([PY, "-X", "utf8", os.path.join(ROOT, "make_review.py")] + argv,
                           capture_output=True, text=True, encoding="utf-8",
                           timeout=180, cwd=ROOT)
        return p

    def test_make_review_audit_output_unchanged(self):
        """audit.json 老用法：stdout 逐行等于**改代码前**的 golden，图尺寸也一样。

        为什么必须逐行比：make_review.py 是四本书 report/review.png 的现役生成器。
        修 dict 输入时最省事的写法是「顺手把 hits 都归一成行」，那会顺带改掉
        audit 那条路径的 tag 文案和去重行为——而人已经看过那些图很多遍了。
        """
        base, pdir, odir, ap = self._fixture()
        out = os.path.join(base, "out.png")
        p = self._run(["--audit", ap, "--ocr", odir, "--pages", pdir,
                       "--out", out, "--n", "5"])
        self.assertEqual(p.returncode, 0, p.stderr[-1500:])
        # 比之前先把出图路径归一掉：它含临时目录名，唯一随环境变化的就只有它。
        # **顺序很重要**：out 在 base 里面，先换 base 就再也找不到 out 了（第一版就这么假红）。
        got = p.stdout.replace(out, "<OUT>").replace(base, "<BASE>")
        want = "\n".join(GOLDEN_AUDIT_STDOUT).replace("%(out)s", "<OUT>") + "\n"
        self.assertEqual(got, want)
        with Image.open(out) as im:
            self.assertEqual(im.size, (496, 360))

    def test_make_review_eats_decisions_json(self):
        """喂 decisions.json 不再崩：旧代码在 hits[a.start:] 抛 KeyError: slice(0,None,None)。

        这条真踩过：runs/lacan/review/decisions.json 有 1515 条真实待裁决，
        因为 make_review 只吃 list，那 1515 条一条批量对照图都没有。
        """
        base, pdir, odir, _ap = self._fixture()
        # 用同一批页数据造一份 decisions.json
        ents = [dec.make_decision("p-001.png", 100.0, A="落人", B="落入", verdict="?"),
                dec.make_decision("p-001.png", 200.0, A="第二行文字", B="第二行改",
                                  verdict="A"),
                dec.make_decision("p-002.png", 120.0, A="约且", B="约旦", verdict="B")]
        dp = os.path.join(base, "decisions.json")
        dec.write(dp, dec.merge(ents))
        out = os.path.join(base, "dec.png")
        p = self._run(["--audit", dp, "--ocr", odir, "--pages", pdir,
                       "--out", out, "--n", "5"])
        self.assertEqual(p.returncode, 0, p.stderr[-1500:])
        self.assertNotIn("KeyError", p.stderr)
        self.assertIn("（3 条", p.stdout)          # 三条都切出来了
        self.assertIn("1) [?] 落人 | 落入", p.stdout)
        self.assertIn("[A]", p.stdout)             # verdict 带过来了
        self.assertTrue(os.path.getsize(out) > 0)

    def test_make_review_reports_unlocated(self):
        """decisions.json 里定位不到的条目要**报到 stderr**，不许静默 continue。

        旧代码那两处 continue 让条目凭空消失：图上少一条、终端一行不提，
        而那正是「丢证据」。
        """
        base, pdir, odir, _ap = self._fixture()
        ents = [dec.make_decision("p-001.png", 100.0, A="落人", B="落入", verdict="?"),
                dec.make_decision("p-002.png", 9000.0, A="戊行", B="己行", verdict="?")]
        dp = os.path.join(base, "decisions.json")
        dec.write(dp, dec.merge(ents))
        p = self._run(["--audit", dp, "--ocr", odir, "--pages", pdir,
                       "--out", os.path.join(base, "dec2.png"), "--n", "5"])
        self.assertEqual(p.returncode, 0, p.stderr[-1500:])
        self.assertIn("定位不到行", p.stderr)
        self.assertIn("p-002.png@9000", p.stderr)

    def test_make_review_keeps_same_y0_multi_column_entries(self):
        """同一页同一行 y0 相同、key 用 #2 区分的两列条目，make_review 不能静默丢第二条。"""
        base, pdir, odir, _ap = self._fixture()
        dp = os.path.join(base, "decisions.json")
        doc = dec.from_disagree([
            {"page": "p-001.png", "y0": 100.0, "A": "落人一", "B": "落入一", "verdict": "?"},
            {"page": "p-001.png", "y0": 100.0, "A": "落人二", "B": "落入二", "verdict": "?"},
        ])
        dec.write(dp, doc)
        out = os.path.join(base, "cols.png")
        p = self._run(["--audit", dp, "--ocr", odir, "--pages", pdir,
                       "--out", out, "--n", "5"])
        self.assertEqual(p.returncode, 0, p.stderr[-1500:])
        self.assertIn("（2 条", p.stdout)
        self.assertIn("落人一", p.stdout)
        self.assertIn("落人二", p.stdout)

    def test_review_sheet_crop_prefers_source_a_dir(self):
        """decisions.source.a=ocr_fix 时，即使 ocr_layout 有同 y0 的行也优先用 ocr_fix 的行框。"""
        base = tempfile.mkdtemp(prefix=".tmp-rs-src-")
        self.addCleanup(shutil.rmtree, base, True)
        root = _mk_run(base, entries=[
            dec.make_decision("p-001.png", 100.0, A="原文第1行", B="改后第1行", verdict="?")
        ])
        doc = dec.read(paths.decisions_path(root))
        doc["source"]["a"] = "ocr_fix"
        dec.write(paths.decisions_path(root), doc)
        # 故意在 ocr_layout 放一个同 y0 但右边界只有 60（宽仅 120）的窄框；
        # 只有真用了 ocr_fix（x0=20..380）裁出来才不会变成竖长条（原图高 >140）。
        lo = paths.ocr_dir(root, "ocr_layout", create=True)
        jsonio.write(os.path.join(lo, "p-001.png.json"), {
            "name": "p-001.png", "w": 400, "h": 300,
            "lines": [{"x0": 20, "y0": 100.0, "x1": 60, "y1": 140.0, "t": "窄", "s": 0.9}],
        })
        import io as _io
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = review_sheet.main(["--work", root, "--n", "5", "--json"])
        self.assertEqual(rc, 0)
        idx = json.loads(buf.getvalue())
        self.assertEqual(idx["count"], 1)
        # 400 宽裁图缩放到 1200（×3）且带 context=1（约 y=92..248，高 156 -> ×3 约 468）；
        # 若错用了 ocr_layout 的窄框（x1=60, 宽 ~120 -> 2x 变 240 -> 再缩放到 1200 变 5x）纵横比会显著不同
        crop = idx["tiles"][0]["crop"]
        self.assertLess(crop["y1"] - crop["y0"], 600)


class TestCollabFiltersAndParser(_TmpCase):
    """新增协同过滤（--pending / --group / --by）与 P1 回复解析器。"""

    def test_pending_group_and_by_filters_and_tile_metadata(self):
        base = tempfile.mkdtemp(prefix=".tmp-rs-collab-")
        self.addCleanup(shutil.rmtree, base, True)
        e1 = dec.make_decision("p-001.png", 100.0, A="已经这样", B="己经这样", verdict="?")
        e2 = dec.make_decision("p-001.png", 200.0, A="进人房间", B="进入房间", verdict="?", level="L1")
        e2["by"] = "agent:claude"
        e3 = dec.make_decision("p-002.png", 100.0, A="自己处理", B="自已处理", verdict="A")
        e3["by"] = "人:小王"
        e3["need_line_confirm"] = True
        root = _mk_run(base, entries=[e1, e2, e3])
        import io as _io

        # --pending --group 已→己
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = review_sheet.main(["--work", root, "--pending", "--group", "已→己", "--json"])
        self.assertEqual(rc, 0)
        idx = json.loads(buf.getvalue())
        self.assertEqual(idx["count"], 1)
        self.assertEqual(idx["filters"], {"only": "eyes", "pending": True, "group": "已→己", "by": ""})
        self.assertEqual(idx["filter"]["dropped"], {"judged": 1, "other_group": 1})
        self.assertEqual(idx["tiles"][0]["group"], "已→己")
        self.assertEqual(idx["tiles"][0]["level"], "L1")
        self.assertFalse(idx["tiles"][0]["need_line_confirm"])

        # --by agent --list --json
        buf2 = _io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc2 = review_sheet.main(["--work", root, "--by", "agent", "--list", "--json"])
        self.assertEqual(rc2, 0)
        p = json.loads(buf2.getvalue())
        self.assertEqual(p["total"], 1)
        self.assertEqual(p["filter"]["dropped"]["other_by"], 2)

        # --by human --json checks need_line_confirm metadata on tile
        buf3 = _io.StringIO()
        with contextlib.redirect_stdout(buf3):
            rc3 = review_sheet.main(["--work", root, "--by", "human", "--json"])
        self.assertEqual(rc3, 0)
        idx3 = json.loads(buf3.getvalue())
        self.assertTrue(idx3["tiles"][0]["need_line_confirm"])
        self.assertEqual(idx3["tiles"][0]["by"], "人:小王")

    def test_parse_replies_p1_text_json_and_need_line_confirm_guard(self):
        sheet_index = {
            "run": "runs/demo",
            "revision": 4,
            "tiles": [
                {"no": 1, "key": "p-001.png@100.0", "A": "这是一行很长的原始文字", "B": "改行一", "need_line_confirm": False},
                {"no": 2, "key": "p-001.png@150.0", "A": "进人房间", "B": "进入房间", "need_line_confirm": True},
                {"no": 3, "key": "p-001.png@200.0", "A": "模糊片段", "B": "模糊字样", "need_line_confirm": False},
                {"no": 4, "key": "p-001.png@250.0", "A": "这是一行很长的第4行文字", "B": "第4行改", "need_line_confirm": False},
            ],
        }
        reply_txt = (
            "```text\n"
            "1) A      原字是「这是一行很长的原始文字」\n"
            "2) B      想选B但标记了need_line_confirm\n"
            "3) 待定   字形模糊，两种读法都通\n"
            "4) C 原字是「短词」\n"
            "```\n"
        )
        res = review_sheet.parse_replies(sheet_index, reply_txt)
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["base_revision"], 4)
        self.assertEqual(res["count"], 4)
        u1, u2, u3, u4 = res["updates"]
        self.assertEqual((u1["key"], u1["verdict"]), ("p-001.png@100.0", "A"))
        # need_line_confirm 命中 A/B 时自动降级为 ? + L3
        self.assertEqual((u2["key"], u2["verdict"], u2["level"]), ("p-001.png@150.0", "?", "L3"))
        self.assertEqual((u3["key"], u3["verdict"]), ("p-001.png@200.0", "?"))
        self.assertEqual((u4["key"], u4["verdict"], u4["replacement"]), ("p-001.png@250.0", "C", "短词"))
        # should warn both about need_line_confirm downgrade and short C fragment
        self.assertEqual(len(res["warnings"]), 2)

        # JSON input + out-of-range error
        bad = review_sheet.parse_replies(sheet_index, json.dumps([
            {"no": 1, "verdict": "B"},
            {"no": 99, "verdict": "A"},
        ]))
        self.assertFalse(bad["ok"])
        self.assertEqual(len(bad["errors"]), 1)

    def test_bookflow_cli_review_filters_and_parse_roundtrip(self):
        base = tempfile.mkdtemp(prefix=".tmp-rs-cli-")
        self.addCleanup(shutil.rmtree, base, True)
        e1 = dec.make_decision("p-001.png", 100.0, A="已经这样", B="己经这样", verdict="?")
        e2 = dec.make_decision("p-001.png", 200.0, A="进人房间", B="进入房间", verdict="A")
        e2["by"] = "human"
        root = _mk_run(base, entries=[e1, e2])
        out_dir = os.path.join(base, "sheets")
        p = subprocess.run(
            [sys.executable, os.path.join(ROOT, "bookflow.py"), "review",
             "--work", root, "--pending", "--group", "已→己",
             "--out-dir", out_dir, "--json"],
            capture_output=True, text=True, encoding="utf-8", cwd=ROOT,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        idx = json.loads(p.stdout)
        self.assertEqual(idx["count"], 1)

        sheet_json = os.path.join(out_dir, "review-0001.json")
        reply_file = os.path.join(base, "reply.txt")
        with open(reply_file, "w", encoding="utf-8") as f:
            f.write("1) B 原字是「己经这样」\n")
        parsed_json = os.path.join(base, "parsed.json")

        p2 = subprocess.run(
            [sys.executable, os.path.join(ROOT, "bookflow.py"), "review",
             "--parse", "--sheet", sheet_json, "--input", reply_file, "--out", parsed_json, "--json"],
            capture_output=True, text=True, encoding="utf-8", cwd=ROOT,
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        parsed = json.loads(p2.stdout)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["updates"][0]["verdict"], "B")

        # 端到端喂给 judge
        p3 = subprocess.run(
            [sys.executable, os.path.join(ROOT, "bookflow.py"), "judge",
             "--work", root, "--input", parsed_json, "--actor", "agent:test", "--json"],
            capture_output=True, text=True, encoding="utf-8", cwd=ROOT,
        )
        self.assertEqual(p3.returncode, 0, p3.stderr)
        res = json.loads(p3.stdout)
        self.assertTrue(res["ok"])
        self.assertEqual(res["changed"], 1)
        doc_after = dec.read(paths.decisions_path(root))
        self.assertEqual(doc_after["decisions"][0]["verdict"], "B")
        self.assertEqual(doc_after["decisions"][0]["by"], "agent:test")


if __name__ == "__main__":
    unittest.main()
