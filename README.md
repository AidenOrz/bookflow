# Bookflow

**把扫描版 PDF 变成对手机和阅读器友好的 EPUB 3.0 电子书。**

Bookflow 是一套完全运行在本地的扫描书数字化工作流。它面向中文扫描版 PDF，打通了从文字识别、版面结构重建、插图表格保留、人机协同精校到 EPUB 3.0 封装的完整链路——不上传任何文件到云，产出可自由重排、目录清晰、支持弹窗脚注的精排电子书。并且提供完善的接口方便agent使用。

> **本地离线运行** · **目录驱动分章** · **EPUB 3.0 弹窗脚注** · **插图与表格保留** · **双 OCR 交叉比对** · **WebUI + AI Agent 协同校对**

> **AI Agent 使用说明**：绿色便携包请先阅读包根目录 `agent.md`；源码仓库请阅读根目录 [AGENT_GUIDE.md](AGENT_GUIDE.md)（打包便携包时自动重命名为 `agent.md`，不混入开发文档）。

---

## 适合什么场景

在手机、电纸书或平板上直接看扫描版 PDF，往往意味着反复双指缩放、无法调字号、目录跳转失效；而普通格式转换工具面对无文字层的扫描件，可能会出现莫名其妙的换行、空格，把页眉页码混进正文、丢掉插图表格、把脚注错配。

Bookflow 专门针对这类**高难度扫描书**设计：

- **学术与社科专著**：需要精准还原多级章节目录、保留大量译注/脚注，并且支持在阅读器里点击浮层查看。
- **图文并茂的扫描本**：自动识别图形区域与表格结构，完成插图入书与表格聚块，而不是静默丢弃。
- **专业级别的精校需求**：拒绝「黑盒自动乱改错字」，通过双引擎分歧召回、对照切图与分级裁决机制，让你（或 AI Agent）只花精力处理真正存疑的词句。

## 核心特性

- **目录驱动分章**：先解析印刷目录页拿到权威条目与层级，再在正文中顺序单调匹配——不靠字号猜，`第X章 / 第X节 / 一、` 三级稳定还原。
- **页眉页脚自适应**：从数据统计学习书眉与页码位置，避免硬阈值误删正文首行。
- **EPUB 3 弹窗脚注**：正文渲染为 `<a epub:type="noteref">`，注文为 `<aside epub:type="footnote">`，兼容 Apple Books / Thorium / Kobo 浮层弹出；锚不上正文的注降级为章末注，**一条不丢**。
- **保守纠错 + 人机协同校对台**：`fix.py` 仅自动修「错误写法根本不是词」的对子；两可候选进 `review/decisions.json`，在本地 Web 工作台或通过 AI Agent 按 L0–L3 分级裁决、回填并一键重编 EPUB。
- **多引擎可扩展**：默认内置 **RapidOCR + PP-DocLayoutV3**（CPU/GPU 均可用）；支持 Windows 原生 WinRT `winocr` / Tesseract 第二引擎交叉比对；可选接入独立环境 **MinerU** 引擎（≥6 GiB NVIDIA 显存）。**强烈建议安装MinerU，大幅增加准确率**

## 特色能力：人机协同精校

OCR 很难对 100% 的古旧扫描页做到零误差。Bookflow 没有强行把所有存疑文字「猜一个覆盖掉」，而是提供了一套可审计、可回滚的裁决闭环：

- **本地工作台直接校对**：在 `bookflow.py ui` 中结合原图切块逐条确认。
- **Markdown 表格批量处理**：通过 `make_table.py` 将待裁决项按词对分组导出为精简两列表格，填完后一键回填。
- **接入多模态 AI Agent 协同**：支持用结构化 JSON 查询全局状态，把待裁决项切成「一屏 N 条」对照图交给多模态模型判读，再通过带并发锁（`lease.py`）的无头命令安全回写：

```bash
# 获取全部书目的机器可读状态
python bookflow.py status --all-runs --json

# 生成「一屏 20 条」待裁决对照图与索引
python bookflow.py review --work ./runs/mybook --pending --n 20 --json

# 解析模型回复并带锁提交裁决
python bookflow.py review --parse \
  --sheet ./runs/mybook/report/review-0001.json \
  --input reply.txt \
  --out parsed.json

python bookflow.py judge \
  --work ./runs/mybook \
  --input parsed.json \
  --actor "agent:claude" \
  --json
```

关于 AI Agent 接入规范与 L0–L3 分级裁决策略，请参阅 [AGENT_GUIDE.md](AGENT_GUIDE.md)（便携包内为 `agent.md`）与 [PROMPTS.md](PROMPTS.md)。

---
## 处理流程一览

Bookflow 将「扫描件转精排书」拆分为相互解耦的阶段，每个阶段的产物分层保存在独立的 `runs/` 目录中，支持断点续跑与按需重跑：

| 阶段 | 核心工作 | 关键机制 |
| --- | --- | --- |
| 1. 图像与文字层提取 | 渲染页图、提取 PDF 书签与文字层、执行 OCR | 支持主 OCR（RapidOCR / MinerU）与第二引擎（WinRT OCR / Tesseract）交叉比对及补识别 |
| 2. 版面与结构重建 | 清理页眉页脚、合段、分章、锚定脚注与图表 | 页眉阈值从全书统计自适应学习；以印刷目录页或书签驱动分章；脚注严格唯一配对，未锚定项降级章末注 |
| 3. 质检与人机校对 | 召回形近字与双引擎分歧，完成人工或 AI 裁决 | 仅自动修正明显非词的形近错误；存疑项进入分级裁决表，支持本地 WebUI、Markdown 表格或多模态模型批量审阅 |
| 4. 成书与校验 | 裁切封面、生成 EPUB 3.0 并执行结构体检 | 输出标准 `noteref` / `aside` 弹窗脚注、嵌入样式表与插图表格，自动校验 EPUB 规范与成书比例 |

## 方式一：Windows 绿色便携包（推荐普通读者，免安装）

便携包已内置 **Python 3.13 运行时**、**Poppler（`pdftoppm` / `pdftotext` / `pdfinfo`）** 与 **RapidOCR / 版面分析依赖**，默认启用 **DirectML**（支持 Windows 独显/核显加速，无可用 GPU 时自动回退 CPU），无需手动装 Python 或配置系统环境变量。

### 1. 下载与校验
1. 从 GitHub Releases 或 Actions 产物下载 `bookflow-v1.0.2-win64-directml.zip`（以及 `SHA256SUMS.txt`；也可在 Actions 手动构建纯 `cpu` 版）。
2. 可选完整性校验（PowerShell）：
   ```powershell
   Get-FileHash .\bookflow-v1.0.2-win64-directml.zip -Algorithm SHA256
   ```
   核对输出哈希与 `SHA256SUMS.txt` 中对应行一致。
3. **解压到普通可写目录**（例如 `D:\Bookflow\`，尽量避免放进 `C:\Program Files\`；中文与空格路径均兼容）。

### 2. 启动与桌面快捷方式
- **双击 `Bookflow.vbs`**（推荐）：无黑框后台启动，并自动以 Edge / Chrome 独立应用窗口打开工作台（任务栏显示 Bookflow 书本图标）。
- **双击 `Bookflow.bat`**：带控制台日志窗口启动，便于观察运行进度或排查报错。
- **双击 `创建桌面快捷方式.vbs`**：一键在桌面生成带 Bookflow 图标的快捷方式。
- **命令行高级模式**：在便携包根目录打开终端，运行 `Bookflow-CLI.bat doctor` 或 `Bookflow-CLI.bat --help`。

> 若 Windows SmartScreen 弹出「未知发布者」提示，确认压缩包来自可信 Release 且 SHA-256 校验一致后，点「更多信息 → 仍要运行」。

### 3. 首次使用与数据保存位置
1. 打开工作台后，先看顶栏右侧 **环境自检胶囊**：
   - 绿色「环境就绪」表示必需依赖全部正常（可选依赖如 `MinerU` 未安装会提示缺省，**完全不影响默认 RapidOCR 正常出书**）。
2. **数据保存位置**：
   - 便携包默认把输入 PDF、工作区、校对表与成品 EPUB 保存在程序根目录的 `data\` 文件夹（`data\input\`、`data\runs\`、`data\dist\`）。移动整个 Bookflow 文件夹即可带走全部数据。
   - 若将程序放到只读目录，会自动改存到 `%LOCALAPPDATA%\Bookflow\`。
   - 点击顶栏路径标签或运行 `Bookflow-CLI.bat doctor --json` 可随时查看实际 `data_root`。
3. **大文件导入**：
   - 网页上传采用流式分块落盘，默认上限 **2048 MiB**（不会爆内存）。
   - 超过 500 MiB 的高清扫描书建议在「新建任务」页切到 **「选择本机路径」** 导入（零拷贝、不复制文件、不受上传上限限制）。
4. **首次 OCR 模型缓存**：
   - 若下载的是未预置模型的标准包（`bundle_models=false`），首次运行 OCR 时会自动联网下载一次模型到本地缓存，完成后可完全离线使用。

---

## 方式二：源码运行与命令行（开发者）

### 1. 安装依赖
Python 建议 **3.11 ~ 3.13**（主运行与测试在 3.13 验证）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[layout,cpu]"      # CPU 版（同时安装 bookflow 命令）
# 普通非 editable 安装也已支持：pip install ".[layout,cpu]"
# Windows 独显/核显 DirectML 加速可将 cpu 改为 gpu-win（安装 onnxruntime-directml）
# 开发与测试工具：pip install -e ".[dev]"
```

同时需要安装 **Poppler**（含 `pdftoppm` / `pdftotext` / `pdfinfo`）并加入 `PATH`。完整环境说明见 [docs/ENVIRONMENT.md](docs/ENVIRONMENT.md)。

### 2. 常用命令

```powershell
$py = ".\.venv\Scripts\python.exe"

# 环境自检（退出码 0 = 必需依赖齐全）
& $py -X utf8 bookflow.py doctor

# 启动本地 Web 工作台（--app 为 Edge/Chrome 独立应用窗口模式）
& $py -X utf8 bookflow.py ui --app

# 一键全流程：PDF → render → ocr → repair → layout → md → audit → decisions → epub
& $py -X utf8 bookflow.py all --work runs/mybook --pdf "D:/books/某书.pdf" `
    --title "书名" --author "作者" --publisher "出版社"

# 只重排版（秒级）
& $py -X utf8 bookflow.py md --work runs/mybook --title "书名"

# 查看进度与下一步（人读 / 纯 JSON）
& $py -X utf8 bookflow.py status --work runs/mybook
& $py -X utf8 bookflow.py status --all-runs --json

# 双引擎补识别与裁决回填闭环
& $py -X utf8 bookflow.py ocr2 --work runs/mybook
& $py -X utf8 bookflow.py decisions --work runs/mybook --from all --merge
& $py -X utf8 bookflow.py review --work runs/mybook --pending --n 20 --json
& $py -X utf8 bookflow.py judge --work runs/mybook --accept-confident --min-ratio 10 --dry-run --json
& $py -X utf8 bookflow.py apply --work runs/mybook --apply --then layout,md,epub --json
```

### 3. 质量门禁、测试与便携包构建

```powershell
& $py -X utf8 bench.py --fixture --json                 # 7 页脱敏成书基线基准
& $py -X utf8 tests/run.py --gate                       # mypy + node --check + bench + fast
& $py -X utf8 tests/run.py --all                        # 全量回归（含矩阵 / Hypothesis / E2E）
& $py -X utf8 tools/diff_cov.py --base main --core -- --fast  # 增量与核心模块覆盖率
& $py -X utf8 tools/build_portable_win.py --verify              # 构建 Windows 绿色便携包（默认 directml，可选 --backend cpu）
```

---

## 本地配置文件 `bookflow.env`

所有可选路径与参数都可以在根目录的 **`bookflow.env`** 中配置，无需修改系统环境变量：

1. 将根目录的 **`bookflow.env.example`** 复制一份并重命名为 **`bookflow.env`**（便携包也可放在 `data\bookflow.env`，优先级更高）。
2. 取消对应行开头的 `#` 并填写实际路径（`bookflow.env` 已加入 `.gitignore`，不会误提交）。

| 配置项 | 说明 | 示例 |
|---|---|---|
| `BOOKFLOW_MINERU_KIT` | 可选引擎 MinerU 的 `mineru-kit.exe` 完整路径 | `E:\workspace\mineru\.venv\Scripts\mineru-kit.exe` |
| `BOOKFLOW_OCR_ENGINE` | 默认 OCR 引擎：`auto` / `rapidocr` / `mineru` | `auto` |
| `BOOKFLOW_HOME` | 自定义用户数据目录（`runs/` `input/` `dist/`） | `D:\BookflowData` |
| `BOOKFLOW_PYTHON` | 源码启动器（`start-ui.bat` / `bookflow.ps1`）使用的解释器 | `D:\venv\Scripts\python.exe` |
| `BOOKFLOW_MAX_UPLOAD_MB` | 网页上传 PDF 大小上限（MiB，默认 `2048`） | `4096` |
| `TESSDATA_PREFIX` | 使用 Tesseract 作第二 OCR 引擎时的语言包目录 | `C:\tessdata` |

## 可选与外部依赖安装与配置

以下依赖多数为可选增强或仅在源码运行/双引擎校对时需要（便携包已内置 Python、Poppler、RapidOCR 与 DirectML）。完整清单、版本快照与阶段阻塞表见 [docs/ENVIRONMENT.md](docs/ENVIRONMENT.md)。

### 1. MinerU（强烈推荐的高精度主 OCR + 版面引擎）

MinerU（v4.x，standard 档识别 + 版面分析）自带 `onnxruntime-directml` 与 `llama.cpp`，与默认 RapidOCR 依赖冲突，需装在**独立的 Python 3.12 虚拟环境**（需 ≥6 GiB NVIDIA 显存；**6 GiB 显卡同时只跑一本**）。未安装完全不影响默认 RapidOCR 正常出书。

1. 创建独立 venv 并安装 MinerU（国内推荐清华源，避免极慢镜像卡住）：
   ```powershell
   uv venv --python 3.12 E:\workspace\mineru\.venv
   E:\workspace\mineru\.venv\Scripts\python.exe -m ensurepip --upgrade
   E:\workspace\mineru\.venv\Scripts\python.exe -m pip install -U "mineru>=4.0,<5" -i https://pypi.tuna.tsinghua.edu.cn/simple
   ```
2. 下载并校验 `standard` 档模型（约 2 GB，国内推荐 `modelscope`）：
   ```powershell
   E:\workspace\mineru\.venv\Scripts\mineru-kit.exe models download --tier standard --source modelscope
   E:\workspace\mineru\.venv\Scripts\mineru-kit.exe models verify --tier standard
   ```
3. 复制 `bookflow.env.example` 为 `bookflow.env`，取消注释并填入 `mineru-kit.exe` 实际路径：
   ```ini
   BOOKFLOW_MINERU_KIT=E:\workspace\mineru\.venv\Scripts\mineru-kit.exe
   ```
4. 在工作台顶栏点 **刷新**（或运行 `bookflow.py doctor`），`mineru` 状态即会变为就绪（无需重启服务）。
5. **档位选择**：推荐默认 **`standard`**（ONNX 版面 + 1.2B VLM，帕累托最优，350 页约 20.7 分钟、需 ≥6 GB 显存）；可在 WebUI「新建任务」页的 **MinerU 档位** 下拉框或 CLI `--mineru-tier` 中切换（`flash` / `basic` 为纯 ONNX 省显存档但字准略低；`advanced` 耗时更长且会丢失原生目录块，一般不推荐）。

### 2. Poppler（`pdftoppm` / `pdftotext` / `pdfinfo`）

绿色便携包已内置，**无需手动安装**；源码运行必需（负责渲染页图、提取 PDF 文字层与元信息）。

- **Windows**：下载 `poppler-windows` Release 解压，将 `Library\bin` 加入系统 `PATH`（或 `conda install -c conda-forge poppler`）。
- **macOS**：`brew install poppler`
- **Linux（Debian/Ubuntu）**：`sudo apt install poppler-utils`
- **验证**：终端执行 `pdftoppm -v`，并在 `bookflow.py doctor` 中确认 `pdftoppm`、`pdftotext` 就绪。

### 3. Windows 原生第二 OCR 引擎 `winocr`（双引擎交叉比对首选）

`ocr2` / `disagree` 默认优先使用 Windows 10/11 系统自带的 WinRT OCR（零额外安装包，与 RapidOCR 异构）。若 `doctor` 提示未就绪：

- **图形界面**：打开「Windows 设置 → 时间和语言 → 语言和区域 → 简体中文 → 语言选项」，安装 **光学字符识别（OCR）**。
- **命令行**（管理员 PowerShell）：
  ```powershell
  Add-WindowsCapability -Online -Name "Language.OCR~~~zh-CN~0.0.1.0"
  ```
- 安装完成后在工作台点 **刷新** 或运行 `bookflow.py doctor` 复查。

### 4. Tesseract 5（跨平台第二 OCR 备选引擎）

用于 `ocr2` / `disagree` 交叉比对（Windows 上 `winocr` 就绪时可不装）。

- **Windows**：`winget install UB-Mannheim.TesseractOCR`（将安装目录加入 `PATH`，或便携包放到 `runtime\tesseract\`），安装时勾选 `Chinese (Simplified)`；如需指定语言包目录，将 `chi_sim.traineddata` 放入该目录并在 `bookflow.env` 配置 `TESSDATA_PREFIX`。
  > 语言包查找顺序：`--tessdata` > `TESSDATA_PREFIX` > `<venv>\tessdata` > `assets\tessdata` > 系统默认目录。
- **macOS**：`brew install tesseract tesseract-lang`
- **Linux（Debian/Ubuntu）**：`sudo apt install tesseract-ocr tesseract-ocr-chi-sim`
- **验证**：执行 `tesseract --list-langs` 确认包含 `chi_sim`，且 `bookflow.py doctor` 显示 `tesseract` 就绪。

### 5. ONNX Runtime 推理后端切换（DirectML GPU 加速 vs 纯 CPU）

便携包已默认内置 `onnxruntime-directml`（无可用 GPU 时自动回退 CPU）。**源码环境**切换后端时，`onnxruntime` 与 `onnxruntime-directml` 不能混装，务必先卸载再装：

```powershell
.\.venv\Scripts\python.exe -m pip uninstall -y onnxruntime onnxruntime-directml
# 选其一：
.\.venv\Scripts\python.exe -m pip install -e ".[layout,gpu-win]"   # Windows DirectML GPU 加速
.\.venv\Scripts\python.exe -m pip install -e ".[layout,cpu]"       # 纯 CPU
```

运行 `bookflow.py doctor --json`，查看 `onnx_backend` 字段（`directml` / `cuda` / `cpu`）确认生效。

### 6. `pypdf`（可选书签增强）与 `dict.txt`（离线词表后备）

- **`pypdf`**：`pip install pypdf`，用于优先读取 PDF 书签与元信息；缺省时自动退回印刷目录页识别，**不影响出书**。
- **`dict.txt`**：无法安装 `jieba` 的离线环境，可将 jieba 的 `dict.txt` 直接放到项目根目录，供 `audit` 与 `disagree` 阶段使用。

---

## 常见问题（FAQ）

- **顶栏提示「未安装可选引擎 MinerU / 找不到 mineru-kit」怎么办？**
  MinerU 是可选增强引擎，默认 RapidOCR 可以直接处理扫描书。如需启用，按上一节在根目录 `bookflow.env` 中填写 `BOOKFLOW_MINERU_KIT` 即可。
- **直接关闭浏览器窗口后，后台 OCR 进程还在跑吗？**
  在终端窗口按 `Ctrl+C` 或关闭服务窗口时，Bookflow 会自动通过 `kill_tree` 清理运行中的子进程树。若通过 `Bookflow.vbs` 无黑框启动，可在网页中点「中止」，或在任务管理器结束 `Bookflow` 对应的 `python.exe`。
- **上传大 PDF 提示 `413` 超过上限？**
  `413` 上限校验仍在生效：当前网页上传已改为流式分块落盘且默认上限提升至 **2048 MiB**（并已修复超限返回 `413` 时的连接复位竞态），普通扫描书直接上传即可。仅当单本超过 2048 MiB 或不想拷贝大文件时，改用「新建任务」页的 **「选择本机路径」** 导入（零拷贝、不受上传上限限制），或在 `bookflow.env` 调大 `BOOKFLOW_MAX_UPLOAD_MB`。
- **为什么纯扫描书的 `verify` 显示不适用？**
  扫描书没有自带 PDF 文字层，无法做「文字层 vs OCR」比对，这不是故障；可在处理进度页使用 `ocr2 + disagree`（双引擎交叉比对）和 `audit`（形近字审核）生成校对清单。
- **如何升级便携包且保留已有书籍？**
  保留旧目录下的 `data\`（以及自定义的 `bookflow.env`），把它们复制到新版本便携包根目录即可。

---

## 目录与文档导航

| 路径 | 说明 |
|---|---|
| [AGENT_GUIDE.md](AGENT_GUIDE.md) | **面向使用者的 AI Agent 操作手册**（环境配置、全流程与校对命令、FAQ；打包时重命名为便携包根目录 `agent.md`） |
| [AGENTS.md](AGENTS.md) | 项目级开发、修复与强测试规则（面向源码协作，不打进便携包） |
| [docs/AGENT_CONTRACT.md](docs/AGENT_CONTRACT.md) | 开发用完整接口契约与测试基准（JSON schema、退出码、租约、WebUI API，不打进便携包） |
| [webui/API.md](webui/API.md) | WebUI 前后端接口契约（冻结） |
| [docs/ENVIRONMENT.md](docs/ENVIRONMENT.md) | 依赖与解释器清单（唯一事实源） |
| [docs/architecture.md](docs/architecture.md) | 系统目标、边界、模块清单与数据契约 |
| [docs/HANDOFF.md](docs/HANDOFF.md) | 当前进度与版本交接记录 |
| [docs/MEMORY.md](docs/MEMORY.md) | 长期工程铁律与踩坑速查 |
| [PROMPTS.md](PROMPTS.md) | 分级裁决策略与提示词（L0–L3） |
| `bookflow.env.example` | 本地配置文件模板（复制为 `bookflow.env` 使用） |
| `pyproject.toml` | 标准 Python 包元数据与可选依赖组（`layout`/`cpu`/`gpu-win`/`dev`） |
| `tools/build_portable_win.py` | Windows 绿色便携整合包构建器（配 `.github/workflows/release.yml` 自动发版） |
| `tools/diff_cov.py` | 增量与核心决策模块行/分支覆盖率工具 |


---
## 许可

[MIT](LICENSE)

## 赞赏码

<img src="./赞赏码.jpg" alt="赞赏码" width="280" />
