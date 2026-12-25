"""bookflow_lib.env — 依赖自检、子进程执行、进程树清理、页数探测与命令记录。"""
import json
import os
import re
import shutil
import subprocess
import sys
import time

import paths

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
PY = sys.executable


def inject_bundled_runtime_path(base_dir=None):
    """将随包内置的 Poppler / Tesseract 运行时目录前置注入 PATH（幂等）。"""
    root = os.path.abspath(base_dir or paths.code_root())
    candidates = (
        os.path.join(root, "runtime", "poppler", "Library", "bin"),
        os.path.join(root, "runtime", "poppler", "bin"),
        os.path.join(root, "runtime", "tesseract"),
    )
    existing = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    seen = {os.path.normcase(os.path.normpath(p)) for p in existing}
    added = []
    for c in candidates:
        if os.path.isdir(c):
            key = os.path.normcase(os.path.normpath(c))
            if key not in seen:
                added.append(c)
                seen.add(key)
    if added:
        os.environ["PATH"] = os.pathsep.join(added + existing)
    return added


def detect_onnx_backend():
    """轻量探测 ONNX Runtime 推理后端，不加载任何模型。"""
    try:
        import onnxruntime as ort
        providers = list(ort.get_available_providers() or [])
    except Exception:        # noqa: BLE001
        return {"available": False, "providers": [], "gpu": False, "backend": "none"}
    if "DmlExecutionProvider" in providers:
        backend, gpu = "directml", True
    elif "CUDAExecutionProvider" in providers:
        backend, gpu = "cuda", True
    elif "CPUExecutionProvider" in providers:
        backend, gpu = "cpu", False
    else:
        backend, gpu = ("cpu" if providers else "none"), False
    return {"available": True, "providers": providers, "gpu": gpu, "backend": backend}


paths.load_local_env()
inject_bundled_runtime_path()

BASE_PKGS = ("PIL", "numpy")          # cover / make_review / run_layout / repair 都用得上
STAGE_PKGS = {
    "render": (),
    "textlayer": (),                   # 只要 poppler 的 pdftotext，textlayer.py 自己会检查
    "verify": (),                      # 复用 disagree.py（需 jieba，单独用 check_dict 查）
    "ocr": ("rapidocr",),
    "repair": ("rapidocr",),
    "layout": ("rapid_layout",),
    "md": (),                          # layout/qa/fix 纯标准库 + difflib；
                                       # pypdf 是**可选增强**（有书签就用），单独 check_md_extra 查
    "audit": (),                       # 需要词典，单独检查
    "disagree": (),                    # 同上
    "decisions": (),
    "apply": (),                       # apply_decisions 纯标准库；--then 时按需查 rapid_layout
    "ocr2": (),                        # run_ocr2 自己检查 tesseract / tessdata
    "table": (),                       # make_table.py：纯标准库 + difflib
    "epub": (),                        # epub3.py 纯标准库
    "prune": (),
    "all": ("rapidocr", "rapid_layout"),
}

# Ctrl+C 收尸时的时间上限。两个都不是"性能参数"，是**安全阀**：
# taskkill 在 RPC/WMI 受限的机器上会挂住，没上限等于把自己锁死在中断路径上。
TASKKILL_TIMEOUT = 10.0   # 等 taskkill 自己退出
KILL_WAIT = 3.0           # taskkill 报成功后，等目标进程真正消失


def _importable(mod):
    try:
        __import__(mod)
        return True
    except ImportError:
        return False


def detect_mineru():
    """独立环境的 MinerU CLI 与单卡最大显存，不加载模型。"""
    local_env = paths.read_local_env()
    env_kit = (os.getenv("BOOKFLOW_MINERU_KIT") or local_env.get("BOOKFLOW_MINERU_KIT") or "").strip()
    sibling = os.path.join(os.path.dirname(HERE), "mineru", ".venv", "Scripts", "mineru-kit.exe")
    kit = next((p for p in (env_kit, sibling)
                if p and os.path.isfile(p)), None) or shutil.which("mineru-kit")
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, check=True, timeout=5)
        vals = list(map(int, r.stdout.split()))
        vram = max(vals) if vals else None
    except (OSError, subprocess.SubprocessError, ValueError):
        vram = None
    gpu_ok = vram is not None and vram >= 6000
    reason = ""
    if not kit:
        reason = (
            "未安装可选引擎 MinerU（不影响默认 RapidOCR 正常出书）。"
            "如需启用：在独立 Python 3.12 环境安装 mineru-kit 后，"
            "将根目录 bookflow.env.example 复制为 bookflow.env 并填入 "
            "BOOKFLOW_MINERU_KIT=你的路径\\mineru-kit.exe"
            "（或设置系统环境变量 BOOKFLOW_MINERU_KIT），在界面点「刷新」即可生效。"
        )
    elif not gpu_ok:
        reason = ("MinerU standard 需要至少 6000 MiB 显存（未检测到 NVIDIA GPU / nvidia-smi）"
                  if vram is None else
                  "MinerU standard 需要至少 6000 MiB 显存（检测到 %d MiB）" % vram)
    return {"available": bool(kit), "kit": kit, "vram_mib": vram, "gpu_ok": gpu_ok, "reason": reason}


MINERU_VLM_TIERS = frozenset({"standard", "advanced"})


def check_env(stage, no_layout=False, ocr_engine="rapidocr", mineru_tier="standard"):
    """按阶段检查依赖；缺什么就说清楚缺什么、换哪个解释器。"""
    pkgs = list(BASE_PKGS) + list(STAGE_PKGS.get(stage, ()))
    if stage in ("ocr", "all") and ocr_engine == "mineru":
        info = detect_mineru()
        tier = (mineru_tier or "standard").strip()
        if not info["available"]:
            sys.exit(info["reason"])
        if tier in MINERU_VLM_TIERS and not info["gpu_ok"]:
            sys.exit(info["reason"])
        pkgs = BASE_PKGS
    elif stage == "all" and no_layout:
        pkgs = [p for p in pkgs if p != "rapid_layout"]
    missing = [m for m in pkgs if not _importable(m)]
    if missing:
        sys.exit("缺少依赖 %s（当前解释器：%s）。\n"
                 "请先安装依赖（pip install -r requirements.txt），或用装好依赖的\n"
                 "Python 解释器运行，例如：\n"
                 "  <装好依赖的 python> bookflow.py %s ..."
                 % (", ".join(missing), PY, stage))


def check_dict():
    """audit / disagree 需要 jieba 词典。"""
    if os.path.exists(os.path.join(HERE, "dict.txt")):
        return
    try:
        import jieba  # noqa: F401
    except ImportError:
        sys.exit("审计/交叉验证阶段需要中文词表：pip install jieba，\n"
                 "或把 jieba 的 dict.txt 放到项目根目录 %s" % HERE)


def check_pdftoppm():
    if shutil.which("pdftoppm") is None:
        sys.exit("render 阶段需要 poppler 的 pdftoppm，请把它加进 PATH。")


def check_pdftotext():
    """文字层走 poppler 的 pdftotext（与 pdftoppm 同一个包，通常一起装好）。"""
    if shutil.which("pdftotext") is None:
        sys.exit("文字层（--text-layer）需要 poppler 的 pdftotext，请把它加进 PATH。\n"
                 "  只要 OCR 的话用 --text-layer off 即可跳过对它的依赖。")


def _script_name(cmd):
    """从命令行里挑出被跑的脚本名（报错时比整条命令好读）。"""
    for part in cmd:
        b = os.path.basename(str(part))
        if b.endswith(".py"):
            return b
    return "子进程"


def _reap(proc):
    """兜底：直接 kill 一次，绝不抛。"""
    try:
        if proc.poll() is None:
            proc.kill()
    except (OSError, ValueError):
        pass


def _kill_tree_nt(proc):
    """Windows：taskkill /T /F 杀整棵树，但**不许把自己挂死**。"""
    try:
        r = subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=False, timeout=TASKKILL_TIMEOUT)
        rc = r.returncode
    except subprocess.TimeoutExpired:
        rc = -1
    except (OSError, ValueError):
        rc = -1
    if rc != 0:
        _reap(proc)
        return
    try:
        proc.wait(timeout=KILL_WAIT)
    except subprocess.TimeoutExpired:
        _reap(proc)


def kill_tree(proc):
    """杀掉子进程**及其派生的所有进程**。"""
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        _kill_tree_nt(proc)
    else:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _reap(proc)
        except (OSError, ValueError):
            _reap(proc)
    _reap(proc)


def sh(cmd, **kw):
    """跑子进程：失败给人话；被中断时**连同子进程一起收尸**。"""
    print("  $ " + " ".join(str(c) for c in cmd), flush=True)
    if sys.stdout is sys.stderr and "stdout" not in kw:
        kw["stdout"] = sys.stderr
    try:
        proc = subprocess.Popen(cmd, **kw)
    except OSError as e:
        sys.exit("%s 启动失败：%s\n  命令：%s"
                 % (_script_name(cmd), e, " ".join(str(c) for c in cmd)))
    try:
        rc = proc.wait()
    except KeyboardInterrupt:
        print("\n  收到中断，正在结束子进程…", flush=True)
        kill_tree(proc)
        sys.exit(130)
    if rc != 0:
        sys.exit("%s 失败（退出码 %d）。\n"
                 "  命令：%s\n"
                 "  上方是该脚本自己的输出；若看不懂，先单独跑这条命令看完整报错。"
                 % (_script_name(cmd), rc, " ".join(str(c) for c in cmd)))


def sh_capture(cmd, **kw):
    """跑子进程并收回 stdout。返回 (退出码, 完整 stdout)。"""
    print("  $ " + " ".join(str(c) for c in cmd), flush=True)
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace", **kw)
    except OSError as e:
        sys.exit("%s 启动失败：%s\n  命令：%s"
                 % (_script_name(cmd), e, " ".join(str(c) for c in cmd)))
    try:
        out, _ = proc.communicate()
    except KeyboardInterrupt:
        print("\n  收到中断，正在结束子进程…", flush=True)
        kill_tree(proc)
        sys.exit(130)
    out = out or ""
    for line in out.splitlines():
        print("  " + line, flush=True)
    return proc.returncode, out


def pdf_page_count(path):
    """PDF 的真实页数；读不到返回 None（**绝不 sys.exit**，pypdf 只是可选依赖）。"""
    if not path or not os.path.isfile(path):
        return None
    exe = shutil.which("pdfinfo")
    if exe:
        try:
            r = subprocess.run([exe, path], capture_output=True, timeout=120,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            r = None
        if r is not None:
            m = re.search(rb"^Pages:\s+(\d+)", r.stdout or b"", re.M)
            if m:
                return int(m.group(1))
    try:
        from pypdf import PdfReader
        n = len(PdfReader(path).pages)
        return n or None
    except Exception:
        return None


def _record_command(work, stage):
    """把本次真实命令行追加进 <work>/commands.jsonl（写不进去只告警）。"""
    try:
        p = os.path.join(paths.work_dir(work), "commands.jsonl")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": "cli",
               "stage": stage, "argv": [str(x) for x in sys.argv],
               "cwd": os.getcwd()}
        with open(p, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:        # noqa: BLE001
        sys.stderr.write("  ！命令记录失败（不影响本次运行）：%s\n" % e)
