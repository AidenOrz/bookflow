"""桌面打包解耦（Stage 1）回归测试：代码/数据目录分离、内置运行时 PATH 与硬编码清理。"""
import os
import sys
import tempfile
import unittest
import unittest.mock as mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import paths                     # noqa: E402
import run_ocr2                  # noqa: E402
from bookflow_lib import env     # noqa: E402


class TestDataRootResolution(unittest.TestCase):
    def test_data_root_mode_priority_matrix(self):
        with tempfile.TemporaryDirectory(prefix=".tmp-pkg-code-") as code_dir, \
                tempfile.TemporaryDirectory(prefix=".tmp-pkg-home-") as env_home, \
                tempfile.TemporaryDirectory(prefix=".tmp-pkg-user-") as user_dir:
            with mock.patch.object(paths, "_user_data_dir", return_value=user_dir):
                # 1) 非 .git 非 .portable 安装态 -> user_dir
                with mock.patch.dict(os.environ, {"BOOKFLOW_HOME": ""}, clear=False):
                    d, mode = paths.data_root_mode(code_dir)
                self.assertEqual((d, mode), (user_dir, "user"))

                # 2) 源码开发态 (.git 存在) -> code_dir
                os.makedirs(os.path.join(code_dir, ".git"), exist_ok=True)
                with mock.patch.dict(os.environ, {"BOOKFLOW_HOME": ""}, clear=False):
                    d, mode = paths.data_root_mode(code_dir)
                self.assertEqual((d, mode), (os.path.abspath(code_dir), "dev"))

                # 3) .portable 存在且可写 -> <code_dir>/data（优先于 .git）
                with open(os.path.join(code_dir, ".portable"), "w", encoding="utf-8") as f:
                    f.write("portable\n")
                with mock.patch.dict(os.environ, {"BOOKFLOW_HOME": ""}, clear=False):
                    d, mode = paths.data_root_mode(code_dir)
                self.assertEqual((d, mode), (os.path.join(os.path.abspath(code_dir), "data"), "portable"))

                # 4) .portable 存在但目录不可写 -> 回退 user_dir
                with mock.patch.object(paths, "_is_writable_dir", return_value=False):
                    with mock.patch.dict(os.environ, {"BOOKFLOW_HOME": ""}, clear=False):
                        d, mode = paths.data_root_mode(code_dir)
                self.assertEqual((d, mode), (user_dir, "user_fallback"))

                # 5) BOOKFLOW_HOME 环境变量优先级最高
                with mock.patch.dict(os.environ, {"BOOKFLOW_HOME": env_home}, clear=False):
                    d, mode = paths.data_root_mode(code_dir)
                self.assertEqual((d, mode), (os.path.abspath(env_home), "env"))


class TestBundledRuntimeAndHardcoding(unittest.TestCase):
    def test_inject_bundled_runtime_path_prepends_and_dedupes(self):
        with tempfile.TemporaryDirectory(prefix=".tmp-pkg-rt-") as base:
            pop_bin = os.path.join(base, "runtime", "poppler", "bin")
            tess_bin = os.path.join(base, "runtime", "tesseract")
            os.makedirs(pop_bin)
            os.makedirs(tess_bin)
            orig_path = r"C:\Windows\System32"
            with mock.patch.dict(os.environ, {"PATH": orig_path}, clear=False):
                added1 = env.inject_bundled_runtime_path(base)
                self.assertEqual(added1, [pop_bin, tess_bin])
                self.assertTrue(os.environ["PATH"].startswith(pop_bin + os.pathsep + tess_bin + os.pathsep))
                # 再次调用应幂等去重
                added2 = env.inject_bundled_runtime_path(base)
                self.assertEqual(added2, [])
                # 空目录不污染 PATH
                with tempfile.TemporaryDirectory(prefix=".tmp-pkg-empty-") as empty:
                    self.assertEqual(env.inject_bundled_runtime_path(empty), [])

    def test_detect_onnx_backend_graceful_fallback(self):
        with mock.patch.dict(sys.modules, {"onnxruntime": None}):
            res = env.detect_onnx_backend()
        self.assertFalse(res["available"])
        self.assertEqual(res["backend"], "none")
        self.assertFalse(res["gpu"])

        fake_ort = mock.MagicMock()
        fake_ort.get_available_providers.return_value = ["DmlExecutionProvider", "CPUExecutionProvider"]
        with mock.patch.dict(sys.modules, {"onnxruntime": fake_ort}):
            res2 = env.detect_onnx_backend()
        self.assertTrue(res2["available"])
        self.assertEqual(res2["backend"], "directml")
        self.assertTrue(res2["gpu"])

    def test_no_machine_specific_ocr_venv_paths_in_launchers_or_tessdata(self):
        for rel in ("start-ui.bat", "bookflow.ps1"):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                content = f.read()
            self.assertNotIn("E:\\ocr-venv", content, f"{rel} 仍残留私人路径 E:\\ocr-venv")
            self.assertIn("runtime", content, f"{rel} 应支持便携 runtime 目录")
        self.assertNotIn("E:\\ocr-venv", run_ocr2.TESSDATA_WORK)
        self.assertTrue(run_ocr2.TESSDATA_WORK.endswith(os.path.join("runtime", "tessdata")))


if __name__ == "__main__":
    unittest.main()
