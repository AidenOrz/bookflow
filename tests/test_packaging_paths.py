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


class TestStreamingUploadAndShutdown(unittest.TestCase):
    def test_stream_multipart_upload_tiny_chunks_and_sha256(self):
        import hashlib
        import io
        from webui import views

        payload = b"%PDF-1.7\n" + (b"0123456789ABCDEF" * 200)
        boundary = b"----TestBound123"
        body = (
            b"--" + boundary + b"\r\n"
            b'Content-Disposition: form-data; name="book_id"\r\n\r\n'
            b"demo-stream\r\n"
            b"--" + boundary + b"\r\n"
            b'Content-Disposition: form-data; name="file"; filename="demo.pdf"\r\n'
            b"Content-Type: application/pdf\r\n\r\n"
            + payload
            + b"\r\n--" + boundary + b"--\r\n"
        )
        with tempfile.TemporaryDirectory(prefix=".tmp-pkg-up-") as tmp:
            dest = os.path.join(tmp, "out.pdf")
            # 使用 chunk_size=64 故意劈开 boundary / header / payload 边界
            info = views.stream_multipart_upload(
                io.BytesIO(body), len(body), boundary, dest, max_bytes=1024 * 1024, chunk_size=64
            )
            self.assertEqual(info["book_id"], "demo-stream")
            self.assertEqual(info["filename"], "demo.pdf")
            self.assertEqual(info["size"], len(payload))
            self.assertEqual(info["sha256"], hashlib.sha256(payload).hexdigest())
            with open(dest, "rb") as f:
                self.assertEqual(f.read(), payload)

    def test_stream_multipart_upload_rejects_oversize_and_non_pdf(self):
        import io
        from webui import views

        boundary = b"B"
        bad_body = (
            b"--B\r\nContent-Disposition: form-data; name=\"file\"; filename=\"fake.pdf\"\r\n"
            b"Content-Type: application/pdf\r\n\r\nNOT-A-PDF\r\n--B--\r\n"
        )
        with tempfile.TemporaryDirectory(prefix=".tmp-pkg-upbad-") as tmp:
            dest = os.path.join(tmp, "bad.pdf")
            with self.assertRaises(views.PayloadTooLarge):
                views.stream_multipart_upload(io.BytesIO(bad_body), len(bad_body), boundary, dest, max_bytes=10)
            self.assertFalse(os.path.exists(dest))

            with self.assertRaises(ValueError):
                views.stream_multipart_upload(io.BytesIO(bad_body), len(bad_body), boundary, dest, max_bytes=1024)
            self.assertFalse(os.path.exists(dest))

    def test_hub_shutdown_all_kills_running_jobs_only(self):
        from webui import jobs

        hub = jobs.Hub()
        j_run = jobs.Job("j1", "runs/a", ["ocr"], ["py"])
        j_run.status = "running"
        j_run.proc = mock.MagicMock()

        j_done = jobs.Job("j2", "runs/b", ["md"], ["py"])
        j_done.status = "done"
        j_done.proc = mock.MagicMock()

        hub.jobs = {"j1": j_run, "j2": j_done}
        hub.by_run = {"runs/a": "j1"}

        with mock.patch("bookflow_lib.env.kill_tree") as mock_kill:
            killed = hub.shutdown_all()
        self.assertEqual(killed, 1)
        mock_kill.assert_called_once_with(j_run.proc)
        self.assertEqual(j_run.status, "aborted")
        self.assertEqual(j_done.status, "done")
        self.assertEqual(hub.by_run, {})


class TestLocalEnvAndMineruHint(unittest.TestCase):
    def test_read_and_load_local_env_precedence(self):
        with tempfile.TemporaryDirectory(prefix=".tmp-pkg-env-code-") as code_dir, \
                tempfile.TemporaryDirectory(prefix=".tmp-pkg-env-data-") as data_dir:
            with open(os.path.join(code_dir, "bookflow.env"), "w", encoding="utf-8") as f:
                f.write("# comment\nBOOKFLOW_MINERU_KIT=\"C:\\code\\mineru-kit.exe\"\nBOOKFLOW_MAX_UPLOAD_MB=1024\n")
            with open(os.path.join(data_dir, "bookflow.env"), "w", encoding="utf-8") as f:
                f.write("BOOKFLOW_MAX_UPLOAD_MB=4096\n")
            vals = paths.read_local_env(code_dir=code_dir, data_dir=data_dir)
            self.assertEqual(vals["BOOKFLOW_MINERU_KIT"], r"C:\code\mineru-kit.exe")
            self.assertEqual(vals["BOOKFLOW_MAX_UPLOAD_MB"], "4096")

            # 系统环境变量优先级高于 bookflow.env
            with mock.patch.dict(os.environ, {"BOOKFLOW_MAX_UPLOAD_MB": "512"}, clear=False):
                os.environ.pop("BOOKFLOW_MINERU_KIT", None)
                paths.load_local_env(code_dir=code_dir)
                self.assertEqual(os.environ["BOOKFLOW_MAX_UPLOAD_MB"], "512")
                self.assertEqual(os.environ["BOOKFLOW_MINERU_KIT"], r"C:\code\mineru-kit.exe")
                os.environ.pop("BOOKFLOW_MINERU_KIT", None)

    def test_detect_mineru_reads_local_env_and_gives_actionable_hint(self):
        with mock.patch.dict(os.environ, {"BOOKFLOW_MINERU_KIT": ""}, clear=False), \
                mock.patch.object(paths, "read_local_env", return_value={}), \
                mock.patch("shutil.which", return_value=None), \
                mock.patch("os.path.isfile", return_value=False):
            info = env.detect_mineru()
        self.assertFalse(info["available"])
        self.assertIn("bookflow.env", info["reason"])
        self.assertIn("可选", info["reason"])
        self.assertIn("BOOKFLOW_MINERU_KIT", info["reason"])

        fake_kit = sys.executable
        with mock.patch.dict(os.environ, {"BOOKFLOW_MINERU_KIT": ""}, clear=False), \
                mock.patch.object(paths, "read_local_env", return_value={"BOOKFLOW_MINERU_KIT": fake_kit}):
            info2 = env.detect_mineru()
        self.assertTrue(info2["available"])
        self.assertEqual(info2["kit"], fake_kit)


class TestStartUiBat(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows cmd.exe launcher test")
    def test_start_ui_bat_resolves_python_via_real_cmd(self):
        import json
        import shutil
        import subprocess

        stub = (
            "import json, sys\n"
            "print(json.dumps({'exe': sys.executable, 'argv': sys.argv[1:]}))\n"
        )
        src_bat = os.path.join(ROOT, "start-ui.bat")

        def _run_bat(tmp_dir, env_override=None, env_file_text=None):
            bat_path = os.path.join(tmp_dir, "start-ui.bat")
            shutil.copy2(src_bat, bat_path)
            with open(os.path.join(tmp_dir, "bookflow.py"), "w", encoding="utf-8") as f:
                f.write(stub)
            if env_file_text is not None:
                with open(os.path.join(tmp_dir, "bookflow.env"), "w", encoding="utf-8") as f:
                    f.write(env_file_text)
            run_env = dict(os.environ)
            run_env.pop("BOOKFLOW_PYTHON", None)
            if env_override:
                run_env.update(env_override)
            return subprocess.run(
                ["cmd.exe", "/c", bat_path, "--no-open"],
                cwd=tmp_dir,
                env=run_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )

        # 1) 未设 BOOKFLOW_PYTHON 且无本地 venv（复现原 9009 故障）
        with tempfile.TemporaryDirectory(prefix=".tmp-bat-default-") as tmp:
            cp = _run_bat(tmp)
            self.assertEqual(cp.returncode, 0, f"stdout={cp.stdout}\nstderr={cp.stderr}")
            got = json.loads(cp.stdout.strip().splitlines()[-1])
            self.assertEqual(got["argv"], ["ui", "--no-open"])

        # 2) BOOKFLOW_PYTHON 指向不存在路径 -> 安全回退 python
        with tempfile.TemporaryDirectory(prefix=".tmp-bat-missing-") as tmp:
            cp = _run_bat(tmp, env_override={"BOOKFLOW_PYTHON": os.path.join(tmp, "nope.exe")})
            self.assertEqual(cp.returncode, 0, f"stdout={cp.stdout}\nstderr={cp.stderr}")
            got = json.loads(cp.stdout.strip().splitlines()[-1])
            self.assertEqual(got["argv"], ["ui", "--no-open"])

        # 3) bookflow.env 设置 BOOKFLOW_PYTHON（含 # 注释行）-> 命中配置解释器
        with tempfile.TemporaryDirectory(prefix=".tmp-bat-envfile-") as tmp:
            cp = _run_bat(tmp, env_file_text=f"# comment line\nBOOKFLOW_PYTHON=\"{sys.executable}\"\n")
            self.assertEqual(cp.returncode, 0, f"stdout={cp.stdout}\nstderr={cp.stderr}")
            got = json.loads(cp.stdout.strip().splitlines()[-1])
            self.assertEqual(got["argv"], ["ui", "--no-open"])
            self.assertEqual(os.path.normcase(got["exe"]), os.path.normcase(sys.executable))


class TestPyprojectAndDocsAlignment(unittest.TestCase):
    def test_pyproject_explicit_flat_layout_and_docs_clean(self):
        import tomllib

        pp_path = os.path.join(ROOT, "pyproject.toml")
        with open(pp_path, "rb") as f:
            doc = tomllib.load(f)

        bs = doc.get("build-system") or {}
        self.assertEqual(bs.get("build-backend"), "setuptools.build_meta")

        ts = (doc.get("tool") or {}).get("setuptools") or {}
        pkgs = list(ts.get("packages") or [])
        mods = list(ts.get("py-modules") or [])
        self.assertEqual(sorted(pkgs), ["bookflow_lib", "decisions_core", "layout", "webui"])
        for forbidden in ("runs", "input", "promo", "dist", "docs", "tests", "tools", "assets"):
            self.assertNotIn(forbidden, pkgs)

        root_py = sorted(
            os.path.splitext(fn)[0]
            for fn in os.listdir(ROOT)
            if fn.endswith(".py") and not fn.startswith(".tmp-")
        )
        self.assertEqual(sorted(mods), root_py, "pyproject.toml py-modules 必须与仓库根生产 .py 完全一致")

        pkg_data = (ts.get("package-data") or {}).get("webui") or []
        self.assertTrue(any("static/js" in p for p in pkg_data))
        self.assertIn("static/js/i18n/*.js", pkg_data)

        for rel in ("README.md", "bookflow.env.example", "AGENTS.md"):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                txt = f.read()
            self.assertNotIn("E:\\ocr-venv", txt, f"{rel} 不应再残留私人路径 E:\\ocr-venv")

    def test_setuptools_prepare_metadata_succeeds(self):
        try:
            import setuptools.build_meta as bm  # noqa: F401
        except ImportError:
            self.skipTest("环境未安装 setuptools")
        import shutil
        import setuptools.build_meta as bm

        cwd = os.getcwd()
        with tempfile.TemporaryDirectory(prefix=".tmp-pp-meta-") as tmp:
            try:
                os.chdir(ROOT)
                dist_info = bm.prepare_metadata_for_build_wheel(tmp)
                self.assertTrue(dist_info.endswith(".dist-info"), dist_info)
                self.assertTrue(os.path.isdir(os.path.join(tmp, dist_info)))
            finally:
                os.chdir(cwd)
                # 清理 setuptools 在仓库根可能创建的临时 egg-info/build 目录
                for leftover in ("bookflow.egg-info", "build"):
                    p = os.path.join(ROOT, leftover)
                    if os.path.isdir(p):
                        shutil.rmtree(p, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
