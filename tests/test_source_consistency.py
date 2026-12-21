"""选源一致性矩阵、负向防泄漏与入口归一化回归测试。"""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import bookflow as bf              # noqa: E402
import jsonio                      # noqa: E402
import manifest                    # noqa: E402
import pagedoc                     # noqa: E402
import paths                       # noqa: E402
import qa                          # noqa: E402
import status as status_mod        # noqa: E402
from webui import crops as crops_mod  # noqa: E402
from webui import views as views_mod  # noqa: E402


class TestSourceConsistencyMatrix(unittest.TestCase):
    """覆盖 CLI / resolve_for_run / status / WebUI views / crops 五入口的一致性与隔离守卫。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = os.path.join(self.tmp.name, "runs", "book1")
        paths.ensure_tiered(self.work)
        pages = paths.pages_dir(self.work, create=True)
        Image.new("RGB", (600, 800), "white").save(os.path.join(pages, "p-001.png"))

    def tearDown(self):
        self.tmp.cleanup()

    def _write_page(self, dir_name, prod_name, text, *, with_confidence=True):
        d = paths.ocr_dir(self.work, dir_name, create=True)
        doc = {
            "name": "p-001.png",
            "w": 600,
            "h": 800,
            "lines": [{"x0": 40, "y0": 200, "x1": 520, "y1": 240, "t": text, "s": 0.99}],
        }
        if not with_confidence:
            pagedoc.stamp(doc, pagedoc.producer(prod_name), has_confidence=False)
        else:
            pagedoc.stamp(doc, pagedoc.producer(prod_name))
        pagedoc.write(os.path.join(d, "p-001.png.json"), doc)

    def _write_usable_textlayer(self):
        text = "甲" * 60
        self._write_page("ocr_text", "pdftotext", text)
        jsonio.write(
            os.path.join(paths.ocr_dir(self.work, "ocr_text"), "_textlayer.meta"),
            {"usable": True, "reason": "ok", "pages": 1, "with_text": 1, "cjk_per_page": 60.0},
        )

    def test_five_entrypoints_agree_across_modes_and_engines(self):
        """2x3x2 矩阵：CLI parse_args / resolve_for_run / status / views._apply_target / crops 必须同源。"""
        self._write_usable_textlayer()
        self._write_page("ocr_fix", "rapidocr-repair", "修复版正文" + "乙" * 50)
        self._write_page("ocr_layout", "pp_doc_layoutv3", "布局版正文" + "丙" * 50)
        self._write_page("ocr_mineru", "mineru", "MinerU正文" + "丁" * 50, with_confidence=False)

        parser = bf.build_parser()
        cases = [
            # (text_layer, ocr_engine, md_src, md_src_explicit, expected_dir)
            ("only", "rapidocr", "", False, "ocr_text"),
            ("only", "mineru", "", False, "ocr_text"),
            ("off", "rapidocr", "", False, "ocr_layout"),
            ("off", "mineru", "", False, "ocr_mineru"),
            ("verify", "rapidocr", "", False, "ocr_layout"),
            ("verify", "mineru", "", False, "ocr_mineru"),
            ("off", "rapidocr", "ocr_fix", True, "ocr_fix"),
            ("verify", "mineru", "ocr_fix", True, "ocr_fix"),
        ]
        for tl_mode, eng, md_src, explicit, expected in cases:
            with self.subTest(tl_mode=tl_mode, eng=eng, md_src=md_src, explicit=explicit):
                manifest.set_params(
                    self.work,
                    text_layer=tl_mode,
                    ocr_engine=eng,
                    md_src=md_src,
                    md_src_explicit=explicit,
                )
                # 1) 真实 CLI argparse 入口（不传 --ocr-engine 时默认 "auto"，由 manifest 决定）
                cli_args = parser.parse_args(["md", "--work", self.work, "--text-layer", tl_mode])
                with contextlib.redirect_stdout(io.StringIO()):
                    cli_chosen = os.path.basename(bf.ocr_dir(cli_args))

                # 2) 纯选源器
                res = bf.resolve_for_run(self.work)

                # 3) status._chosen_source
                st_name, _ = status_mod._chosen_source(self.work)

                # 4) webui.views._apply_target
                ap_dir, _, _ = views_mod._apply_target(self.work)
                ap_name = os.path.basename(ap_dir)

                # 5) webui.crops.crop_png（能正常裁图且无告警）
                png, warn = crops_mod.crop_png(self.work, "p-001.png", 200, context=0)

                self.assertEqual(cli_chosen, expected)
                self.assertTrue(res.ok)
                self.assertEqual(res.chosen_name, expected)
                self.assertEqual(st_name, expected)
                self.assertEqual(ap_name, expected)
                self.assertIsNotNone(png)
                self.assertEqual(warn, "")

    def test_verify_rapidocr_prefers_textlayer_when_layout_absent(self):
        """verify + rapidocr 且无 ocr_layout/ocr_merged 时，五入口一致选中 ocr_text。"""
        self._write_usable_textlayer()
        self._write_page("ocr_fix", "rapidocr-repair", "修复版正文" + "乙" * 50)
        manifest.set_params(self.work, text_layer="verify", ocr_engine="rapidocr",
                            md_src="", md_src_explicit=False)
        cli_args = bf.build_parser().parse_args(["md", "--work", self.work])
        with contextlib.redirect_stdout(io.StringIO()):
            cli_chosen = os.path.basename(bf.ocr_dir(cli_args))
        res = bf.resolve_for_run(self.work)
        self.assertEqual(cli_chosen, "ocr_text")
        self.assertEqual(res.chosen_name, "ocr_text")
        self.assertEqual(status_mod._chosen_source(self.work)[0], "ocr_text")
        self.assertEqual(os.path.basename(views_mod._apply_target(self.work)[0]), "ocr_text")
        png, warn = crops_mod.crop_png(self.work, "p-001.png", 200, context=0)
        self.assertIsNotNone(png)
        self.assertEqual(warn, "")

    def test_negative_isolation_only_missing_never_leaks_other_ocr(self):
        """负向反例：--text-layer only 且 ocr_text 缺失时，禁止越界偷读 ocr_layout / ocr_mineru。"""
        self._write_page("ocr_layout", "pp_doc_layoutv3", "布局版正文")
        self._write_page("ocr_mineru", "mineru", "MinerU正文", with_confidence=False)
        self._write_page("ocr_fix", "rapidocr-repair", "修复版正文")
        manifest.set_params(self.work, text_layer="only", ocr_engine="rapidocr", md_src="ocr_layout", md_src_explicit=True)

        res = bf.resolve_for_run(self.work)
        self.assertFalse(res.ok)
        self.assertFalse(res.is_error_fallback)
        self.assertEqual(status_mod._chosen_source(self.work)[0], "")
        self.assertEqual(views_mod._apply_target(self.work)[0], "")
        png, why = crops_mod.crop_png(self.work, "p-001.png", 200, context=0)
        self.assertIsNone(png)
        self.assertIn("附近没有行", why)

    def test_negative_isolation_off_ignores_explicit_textlayer(self):
        """负向反例：--text-layer off 时即使 manifest 记过 md_src=ocr_text，所有入口均禁止选用。"""
        self._write_usable_textlayer()
        self._write_page("ocr_fix", "rapidocr-repair", "修复版正文" + "乙" * 50)
        manifest.set_params(self.work, text_layer="off", ocr_engine="rapidocr", md_src="ocr_text", md_src_explicit=True)

        res = bf.resolve_for_run(self.work)
        self.assertTrue(res.ok)
        self.assertEqual(res.chosen_name, "ocr_fix")
        self.assertEqual(status_mod._chosen_source(self.work)[0], "ocr_fix")
        self.assertEqual(os.path.basename(views_mod._apply_target(self.work)[0]), "ocr_fix")

    def test_pagedoc_legacy_mineru_has_no_confidence(self):
        """入口归一化：无 has_confidence 字段的历史 MinerU 页 JSON 也应判定为无逐行置信度。"""
        legacy_mineru = {
            "schema": "bookflow.pages",
            "schema_version": 1,
            "producer": {"name": "mineru", "version": "4.4.4"},
            "name": "p-001.png",
            "w": 600,
            "h": 800,
            "lines": [{"x0": 40, "y0": 200, "x1": 520, "y1": 240, "w": 480, "h": 40,
                       "t": "正文一段，足够长了。", "s": 0.1}],
        }
        self.assertEqual(pagedoc.producer_name(legacy_mineru), "mineru")
        self.assertFalse(pagedoc.page_has_confidence(legacy_mineru))
        rep = qa.run("正文一段，足够长了。\n", [{"idx": 0, "name": "p-001.png", **legacy_mineru}],
                     {0: legacy_mineru["lines"]}, 500, 30)
        self.assertFalse(rep["low_score_applicable"])
        self.assertEqual(rep["low_score_pages"], 0)


if __name__ == "__main__":
    unittest.main()
