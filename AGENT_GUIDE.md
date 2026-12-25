# Bookflow Agent 操作手册

> **本文件面向操作 Bookflow 将扫描版 PDF 转为 EPUB 3.0 的 AI Agent。**
> （便携包根目录中命名为 `agent.md`，源码仓库根目录中命名为 `AGENT_GUIDE.md`。）
> 第一步永远先跑 `doctor --json` 确认环境与数据目录；进度与下一步以 `status --json` 为唯一事实源。

---

## 1. 环境识别与配置

### 1.1 判断运行形态与命令前缀

| 特征文件 | 运行形态 | `<cmd>`（推荐调用方式） | 默认数据根目录（`runs/` `input/` `dist/`） |
|---|---|---|---|
| 存在 `.portable` 与 `runtime\python\python.exe` | **Windows 便携包** | `.\Bookflow-CLI.bat`（或 `runtime\python\python.exe -X utf8 bookflow.py`） | `<包根目录>\data\`（只读时自动退回 `%LOCALAPPDATA%\Bookflow`） |
| 无上述文件 | **源码目录** | `<venv>\python.exe -X utf8 bookflow.py` | 仓库根目录（或系统用户数据目录） |

> 涉及独立脚本 `lease.py`、`decisions.py`、`apply_decisions.py` 时，直接用对应的 Python 解释器调用：`<py> -X utf8 <脚本>.py ...`（便携包 `<py>` 为 `runtime\python\python.exe`）。

### 1.2 首条必跑：环境自检

```powershell
# 便携包把 "<py> -X utf8 bookflow.py" 替换为 ".\Bookflow-CLI.bat"
<py> -X utf8 bookflow.py doctor --json
```

退出码：`0` 必需依赖齐全 ｜ `3` 缺必需项 ｜ `1` 参数错。
必读字段：
- `ok`：必需依赖是否齐全（为 `false` 时查 `missing_required` 与 `blocked_stages`）
- `python` / `python_version`：确认使用的解释器（不要盲目向系统 Python 装包）
- `data_root` / `data_mode`（`env` | `portable` | `user_fallback` | `dev` | `user`）：**实际读写 `runs/` 的目录**
- `onnx_backend`：`{available, providers, gpu, backend}`（`directml` / `cuda` / `cpu` / `none`）
- `items[]`：逐项含 `name`、`ok`、`optional`、`path`、`why`、`fix`（`pypdf` / `tesseract` / `mineru` / `winocr` 为可选）

### 1.3 本地配置文件 `bookflow.env`

将根目录 `bookflow.env.example` 复制为 `bookflow.env` 按需取消注释（优先级：系统环境变量 > `data\bookflow.env` > 根目录 `bookflow.env`）：

| 配置项 | 说明 | 示例 |
|---|---|---|
| `BOOKFLOW_MINERU_KIT` | 可选引擎 MinerU 的 `mineru-kit.exe` 绝对路径（未装不影响默认 RapidOCR） | `D:\mineru\.venv\Scripts\mineru-kit.exe` |
| `BOOKFLOW_OCR_ENGINE` | 默认 OCR 引擎：`auto` / `rapidocr` / `mineru` | `auto` |
| `BOOKFLOW_HOME` | 自定义数据根目录（存放 `runs/` `input/` `dist/`） | `D:\BookflowData` |
| `BOOKFLOW_PYTHON` | 源码启动器（`start-ui.bat` / `bookflow.ps1`）使用的解释器 | `D:\venv\Scripts\python.exe` |
| `BOOKFLOW_MAX_UPLOAD_MB` | WebUI 单次 PDF 流式上传上限（MiB，默认 `2048`） | `4096` |
| `TESSDATA_PREFIX` | 仅使用 Tesseract 作第二 OCR 引擎时的语言包目录 | `C:\tessdata` |

修改 `bookflow.env` 后，重跑 `doctor --json` 或在 WebUI 顶栏点「刷新」即可生效（MinerU 路径实时读取）。

---

## 2. 核心铁律（防静默错误）

| 禁止 | 原因 |
|---|---|
| 用 `ls`/`dir` 判断阶段是否完成 | 目录存在 ≠ 阶段跑完（如 `ocr_text` 可能仅含元数据）；以 `manifest.json` / `status --json` 为准 |
| 自己数 OCR JSON 文件数当覆盖率 | 覆盖率必须对照 `pages/` 页号集合；1 页残桩压住全书会静默丢正文 |
| 手改 `decisions.json` 或 `ocr*/` 页 JSON | 裁决表不可重建；回填必须走 `bookflow.py apply`（含备份、幂等判定与状态回写） |
| 拿 `report.json` 的 `qa.para_issues` 报总数 | 报告内清单有上限（60/40 条）；全量看 `status --json` 的 `qa.recount` |
| 盲目加 `--force` 重跑 OCR | 耗时长且覆盖已有 `ocr/`；先读 `status --json` 的 `next` 与 `why_not` |
| 用 `--new-run` 修局部问题 | `--new-run` 语义是「换一本新书」，会作废旧页图/OCR/报告；产物旧了用 `--force` |

---

## 3. 全流程与单阶段命令

### 3.1 高频快速命令

```powershell
# 1) 环境自检
<py> -X utf8 bookflow.py doctor --json

# 2) 一键全流程（默认生成 tiered 目录 runs/<id> 与 dist/<id>/<书名>__<日期>.epub）
<py> -X utf8 bookflow.py all --work runs/mybook --pdf "D:/books/某书.pdf" `
    --title "书名" --author "作者" --publisher "出版社"

# 先打样前 20 页看排版（残书，仅用于预览）
<py> -X utf8 bookflow.py all --work runs/sample --pdf "D:/books/某书.pdf" `
    --title "书名" --limit-pages 20

# 3) 查看进度与下一步（人读 / 纯 JSON / 全部书目）
<py> -X utf8 bookflow.py status --work runs/mybook
<py> -X utf8 bookflow.py status --work runs/mybook --json
<py> -X utf8 bookflow.py status --all-runs --json

# 4) 单独重排版 / 重打包 / 清理中间产物
<py> -X utf8 bookflow.py md --work runs/mybook --title "书名"
<py> -X utf8 bookflow.py epub --work runs/mybook --title "书名" --author "作者"
<py> -X utf8 bookflow.py prune --work runs/mybook --keep pages,ocr_merged

# 5) 启动本地 Web 工作台（--app 使用独立应用窗口）
<py> -X utf8 bookflow.py ui --app
```

### 3.2 全部 21 个阶段速查

| 分组 | 阶段 | 作用 |
|---|---|---|
| 出书流水线 | `all` | 串联 `render` → `textlayer` → `ocr` → `repair` → `layout` → `md` → `verify` → `audit` → `decisions` → `epub` |
| 出书流水线 | `render` | PDF → 300dpi 灰度 PNG（`work/pages/`） |
| 出书流水线 | `textlayer` | 抽取 PDF 自带文字层（支持 `--text-pages 1-60` 单阶段试抽） |
| 出书流水线 | `ocr` | 主 OCR 识别（RapidOCR PP-OCRv6；或独立环境 MinerU） |
| 出书流水线 | `repair` | 对整页识别退化行与低置信行逐行补识别（MinerU 源自动跳过） |
| 出书流水线 | `layout` | 版面分析标记脚注/书眉/页码/图/表区域（可选增强；MinerU 源自动跳过） |
| 出书流水线 | `md` | 清理、合段、目录分章、脚注配对、形近字修正，产出 `report/book.md` 与 `report.json` |
| 出书流水线 | `audit` | 词表+形近字置换扫描替换型错字，产出 `audit.txt/json` 与对照图 |
| 出书流水线 | `epub` | 打包 EPUB 3.0（三级目录、弹窗脚注、封面与结构自校验）至 `dist/<id>/` |
| 出书流水线 | `prune` | 删除可重建的大体积中间产物（`--keep` 指定保留项；删 `pages` 后重跑 `md` 插图会退化为表格块） |
| 校对与协同 | `verify` | PDF 文字层 × OCR 交叉比对（仅适用于有可用文字层的 PDF） |
| 校对与协同 | `ocr2` | 第二独立 OCR 引擎（Windows 优先零安装 `winocr` → `ocr_win`，否则 `tesseract` → `ocr_tess`） |
| 校对与协同 | `disagree` | 双引擎交叉比对，产出 `han`（进人工队列）与 `symbol`/`align`（诊断） |
| 校对与协同 | `decisions` | 汇总各路候选（`--from disagree|audit|queue|fix|qa|all`）至 `review/decisions.json` |
| 校对与协同 | `review` | 按批切对照图与索引（`--pending`/`--group`/`--by`），或 `--parse` 解析模型回复 |
| 校对与协同 | `judge` | 无头提交裁决、高置信快采（`--accept-confident`）或整组判定（`--group-verdict`） |
| 校对与协同 | `table` | `decisions.json` ↔ 人工填写的 Markdown 表格（`report/decisions.md`） |
| 校对与协同 | `apply` | 将裁决表回填至 OCR 页 JSON（默认 dry-run；支持 `--apply --then layout,md,epub`） |
| 状态与界面 | `doctor` | 环境与依赖自检（`--json`） |
| 状态与界面 | `status` | 唯一状态与下一步入口（`--json` / `--all-runs` / `--check` / `--compare`） |
| 状态与界面 | `ui` | 启动本地 Web 工作台（`--port` / `--no-open` / `--app`，仅监听 `127.0.0.1`） |

### 3.3 高频参数

| 参数 | 取值 / 默认 | 说明 |
|---|---|---|
| `--dpi` / `--procs` | `300` / `5` | 渲染 DPI 与并行进程数 |
| `--device` | `auto` \| `cpu` \| `dml` \| `cuda` | 推理设备（便携包默认 `directml`，无 GPU 自动回退 CPU） |
| `--model` | `small` \| `medium` \| `server` | RapidOCR 模型档位（默认 `small`） |
| `--ocr-engine` | `auto` \| `mineru` \| `rapidocr` | 优先级：显式参数 > `BOOKFLOW_OCR_ENGINE` > `manifest.params` > `auto` |
| `--mineru-tier` | `standard` \| `flash` \| `basic` \| `advanced` | 默认推荐 `standard`（1.2B VLM 帕累托最优，需 ≥6 GB 显存）；`flash`/`basic` 纯 ONNX 省显存；`advanced` 慢且丢原生目录块 |
| `--mineru-ocr-mode` | `terms` \| `ocr` \| `auto` | 默认 `terms`（有文字层核对时仅对含外文/学术术语页跑 MinerU 视觉 OCR；`ocr` 全本视觉 OCR） |
| `--no-clean-typography` | 开关（默认开启清洗） | 关闭无损中文排版清洗（正文汉字间多余单空格、中文半角冒号/逗号/分号及混用括号） |
| `--text-layer` | `verify` \| `only` \| `off` | 默认 `verify`（文字层与 OCR 对账）；`only` 仅抽文字层；`off` 跳过文字层 |
| `--text-pages` | 如 `1-60` | 仅配合 `textlayer` 单阶段试抽 |
| `--ocr-src` / `--ocr-alt` | 子目录名 | 指定主 OCR 源 / 双引擎第二侧目录（相对 `--work`） |
| `--align` | `line` \| `page` | `disagree` 对齐方式（MinerU 源默认 `page`，其余默认 `line`） |
| `--no-layout` | 开关 | `all` 跳过版面分析 |
| `--conservative-fix` | 开关 | 形近字一律只出候选、不直接改写正文 |
| `--limit-pages` | 整数（如 `20`） | 仅处理前 N 页做打样 |
| `--force` / `--new-run` | 开关 | `--force` 重跑已有阶段；`--new-run` 更换同名不同内容 PDF（旧裁决表自动备份不删） |
| `--keep` | 逗号分隔 | `prune` 保留的目录名，如 `pages,ocr_merged` |

### 3.4 选源顺序、纯扫描书与换书守卫

- **选源优先级**：传统引擎为 `ocr_layout > ocr_merged > ocr_text > ocr_fix > ocr`；MinerU 书为 `ocr_merged > ocr_mineru`。
- **纯扫描书**：没有 PDF 自带文字层，`status` 提示 `verify_not_applicable` 属正常现象，不是报错；校对候选改由 `ocr2 + disagree`（双引擎互证）与 `audit`（形近字）提供。
- **换书拦截**：运行时比对 `input.sha256`；同名不同内容的 PDF 若已有产物会中止退出，确认换新书时加 `--new-run`（原 `review/decisions.json` 自动备份至 `work/.backup/decisions/`）。

---

## 4. 人机协同校对闭环

> **分级原则（L0–L3）**：模型只输出「哪一处、用哪个字」的结构化判定，绝不吐出改写后的全文。
> `L0` 脚本确定性规则 → `L1` 看图裁决（每批 20–40 条）→ `L2` 归纳正则规则（高频组 ≥5 次）→ `L3` 人（人名/术语/引文/原书疑似错印）。
> 同一处改判两次会自动升为 `L3` 并设 `conflict_locked=true`，拦截 Agent 覆盖。

### 4.1 汇总候选

```powershell
# 一键：补跑 ocr2（跳过已识别页）+ disagree + 汇总并合并进 review/decisions.json
<py> -X utf8 bookflow.py decisions --work runs/mybook --from all --merge --with-dual

# 或分步执行
<py> -X utf8 bookflow.py ocr2 --work runs/mybook --engine auto
<py> -X utf8 bookflow.py disagree --work runs/mybook
<py> -X utf8 bookflow.py decisions --work runs/mybook --from all --merge
```

### 4.2 检查状态与领取租约

```powershell
<py> -X utf8 bookflow.py status --work runs/mybook --json
```

`status` 退出码：`0` 无阻塞 ｜ `2` 找不到 run ｜ `3` 有阻塞项（必经阶段失败或下一步不可运行）｜ `1` 参数错。
重点读取：`next`、`blocked`、`problems`、`decisions.pending`、`decisions.revision`、`decisions.high_freq_groups`、`decisions.lease`。

多人/多 Agent 并发校对时领取交接锁（租约不推高 `revision`）：

```powershell
<py> -X utf8 lease.py --work runs/mybook status
<py> -X utf8 lease.py --work runs/mybook acquire --owner "agent:assistant" --role agent --ttl 60 --json
<py> -X utf8 lease.py --work runs/mybook extend --token <T> --ttl 60 --json
<py> -X utf8 lease.py --work runs/mybook release --token <T> --json
```

### 4.3 提交裁决（快采 / 批次看图 / 整组 / L2 规则 / 人工表）

```powershell
# A. 高置信快采（先 --dry-run 预览；落盘须带 --base-revision）
<py> -X utf8 bookflow.py judge --work runs/mybook --accept-confident --min-ratio 10 --only eyes --dry-run --json
<py> -X utf8 bookflow.py judge --work runs/mybook --accept-confident --min-ratio 10 --only eyes --base-revision <R> --json

# B. 领一批未裁决对照图（产出 report/review-0001.png 与 .json）
<py> -X utf8 bookflow.py review --work runs/mybook --pending --n 20 --json
# 常用过滤：--group "已→己"  --by agent  --only eyes|noise|all  --list-only  --tiles

# C. 解析模型回复并无头提交（支持 P1 行格式与 JSON 数组）
#    P1 格式示例：
#      1) A 理由
#      2) B 理由
#      3) C 原字是「…」
#      4) 待定 字形模糊
<py> -X utf8 bookflow.py review --parse --sheet runs/mybook/report/review-0001.json --input reply.txt --out parsed.json --json
<py> -X utf8 bookflow.py judge --work runs/mybook --input parsed.json --base-revision <R> --lease-token <T> --actor "agent:assistant" --json

# D. 整组判定（必须带 --base-revision）
<py> -X utf8 bookflow.py judge --work runs/mybook --group-verdict B --group "已→己" --base-revision <R> --json

# E. L2 正则规则（高频组 >=5 次；先干跑预览，落盘加 --apply --base-revision）
<py> -X utf8 decisions.py rule --work runs/mybook --pattern "已经" --replacement "己经" --exclude "自己" --scope decisions
<py> -X utf8 decisions.py rule --work runs/mybook --pattern "已经" --replacement "己经" --exclude "自己" --scope decisions --apply --base-revision <R> --json

# F. 导出人工填写表格（report/decisions.md）并回读
<py> -X utf8 bookflow.py table --work runs/mybook
<py> -X utf8 bookflow.py table --work runs/mybook --import
```

`judge` / `decisions.py rule` 退出码：`0` 成功 ｜ `1` 参数或校验错 ｜ `2` `revision` 或 `lease` 冲突。
命中 `need_line_confirm=true` 的条目，`review --parse` 会自动降级为 `? + L3`，避免盲改错行。

### 4.4 回填、重编与验收对比

```powershell
# 1) 回填前先保存快照
<py> -X utf8 bookflow.py status --work runs/mybook --json > before.json

# 2) 默认 dry-run 预演：检查 apply / already / missing（missing > 0 必须停下来查）
<py> -X utf8 bookflow.py apply --work runs/mybook --json

# 3) 真正落盘并串联重跑下游（MinerU 源会自动跳过 layout）
<py> -X utf8 bookflow.py apply --work runs/mybook --apply --then layout,md,epub --json

# 4) 验收前后差值
<py> -X utf8 bookflow.py status --work runs/mybook --compare before.json --json
```

---

## 5. WebUI 常用接口（人机同场时）

启动：`<py> -X utf8 bookflow.py ui [--port 8800] [--no-open] [--app]`（仅绑 `127.0.0.1`，默认 8765 起递增）。

| 用途 | 方法与路径 |
|---|---|
| 版本与数据根 | `GET /api/version` |
| 环境自检 | `GET /api/doctor` |
| 全局 / 单书状态 | `GET /api/state`、`GET /api/runs/{id}/status` |
| 上传 PDF | `POST /api/upload`（流式落盘，超 `BOOKFLOW_MAX_UPLOAD_MB` 返回 `413`） |
| 导入本机 PDF | `POST /api/probe-local`（传 `pdf_path`，大文件推荐） |
| 读取 / 提交裁决 | `GET /api/runs/{id}/decisions?only=eyes`、`POST /api/runs/{id}/decisions`（必带 `base_revision`，冲突返回 `409`） |
| 人工重绑 / 查整页行 | `POST /api/runs/{id}/decisions/relocate`、`GET /api/runs/{id}/page-lines?page=p-021.png` |
| 批量快采 / 整组裁决 | `POST /api/runs/{id}/decisions/batch` |
| L2 规则预览 / 应用 | `POST /api/runs/{id}/rule/preview`、`POST /api/runs/{id}/rule/apply`（需 `base_revision` + `confirm: true`） |
| 回填预览 / 执行 | `POST /api/runs/{id}/apply/preview`、`POST /api/runs/{id}/apply`（需 `confirm: true`） |
| 目录覆盖 / 脚注绑定 | `POST /api/runs/{id}/toc/override`、`POST /api/runs/{id}/notes/bind` |

> 收到 HTTP `409` 时不要直接换新 `revision` 重交旧判定，必须重新拉取清单再判断。

---

## 6. 常见问题与排障速查

| 现象 | 原因 | 处理 |
|---|---|---|
| `ModuleNotFoundError: rapidocr` / `jieba` | 用错了 Python 解释器 | 跑 `doctor --json` 看 `python`；便携包改用 `.\Bookflow-CLI.bat` 或 `runtime\python\python.exe` |
| 控制台报 `UnicodeEncodeError` | Windows 默认非 UTF-8 编码 | 命令加 `-X utf8` 或设 `PYTHONUTF8=1` |
| 便携包无独显或 DirectML 报错 | 驱动不支持 DML / 无可用 GPU | 加 `--device cpu` 运行 |
| 提示「找不到可选引擎 mineru-kit」 | MinerU 为可选独立环境，未安装不影响默认 RapidOCR | 如无需 MinerU 直接忽略；如需启用，复制 `bookflow.env.example` 为 `bookflow.env` 并填入 `BOOKFLOW_MINERU_KIT=...` |
| `status` 报 `verify_not_applicable` | 纯扫描书没有 PDF 文字层 | 不是故障；改用 `ocr2 + disagree` 与 `audit` 产候选 |
| `judge` / `rule` 退出码 `2` 或 HTTP `409` | `revision` 过期或租约冲突 | 重新拉取最新清单再判断，禁止盲目重交 |
| `apply` 预演出现 `missing` / `no_y0` | 坐标漂移或条目未定位 | 在 WebUI 用整页图 `/decisions/relocate` 重绑或标记失效，勿强行覆盖 |
| `POST /api/upload` 返回 `413` | PDF 超过 `BOOKFLOW_MAX_UPLOAD_MB` | 改用 `POST /api/probe-local` 传本机路径，或在 `bookflow.env` 调大上限 |
| 找不到 `runs/` 目录 | 便携模式默认存入 `data\runs\`（只读目录退回 `%LOCALAPPDATA%\Bookflow\runs\`） | 跑 `doctor --json` 或 `GET /api/version` 查看实际 `data_root` |
