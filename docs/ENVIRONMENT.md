# ENVIRONMENT — 依赖、解释器与自检

> 这份文件是**环境依赖的唯一事实源**。README、AGENTS.md、AGENT_CONTRACT.md、MEMORY.md 里谈到依赖时
> 只写一句指向这里，不各写一套——已经有过两处说法互相矛盾（一处说"别用 PATH 上的
> anaconda"，另一处示例却直接把 `$py` 设成 `python`）。
>
> 一条命令验证本文是否仍然成立：
> ~~~powershell
> & $py -X utf8 bookflow.py doctor
> ~~~

---

## 0. 最容易踩的一步：先确认你在用哪个解释器

**这台机器上装了不止一个 Python，而 PATH 上的那个跑不了本项目。**

| 路径 | 是什么 | 能跑本项目吗 |
|---|---|---|
| `E:\ocr-venv\Scripts\python.exe` | 项目专用虚拟环境（base 是 anaconda），OCR 依赖齐全 | ✅ **用这个** |
| `E:\anaconda3\python.exe` | anaconda base，PATH 上默认命中的就是它 | ❌ 缺 rapidocr / rapid_layout / jieba |

判断当前会话用的是哪个，看 `doctor` 的第一行（它会直接打印解释器路径）：

~~~powershell
& $py -X utf8 bookflow.py doctor
# Python 3.13.9 ｜ E:\ocr-venv\Scripts\python.exe
~~~

**为什么单独写这一节**：曾经只查了 PATH 上的 anaconda，就得出"本机没装 jieba"的结论，
于是 `pip install jieba` 装进了 anaconda base——而项目真正用的 `E:\ocr-venv` 里
jieba 早在两周前就装好了。依赖缺失的断言必须先在**正确的解释器**上做，
否则会一边误判环境、一边污染一个不该被改的环境。

> 换机器/换 venv 时，`E:\ocr-venv` 这个名字不成立，只有"哪个解释器装齐了依赖"成立。
> 用 `doctor` 的退出码判断，不要照抄路径。

---

## 1. Python 依赖

安装（Windows，路径按你机器改）：

~~~powershell
& 'E:\anaconda3\python.exe' -m venv E:\ocr-venv
& 'E:\ocr-venv\Scripts\python.exe' -m pip install -r requirements.txt
~~~

### 必需（缺了对应阶段一定跑不了）

| 包 | 用途 | 缺了会挡住的阶段 |
|---|---|---|
| `rapidocr` | 主 OCR 引擎（PP-OCRv6） | `ocr` / `repair` |
| `Pillow`（导入名 `PIL`） | 裁图 / 封面 / 对照图 | `render` / `layout` / `audit` / `epub` |
| `numpy` | 版面分析与对照图 | `layout` / `audit` |
| `rapid_layout` | 版面区域标签（PP-DocLayoutV3） | `layout` |
| `jieba` | 中文词表 | `audit` / `disagree` |
| `onnxruntime` + `onnxruntime-directml` | OCR 推理后端（directml = Windows GPU 加速） | `ocr` / `repair` / `layout` |

`jieba` 还有一个免安装的后备：把 `dict.txt` 放在**仓库根目录**，
`doctor` 与 `audit.load_dict()` 都会优先用它。这是给"装不了包的环境"留的口子。

### 可选（缺了只降级，不算跑不了）

| 包 | 用途 | 缺了会怎样 |
|---|---|---|
| `pypdf` | 读 PDF 书签与元信息 | 退回解析目录页识别目录；**不影响出书** |

这两档必须分开：`doctor` 的 `optional` 字段就是这条界线。
把可选件算进"跑不了"，自检会在一切正常的机器上说"epub 跑不了"——
自检说一次假话，人就再也不看它了。

---

## 2. 外部依赖（非 pip，必须在 PATH 上）

| 程序 | 用途 | 缺了会怎样 | 装法 |
|---|---|---|---|
| `pdftoppm` | PDF → 300dpi 页图 | `render` 跑不了 | 装 poppler，把 `Library\bin` 加进 PATH |
| `pdftotext` | 抽 PDF 自带文字层 | `textlayer` 跑不了 | 同上 |
| `pdfinfo` | 读页数 / 元信息 | 降级（可选） | 同上 |
| `winocr` | Windows 原生 WinRT 第二 OCR（默认 `ocr2` 引擎，零额外安装包） | 退回 `tesseract`；均无则 `disagree` 不可用 | Windows 10/11 系统自带简体中文语言包（`zh-Hans-CN`） |
| `tesseract` | 跨平台第二 OCR（与 rapidocr 完全不同实现） | `winocr` 可用时不挡；否则 `disagree` 用不了 | 装 tesseract + `chi_sim` 语言包 |

本机 poppler 的实际位置（供参考，别照抄）：

~~~powershell
Get-Command pdftoppm      # E:\misaka\poppler\poppler-26.09.0\Library\bin\pdftoppm.exe
~~~

`tesseract` 的语言包单独放在 `E:\ocr-venv\tessdata`（`run_ocr2.py` 里按这个约定找），
程序本体与语言包不在一处，装的时候容易只装一个。

---

## 3. 一张表：缺了什么，哪个阶段跑不了

`doctor` 的 `blocked_stages` 就是这张表的机器可读版：

~~~powershell
& $py -X utf8 bookflow.py doctor --json
~~~

注意**只有必经阶段**（`render` / `ocr` / `md` / `audit` / `epub`）的依赖缺失才值得停手。
`layout` / `textlayer` / `verify` 是可选增强，缺依赖最多是少一道保险，书照样出——
这条语义与 `status` 的 `ESSENTIAL` 同源，见 [AGENT_CONTRACT.md](AGENT_CONTRACT.md) §2.1。

退出码：`0` 必需依赖齐全 ｜ `3` 缺必需项 ｜ `1` 参数错。

---

## 4. 本机实测快照

以下是 `2026-12-03` 在开发机上**实际跑出来**的版本号，仅供对照；换机器请以
`doctor` 与 `pip list` 的输出为准，不要把这个表当要求。

| 项 | 版本 |
|---|---|
| Python | 3.13.9 |
| rapidocr | 3.10.0 |
| rapid-layout | 1.2.1 |
| jieba | 0.42.1 |
| Pillow / numpy | 13.0.0 / 2.5.4 |
| pypdf | 7.1.0 |
| onnxruntime / directml | 1.31.1 / 1.24.4 |
| GPU provider | `DmlExecutionProvider`（RTX 3060 Laptop 6GB，无需 CUDA） |
| poppler | 26.09.0 |
| tesseract | 5.4（本体在 `C:\Program Files\Tesseract-OCR`，`chi_sim` 在 `E:\ocr-venv\tessdata`） |

---

## 5. 常见误判

- **"某包没装"只在一个解释器上成立。** 先看 `doctor` 第一行的路径（见 §0）。
- **`doctor` 说缺 `tesseract` ≠ 项目坏了。** Windows 上 `winocr` 就绪时即可直接跑 `ocr2` / `disagree`；且 `disagree` 本来就不在出书主干里。
- **`ModuleNotFoundError` 的栈里出现 anaconda 路径，不代表跑错了环境。**
  venv 复用 base 解释器的标准库，`sys.prefix` 是 venv、`sys.base_prefix` 是 anaconda 是正常的。
- **改了依赖要同步这里和 `requirements.txt`**，两处不一致时以 `doctor` 为准并修文档。
---

## 6. 可选的第三引擎：MinerU（独立环境，不进 bookflow 依赖）

MinerU 4.x 要求 Python `>=3.11,<3.15`，且自带 `onnxruntime-directml` + `llama.cpp`，
与 `E:\ocr-venv` 的 rapidocr / rapid_layout 会互相顶。所以它**装在仓库之外的独立 venv**，
bookflow 的 `doctor` / `requirements.txt` 都不包含它——缺失不影响任何阶段。

| 项目 | 路径 |
|---|---|
| 环境 | `E:\workspace\mineru\.venv`（Python 3.12.13） |
| CLI | `E:\workspace\mineru\.venv\Scripts\mineru-kit.exe` |
| 模型 | `E:\workspace\mineru\models`（1.95 GB，standard 档） |

**MinerU 现在是一等引擎，不需要仓库外的转换器。** 直接让 bookflow 调用它：

~~~powershell
& $py bookflow.py ocr --work ./run1 --pdf "D:/books/某书.pdf" --ocr-engine mineru
~~~

`bookflow_lib/stages.py` 会调 `mineru-kit parse --tier standard`，产物由 `run_mineru.py`
直接写成 bookflow 的页级 JSON 落到 `work\ocr_mineru\`（带 `region` / `para_start` /
`block_idx`，并标 `has_confidence=false` 表示 MinerU 不提供逐行置信度）。

选源优先级见 [MEMORY.md](MEMORY.md)「选源按用途隔离」与 `bookflow_lib/sources.ocr_dir()`；
`--ocr-engine` 的路由顺序是 **显式 `--ocr-engine` > 环境变量 `BOOKFLOW_OCR_ENGINE` >
`manifest.params.ocr_engine` > `auto` 探测**。

`mineru\tools\mineru_to_pagedoc.py` 是**旧的仓库外转换器**，只为复现历史产物保留；
新流程不要用它（两套转换器的字段口径不同，混用会让 `recount` 与 `stored` 对不上）。

**完整安装步骤、镜像选择、三个真实踩过的坑见**
[`E:\workspace\mineru\README.md`](../../../mineru/README.md)。

三点最容易被误判的：

- **装包必须用清华源**。实测同一台机器：阿里云 0.16 MB/s（装到一半卡死），清华 11.9 MB/s。
- **`-v true` 会让 MinerU 报 `失败=1`、退出码 1，但产物是好的**（`true` 被当成输入文件）。看产物，不看退出码。
- **6 GB 显存同时只能跑一本**。实测单本稳定占 3.1~3.3 GB；并行第二本会爆显存。

---

## 7. 开发与测试可选工具（不进 `requirements.txt`）

主运行链保持纯标准库（除 §1 必需 OCR/图像依赖），以下工具仅供开发期静态检查、属性测试与浏览器 E2E 自测使用，**缺省不影响 `bookflow` 运行与出书**：

| 工具 / 环境 | 用途 | 缺失时降级行为 |
|---|---|---|
| `mypy`（配合仓库根目录 `mypy.ini`） | 静态类型检查核心契约与边界模块（`tests/run.py --gate` 首关） | 若环境未安装 `mypy`，`--gate` 跳过该检查项；Windows 上建议用 `python -m mypy --config-file mypy.ini ...` 调用，避免部分 `mypy.exe` 启动器的 DLL 重定位问题 |
| `hypothesis` | 属性测试与有状态协同机测试（`tests/test_property_invariants.py`） | 仅影响对应属性测试文件；无依赖时相关测试跳过 |
| `coverage` | `tools/diff_cov.py` 启用 `--branch` 统计增量与 `--core` 核心模块分支覆盖率 | 无 `coverage` 时自动退回零依赖 `trace` 行覆盖率（分支项显示 N/A） |
| `playwright` + 本机 Edge/Chromium | WebUI 5 路由无头浏览器 E2E 冒烟测试（`tests/test_webui_e2e.py`，标记 `@slow("e2e")`） | 未安装 `playwright` 或浏览器不可启动时自动跳过（注意：在受限沙箱管道中无头启动 Edge 可能失败，完整 E2E 需允许子进程通信的权限运行） |
| Node.js（`node --check`） | 递归语法检查 `webui/static/js/**/*.js`（`tests/run.py --gate` 必跑项之一） | `test_webui_js` / `--gate` 在缺少 `node` 时会跳过对应语法校验 |
