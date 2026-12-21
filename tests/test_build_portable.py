"""Windows 便携包构建器与 `--app` 独立窗口模式的回归测试（零网络，归 fast 层）。"""
import hashlib
import os
import sys
import tempfile
import unittest
import unittest.mock as mock
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import bookflow                    # noqa: E402
import paths                       # noqa: E402
from tools import build_portable_win as bpw  # noqa: E402
from webui import server as ws     # noqa: E402


class TestBuildPortableWin(unittest.TestCase):
    def test_patch_embed_pth_enables_site_and_appends_root_idempotently(self):
        with tempfile.TemporaryDirectory(prefix=".tmp-bpw-pth-") as tmp:
            pth = os.path.join(tmp, "python313._pth")
            with open(pth, "w", encoding="utf-8") as f:
                f.write("python313.zip\n.\n#import site\n")

            bpw.patch_embed_pth(tmp)
            with open(pth, encoding="utf-8") as f:
                content1 = f.read()
            self.assertIn("\n../..\n", content1)
            self.assertIn("\nimport site\n", content1)
            self.assertNotIn("#import site", content1)

            # 再次执行保持幂等
            bpw.patch_embed_pth(tmp)
            with open(pth, encoding="utf-8") as f:
                content2 = f.read()
            self.assertEqual(content1, content2)

    def test_default_backend_is_directml_and_workflow_matches(self):
        self.assertEqual(bpw.parse_args([]).backend, "directml")
        wf_path = os.path.join(ROOT, ".github", "workflows", "release.yml")
        with open(wf_path, encoding="utf-8") as f:
            wf_text = f.read()
        self.assertRegex(wf_text, r'default:\s*"directml"')
        self.assertIn('else { "directml" }', wf_text)

        with tempfile.TemporaryDirectory(prefix=".tmp-bpw-dml-") as out_dir:
            rc = bpw.main(["--version", "1.0.0", "--out", out_dir, "--skip-runtime"])
            self.assertEqual(rc, 0)
            zip_path = os.path.join(out_dir, "bookflow-v1.0.0-win64-directml.zip")
            sums_path = os.path.join(out_dir, "SHA256SUMS.txt")
            self.assertTrue(os.path.isfile(zip_path))
            self.assertTrue(os.path.isfile(sums_path))
            with open(sums_path, encoding="utf-8") as f:
                self.assertIn("  bookflow-v1.0.0-win64-directml.zip", f.read())

    def test_skip_runtime_cli_builds_clean_zip_and_sha256(self):
        with tempfile.TemporaryDirectory(prefix=".tmp-bpw-out-") as out_dir:
            rc = bpw.main(["--version", "1.0.0", "--backend", "cpu", "--out", out_dir, "--skip-runtime"])
            self.assertEqual(rc, 0)

            stage_dir = os.path.join(out_dir, "bookflow-v1.0.0-win64-cpu")
            zip_path = os.path.join(out_dir, "bookflow-v1.0.0-win64-cpu.zip")
            sums_path = os.path.join(out_dir, "SHA256SUMS.txt")
            self.assertTrue(os.path.isdir(stage_dir))
            self.assertTrue(os.path.isfile(zip_path))
            self.assertTrue(os.path.isfile(sums_path))

            # 便携目录识别验证
            with mock.patch.dict(os.environ, {"BOOKFLOW_HOME": ""}, clear=False):
                d_root, d_mode = paths.data_root_mode(stage_dir)
            self.assertEqual((d_root, d_mode), (os.path.join(os.path.abspath(stage_dir), "data"), "portable"))

            # zip 内容白名单与负向防泄漏检查
            with zipfile.ZipFile(zip_path) as zf:
                names = set(zf.namelist())
            prefix = "bookflow-v1.0.0-win64-cpu/"
            for must_have in (
                ".portable",
                "Bookflow.bat",
                "Bookflow.vbs",
                "Bookflow-CLI.bat",
                "创建桌面快捷方式.vbs",
                "README.md",
                "agent.md",
                "bookflow.env.example",
                "bookflow.py",
                "pyproject.toml",
                "webui/static/index.html",
                "webui/static/favicon.ico",
                "webui/static/favicon.svg",
                "webui/static/manifest.webmanifest",
                "assets/style.css",
                "assets/bookflow.ico",
            ):
                self.assertIn(prefix + must_have, names, f"zip 缺少必需文件 {must_have}")
            self.assertNotIn(prefix + "使用说明.txt", names, "旧简化版使用说明.txt 应已合并到 README.md")
            self.assertNotIn(prefix + "AGENT_GUIDE.md", names, "AGENT_GUIDE.md 应在包内重命名为 agent.md")
            self.assertNotIn(prefix + "AGENTS.md", names, "开发用 AGENTS.md 不得打进便携包")

            # 使用者手册逐字节校验与防开发内容混入
            with open(os.path.join(ROOT, "AGENT_GUIDE.md"), "rb") as f:
                want_guide = f.read()
            with zipfile.ZipFile(zip_path) as zf:
                got_guide = zf.read(prefix + "agent.md")
            self.assertEqual(got_guide, want_guide, "包内 agent.md 必须与仓库 AGENT_GUIDE.md 逐字节一致")
            guide_text = got_guide.decode("utf-8")
            for required_cmd in ("bookflow.py all", "bookflow.py doctor", "bookflow.py status",
                                 "bookflow.py apply", "bookflow.env"):
                self.assertIn(required_cmd, guide_text)
            for dev_only in ("tests/run.py", "tools/diff_cov.py", "E:\\ocr-venv", "docs/HANDOFF.md"):
                self.assertNotIn(dev_only, guide_text)

            for name in names:
                rel = name[len(prefix):]
                for forbidden in ("tests/", "tools/", "docs/", ".git/", "runs/", "input/", "__pycache__/"):
                    self.assertFalse(rel.startswith(forbidden), f"zip 误打入禁止目录：{name}")
                self.assertFalse(rel.endswith(".pyc"), f"zip 误打入字节码：{name}")

            # 启动器不得残留开发机私人路径
            for launcher in ("Bookflow.bat", "Bookflow-CLI.bat"):
                with open(os.path.join(stage_dir, launcher), encoding="utf-8") as f:
                    self.assertNotIn("E:\\ocr-venv", f.read())

            # SHA256SUMS.txt 与实际 zip 一致
            h = hashlib.sha256()
            with open(zip_path, "rb") as f:
                h.update(f.read())
            want_line = f"{h.hexdigest()}  bookflow-v1.0.0-win64-cpu.zip"
            with open(sums_path, encoding="utf-8") as f:
                self.assertIn(want_line, f.read())

    def test_cli_runs_under_cp1252_stdout(self):
        import subprocess

        with tempfile.TemporaryDirectory(prefix=".tmp-bpw-cp1252-") as out_dir:
            env = dict(os.environ)
            env.pop("PYTHONUTF8", None)
            env["PYTHONIOENCODING"] = "cp1252"
            cp = subprocess.run(
                [sys.executable, os.path.join(ROOT, "tools", "build_portable_win.py"),
                 "--skip-runtime", "--no-zip", "--out", out_dir],
                cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            )
            self.assertEqual(cp.returncode, 0, f"stdout={cp.stdout}\nstderr={cp.stderr}")


class TestAppWindowMode(unittest.TestCase):
    def test_parser_accepts_ui_app_flag(self):
        args = bookflow.build_parser().parse_args(["ui", "--app", "--port", "8800"])
        self.assertEqual(args.stage, "ui")
        self.assertTrue(args.app)
        self.assertEqual(args.port, 8800)

    def test_open_app_window_falls_back_to_webbrowser(self):
        with mock.patch.object(ws, "_find_app_browser", return_value=""), \
                mock.patch("webbrowser.open") as mock_open:
            used_app = ws._open_app_window("http://127.0.0.1:8765")
        self.assertFalse(used_app)
        mock_open.assert_called_once_with("http://127.0.0.1:8765")


if __name__ == "__main__":
    unittest.main()
