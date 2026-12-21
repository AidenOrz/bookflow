#!/usr/bin/env python
"""tools/build_portable_win.py — 构建 Windows 绿色便携整合包（免装 Python / Poppler）。

产物结构：
  <stage>/
    .portable                 # 触发 paths.data_root_mode() == ("<root>/data", "portable")
    data/                     # 用户数据目录（runs/ input/ dist/，只读目录自动退回 %LOCALAPPDATA%\\Bookflow）
    Bookflow.bat              # 自动注入 runtime\\poppler 并以 --app 独立窗口启动 WebUI
    Bookflow.vbs              # 无黑框双击启动器
    Bookflow-CLI.bat          # 透传任意 CLI 参数
    创建桌面快捷方式.vbs      # 生成带 Bookflow 图标的桌面快捷方式
    README.md                 # 面向普通读者的完整使用说明
    agent.md                  # 面向使用者 AI Agent 的精简命令手册（由仓库根目录 AGENT_GUIDE.md 重命名）
    bookflow.env.example      # 本地配置文件模板（复制为 bookflow.env 使用）
    bookflow.py / *.py / ...  # 仅运行必需代码与 webui/ assets/ 资源（剔除 tests/ docs/ .git/ runs/ AGENTS.md）
    runtime/
      python/                 # Python 3.13 Embeddable + 依赖（默认 directml，可选 cpu）
      poppler/Library/bin/    # pdftoppm / pdftotext / pdfinfo 及 DLL

用法：
  python tools/build_portable_win.py --skip-runtime                 # 仅构建应用骨架与 zip（零网络）
  python tools/build_portable_win.py --verify                       # 完整构建 DirectML GPU 版并隔离冒烟验收
  python tools/build_portable_win.py --backend cpu --verify         # 显式构建 CPU 版
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import paths  # noqa: E402
import stdio  # noqa: E402

RUNTIME_DIRS = ("bookflow_lib", "decisions_core", "layout", "webui", "assets")
ROOT_META_FILES = ("README.md", "bookflow.env.example", "pyproject.toml", "requirements.txt", "LICENSE", "赞赏码.jpg")
ROOT_META_RENAMES = (("AGENT_GUIDE.md", "agent.md"),)
EXCLUDE_DIR_NAMES = {"__pycache__", ".git", ".pytest_cache", ".mypy_cache", ".hypothesis", "tests", "tools"}
EXCLUDE_EXTS = (".pyc", ".pyo", ".pyd.tmp")

DEFAULT_PYTHON_EMBED_URL = "https://www.python.org/ftp/python/3.13.3/python-3.13.3-embed-amd64.zip"
DEFAULT_GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py"
DEFAULT_POPPLER_URL = (
    "https://github.com/oschwartz10612/poppler-windows/releases/download/v24.08.0-0/"
    "Release-24.08.0-0.zip"
)

BASE_PIP_PACKAGES = (
    "pillow>=10",
    "numpy>=1.24",
    "jieba>=0.42",
    "pypdf>=5.0",
    "rapidocr>=3.0",
    "rapid_layout",
)

BOOKFLOW_BAT = """@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

if exist "%~dp0runtime\\poppler\\Library\\bin" set "PATH=%~dp0runtime\\poppler\\Library\\bin;%PATH%"
if exist "%~dp0runtime\\poppler\\bin" set "PATH=%~dp0runtime\\poppler\\bin;%PATH%"
if exist "%~dp0runtime\\tesseract" set "PATH=%~dp0runtime\\tesseract;%PATH%"

set "PY=%~dp0runtime\\python\\python.exe"
if not exist "%PY%" (
    echo [bookflow] 未找到内置 Python 运行时：%PY%
    pause
    exit /b 1
)

"%PY%" -X utf8 "%~dp0bookflow.py" ui --app %*
if errorlevel 1 (
    echo.
    echo [bookflow] 启动或运行异常退出，错误码 %ERRORLEVEL%。
    pause
    exit /b %ERRORLEVEL%
)
"""

BOOKFLOW_VBS = """Option Explicit
Dim shell, fso, root, bat
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
root = fso.GetParentFolderName(WScript.ScriptFullName)
bat = Chr(34) & root & "\\Bookflow.bat" & Chr(34)
shell.CurrentDirectory = root
shell.Run bat, 0, False
"""

BOOKFLOW_CLI_BAT = """@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

if exist "%~dp0runtime\\poppler\\Library\\bin" set "PATH=%~dp0runtime\\poppler\\Library\\bin;%PATH%"
if exist "%~dp0runtime\\poppler\\bin" set "PATH=%~dp0runtime\\poppler\\bin;%PATH%"
if exist "%~dp0runtime\\tesseract" set "PATH=%~dp0runtime\\tesseract;%PATH%"

set "PY=%~dp0runtime\\python\\python.exe"
if not exist "%PY%" (
    echo [bookflow] 未找到内置 Python 运行时：%PY%
    exit /b 1
)

"%PY%" -X utf8 "%~dp0bookflow.py" %*
exit /b %ERRORLEVEL%
"""

CREATE_SHORTCUT_VBS = """Option Explicit
Dim shell, fso, root, desktop, lnk, ico
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
root = fso.GetParentFolderName(WScript.ScriptFullName)
desktop = shell.SpecialFolders("Desktop")
Set lnk = shell.CreateShortcut(desktop & "\\Bookflow.lnk")
lnk.TargetPath = root & "\\Bookflow.vbs"
lnk.WorkingDirectory = root
ico = root & "\\assets\\bookflow.ico"
If fso.FileExists(ico) Then
    lnk.IconLocation = ico & ", 0"
End If
lnk.Description = "Bookflow 本地扫描 PDF → EPUB 3.0 工作台"
lnk.Save
MsgBox "已在桌面创建 Bookflow 快捷方式。", 64, "Bookflow"
"""


def _ignore_filter(_dir: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    for n in names:
        if n in EXCLUDE_DIR_NAMES or n.startswith(".tmp-") or n.endswith(EXCLUDE_EXTS):
            ignored.add(n)
    return ignored


def patch_embed_pth(python_dir: str) -> str:
    """修补嵌入式 Python 的 `python*._pth`：开启 `import site` 并补入包根 `../..`。"""
    pth_files = sorted(f for f in os.listdir(python_dir) if f.endswith("._pth"))
    if not pth_files:
        raise FileNotFoundError("未在 %s 中找到 python*._pth 文件" % python_dir)
    pth_path = os.path.join(python_dir, pth_files[0])
    with open(pth_path, encoding="utf-8") as f:
        lines = [ln.rstrip("\r\n") for ln in f]

    out: list[str] = []
    has_root = False
    has_site = False
    for ln in lines:
        stripped = ln.strip()
        if stripped in ("#import site", "import site"):
            out.append("import site")
            has_site = True
            continue
        if stripped == "../..":
            has_root = True
        out.append(ln)
    if not has_root:
        insert_at = max(0, len(out) - 1) if has_site else len(out)
        out.insert(insert_at, "../..")
    if not has_site:
        out.append("import site")

    with open(pth_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    return pth_path


def stage_app_files(src_root: str, stage_dir: str) -> None:
    """按运行期白名单拷贝应用文件并写入便携启动器。"""
    if os.path.exists(stage_dir):
        shutil.rmtree(stage_dir)
    os.makedirs(stage_dir, exist_ok=True)

    # 根目录运行期 .py 文件
    for name in sorted(os.listdir(src_root)):
        full = os.path.join(src_root, name)
        if os.path.isfile(full) and name.endswith(".py") and not name.startswith(".tmp-"):
            shutil.copy2(full, os.path.join(stage_dir, name))
        elif os.path.isfile(full) and name in ROOT_META_FILES:
            shutil.copy2(full, os.path.join(stage_dir, name))

    # 需要重命名打入包根的文档（如 AGENT_GUIDE.md -> agent.md，避免与开发用 AGENTS.md / docs/AGENT_CONTRACT.md 混淆）
    for src_name, dst_name in ROOT_META_RENAMES:
        src_path = os.path.join(src_root, src_name)
        if not os.path.isfile(src_path):
            raise FileNotFoundError("打包必需文档缺失：%s（目标名 %s）" % (src_path, dst_name))
        shutil.copy2(src_path, os.path.join(stage_dir, dst_name))

    # 运行期子目录（排除 tests/ tools/ __pycache__/）
    for dname in RUNTIME_DIRS:
        src_d = os.path.join(src_root, dname)
        if not os.path.isdir(src_d):
            continue
        shutil.copytree(src_d, os.path.join(stage_dir, dname), ignore=_ignore_filter)

    # 便携标记与空数据目录
    with open(os.path.join(stage_dir, ".portable"), "w", encoding="utf-8", newline="\n") as f:
        f.write("portable\n")
    os.makedirs(os.path.join(stage_dir, "data"), exist_ok=True)

    # Windows 启动器与中文说明
    with open(os.path.join(stage_dir, "Bookflow.bat"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write(BOOKFLOW_BAT)
    with open(os.path.join(stage_dir, "Bookflow.vbs"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write(BOOKFLOW_VBS)
    with open(os.path.join(stage_dir, "Bookflow-CLI.bat"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write(BOOKFLOW_CLI_BAT)
    with open(os.path.join(stage_dir, "创建桌面快捷方式.vbs"), "w", encoding="utf-16") as f:
        f.write(CREATE_SHORTCUT_VBS)


def _download_file(url: str, dst: str) -> str:
    print("  下载 %s -> %s" % (url, dst))
    req = urllib.request.Request(url, headers={"User-Agent": "bookflow-packager/1.0"})
    with urllib.request.urlopen(req, timeout=180) as resp, open(dst, "wb") as out:
        shutil.copyfileobj(resp, out)
    return dst


def setup_embedded_python(
    stage_dir: str,
    python_zip: str,
    backend: str,
    get_pip_path: str | None = None,
    bundle_models: bool = False,
) -> str:
    """解压 Python Embeddable、开启 site/包根路径并安装依赖。"""
    py_dir = os.path.join(stage_dir, "runtime", "python")
    os.makedirs(py_dir, exist_ok=True)
    with zipfile.ZipFile(python_zip) as zf:
        zf.extractall(py_dir)
    patch_embed_pth(py_dir)

    py_exe = os.path.join(py_dir, "python.exe")
    if not get_pip_path:
        get_pip_path = _download_file(DEFAULT_GET_PIP_URL, os.path.join(py_dir, ".tmp-get-pip.py"))
        cleanup_gp = True
    else:
        cleanup_gp = False
    try:
        subprocess.run([py_exe, get_pip_path, "--no-warn-script-location"], check=True)
    finally:
        if cleanup_gp and os.path.exists(get_pip_path):
            os.remove(get_pip_path)

    ort_pkg = "onnxruntime-directml" if backend == "directml" else "onnxruntime"
    pkgs = [*BASE_PIP_PACKAGES, ort_pkg]
    # Python Embeddable 的 python*._pth 会忽略子进程 PYTHONPATH，导致 pip 隔离构建
    # jieba 源码包时找不到 setuptools；先直装构建依赖再关闭隔离安装，最后卸载瘦身。
    subprocess.run(
        [py_exe, "-m", "pip", "install", "--no-cache-dir", "--no-warn-script-location", "setuptools", "wheel"],
        check=True,
    )
    subprocess.run(
        [py_exe, "-m", "pip", "install", "--no-cache-dir", "--no-warn-script-location",
         "--no-build-isolation", *pkgs],
        check=True,
    )
    subprocess.run(
        [py_exe, "-m", "pip", "uninstall", "-y", "setuptools", "wheel"],
        check=True,
    )
    if bundle_models:
        print("  预热 OCR 与版面模型缓存…")
        subprocess.run(
            [
                py_exe, "-c",
                "from rapidocr import RapidOCR; RapidOCR(); "
                "from rapid_layout import RapidLayout; RapidLayout()",
            ],
            check=True,
        )
    return py_exe


def setup_poppler(stage_dir: str, poppler_zip: str) -> str:
    """解压 Poppler Windows 包并将含 pdftoppm.exe 的目录放置到 runtime/poppler/Library/bin。"""
    dst_bin = os.path.join(stage_dir, "runtime", "poppler", "Library", "bin")
    os.makedirs(dst_bin, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".tmp-poppler-") as tmp:
        with zipfile.ZipFile(poppler_zip) as zf:
            zf.extractall(tmp)
        found_bin = ""
        for dp, _dn, fns in os.walk(tmp):
            lower = {f.lower() for f in fns}
            if "pdftoppm.exe" in lower and "pdftotext.exe" in lower:
                found_bin = dp
                break
        if not found_bin:
            raise FileNotFoundError("Poppler 压缩包内未找到 pdftoppm.exe 与 pdftotext.exe")
        shutil.copytree(found_bin, dst_bin, dirs_exist_ok=True)
    return dst_bin


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def verify_portable_dir(stage_dir: str, fixture_src: str) -> dict:
    """在清空外部 PATH 的隔离环境中验收便携包：doctor + bench + WebUI 冒烟。"""
    py_exe = os.path.join(stage_dir, "runtime", "python", "python.exe")
    if not os.path.isfile(py_exe):
        raise FileNotFoundError("找不到内置 Python：%s" % py_exe)

    iso_env = {
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
        "WINDIR": os.environ.get("WINDIR", r"C:\Windows"),
        "TEMP": os.environ.get("TEMP", tempfile.gettempdir()),
        "TMP": os.environ.get("TMP", tempfile.gettempdir()),
        "PATH": os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32"),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    }

    # 1) doctor --json
    cp_doc = subprocess.run(
        [py_exe, "-X", "utf8", os.path.join(stage_dir, "bookflow.py"), "doctor", "--json"],
        cwd=stage_dir, env=iso_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if cp_doc.returncode != 0:
        raise RuntimeError("隔离 doctor 失败 (rc=%d): %s %s" % (cp_doc.returncode, cp_doc.stdout, cp_doc.stderr))
    doc = json.loads(cp_doc.stdout)
    if not doc.get("ok"):
        raise RuntimeError("隔离 doctor 检查未全绿: %s" % doc.get("missing_required"))
    if doc.get("data_mode") != "portable":
        raise RuntimeError("期望 data_mode=portable，实际 %r" % doc.get("data_mode"))
    pop_root = os.path.normcase(os.path.join(stage_dir, "runtime", "poppler"))
    for tool_name in ("pdftoppm", "pdftotext"):
        item = next((x for x in doc.get("items", []) if x.get("name") == tool_name), None)
        if not item or not os.path.normcase(item.get("path") or "").startswith(pop_root):
            raise RuntimeError("%s 未命中内置 poppler：%r" % (tool_name, item))

    # 2) bench.py --work <fixture_copy> --json
    with tempfile.TemporaryDirectory(prefix=".tmp-portable-bench-") as bench_tmp:
        work_copy = os.path.join(bench_tmp, "sample_book")
        shutil.copytree(fixture_src, work_copy)
        cp_b = subprocess.run(
            [py_exe, "-X", "utf8", os.path.join(stage_dir, "bench.py"), "--work", work_copy, "--json"],
            cwd=stage_dir, env=iso_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        if cp_b.returncode != 0:
            raise RuntimeError("隔离 bench 失败 (rc=%d): %s %s" % (cp_b.returncode, cp_b.stdout, cp_b.stderr))
        bench_doc = json.loads(cp_b.stdout)
        ep_errs = int((bench_doc.get("epub") or {}).get("validate_errors", -1))
        if ep_errs != 0:
            raise RuntimeError("隔离 bench EPUB 校验失败: %r" % bench_doc.get("epub"))

    # 3) WebUI 冒烟（/api/version, /api/doctor, /api/state）
    port = _free_port()
    srv = subprocess.Popen(
        [py_exe, "-X", "utf8", os.path.join(stage_dir, "bookflow.py"), "ui", "--port", str(port), "--no-open"],
        cwd=stage_dir, env=iso_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        base = "http://127.0.0.1:%d" % port
        ver = None
        for _ in range(40):
            try:
                with urllib.request.urlopen(base + "/api/version", timeout=3) as r:
                    ver = json.loads(r.read().decode("utf-8"))
                    break
            except Exception:
                time.sleep(0.25)
        if not ver or ver.get("data_mode") != "portable":
            raise RuntimeError("WebUI /api/version 冒烟失败: %r" % (ver,))
        with urllib.request.urlopen(base + "/api/doctor", timeout=60) as r:
            d_api = json.loads(r.read().decode("utf-8"))
            if not d_api.get("ok"):
                raise RuntimeError("WebUI /api/doctor 未全绿: %r" % (d_api,))
        with urllib.request.urlopen(base + "/api/state", timeout=30) as r:
            s_api = json.loads(r.read().decode("utf-8"))
            if "presets" not in s_api:
                raise RuntimeError("WebUI /api/state 缺少 presets: %r" % (s_api,))
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
            srv.wait(timeout=5)

    return {"doctor_ok": True, "data_mode": doc["data_mode"], "bench_validate_errors": ep_errs, "webui_ok": True}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def pack_zip_and_sha256(stage_dir: str, out_dir: str, archive_name: str) -> tuple[str, str]:
    """将 stage_dir 打包为 zip 并生成/更新 SHA256SUMS.txt。"""
    os.makedirs(out_dir, exist_ok=True)
    zip_name = archive_name if archive_name.endswith(".zip") else (archive_name + ".zip")
    zip_path = os.path.join(out_dir, zip_name)
    root_folder = os.path.splitext(zip_name)[0]

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for dp, dns, fns in os.walk(stage_dir):
            dns[:] = sorted(dns)
            for fn in sorted(fns):
                full = os.path.join(dp, fn)
                rel = os.path.relpath(full, stage_dir).replace("\\", "/")
                zf.write(full, f"{root_folder}/{rel}")
        # 确保空的 data/ 目录也写入 zip
        data_arc = f"{root_folder}/data/"
        if data_arc not in zf.namelist():
            zf.writestr(data_arc, b"")

    digest = sha256_file(zip_path)
    sums_path = os.path.join(out_dir, "SHA256SUMS.txt")
    lines = []
    if os.path.exists(sums_path):
        with open(sums_path, encoding="utf-8") as f:
            lines = [ln.rstrip("\r\n") for ln in f if ln.strip() and not ln.strip().endswith("  " + zip_name)]
    lines.append("%s  %s" % (digest, zip_name))
    with open(sums_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(sorted(lines)) + "\n")
    return zip_path, sums_path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="构建 Bookflow Windows 绿色便携整合包")
    ap.add_argument("--version", default=paths.APP_VERSION, help="版本号（默认 %s）" % paths.APP_VERSION)
    ap.add_argument("--backend", choices=("cpu", "directml"), default="directml",
                    help="ONNX 推理后端（默认 directml，无 GPU 时自动回退 CPU）")
    ap.add_argument("--out", default=os.path.join(ROOT, "dist", "release"), help="输出目录")
    ap.add_argument("--python-zip", default="", help="本地 Python Embeddable zip 路径（空则自动下载）")
    ap.add_argument("--poppler-zip", default="", help="本地 Poppler Windows zip 路径（空则自动下载）")
    ap.add_argument("--get-pip", default="", help="本地 get-pip.py 路径（空则自动下载）")
    ap.add_argument("--skip-runtime", action="store_true", help="跳过下载/安装 Python 与 Poppler（构建骨架包）")
    ap.add_argument("--bundle-models", action="store_true", help="构建时预热 OCR/版面模型缓存")
    ap.add_argument("--verify", action="store_true", help="构建后在清空 PATH 的隔离环境中冒烟验收")
    ap.add_argument("--no-zip", action="store_true", help="只生成 stage 目录不打 zip")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    stdio.utf8_stdio()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(line_buffering=True)
            except Exception:
                pass
    args = parse_args(argv)
    out_dir = os.path.abspath(args.out)
    archive_name = "bookflow-v%s-win64-%s" % (args.version.lstrip("v"), args.backend)
    stage_dir = os.path.join(out_dir, archive_name)

    print("[1/4] 收集运行期文件 -> %s" % stage_dir)
    stage_app_files(ROOT, stage_dir)

    if not args.skip_runtime:
        with tempfile.TemporaryDirectory(prefix=".tmp-dl-") as dl_tmp:
            py_zip = args.python_zip or _download_file(DEFAULT_PYTHON_EMBED_URL, os.path.join(dl_tmp, "python-embed.zip"))
            pop_zip = args.poppler_zip or _download_file(DEFAULT_POPPLER_URL, os.path.join(dl_tmp, "poppler.zip"))
            print("[2/4] 安装嵌入式 Python + %s 依赖…" % args.backend)
            setup_embedded_python(
                stage_dir, py_zip, args.backend,
                get_pip_path=(args.get_pip or None),
                bundle_models=args.bundle_models,
            )
            print("[3/4] 置入内置 Poppler 运行时…")
            setup_poppler(stage_dir, pop_zip)
    else:
        print("[2/4] --skip-runtime：跳过运行时下载与依赖安装")

    if args.verify:
        print("[verify] 执行隔离 PATH 冒烟验收…")
        fixture = os.path.join(ROOT, "tests", "fixtures", "sample_book")
        res = verify_portable_dir(stage_dir, fixture)
        print("  验收通过：%s" % json.dumps(res, ensure_ascii=False))

    if not args.no_zip:
        print("[4/4] 打包 ZIP 与 SHA256SUMS.txt…")
        zip_path, sums_path = pack_zip_and_sha256(stage_dir, out_dir, archive_name)
        print("  产物：%s" % zip_path)
        print("  校验：%s" % sums_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
