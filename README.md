# bookflow

扫描版 PDF → 可跳转、可重排的电纸书 EPUB 3.0。整条链路本地运行，不上传任何页面。

## 它解决什么问题

PDF→EPUB 其实是**两个异质任务**：像素→文字（OCR，占 80% 工作量与 95% 的失败率），
以及文字→结构（分章、合段、目录）。市面上的工具大多只做后半段，默认输入自带完好文字层；
遇到纯扫描书就直接放弃。

这个工作流把前半段也做实，并且 **章节层级交给书里印好的目录页决定，不靠字号猜**。

## 几个关键取舍

- **目录驱动分章**：先解析印刷目录页拿到权威条目与层级，再在正文里顺序单调匹配。
  比按字号/版式猜稳得多，`第X章 / 第X节 / 一、` 三级能稳定还原。
- **页眉页脚阈值自适应**：从数据里学书眉的位置，不写死常数。写死 10.5% 曾把正文首行整行删掉。
- **EPUB3 弹窗脚注**：正文渲染成 `<a epub:type="noteref">`，注文是 `<aside epub:type="footnote">`，
  Apple Books / Thorium / Kobo 直接浮层弹出。锚不上正文的注降级成章末注，**一条都不丢**。
- **宁可少连不可错连**：脚注只在本页"正文恰好一个该号 + 注区恰好一条同号"时才内联。
  盲目按顺序配对实测 26 对里 26 对错配。
- **不自动改错字**：fix 只收录"错误写法在中文里根本不是词"的对子；两种写法都成立的只出候选清单，
  交人裁决（见 [PROMPTS.md](PROMPTS.md) 的 L0~L3 分级）。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/README.md](docs/README.md) | 快速开始、阶段命令、实测数据、引擎选型、已知限制 |
| [docs/architecture.md](docs/architecture.md) | 系统目标与边界、架构图、模块清单、数据契约、关键设计决策 |
| [docs/HANDOFF.md](docs/HANDOFF.md) | 当前进度、已修问题清单、下一步 |
| [docs/ENVIRONMENT.md](docs/ENVIRONMENT.md) | **依赖与解释器（唯一事实源）**：装什么、缺了哪个阶段跑不了、怎么用 `doctor` 自检 |
| [docs/MEMORY.md](docs/MEMORY.md) | 事实速查、约定、踩过的坑（每条都有真实案例） |
| [docs/LAYOUT.md](docs/LAYOUT.md) | **目录分层与输出规范（已实现）**：三种布局、四类产物边界、manifest、迁移工具 |
| [docs/IO-CONVENTIONS.md](docs/IO-CONVENTIONS.md) | 上面那份规范的**论证与实测依据**（问题清单、命名规则、迁移路线） |
| [webui/API.md](webui/API.md) | WebUI 前后端 API 契约（已冻结） |
| [AGENTS.md](AGENTS.md) | **给 AI agent 的接入契约**：标准入口、状态 JSON 字段、退出码、协同约定 |
| [PROMPTS.md](PROMPTS.md) | 分级裁决策略与提示词（L0~L3） |
| [docs/REVIEW-2026-11-18.md](docs/REVIEW-2026-11-18.md) | 2026-11-18 的审阅报告（6 项，已全部修复） |

## 30 秒上手

依赖、解释器选择与自检方式见 **[docs/ENVIRONMENT.md](docs/ENVIRONMENT.md)**。
一句话：**PATH 上的 `python` 未必是装好 OCR 依赖的那个**，先用 `doctor` 确认，
再把它填进下面的 `$py`。

~~~powershell
# $py 换成**装好依赖**的解释器路径，例如 E:\ocr-venv\Scripts\python.exe
# 先验证：& $py bookflow.py doctor   → 退出码 0 才说明必需依赖齐全
$py = "python"

# 图形界面（本地工作台：方案、处理进度、校对、成品；Windows 也可用 start-ui.bat / .\bookflow.ps1）
& $py bookflow.py ui

# 全流程：PDF → pages → ocr → repair → layout → md → audit → decisions → epub（含弹窗脚注）
& $py bookflow.py all --work ./run1 --pdf "D:/books/某书.pdf" `
    --title "书名" --author "作者" --publisher "出版社"

# 只重排版（改了 layout.py 之后，秒级）
& $py bookflow.py md --work ./run1 --title "书名"

# 这本书现在到哪一步了（人读 / 给 agent 读纯 JSON）
& $py bookflow.py status --work runs/lacan
& $py bookflow.py status --all-runs --json

# 环境自检：缺什么会让哪个阶段跑不了
& $py bookflow.py doctor

# 第二 OCR（Tesseract）与候选收敛、批量裁决、回填串联下游
& $py bookflow.py ocr2 --work runs/lacan [--dst ocr_tess]
& $py bookflow.py decisions --work runs/lacan --from all --merge
& $py bookflow.py review --work runs/lacan --pending --n 20 --json
& $py bookflow.py review --parse --sheet runs/lacan/report/review-0001.json --input reply.txt --out parsed.json
& $py bookflow.py judge --work runs/lacan --input parsed.json --actor "agent:claude" --json
& $py bookflow.py judge --work runs/lacan --accept-confident --min-ratio 10 --dry-run --json
& $py bookflow.py apply --work runs/lacan --apply --then layout,md,epub --json

# 端到端成书基线基准（7 页合成脱敏集，不污染目录）
& $py -X utf8 bench.py --fixture --json

# 跑测试（统一缓冲输出 + 快慢分级；标准 unittest discover 同样可用）
& $py -X utf8 tests/run.py --fast          # 日常快速回归（纯单测，跳过 HTTP/CLI/图像慢测）
& $py -X utf8 tests/run.py                 # 全量测试（缓冲噪音，失败才吐日志）
& $py -X utf8 tests/run.py --json          # 机器可读 JSON 报告（stdout 只有一份 JSON）
& $py -m unittest discover -s tests -q -b  # 标准 unittest 兼容入口
~~~

## 目录

| 路径 | 说明 |
|---|---|
| `bookflow.py` | CLI 入口与阶段编排 |
| `run_ocr.py` / `repair.py` | OCR 与补识别 |
| `run_layout.py` | 版面分析（脚注/页眉/页码分流，可选） |
| `layout.py` | 版面清理、合段、目录驱动分章、脚注锚定（核心，最复杂） |
| `fix.py` / `qa.py` / `audit.py` | 形近字修正 / 质检 / 替换型错字候选 |
| `disagree.py` / `decisions.py` / `apply_decisions.py` | 双模型分歧召回 / 裁决表适配・锁・L2 规则・无头 `judge` / 裁决回填 |
| `make_table.py` | 裁决表 ⇄ 人填的 Markdown 表格（只填两列，按词对分组） |
| `paths.py` / `manifest.py` / `runs.py` | 目录分层解析 / 本次运行的事实源 / run 发现与进度 |
| `webui/` | 本地面板：`server.py`（纯标准库后端）+ `static/`（零构建前端） |
| `tools/migrate_layout.py` | 平铺工作目录 → 分层布局的可回滚迁移 |
| `epub3.py` / `make_epub.py` | EPUB3 构建（弹窗脚注 `noteref`/`aside`）与 CLI |
| `assets/style.css` | 成书样式表 |
| `cover.py` / `check_epub.py` | 封面裁切 / EPUB 结构校验 |
| `jsonio.py` | JSON 读写工具（原子写、句柄安全） |
| `status.py` | **状态汇总与环境自检**：一条命令说清「到哪一步、卡在哪、下一步做什么」（给人与 agent 共用） |
| `review_sheet.py` | **待裁决项 → 一屏 N 条的对照图 + 索引**（给多模态模型的批量输入） |
| `lease.py` | 裁决表的**交接锁**：谁现在在改这本书、改到什么时候 |
| `bench.py` | **端到端成书基线基准**：跑通 `layout` + `fix` + `qa` + `epub3`（支持 `--fixture` / `--work` / `--compare`） |
| `start-ui.bat` / `bookflow.ps1` | Windows 一键启动器（自动探测 Python 环境并转发至 `bookflow.py`） |
| `tests/` | 回归测试与分级入口：`tests/run.py`（统一输出 + `--fast`/`--slow` 分级）、`tests/_tiers.py`、`tests/fixtures/sample_book/`（7 页合成脱敏集），兼容 `unittest discover -s tests` |
| `input/` `runs/` `dist/` | 输入落档 / 新书工作目录 / 交付物（均不入库） |
| `pages/` `ocr*/` `out/` | 旧平铺布局的运行产物（已 `.gitignore`，不入库） |

## 关于扫描书与版权

仓库里只有代码、文档和测试。**扫描页、OCR 中间结果、成书都不入库**，
它们有版权，只应留在你自己的机器上。

## 许可

MIT