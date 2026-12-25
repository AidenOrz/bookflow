# docs/AGENT_CONTRACT.md — Bookflow 开发用接口契约与测试基准

> **本文件为源码开发与维护契约（不打进便携包）。** 包含完整的 CLI / JSON schema / 退出码 / WebUI API / 租约契约及开发测试门禁。
> - 面向**使用者 AI Agent** 的精简操作手册（打包时重命名为便携包根目录 `agent.md`）：见 [../AGENT_GUIDE.md](../AGENT_GUIDE.md)
> - 给人看的使用说明与安装教程：见 [../README.md](../README.md)
> - 项目常驻开发与测试规则（仅源码仓库适用）：见 [../AGENTS.md](../AGENTS.md)
> - 它是契约：下面每条命令、每个字段、每个退出码都可以被脚本依赖，改动要同步这里。

---

## 0. 三十秒版本

> 下面的 `<py>` 指**装好依赖的 Python 解释器**：
> - **Windows 绿色便携包**：`runtime\python\python.exe`（或直接用根目录 `Bookflow-CLI.bat`）
> - **源码开发目录**：你的 venv 解释器（如 `.venv\Scripts\python.exe` 或已安装依赖的 `python`）
>
> **第一步永远是跑 `doctor --json` 确认解释器、数据目录与依赖状态**，不要直接盲跑其他阶段。

```powershell
# 便携包可直接把 "<py> -X utf8 bookflow.py" 替换为 ".\Bookflow-CLI.bat"
<py> -X utf8 bookflow.py doctor --json                                                                   # 环境自检（首选入口）
<py> -X utf8 bookflow.py status --work runs/<id>                                                         # 人读进度与下一步
<py> -X utf8 bookflow.py status --all-runs --json                                                        # 全部书目（纯 JSON）
<py> -X utf8 bookflow.py review --work runs/<id> --pending --n 20 --json                                 # 领一批未裁决项（切片图 + 索引）
<py> -X utf8 bookflow.py review --parse --sheet runs/<id>/report/review-0001.json --input reply.txt --json # P1 回复转提交 JSON
<py> -X utf8 bookflow.py judge --work runs/<id> --input parsed.json --actor agent:claude --json          # 无头提交（带锁+L3守卫）
<py> -X utf8 bookflow.py apply --work runs/<id> --apply --then layout,md,epub --json                     # 回填并重跑下游阶段
<py> -X utf8 bookflow.py ui --app                                                                        # 启动独立应用窗口工作台
```

**不要**用 `ls`/`dir` 翻 `work/` 目录判断进度，也不要自己写脚本解析 `report.json` / `qa.txt` / `decisions.json`。理由见 §1。

---

## 0.1 Agent 环境识别与配置（便携包 vs 源码目录）

### 第一步：判断当前处于哪种形态

| 特征文件 | 运行形态 | 解释器 `<py>` | 默认数据根目录（`runs/` `input/` `dist/`） |
|---|---|---|---|
| 存在 `.portable` 和 `runtime\python\python.exe` | **Windows 绿色便携包** | `runtime\python\python.exe`（或 `Bookflow-CLI.bat`） | `<包根目录>\data\`（只读时自动退回 `%LOCALAPPDATA%\Bookflow`） |
| 存在 `.git` | **源码仓库** | 你的 venv（`.venv\Scripts\python.exe` 或 `python`） | `<仓库根目录>\` |
| 以上皆无 | 系统安装态 | 安装环境的 `python` | `%LOCALAPPDATA%\Bookflow`（Linux 为 `~/.local/share/bookflow`） |

### 第二步：核对 `doctor --json` 关键字段

```powershell
<py> -X utf8 bookflow.py doctor --json
```

重点检查：
- `ok`：必需依赖是否齐全（`false` 时退出码 `3`，看 `missing_required` 与 `blocked_stages`）
- `python` / `python_version`：确认跑的是正确解释器（不要看到某个 Python 缺包就乱装进系统 Python）
- `app_version` / `data_root` / `data_mode`（`env` | `portable` | `user_fallback` | `dev` | `user`）：确定**实际写入与读取的 `runs/` 在哪里**
- `onnx_backend`：`{available, providers, gpu, backend}`（`directml` / `cuda` / `cpu` / `none`）
- `items[]`：逐项给出 `name`、`ok`、`optional`、`path`、`why`、`fix`

### 第三步：通过 `bookflow.env` 配置可选路径与参数

不要要求用户手改系统环境变量，优先使用根目录配置文件 `bookflow.env`：

1. 将根目录 `bookflow.env.example` 复制为 `bookflow.env`（`data\bookflow.env` 优先级更高；系统环境变量优先级最高）。
2. 常用键（每行一个 `KEY=VALUE`，支持 `#` 注释与引号）：
   - `BOOKFLOW_MINERU_KIT`：可选第二引擎 MinerU 的 `mineru-kit.exe` 绝对路径（见下例；未安装不影响默认 RapidOCR）
   - `BOOKFLOW_OCR_ENGINE`：`auto` | `rapidocr` | `mineru`
   - `BOOKFLOW_HOME`：自定义用户数据根目录（存放 `runs/`、`input/`、`dist/`）
   - `BOOKFLOW_PYTHON`：指定 `start-ui.bat` / `bookflow.ps1` 使用的 Python 解释器
   - `BOOKFLOW_MAX_UPLOAD_MB`：WebUI 单次 PDF 流式上传上限（MiB，默认 `2048`）
   - `TESSDATA_PREFIX`：仅使用 Tesseract 作为第二 OCR 引擎时的语言包目录

```ini
# bookflow.env 示例
BOOKFLOW_MINERU_KIT=E:\workspace\mineru\.venv\Scripts\mineru-kit.exe
BOOKFLOW_OCR_ENGINE=auto
```

> 改完 `bookflow.env` 后，在 WebUI 顶栏点「刷新」或重跑 `doctor --json` 即可生效（`detect_mineru()` 会实时读取 `bookflow.env`）。
> 源码开发的完整依赖表与版本快照见 [ENVIRONMENT.md](ENVIRONMENT.md)（便携包内不含 `docs/` 时以本节与 `doctor --json` 为准）。

---

## 1. 铁律（违反会产生「静默错误」，这是本项目的头号风险）

| 不许 | 为什么 |
|---|---|
| 用 `ls`/`dir` 判断某阶段是否跑完 | **目录存在 ≠ 阶段跑完**：`ocr_text` 可能只剩 `_textlayer.meta`，与「还没跑」在文件系统上一模一样；`manifest.json` 才是唯一事实源 |
| 自己数 OCR 目录里的页数就当「覆盖全书」 | 覆盖率要拿 `pages/` 的页号集合比。1 页残桩压住全书会让正文静默消失且退出码仍为 0 |
| 手改 `decisions.json` 或 `ocr*/` 里的页 JSON | 裁决表是全项目**唯一不可重建**的产物；回填必须走 `apply_decisions.py` / `bookflow.py apply`（备份 + 命中行替换 + 状态回写） |
| 只读 `report.json` 的 `qa.para_issues` 就报总数 | 那个清单**有上限**（60 条 / 40 条）。真实全量看 `status.py` 重算（`qa.recount`）或 `qa.issue_counts` |
| 自己写一套「该读哪个 OCR 目录」的顺序 | 优先级 + 覆盖率换源 + 新鲜度告警 + 文字层派生判定全在 `bookflow_lib/sources.py`（`bookflow.ocr_dir()`）里 |
| 跑 `--force` 重跑 OCR「试试看」 | 半小时起步，而且会覆盖现有的 `ocr/`。要重跑先看 `status` 给的 `why_not` |
| 用 `--new-run` 修局部问题 | 它的语义是「这个 PDF 是**另一本书**」：会作废旧页图/OCR/报告。只是产物旧了要用 `--force` |

---

## 2. 标准入口

### 2.1 `bookflow.py status` — 状态汇总

```powershell
<py> -X utf8 bookflow.py status --work <run-id|目录>        # 人读
<py> -X utf8 bookflow.py status --work <...> --json         # 机器读（stdout 只有一份 JSON）
<py> -X utf8 bookflow.py status --all-runs --json           # 全部书目
<py> -X utf8 bookflow.py status --work <...> --check        # 附带环境自检
<py> -X utf8 bookflow.py status --work <...> --compare <before.json> --json  # 对比回填/重编前后指标
```

**退出码**：`0` 无阻塞项 ｜ `2` 找不到 run ｜ `3` 有阻塞项（**必经阶段** failed，或下一步做不了）｜ `1` 参数错。

**JSON 顶层字段**（`schema = "bookflow.status"`）：

| 字段 | 内容 |
|---|---|
| `run` | `id/path/layout/title/pages/progress{done,total,percent,current}/source_pdf/input_sha256` |
| `stages` | 固定 9 项（`manifest.STAGES`），每项 `stage/status/at/count/detail/can_run/why_not/inferred`。`status ∈ ok\|degraded\|failed\|skipped\|missing`；`can_run=false` 时 `why_not` 是人话理由 |
| `ocr` | `dirs[]`（每项 `name/pages/covered/want/coverage/updated/producers/in_priority`）+ `chosen` + `chosen_reason` |
| `decisions` | `present/total/pending/stats{A,B,C,?}/status/locatable/unlocatable/invalid/source{a,b,queue_from,a_engine,b_engine,bucket}/by/levels{L0,L1,L2,L3}/l3_pending/escalated/need_line_confirm/collab{unjudged,machine,agent,rule,human}/high_freq_groups/lease/revision/path`（`total == locatable + unlocatable + invalid`） |
| `qa` | `stored`（含每份清单 `kept` 与上限 `cap`）+ `recount`（重算 `book.md` 全量，`para_total/para_kinds/para_sample[{kind,line,page,text}]/notes/dashes`）+ `delta{para_report,para_recount,truncated}` |
| `artifacts` | `report[]`（文件名/字节/路径）、`epub`、`sheets[]` |
| `next` | **唯一**下一步：`{stage,status,can_run,why_not,say}` |
| `blocked` | 布尔。为真时退出码是 `3` |
| `problems` | `[{level,kind,say}]`，`level ∈ error\|warn\|info`。`kind` 稳定枚举：`ocr_coverage / ocr_source / ocr_source_mismatch / stale_source / qa_truncated / note_broken / note_anchor / dash / review_warning / stage_failed / blocked / optional_stage_failed / verify_not_applicable / no_source_pdf`。只有 `error` 才让 `blocked=true` |
| `compare` | 仅 `--compare <before.json>` 时出现，含 `metrics{pending,applied,missing,cjk_chars,para_total,note_broken}` 前后差值 |
| `doctor` | 仅 `--check` 时出现，见 §2.2 |

`next.stage` 的**必经集合**只有 `render/ocr/md/audit/epub`（`ESSENTIAL`）。`textlayer/layout/verify` 是可选增强，失败只报 `level=warn / kind=optional_stage_failed`，不阻塞出书。纯扫描书没有文字层时 `verify` 报 `kind=verify_not_applicable`（`level=info`），候选来自 `disagree`（双引擎互证）与 `audit`（形近字清单）。

### 2.2 `bookflow.py doctor` — 环境自检

```powershell
<py> -X utf8 bookflow.py doctor [--json]
```

退出码：`0` 必需依赖齐全 ｜ `3` 缺必需项 ｜ `1` 参数错。
- `optional=true` 的项（`pypdf` / `tesseract` / `mineru` / `winocr`）缺失不算阻塞。
- 顶层同时返回 `app_version`、`data_root`、`data_mode`、`onnx_backend`、`python`、`python_version`。

### 2.3 `bookflow.py review` / `judge` — 领一批待裁决项、解析回复与无头提交

```powershell
<py> -X utf8 bookflow.py review --work runs/<id> --pending --n 20 --json
<py> -X utf8 bookflow.py review --work runs/<id> --list-only
<py> -X utf8 bookflow.py review --work runs/<id> --group "已→己" --by agent
<py> -X utf8 bookflow.py review --work runs/<id> --start 20 --n 20 --from audit --tiles
<py> -X utf8 bookflow.py review --work runs/<id> --only eyes|noise|all
<py> -X utf8 bookflow.py review --parse --sheet runs/<id>/report/review-0001.json --input reply.txt --out parsed.json --json
<py> -X utf8 bookflow.py judge --work runs/<id> --input parsed.json --actor "agent:claude" --json
<py> -X utf8 bookflow.py judge --work runs/<id> --accept-confident --min-ratio 10 --only eyes --dry-run --json
<py> -X utf8 bookflow.py judge --work runs/<id> --group-verdict B --group "已→己" --base-revision 2 --json
<py> -X utf8 bookflow.py decisions --work runs/<id> --from all --merge [--with-dual]
<py> -X utf8 bookflow.py apply --work runs/<id> [--src ocr_fix] [--apply] [--then layout,md,epub] [--json]
<py> -X utf8 bookflow.py ocr2 --work runs/<id> [--engine auto|winocr|tesseract] [--dst ocr_win|ocr_tess] [--lang chi_sim] [--psm 3] [--procs 5] [--limit-pages 20] [--force]
<py> -X utf8 decisions.py rule --work runs/<id> --pattern "已经" --replacement "己经" --exclude "自己" [--scope decisions|book] [--apply --base-revision 2 --json]
```

产物成对落在 `report/`：`review-0001.png`（竖拼对照图）与 `review-0001.json`（索引，`tiles[].no` 从 1 开始与图上编号一致，附带 `group / level / need_line_confirm / occ / by / note`，定位失败进 `skipped[]`）。

`review --parse` 支持 `PROMPTS.md` P1 行格式与 JSON 数组；命中 `need_line_confirm=true` 自动降级为 `? + L3`。`judge` 退出码：`0` 成功 / `1` 参数或校验错 / `2` `revision` 或 `lease` 冲突。

### 2.4 单条切片图直达

```
GET /api/runs/{id}/crop?page=p-021.png&y0=1436.3&context=1
GET /api/runs/{id}/page?page=p-021.png[&box=x0,y0,x1,y1]
```

批量裁决一律用 `review` 阶段（省约 20 倍体积），不要循环打 `/crop`。

### 2.5 `bench.py` 与质量门禁（源码开发仓库）

```powershell
<py> -X utf8 bench.py --fixture --json                        # 跑内置 7 页脱敏测试集
<py> -X utf8 bench.py --work runs/<id> --json                  # 跑指定工作目录（产物落临时目录）
<py> -X utf8 bench.py --fixture --json --compare base.json     # 对比指标差值
<py> -X utf8 tests/run.py --gate                               # mypy + node --check + bench + fast
<py> -X utf8 tests/run.py --all                                # 全量回归（fast + slow）
<py> -X utf8 tools/diff_cov.py --base main --core -- --fast    # 增量与核心模块覆盖率
```

（注：便携包按白名单裁剪，不含 `tests/` 与 `tools/`，上述 `tests/run.py` / `diff_cov.py` 仅在源码仓库可用。）

### 2.6 `bookflow.py apply` / `decisions` / `ocr2` / `mineru` — 统一闭环命令

- `bookflow.py all|ocr --work <dir> --pdf <path> --ocr-engine auto|mineru|rapidocr`：
  优先级 **显式 `--ocr-engine` > `BOOKFLOW_OCR_ENGINE`（系统环境变量或 `bookflow.env`）> `manifest.params.ocr_engine` > `auto`**；`auto` 沿用原书引擎，新书全本在 `mineru-kit` 就绪且显存 ≥6000 MiB 时优先 `mineru`。
- `--mineru-tier flash|basic|standard|advanced`（默认 `standard`，持久化至 `manifest.params.mineru_tier`）：实测 `standard` 为唯一高质量帕累托最优点（完整保留 `index` 目录块 + 1.2B VLM 语义识别）；`flash`/`basic` 纯 ONNX 档位在 `<6000 MiB` 显存下也放行；`advanced` 为两阶段 VLM 且会丢失原生 `index` 目录块。
- `--mineru-ocr-mode terms|ocr|auto`（默认 `terms`）：`terms` 在 `text_layer=verify` 时先常规产出全书 MinerU 结果，再自动扫描 `ocr_text` 中含外文/学术术语的页面定向补跑 `--ocr-mode ocr`（写入 `engine.ocr_mode="ocr"`）；`ocr` 全本强制视觉 OCR；`auto` 沿用 MinerU 默认行为。
- `--no-clean-typography`（默认开启 `clean_typography=True`）：关闭 `layout.to_markdown_with_pages()` 中的无损中文排版清洗（清理正文汉字间多余单空格、中文半角冒号/逗号/分号及混用括号；标题仅清标点保留空格，表格/图片块与 URL/时间/英文/千分位数字不受影响）。
- `bookflow.py apply --work <dir> [--src <dir>] [--decisions <path>] [--apply] [--then layout,md,epub] [--json]`：默认 dry-run；带 `--apply --then ...` 回填后串联重跑下游并输出 `schema = "bookflow.apply"`。
- `bookflow.py decisions --work <dir> --from <disagree|audit|queue|fix|qa|all> [--merge] [--out <path>]`：`all` 合并全部候选并保留已有人工裁决与 `L3`/`conflict_locked` 锁。
- `bookflow.py ocr2 --work <dir> [--engine auto|winocr|tesseract] ...`：默认 `auto` 在 Windows 优先用零安装 WinRT 原生 OCR（`ocr_win`），无则退回 Tesseract（`ocr_tess`）。

---

## 3. WebUI 接口（需要"人也在场"时用）

启动：`<py> -X utf8 bookflow.py ui [--port 8800] [--no-open] [--app]`（只绑 `127.0.0.1`，默认端口 8765 起递增）。契约全文见 [../webui/API.md](../webui/API.md)：

| 用途 | 请求 |
|---|---|
| 版本与数据根 | `GET /api/version`（`app_version`, `api_version`, `data_root`, `code_root`, `data_mode`, `max_upload_mb`） |
| 环境自检 | `GET /api/doctor` |
| 上传 PDF | `POST /api/upload`（流式分块落盘，`BOOKFLOW_MAX_UPLOAD_MB` 默认 `2048` MiB；超限返回 `413`，非 PDF 返回 `400`；`book_id` 支持中文安全目录名） |
| 探测本地 PDF | `POST /api/probe-local`（传 `pdf_path`，免上传大文件，返回 `{path, pages, meta}`） |
| 起新任务 | `POST /api/runs`（`book_id` 走 `runs.is_valid_id()`；`params.ocr_engine ∈ auto\|mineru\|rapidocr`） |
| 状态汇总 | `GET /api/state` 或 `GET /api/runs/{id}/status` |
| 裁决清单 / 协同分布 | `GET /api/runs/{id}/decisions?only=eyes` 或 `GET /api/runs/{id}/collab` |
| 提交裁决 | `POST /api/runs/{id}/decisions`（必带 `base_revision`；不一致返回 `409` 且零写盘） |
| 人工重绑 / 标记失效 | `POST /api/runs/{id}/decisions/relocate` 与 `GET /api/runs/{id}/page-lines?page=p-021.png[&src=...]` |
| 批量快采 / 整组裁决 | `POST /api/runs/{id}/decisions/batch`（`accept_confident` / `group_verdict`） |
| L2 规则预览 / 应用 | `POST /api/runs/{id}/rule/preview`、`POST /api/runs/{id}/rule/apply`（`base_revision` + `confirm: true`） |
| 干跑 / 真正回填 | `POST /api/runs/{id}/apply/preview`、`POST /api/runs/{id}/apply`（`confirm: true`） |
| 目录覆盖 / 脚注绑定 | `POST /api/runs/{id}/toc/override`、`POST /api/runs/{id}/notes/bind` |
| 图示与表格清单 | `GET /api/runs/{id}/figures` |

**遇到 `409` 不是直接换新 revision 重试**：正确动作是重新拉清单、重新判断。

---

## 4. 人机协同：谁在改这本书

```powershell
<py> -X utf8 lease.py --work runs/<id> status
<py> -X utf8 lease.py --work runs/<id> acquire --owner "agent:claude" --role agent --ttl 60 --json
<py> -X utf8 lease.py --work runs/<id> extend --token <T> --ttl 60
<py> -X utf8 lease.py --work runs/<id> release --token <T>
```

核心约定：
1. **租约不推高 `revision`**（租约回答「谁在改」，`revision` 回答「内容改过几次」）。
2. 过期租约视为无人持有，但 `status` 如实报 `expired: true` 与原持有者。
3. 人是最终裁决者：`acquire --force` 可抢占并记 `took_over_from`。
4. **锁归属看 `token`，不看署名**。
5. **WebUI 领锁 `role` 跟校对者类别走**（人工 → `human`，AI 助手 → `agent`）。

---

## 5. 裁决分级

详见 [../PROMPTS.md](../PROMPTS.md)。核心原则：**只输出「哪一处、该用哪个字」的结构化判定，改由脚本执行**，绝不让模型吐出改写后的全文。

```
L0 确定性规则（脚本自动）→ L1 看图裁决（多模态模型，一屏 20~40 条）
→ L2 归纳规则（模型提炼，落成规则）→ L3 人（人名/术语/引文、原书自身可能有误、结构判断）
```

停止条件（`decisions.submit()` 自动回传）：本轮候选 < 5 停（`stop_hints`）；确认率 < 30% 停（`confirm_rate`）；同一处改判两次自动升级 `L3` 并设 `conflict_locked=true` 拦 agent 覆盖。

**"谁是人"是白名单**：仅 `actor` 以 `人:`/`human:` 开头或活跃租约 `role="human"` 才算人；其余一律按 agent 处理。

---

## 6. 一份典型的 agent 工作循环

```
1. doctor --json            -> 核对解释器、data_root、ok 与 blocked_stages
2. status --json            -> 读 next / decisions.high_freq_groups / pending
3. review --pending --n 20  -> 拿到 tiles[]（crop 图、A/B 文本、need_line_confirm/occ）
4. 看图/读文，逐条判 A/B/C/? -> 高频组可先走 decisions.py rule 干跑 + --apply
5. review --parse -> judge  -> 或 POST /decisions（带 base_revision / lease_token / actor）
6. POST /apply/preview      -> 看 counts：apply / already / missing
7. POST /apply（confirm）   -> 回填 + 自动重跑 layout/md/epub
8. status --compare <快照>  -> 确认 blocked=false、pending 减少、epub 更新与指标变化
```

第 6 步 `missing` 不为 0 时必须停下来检查（常见原因：先回填未重跑 layout，或有条目 `y0` 为空需人工重绑/标记失效）。

---

## 6.5 Agent 常见问题与排障速查（FAQ）

| 现象 | 原因 | 正确处理 |
|---|---|---|
| `ModuleNotFoundError: rapidocr` / `jieba` | 用错了 PATH 上的 Python 解释器 | 先跑 `doctor --json` 看 `python` 字段；便携包改用 `runtime\python\python.exe` 或 `Bookflow-CLI.bat` |
| 控制台报 `UnicodeEncodeError: 'gbk' / 'cp1252'` | Windows 默认非 UTF-8 编码 | 命令加 `-X utf8` 或设 `PYTHONUTF8=1` |
| 提示「找不到可选引擎 mineru-kit」 | MinerU 是可选独立环境，未安装不影响 RapidOCR | 如无需 MinerU 直接忽略；如需启用，复制 `bookflow.env.example` 为 `bookflow.env` 并填入 `BOOKFLOW_MINERU_KIT=<路径>\mineru-kit.exe` |
| `status` 显示 `verify_not_applicable` | 纯扫描书没有 PDF 文字层 | 不是故障；改用 `bookflow.py ocr2` + `disagree`（双引擎）与 `audit`（形近字）产候选 |
| `submit` / `judge` 返回退出码 `2` 或 HTTP `409` | `revision` 过期或被他人持有 `lease` | 重新拉取最新清单再判断，禁止拿新 `revision` 盲目重交旧判定 |
| `apply/preview` 报 `missing` 或 `no_y0` | 坐标漂移或条目未定位 | 对 `no_y0` / `need_line_confirm` 引导人工看整页图用 `/decisions/relocate` 重绑或标 `invalid`，勿强行写盘 |
| `POST /api/upload` 返回 `413` | PDF 超过 `BOOKFLOW_MAX_UPLOAD_MB`（默认 `2048` MiB） | 改用 `POST /api/probe-local` 传本机路径导入，或在 `bookflow.env` 调大上限 |
| 便携包里找不到 `runs/` 目录 | 便携模式默认把数据放 `data\runs\`（只读目录退回 `%LOCALAPPDATA%\Bookflow\runs\`） | 运行 `doctor --json` 或 `GET /api/version` 查看真实 `data_root` |

---

## 7. 文档地图

| 想知道什么 | 看哪 |
|---|---|
| 面向使用者 AI Agent 的精简命令手册（便携包内为 `agent.md`） | [../AGENT_GUIDE.md](../AGENT_GUIDE.md) |
| 用户安装、便携包启动、CLI 速查与 `bookflow.env` | [../README.md](../README.md) |
| **依赖装什么、哪个解释器、缺了挡哪个阶段** | [ENVIRONMENT.md](ENVIRONMENT.md) |
| 系统目标、边界、模块清单、数据流、关键设计决策 | [architecture.md](architecture.md) |
| 做到哪了、下一步 | [HANDOFF.md](HANDOFF.md) |
| 长期知识、约定、踩过的坑 | [MEMORY.md](MEMORY.md) |
| 项目常驻开发、修复与强测试规则 | [../AGENTS.md](../AGENTS.md) |
| WebUI 契约（冻结） | [../webui/API.md](../webui/API.md) |
| 分级裁决策略与提示词 | [../PROMPTS.md](../PROMPTS.md) |
