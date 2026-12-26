# bookflow WebUI API 契约（v1，已冻结）

> 本文件是**前后端唯一的接口约定**。后端按它实现，前端按它消费。
> 改动必须先改这里，再改两端。
> 服务只绑 `127.0.0.1`，默认端口 8765（占用则递增）。

## 0. 运行方式

```powershell
python bookflow.py ui            # 起服务并打开浏览器
python bookflow.py ui --port 8800 --no-open
start-ui.bat                     # Windows 一键启动（优先 BOOKFLOW_PYTHON / runtime\python / .venv / venv，自动注入内置 poppler）
.\bookflow.ps1 ui                # PowerShell 入口（同样自动探测解释器与内置运行时，可透传任意子命令）
```

前端是**纯静态文件**（`webui/static/`），由后端在 `/` 直接托管：
无构建步骤、无 CDN、无 npm 依赖、可离线。用原生 ES module + fetch + EventSource。

## 1. 通用约定

- 所有响应 `application/json; charset=utf-8`，字段名 snake_case。
- 出错统一返回 HTTP 4xx/5xx + `{"error": "人话原因", "detail": "可选"}`。
- 路径参数里的 run id 是 `runs/<book-id>` 的目录名，或仓库根工作目录的名字
  （见 `GET /api/runs` 返回的 `id`）。前端**不要**自己拼路径。
- 时间一律 ISO8601 本地时间字符串。

## 2. 运行与预设

### GET /api/state
一次拿全，页面首屏只发这一个请求。

```json
{
  "version": "bookflow-webui/1",
  "cwd": "E:\\workspace\\bookflow",
  "presets": [
    {"id": "scan", "name": "扫描本", "description": "没有可用文字层，全程 OCR；形近字只出候选不自动改", "builtin": true,
     "params": {"text_layer": "off", "conservative_fix": true, "clean_typography": true, "mineru_tier": "standard", "mineru_ocr_mode": "auto", "no_layout": false}},
    {"id": "modern", "name": "带文字层书籍", "description": "文字层可用：抽出来与 OCR 交叉验证，正文用文字层", "builtin": true,
     "params": {"text_layer": "verify", "conservative_fix": false, "clean_typography": true, "mineru_tier": "standard", "mineru_ocr_mode": "auto", "no_layout": false}},
    {"id": "sample", "name": "前 20 页极速打样", "description": "只渲染前 20 页，几分钟出一本样书给排版预览", "builtin": true,
     "params": {"text_layer": "verify", "conservative_fix": false, "clean_typography": true, "mineru_tier": "standard", "mineru_ocr_mode": "auto", "no_layout": false, "limit_pages": 20}}
  ],
  "runs": [
    {
      "id": "run-lacan",
      "path": "run-lacan",
      "layout": "flat",
      "title": "拉康式主体：在语言与享乐之间",
      "pages": 310,
      "has_epub": true,
      "epub_name": "拉康式主体：在语言与享乐之间.epub",
      "pending_decisions": 2380,
      "total_decisions": 2400,
      "active_job": null,
      "last_job": null,
      "stages": [
        {"stage": "render", "status": "ok", "at": "2026-11-15T20:41:03", "count": 310,
         "detail": "", "can_run": true, "why_not": ""}
      ],
      "progress": {"done": 7, "total": 9, "percent": 77.8, "current": "epub"}
    }
  ],
  "runnable": ["all", "render", "textlayer", "ocr", "ocr2", "repair", "layout", "md", "verify", "audit", "disagree", "decisions", "epub"]
}
```

- `layout`：`"tiered"`（`work/ report/ review/` 三层）或 `"flat"`（旧的单层 `pages/ out/`）。
- `stages`：**固定顺序** `render,textlayer,ocr,repair,layout,md,verify,audit,epub`；
  状态取 `ok | degraded | failed | skipped | missing`；`missing` 表示还没跑。
  未运行阶段的 `count` 为 `null`（不伪造 `0`）；已标 `ok` 的计数型阶段若 manifest 缺 `count`，由 `runs.stage_list()` 自动回退磁盘实际页数。
- `can_run` / `why_not`：**现在**点「运行/重跑」会不会当场失败，以及跑不了的人话理由。
  它与 `status` 正交——`status=ok` 也可能 `can_run=false`（产物齐全，但源 PDF 已不在本机，
  重跑必然失败；实测四本书的 `render` 都是这种）。判据在 `runs.stage_runnable()`：
  纯文件系统检查、绝不抛异常，因为 `/api/state` 会对每本书、每个阶段调它。
  前端必须给每一行都画操作入口，并把 `why_not` **写在行内**（只放 tooltip 等于没写）。
- `pending_decisions`：`decisions.json` 里未失效（排除 `status == "invalid"`）且 `verdict == "?"` 的条数（同源 `is_active_pending`）；没有裁决表时为 0。
- `total_decisions`：`decisions.json` 总条数；没有裁决表时为 0。

### GET /api/presets · POST /api/presets · DELETE /api/presets/{id}
管理内置方案与用户自定义命名方案（持久化于 `<data_root>/presets.json`）：
- `GET /api/presets`：返回 `{"presets": [...]}`（内置项 `builtin: true`，自定义项 `builtin: false`）。
- `POST /api/presets`：传入 `{"name": "方案名", "description": "可选说明", "params": {...}}`（可选 `id`，留空自动生成 `custom-xxxxxx`）；校验参数合法性并原子写盘，返回 `{"preset": {...}, "presets": [...]}`（非法参数或试图覆盖内置 ID 返回 `400`）。
- `DELETE /api/presets/{id}`：删除指定自定义方案，返回 `{"deleted": "<id>", "presets": [...]}`（内置方案返回 `400`，不存在返回 `404`）。
- `POST /api/runs` 的 `preset` 字段支持 `"scan"` / `"modern"` / `"sample"` / `"custom"` 及任意已保存自定义方案 ID。

### GET /api/version
返回应用版本、当前数据根、代码根、数据目录模式与上传上限：
`{"app_version": "1.0.4", "api_version": "bookflow-webui/1", "data_root": "...", "code_root": "...", "data_mode": "dev|portable|env|user|user_fallback", "max_upload_mb": 2048}`。

### GET /api/doctor
返回环境自检结果（直接转发 `status.doctor()`）：`{ok, missing, missing_required, items, blocked_stages, python, python_version, app_version, data_root, data_mode, onnx_backend}`。

### POST /api/probe-local
校验本机 PDF 路径（不上传文件体到内存）。请求体 `{"pdf_path": "D:/books/a.pdf"}`，返回：
`{"path": "D:\\books\\a.pdf", "pages": 310, "meta": {"title": "...", "author": "...", "publisher": "..."}}`。
缺少 `pdf_path` 或扩展名非 `.pdf` 返回 400；文件不存在返回 404。

### GET /api/runs/{id}/status
返回单本书的状态汇总（直接转发 `status.book_status(root, repo=ROOT)` 并附加 `active_job` / `last_job` 快照，结构与 `bookflow.py status --json` 一致）。`GET /api/state` 的 `runs[]` 每项同样附带 `active_job` / `last_job`。

### POST /api/upload
`multipart/form-data`，字段名 `file`（PDF，支持可选 `book_id` 文本字段）。**流式分块落盘**到 `input/<book-id>/source.pdf` 并同步校验 `%PDF-` 文件头与计算 SHA-256（避免大扫描书打爆内存）。
可通过环境变量 `BOOKFLOW_MAX_UPLOAD_MB` 调整上限（默认 `2048` MiB）；超限返回 `413`（附 `Connection: close`，服务端先半关闭写端再限时排空未读请求体以避免客户端出现 TCP RST），非 multipart 或非 PDF 文件返回 `400`。

```json
{"upload_id": "lacan", "path": "input/lacan/source.pdf", "pages": 310,
 "meta": {"title": "拉康式主体", "author": "", "publisher": ""},
 "replaced": false}
```

`pages` 用 `pdfinfo` 读，读不到时为 `null`。`meta` 从 PDF 元信息尽力猜，全空也要返回。

`replaced`：这个 `upload_id` 之前已经有**内容不同**的 PDF（同名重传）。
前端必须把这件事说出来——run 目录里留着的是上一本书的页图/文字层/OCR，
真跑起来会被 `bookflow.guard_pdf_identity()` 拦下（见 README「换书」一节）。

### POST /api/runs
起一个新 run 并开始跑流水线。

请求体：
```json
{"pdf_path": "input/lacan/source.pdf", "book_id": "lacan",
 "preset": "modern", "title": "拉康式主体", "author": "", "publisher": "",
 "stages": ["all"], "params": {"ocr_engine": "auto", "dpi": 300, "device": "auto", "model": "small"}}
```

- `book_id` 支持中文/Unicode 字母数字与 `._-`（`runs.is_valid_id()`），禁止首尾点、空格、路径分隔符、Windows 非法字符与保留设备名（`CON`/`PRN`/`AUX`/`NUL`/`COM1-9`/`LPT1-9`）；`pdf_path` 可以是 `upload_id` 生成的路径，也可以是绝对路径。
- `params.ocr_engine` 支持 `auto` / `mineru` / `rapidocr`（非法值返回 `400`），重跑阶段自动从 `manifest.params` 恢复。
- `params.mineru_tier` 支持 `standard`（推荐默认，1.2B VLM 帕累托最优，需 ≥6 GB 显存）/ `flash`（纯 ONNX 极速）/ `basic`（纯 ONNX + 公式/表格）/ `advanced`（两阶段 VLM，慢且丢原生目录块）；非法值返回 `400`，重跑阶段自动从 `manifest.params` 恢复。
- `params.mineru_ocr_mode` 支持 `auto`（默认，沿用 MinerU 默认行为）/ `ocr` / `terms`（非法值返回 `400`）。
- `params.clean_typography` 为布尔值（默认 `true`，无损中文排版清洗；传 `false` 时命令行附加 `--no-clean-typography`）。
- `stages`：默认 `["all"]`；也可以传子集如 `["render","ocr","md"]` 逐段跑。
- 返回 `{"run_id": "lacan", "job_id": "job-1", "resolved": {"text_layer":"verify", ...}}`
  —— `resolved` 是把 preset 与显式 params 合并后的**最终生效参数**，
  前端必须在「审批」步骤把这整份原样展示给人看。

### POST /api/runs/{id}/stages/{stage}
只跑某个阶段或续跑全流程（`stage ∈ all|render|textlayer|ocr|ocr2|repair|layout|md|verify|audit|disagree|decisions|epub`）。当 `stage=all` 时缺源 PDF 返回 `400`；默认 `force=false` 自动断点续跑剩余阶段，传 `force=true` 从头重跑全部。请求体 `{"params": {...}, "pdf": "...", "title": "..."}`（顶层或 `params` 均可带 `ocr_engine`、`from_`/`from`、`merge`、`with_dual`、`ocr_alt`、`ocr_src`、`only`、`out`、`pages`、`dst`、`lang`、`psm`、`tessdata`、`limit_pages`、`force`），**可空**。其中 `stage=decisions` 带 `with_dual=true` 时透传 `--with-dual`，按 `ocr2 → disagree → decisions` 多阶段串联执行并推进 SSE 进度。

```json
{"job_id": "job-7", "resolved": {"text_layer": "off", "dpi": 300},
 "argv": ["bookflow.py", "md", "--work", "...", "--text-layer", "off", "--dpi", "300"]}
```

- **参数一律从 manifest 恢复，请求体只是覆盖**。`build_argv()` 会在 `limit_pages > 0` 时透传 `--limit-pages <N>`（使 `sample` 预设真正在流水线生效）。重跑界面上没有参数表单，前端发的就是
  空对象；如果后端直接用请求参数，命令会退回命令行默认值，同一本书的重排结果和上一次
  不一样（实测：任务用 `text_layer=off` 跑的书，重跑 `md` 变成默认 `verify`，OCR 源从
  OCR 结果悄悄换成文字层）。恢复的字段见 `server.RERUN_PARAM_KEYS`。
- 源 PDF 与书名/作者/出版社同样从 manifest + `input/<id>/source.pdf` 恢复：
  `render/ocr/textlayer` 没有 `--pdf` 会当场 `sys.exit`，而界面上无处填它。
- 返回里的 `resolved` / `argv` 就是**这次真正要跑的东西**，前端可原样展示。
- 每次起作业都会把这条命令追加进 `<run>/work/commands.jsonl`（WebUI 与 CLI 同格式）。
  `manifest.params` 记的是归一后的字段集合，看不出这次带的是 `--force` 还是 `--new-run`，
  排查「为什么这次和上次不一样」时看这一行。

### POST /api/runs/{id}/abort
安全中断当前 job（后端调 `kill_tree`，清理整棵子进程树）。返回 `{"ok": true}`。

## 3. 作业流（SSE）

### GET /api/jobs/{job_id}/stream
`text/event-stream`。连接后**先补发最近 200 行日志**，再持续推送。

四种事件：

```
event: log
data: {"t":"2026-11-18T11:41:03","stage":"ocr","line":"  页 12/310"}

event: stage
data: {"stage":"ocr","status":"running","percent":12.3,"eta_seconds":120,"page":38,"total":310}

event: done
data: {"stage":"ocr","status":"ok","rc":0,"elapsed":183.2}

event: job
data: {"job_id":"job-1","status":"done","rc":0}
```

`done` 之后连接关闭。前端 `EventSource` 断开即视为终态（除非主动 abort）。
多阶段作业（`all` 与 `apply --then ...`）会通过 `Job.stage_transition_hint()` 随日志行单调推进 `cur` 与 `stage` SSE 事件；结束上一阶段时保留 `page`/`total`。`StageProgressParser` 同时解析常规页进度与 `预计剩余` ETA 以及 MinerU 多窗口/tqdm 子阶段进度，`Hub._run()` 另以轻量磁盘轮询补齐 `pdftoppm` 等无 stdout 进度阶段的实时 `page`/`total`/`percent`（`--force` 重跑下仅计入本阶段开始后的新文件）。

### GET /api/jobs/{job_id}
非流式状态：`{"job_id":"job-1","status":"running|done|failed|killed","rc":0,"lines":120}`。

## 4. 裁决（核心）

### GET /api/runs/{id}/decisions?only=eyes
`only` ∈ `eyes|noise|all`，默认 `eyes`。

```json
{
  "total": 1515, "pending": 716, "revision": 2,
  "lease": {"present": true, "active": true, "expired": false,
            "owner": "agent:claude", "role": "agent", "token": "9f2c…",
            "since": "2026-11-28T23:10:00", "expires": "2026-11-29T00:40:00",
            "ttl_minutes": 90, "keys": ["p-021.png@1436.3"], "remaining_seconds": 5412},
  "stats": {"A": 505, "B": 294, "C": 0, "?": 716},
  "source": {"a": "ocr_fix", "b": "ocr_tess",
             "a_engine": {"producers": {"rapidocr-repair 3.10.0": 8}},
             "b_engine": {"producers": {"tesseract 5.4.0": 8}}},
  "unlocated": [ {"key":"p-088.png@?#7","page":"p-088.png","suggestion":"自白→自日",
                  "why":"…","need_line_confirm": true} ],
  "groups": [
    {"group": "已→己", "count": 60, "verdict": "", "note": "",
     "items": [
       {"key":"p-021.png@1436.3","page":"p-021.png","y0":1436.3,
        "A":"他者的欲望…像自已一样的小他者，","B":"他者的欲望…像自己一样的小他者，",
        "verdict":"","replacement":null,"status":"pending",
        "note":"audit 词表建议 已→己；需看图确认",
        "diff":[{"op":"replace","a":"已","b":"己"}],
        "occ":{"line":9,"col":22,"ordinal":1,"total":2},
        "need_line_confirm": false,
        "by": "人:小王", "at": "2026-11-28T22:41:07",
        "level": "L1", "history": [], "conflict_locked": false,
        "crop_url":"/api/runs/run-lacan/crop?page=p-021.png&y0=1436.3",
        "page_url":"/api/runs/run-lacan/page?page=p-021.png"}
     ]}
  ],
  "collab": {"total": 1515, "actors": {"unjudged": 716, "machine": 799, "agent": 0, "rule": 0, "human": 0},
             "levels": {"L0": 0, "L1": 1515, "L2": 0, "L3": 0},
             "l3_pending": 0, "escalated": 0, "need_line_confirm": 0,
             "high_freq_groups": []}
}
```

- `groups` 按条数降序，`unlocated` 永远单独给、永远排在最前（`groups` 里不含它们）。`status == "invalid"` 的失效条目已从 `groups`、`unlocated`、`pending` 与 `kind_counts` 中剔除，仅保留在裁决表及 `stats` 中供审计。
- `diff[].op` ∈ `equal|replace|insert|delete`。任一侧为空（如 QA 低置信/可疑短行无 `B` 候选）时，`diff` 固定返回 `[]`，前端不渲染伪全行删除线并隐藏空白 `B` 框、禁用「采用 B」（仅保留「采用 A」与「自行输入」）；`make_table.group_of()` 将其归为 `QA 低置信行` / `QA 可疑短行` / `待人工核对（无建议）` / `待人工核对（无原文）`，不混入 `high_freq_groups`。
- **`revision` 是并发基线**：前端提交时必须原样带回（见 POST）。
- **`lease` 是「现在谁在改」**（见下面「租约」小节）：`active: true` 时校对页必须把持有者、
  `expires` 与 `keys` 显示出来并**禁用提交**（否则用户敲完几十条才在提交时吃 409）。
  `expired: true` 表示上一个持有者已超时——此时可以照常提交（过期等于无人持有），
  但要提示「agent:claude 的租约已于 00:40 超时」，让人知道对面可能是崩掉的进程。
  没有裁决表时（`missing: true`）这个键仍然存在，值为 `state({})` 的空形状，前端不必判 undefined。
- `source` 是这份队列**是哪两个引擎**对出来的（由 `disagree.py` 落盘）：`a_engine`/`b_engine` 里
  是 `{producer 描述: 命中页数}` 与 `{engine 参数字典: 次数}`。界面上要显示「A 侧 X ｜ B 侧 Y」——
  人判之前必须先知道这两个候选是谁读出来的。
- `occ` 表示「这一条是同一行里的第几处」（`total > 1` 时界面显示「本行第 N 处 / 共 M 处」）。
- `by` / `at` 是归属：谁判的、什么时候判的。**没有判过的条目是空串**（不是 `null`），
  界面对空串不显示即可。它们只在真正改变了 `verdict`/`replacement` 时写入，没变的条目
  保留原值——这套字段让「同一处被改了两次」这条停止条件第一次变得可执行
  （`PROMPTS.md` 的停止条件，此前因为文件里没有任何归属信息而无法落地）。
- **`need_line_confirm: true` 的条目必须禁用一键 A/B**：机器认不出是哪一处，只允许整行输入。
  只禁按钮不够，键盘快捷键也要在同一处拦住。

### POST /api/runs/{id}/decisions
提交裁决。**这是审批动作**，只允许在用户确认后调用。

```json
{"base_revision": 2,
 "lease_token": "9f2c…",
 "actor": "人:小王",
 "updates": [{"key":"p-021.png@1436.3","verdict":"B"},
             {"key":"p-031.png@994.0","verdict":"C","replacement":"整行原文改好后的完整一行"}]}
```

返回：

```json
{"changed": 4, "skipped": 21, "errors": [], "revision": 3,
 "escalated_l3": [], "confirm_rate": 0.8, "remaining_pending": 712, "stop_hints": []}
```

- 请求体可选 `force_l3: true`：人工核定后覆盖已因两次改判锁定的 `conflict_locked` 条目；未带此标志且尝试覆写 L3 锁定条目时返回 400（整份不写盘）。
- **谁是"人"是白名单，不是黑名单**：只有 `actor` 以 `人:` / `human:` 开头，或当前活跃租约的 `role == "human"`，才算人；其余（包括缺省的 `webui` / `cli` / `rule:l2`，以及任何认不出的署名）**一律按 agent 处理**。方向不能反过来——默认当人等于给所有匿名写入者发人的权限，而 `conflict_locked` 存在的前提正是"除人以外谁都不能再改"。
- 每次对已有归属（或已回填状态）的条目变更判定时自动向条目 `history[]` 追加旧判定；当 `history` 达 2 条时自动升级为 `level: "L3"`、`conflict_locked: true`。`escalated_l3` **只在首次升级那一次**返回（升级是事件，不是状态：锁定之后每次改动 history 都会继续变长，按长度重复上报会让调用方以为又新锁了一批）。

- `lease_token` **可选**：有活跃租约时必须带上 `/lease` 拿到的那个 token，否则 409。
  没有活跃租约时带不带都一样——不带 token 且没人持锁的行为与加租约之前**一字不差**，
  老前端与旧脚本不用改一个字（这是硬约束，不是懒惰）。
- `actor` **可选**：归属标记，只在真正改了 `verdict`/`replacement` 的条目上写进 `by`。
  有活跃租约时优先用租约的 `owner`（这批活是它领的），其次用 `actor`，都没有时写 `"webui"`。
  `at` 是本地 ISO 秒级时间。**没变的条目保留原来的 `by`/`at`**——那是历史，抹掉等于伪造审计记录。

- **`base_revision` 必填**：必须是拉取清单时拿到的那个 `revision`。缺了直接 400——
  把「没带」当成「不设防」是唯一能绕过并发保护的姿势，而绕过它的人恰恰不知道有这层保护。
- 与磁盘不一致 → **409** 且一个字节都不写（`detail` 里带 `revision 2 -> 5`）。
  租约冲突同样是 409，但 `detail` 是 `持有者：agent:claude`——两种 409 的处置动作不同（刷新重提
   vs 等/超时/接管），必须能从响应里分辨出来，不能糊成一句「冲突」。判断顺序是**先 revision 后租约**：
  revision 不一致时整个视图都是旧的，那时报「谁在改」给的是一个可能已经过时的答案；刷新之后
  租约自然跟着更新，再判它才有意义。（`lease.acquire` 里是同一个顺序，同一套语义不写两遍。）
  这是用来挡「人打开页面后 AI 提交了一批结果、人再提交旧页面里的结果」的：
  整批拒绝而不是逐条合并——两边都改过同一条时该由人决定谁对，不该由代码替人挑一边。
- 前端收到 409 **不许清空本地未提交的判定**（人刚敲的几十条不能因为一次冲突就消失），只提示刷新后重提。
- 校验失败（key 不存在、C 缺 replacement、B/C 缺 y0、空 B 候选判 B）→ 400，`errors` 里逐条说明，**一个字节都不写**。

### 租约：谁在改这本书的裁决表

`revision` 闸门解决的是「同时写」的原子性：不一致就 409、一个字节不写。但它回答不了
**现在谁在改**——人打开校对页、agent 同时在跑批，双方各拿一次 409 再各自刷新重试，
形成拉锯；而且没人知道对面是谁、还要多久、改哪一批。

租约是 `decisions.json` 顶层的一个**可选**块（`lease.py` 负责读写）：

```json
{"owner": "agent:claude", "role": "agent", "token": "9f2c…",
 "since": "2026-11-28T23:10:00", "expires": "2026-11-29T00:40:00",
 "ttl_minutes": 90, "keys": ["p-021.png@1436.3"],
 "took_over_from": "人:小王"}
```

| 字段 | 说明 |
|---|---|
| `owner` | 自由字符串（`人:小王` / `agent:claude`），**只做展示与比对，不做鉴权**。 |
| `role` | `human` 或 `agent`。不是权限模型，只是让界面能说「agent 正在处理」而不是「某人」。 |
| `token` | 领取/续期/释放/提交时用它证明「锁在我手上」。 |
| `since` / `expires` | 本地 ISO 秒级。`expires` 早于现在 = 过期 = 无人持有。 |
| `ttl_minutes` | 领取时给的时长；`extend` 不传 `ttl` 时沿用它，绝不悄悄涨成默认 90。 |
| `keys` | 可选，本批要动的 key 列表（agent 领一批活时填），用于「这一批归谁」。 |
| `took_over_from` | 只在发生过抢占（`force`）时出现，记原持有者。 |

三条语义，每条都对应一个真实的失败姿势：

1. **缺 `lease` 块 = 加租约之前的行为，一字不变。** 仓库里三本旧书的裁决表都没有这个块，
   它们必须照旧可读可写可回填——所以所有读写路径都不许把这个键当成必需。
2. **租约不推动 `revision`。** `revision` 的语义是「裁决**内容**被改过几次」。领一次锁就
   推一格的话，所有开着的校对页立刻失效，而这正是租约要消除的拉锯。（实现上靠 `write()`
   的 `_decision_signature` 天然成立，但它是一条**约定**，所以有回归用例钉着。）
3. **过期租约 = 无人持有，但 `expired: true` 与原持有者要如实报出来。** 直接当「没有租约」
   会让人以为从来没人锁过，看不出「上一个 agent 卡住了」；而从文件里删掉它则会让「谁曾经
   锁住这本书」这条复盘证据消失。它在下一次 acquire/release 时才被覆盖。

### GET /api/runs/{id}/lease
```json
{"lease": {"present": true, "active": true, "expired": false,
           "owner": "agent:claude", "role": "agent", "token": "9f2c…",
           "since": "2026-11-28T23:10:00", "expires": "2026-11-29T00:40:00",
           "ttl_minutes": 90, "keys": [], "remaining_seconds": 5412},
 "revision": 2}
```

- `present`：文件里有 lease 块（哪怕已过期）；`active`：`present` 且还没到 `expires`；
  `expired`：`present` 且已到（**或 `expires` 坏掉**——坏字段按过期处理，否则一个笔误
  就把这张表永久锁死）。`active` 不在最初的字段清单里，但 `status.py` 已经在读它，
  而且「过期不拦人」这条语义只有靠它才说得清。
- 多一个字段 `took_over_from` 时**只在发生过抢占（force）时出现**——没有这个键表示没人抢过，
  而不是"不知道谁抢过"。`state()` 对老文档不补空键，所以字段集合会随文档变。
- 没有裁决表时 **404**（租约住在裁决表顶层，无处可写），`error` 里说清先跑 `decisions` 阶段；
  **文件在但 JSON 坏了是 500**（去查损坏原因）——都说成"找不到"会让人去重跑一个已经把文件
  写坏了的阶段，而重跑会覆盖掉那份损坏证据。
  这与「没有租约」又是两件事：没有裁决表是 404，没有租约是 200 + `present: false`。

### POST /api/runs/{id}/lease
```json
{"owner": "agent:claude", "role": "agent", "ttl_minutes": 60,
 "keys": ["p-021.png@1436.3"], "base_revision": 2, "force": false}
```

成功 **200**：`{"token": "9f2c…", "lease": {…同上…}, "revision": 2}`（`revision` 不变）。

- `owner` 必填（空 -> 400）；`role` 只能是 `human|agent`；`ttl_minutes` 缺省 90，必须 > 0。
- `base_revision` 可选：给了就必须与磁盘一致，否则 409（`kind=revision`）。它的用途是
  「别在过期视图上领锁」——不是防并发写，那是 `/decisions` 的事。
- 活跃租约存在且 `owner` **不同** -> 409（`kind=lease`），`detail` 是 `持有者：agent:claude`。
- `force: true` 才可抢占，并把原持有者记进 `lease.took_over_from`——人接管卡住的 agent 用这条。
  `force` **不**绕过 `base_revision`：抢占是「接管卡住的人」，不是「我的视图过期了」的免责。
- 同一 `owner` 再调一次 = **续期**，`token` 保持不变。换 token 会让正在跑的 agent 手里那枚
  立刻失效，于是它自己把自己锁在门外（它每批活开始前都会 acquire 一次）。

### DELETE /api/runs/{id}/lease
请求体 `{"token": "9f2c…"}`。成功 200 `{"token": "", "lease": {present:false,…}, "revision": 2}`。

- token 不匹配 -> 409；**没有租约** -> 200 + `{"ok": false, "reason": "..."}`，不算异常
  （重复释放是安全的，脚本不必特判）。
- 只有这条路能真正从文件里删掉租约。`decisions.write()` 默认「磁盘上有就沿用」，
  防止回填/decisions 重跑这类无关写盘把别人正持有的锁静默删掉。

### GET /api/runs/{id}/collab
返回当前裁决表的协同分布、`levels`、多次改判升级统计及高频错字对（`>=5` 次且含待裁决，供 L2 规则归纳）：

```json
{"missing": false, "revision": 2, "lease": {…},
 "collab": {"total": 1515, "actors": {…}, "levels": {…},
            "l3_pending": 0, "escalated": 0, "need_line_confirm": 0,
            "high_freq_groups": [{"group": "已→己", "total": 23, "pending": 19, "samples": […]}]}}
```

### POST /api/runs/{id}/decisions/batch
批量校对快捷动作（薄转发到 `decisions.accept_confident()` / `decisions.apply_group_verdict()`）：
- `{"action": "accept_confident", "min_ratio": 10.0, "only": "eyes", "dry_run": true|false, "confirm": true, "base_revision": 2, "lease_token": "...", "actor": "rule:confident"}`：
  `dry_run=false` 时必须带 `confirm: true` 与 `base_revision`。
- `{"action": "group_verdict", "group": "已→己", "verdict": "A|B", "only": "eyes", "confirm": true, "base_revision": 2, "lease_token": "...", "actor": "人:小王"}`：
  必须带 `confirm: true` 与 `base_revision`，跳过 `conflict_locked` / `need_line_confirm` / `L3` 条目。并发/锁冲突均返回 409。

### POST /api/runs/{id}/decisions/relocate

在校对页（未定位条目）或写回预览中人工指定行或标记失效。请求示例：

```json
{"key":"p-021.png@1436.3","action":"rebind","page":"p-021.png","y0":1452.5,"text":"当前行原文","base_revision":2,"actor":"人:小王"}
```

- `rebind` 必须提供数值 `y0`，可选提供 `page`（`p-NNN.png`，支持跨页补坐标），重算 `page@y0` 主键（冲突时追加 `#2`、`#3` 等），清除 `need_line_confirm`，状态恢复为 `pending`。点选候选行时传入该行的 `text`：原 `A` 为空时直接补齐为 `A`，否则若与原 `A` 不同记录为 `bound_text` 供坐标命中时整行核对。
- `invalidate` 只需 `key`、`action` 和 `base_revision`。状态变为 `invalid`，回填计入 `skip`，且不再出现在待校对/未定位列表中。

两种操作均只写裁决表，记录 `by/at/history` 并递增版本。成功返回 `{ok:true, revision, entry, conflict:null, error:null}`，下一次操作使用新主键和新版本。`actor`、`lease_token` 可选，持锁时按租约署名；参数错误返回 400，版本或租约冲突返回 409，须重新读取预览再确认。

### POST /api/runs/{id}/rule/preview
**干跑** L2 正则规则（自动跳过 `need_line_confirm`、`conflict_locked` 与已裁决条目；命中 `exclude` 单独统计）。请求体 `{"pattern":"已经","replacement":"己经","exclude":"自己","group":"已→己","only":"eyes","scope":"decisions|book"}`：
- `scope="decisions"`（默认）：作用于裁决表 `A` 侧原行；
- `scope="book"`：通过 `bookflow.ocr_dir()` 扫描全书 OCR 行并按 `exclude` 过滤。
返回 `matched/excluded/excluded_sample/skipped_reasons/items/revision`。

### POST /api/runs/{id}/rule/apply
批量将预览后的 L2 规则写入 `decisions.json`（不直接改 `book.md` 或页级 JSON）。请求体需带 `base_revision` 与 `confirm: true`（可选 `lease_token` / `actor` / `scope="decisions"|"book"`），并发/锁语义与 `POST /decisions` 一致。当 `scope="book"` 且有改动时追加记录到 `<review_dir>/book_rules.json`。

`base_revision` 是**硬约束**（`decisions.apply_rule()` 内部也拒绝 `None`）：一批规则动辄几十上百条，拿过期视图应用会把期间别人的裁决整片覆盖。`preview` 的 `items` 只回前 50 条便于弹窗展示，**`matched` 才是真正会写入的条数**——两者不一致时以 `matched` 为准。

### GET /api/runs/{id}/crop?page=p-021.png&y0=1436.3&height=70
按行 y 坐标从 `pages/p-021.png` 裁一条高分辨率切片（上下各留 8px 视觉留白）。
返回 `image/png`。`height` 缺省按行高，可给上限。

### GET /api/runs/{id}/page?page=p-021.png
整页原图，`image/png`。可选 `box=x0,y0,x1,y1` 只取一块。

### GET /api/runs/{id}/page-lines?page=p-021.png[&src=ocr_fix]

只读，按页内原顺序返回全部 OCR 行。默认选源与写回预览一致，`src` 可指定工作区内的 OCR 目录。页名格式错误返回 400，找不到对应页返回 404。

```json
{"page":"p-021.png","src":"ocr_fix","lines":[{"y0":1452.5,"text":"当前行原文","region":"text"}]}
```

### POST /api/runs/{id}/apply/preview
**干跑**，不写盘。返回回填计划：

```json
{"revision":2,"src":"ocr_fix","counts":{"apply":1,"already":0,"missing":1,"skip":3,"text_fallback":0},
 "items":[{"kind":"apply","key":"p-020.png@120","old":"…已…","new":"…己…","reason":"","matched_by":"y0"},
          {"kind":"missing","key":"p-021.png@1436.3","page":"p-021.png","y0":1436.3,
           "A":"原文","want":"目标","old":"","new":"目标","reason":"原坐标附近无行",
           "diag":{"code":"y0_miss","causes":["该页可能已重新布局"],
                   "candidates":[{"y0":1452.5,"text":"当前行原文","sim":0.5714,"dist":16.2}]}}]}
```

`items` 包含全部 `missing` 及最多 20 条已定位样本。`matched_by=y0` 表示按坐标命中；`matched_by=text` 表示按同页未占用行中的唯一目标或唯一原文精确命中。`counts.text_fallback` 是后者的总数，已计入 `already` 或 `apply`。

`diag.code` 为 `no_page`（缺页）、`no_y0`（无坐标）、`y0_miss`（坐标附近无可用行）或 `text_mismatch`（原文变化）。`causes` 列出可能原因。`candidates` 最多 3 行，按与 `A` 的相似度 `sim` 降序、坐标距离 `dist` 升序排列，原坐标未知时距离为 `null`。相似度仅用于人工选行。

### POST /api/runs/{id}/apply
真正回填并重建成书。请求体：

```json
{"confirm": true, "then": ["layout", "md", "epub"]}
```

`confirm` 必须为 `true`，否则 400（防止误点）。

可选 `lease_token`：有活跃租约时不带（或带错）-> **409**。回填是**破坏性**动作
（原地覆写页级 JSON），不能与另一边并发；这里没有 doc 在手，后端按需读一次裁决表。

返回 `{"job_id": "job-9"}`，用 SSE 看进度。后端实际启动 `bookflow.py apply --work <root> --src <src> --apply --then <stages>`（经 `stage_manifest` 恢复参数与输入；若因 `--no-layout` 或缺 `rapid_layout` 跳过 `layout`，仍继续执行 `md,epub`）。
默认 `then` 就是 `["layout","md","epub"]`——**缺了 layout 那一环裁决成果会被静默丢弃**。

## 5. 检视与成书

### GET /api/runs/{id}/report
`report.json` 的精简投影：

```json
{"book": {"title":"","author":"","publisher":""},
 "pages": 310, "cjk_chars": 233812,
 "fix": {"fixed": 12, "candidates": 3},
 "toc": {"entries": 103, "matched": 101, "source": "bookmarks",
         "tree": [{"level":1,"title":"第一部分 酷刑","page":15,"printed_page":3,"score":0.98}],
         "unmatched": [], "overrides": []},
 "notes": {"total": 243, "linked": 110, "orphan": 133, "pages": 88,
           "orphan_by_reason": {}, "orphan_detail": [], "broken": [], "bindings": []},
 "qa": {"issues": [{"level":"error","page":3,"kind":"EMPTY_PAGE","text":"整页无文字"}],
       "counts": {"EMPTY_PAGE": 9, "SPARSE_PAGE": 6, "SHORT_LINE": 70, "LOW_SCORE": 5,
                  "SHORT_PARA": 16, "NO_END_PUNCT": 41, "DUP_PARA": 3,
                  "断句被切开": 14, "疑似连读": 26},
       "total": 150, "truncated": true,
       "lower_bound": ["断句被切开", "疑似连读", "SHORT_PARA", "NO_END_PUNCT", "DUP_PARA"]},
 "figures": {"made": 121, "files": 121}}
```

- `toc.unmatched[]`：`{ei,title,level,printed_page,status,candidates}`。`ei` 从 0 起，`status` 为
  `unmatched` 或 `keep_unmatched`。每项至多 3 个候选 `{page,line,y0,text,score,why}`，按分数降序。
  `line` 为清洗后行下标；候选、脚注及两条写接口的页码均为 **1 基真实文件页号**
  （`p-007.png` → 7，去重删页后仍指向真实文件页），`tree[].page` 仍为 0 基真实文件页号
  （前端展示时 +1）；`qa` 的 `sparse_pages`/`short_lines`/`low_score` 元组第 2 项同为
  **0 基真实文件页号**（由 `views.py` 投影时 +1）。页名不是 `p-NNN.png` 时这些页码字段
  为 `null`（不退回 idx+1），并见下方 `review_warnings` / `page_no_unknown`。
- `notes.orphan_detail[]`：`{id,key,page,mark,text,reason}`。`orphan_by_reason` 按 `no_body_mark`（正文无可用注号）、
  `ambiguous_body_mark`（正文或同页注文编号重复）、`missing_note_mark`（注文缺注号）、
  `star_page_mismatch`（星号与块数不符或非末块缺句末标点）计数。旧报告缺明细时返回 `[]`，缺统计时返回 `{}`。
- `notes.broken[]`：`{kind,id,count,snippet}`，当实时 `book.md`（或报告快照）存在 `FN_NO_REF` / `FN_NO_DEF` / `FN_DUP_REF` 时列出不闭合脚注摘录，便于成品页直接定位。
- `toc.overrides` 和 `notes.bindings` 是当前保存的数组，默认 `[]`。保存不会改写成品；依次成功重跑 `md`、`epub` 后生效。
- `review_warnings[]`：人工覆写件（`toc_overrides.json` / `note_bindings.json`）未生效或页名
  取不到文件页号的留痕，结构 `{kind, file|key, reason}`；`kind ∈ parse_error|invalid_schema|toc|note|page_no_unknown`。
  新 WebUI 写入的绑定项带 `page_basis: "file"`（按真实文件页号直通）；缺该字段的旧格式人工件
  （页码存旧 idx+1）与文件页号口径解释不一致时落 `toc`/`note` 并写明两种解释各指向哪页，
  绝不静默绑到错页。`page_no_unknown[]` 另列页名无法解析的页（`{kind,idx,file,reason}`）。

### POST /api/runs/{id}/toc/override
按非负整数 `ei` 替换一条设置。`orig_title` 为原题名，目录重排时用于对齐。`action`：

- `bind`：必填正整数 `page`，可选数值 `y0`（缺省或 `null` 按题名找行）、`title`、正整数 `level`。
- `rename`：必填非空 `title`，可选 `level`；保留已命中的位置，未命中时用新题名匹配。
- `keep_unmatched`：标记保留未命中；`clear`：删除此项设置。

### POST /api/runs/{id}/notes/bind
`key` 必填，取自 `orphan_detail`，由页码、注号和去空白的前 24 字组成。`action` 为 `bind` 时必填
正整数 `body_page`、数值 `body_y0`，可选 `page`、`mark`、`text_prefix`、`after_text`。
在目标页纵坐标最近的正文行中，紧接首个匹配片段插入引用；片段为空或找不到时插在行尾。
`unbind` 按 `key` 删除绑定。自动配对成功的注不重复绑定。

两条写接口均走跨进程文件锁保护（`decisions.locked()`）防止并发覆盖，返回 `{"ok":true,"items":[...]}`（更新后全量），参数非法返回 400。
人工件目录下的 `toc_overrides.json`、`note_bindings.json` 均为 `{"version":1,"items":[...]}`；`bind` 项默认写入 `"page_basis": "file"` 表示页码按真实文件页号解释。

### qa 投影规则（`report.json` 的 qa 块里**没有** `issues` 键）

必须说清楚，因为这条曾经是一个**静默漏报**：旧版 `report_view()` 直接
`qa.get("issues") or []`，而 `make_md.py` 写进 `report.json` 的 qa 块只有
`para_issues / short_lines / low_score / sparse_pages / cross_page_sample` 加
`issue_counts / pages / cjk_chars / total_chars`。实测四本书 `GET /api/runs/*/report`
的 `qa.issues` **全是 0 条**，成品页永远显示「没有质检问题」，而 lacan 的真实段落异常
是 **619 条**、sengguan **542 条**——越有问题的书，界面越干净。

所以后端从那些键**投影**出 `issues`，每项 `{level, page, kind, text}`：

| 来源 | kind | level | page |
|---|---|---|---|
| `sparse_pages` | `EMPTY_PAGE` / `SPARSE_PAGE` | error | 1 基 PDF 页号 |
| `low_score` | `LOW_SCORE` | warn | 1 基 PDF 页号 |
| `short_lines` | `SHORT_LINE` | warn | 1 基 PDF 页号 |
| `cross_page_sample` | `断句被切开` / `疑似连读` | warn | 上页 1 基页号 |
| `para_issues` | `SHORT_PARA` / `DUP_PARA` / `NO_END_PUNCT` | info | **null** |
| `notes.issues` | `FN_NO_DEF` / `FN_NO_REF` / `FN_DUP_REF` | info | **null** |
| `dashes.suspect` | `DASH_SUSPECT` | warn | **null** |

- `kind` 保留**原始代码名**（不是"体检问题/段落异常"这种人话分类）：前端与 `status.py`
  都要按它分类，改名等于把两边一起改。
- **`low_score_applicable`**：逐行置信度不是每个引擎都给（MinerU 的页 JSON 标
  `has_confidence=false`）。`true` 表示**至少有部分页**提供了置信度，此时 `low_score`
  为空才是「真的没有低置信行」；`false` 表示全本都不提供，`low_score` 恒空**不代表质量好**。
  混合来源的书（部分页文字层、部分页 MinerU）看 `low_score_pages` 与 `pages` 是否相等——
  不相等的部分是「无从判断」，不算零问题。
- **`review_warnings`**（`GET /api/runs/{id}/report` 顶层；`report.json` 中落在 `layout.review_warnings`）：人工覆写件 `review/toc_overrides.json`、
  `review/note_bindings.json` 里**没能生效**的条目或页名解析异常。置空表示「都生效了」，非空表示有人工
  判定被丢弃——`kind ∈ parse_error\|invalid_schema\|toc\|note\|page_no_unknown`，WebUI 成品页与 `status.py` 均展示告警，不许静默。
- **`para_issues` 的页码必须是 `null`**：它的第二列是 `book.md` 的**行号**，不是页码。
  把它当页码显示会指到完全无关的页（实测 lacan 首条行号 4，那一段在扉页，第 4 页上根本没有）。
- `counts` 是各 kind 的**真实条数**，取 `qa.issue_counts`（qa.py 落盘的全量计数），
  不是清单长度——清单本身有上限（`para_issues` 60、`short_lines`/`low_score` 各 40、
  `cross_page_sample` 40），拿清单长度当条数会少报一个量级。
- `truncated: true` 表示**至少一份清单顶到上限**（这是下界判断：不重算 `book.md`
  就无法知道确切的越界条数，而这条路径不重算正文）。`lower_bound` 列出哪些 kind 的
  `counts` 只是下界（段落异常不在 `issue_counts` 里，只能数截断后的清单）。
- `total` 就是 `counts` 求和，**与前端「检出 N 条」同一口径**。`counts` 必须是一个**划分**：
  同一批问题不能在两个 kind 里各算一次（早先这里额外给过一个 `CROSS_PAGE` 键，它在数值上等于
  「断句被切开 + 疑似连读」之和，前端再把 counts 加起来就整体翻倍）。
- `total` 是**下界**：段落异常那几类的 `counts` 只是截断后的清单长度（lacan 清单 60 条、
  真值 619 条），而**不重算 `book.md` 就拿不到真值**。`lower_bound` 非空时 `total` 一定小报
  ——两个字段必须一起看，想看真值走 `status.py` 或 `qa.txt`。宁可给一个标了「下界」的数，
  也不给一个看起来精确、实际少一个量级的数：后者正是这条接口最初的那个 bug（0 条）。

### GET /api/runs/{id}/figures
返回该书成书里的插图与表格画廊清单：优先读取 `report.json` 的 `layout.regions.items`，缺失时回退扫描 `images/` 目录。
```json
{
  "items": [
    {"kind": "fig", "page": 199, "name": "fig-p199-1.png", "caption": "图8.11",
     "url": "/api/runs/runs/lacan/images?name=fig-p199-1.png",
     "page_url": "/api/runs/runs/lacan/page?page=p-199.png"}
  ]
}
```
`kind ∈ fig | tbl_img | tbl_text`（`tbl_text` 的 `name` 与 `url` 为空串）。

### GET /api/runs/{id}/epub/context?name=<image_name>[&before=3&after=3&match=0]
在当前 run 最新的 EPUB 文件中按 spine 顺序查找引用了 `<image_name>`（按 `src` 文件名精确匹配）的章节与块级元素，返回前后各 `before`/`after`（默认 3，钳制 `[0, 60]`）个块的只读结构化投影及本片段引用的脚注。

```json
{
  "found": true,
  "reason": "",
  "epub_name": "拉康式主体：在语言与享乐之间.epub",
  "chapter_file": "c001.xhtml",
  "chapter_title": "第一讲",
  "target_name": "fig-p033-1.png",
  "match_index": 0,
  "total_matches": 1,
  "block_index": 12,
  "total_blocks": 48,
  "range": {"start": 9, "end": 15},
  "max_window": 60,
  "remaining_before": 9,
  "remaining_after": 32,
  "has_more_before": true,
  "has_more_after": true,
  "blocks": [
    {"index": 11, "kind": "p", "inlines": [{"t": "text", "text": "……"}], "is_target": false},
    {"index": 12, "kind": "figure", "name": "fig-p033-1.png", "src": "images/fig-p033-1.png",
     "url": "/api/runs/runs/lacan/images?name=fig-p033-1.png", "alt": "图1.1", "caption": "图1.1", "is_target": true}
  ],
  "footnotes": [{"id": "fn-1", "num": "1", "text": "注释正文"}]
}
```

- `blocks[].kind` ∈ `heading | p | figure | table | pre | endnote | blockquote`。
- `has_more_before` / `has_more_after` 仅在「尚有剩余块 **且** 未触达 `max_window` 上限」时为 `true`；触顶时转为 `false` 并通过 `remaining_before` / `remaining_after` 告知仍有几段未展开，避免前端渲染点击无效的按钮。
- 缺少 `name` 或 `name` 含路径分隔符/`..` 返回 400；无 EPUB 或未找到图片返回 200 + `found: false` + 人话 `reason`。

### GET /api/runs/{id}/epub/asset?path=<rel>
只读兜底接口：当 EPUB 上下文中的图片不在本地 `images/` 目录时，直接从 EPUB 包内读取图片字节并返回对应 `image/*` MIME 类型。仅允许图片扩展名（`.png/.jpg/.jpeg/.gif/.webp/.svg`），拒绝 `..` 与绝对路径（非法路径返回 400，不存在返回 404）。

### GET /api/runs/{id}/markdown?path=book.md
返回纯文本（`text/plain; charset=utf-8`），用于「阅读预览」。

### GET /api/runs/{id}/file?path=qa.txt
按 `path`（相对该 run 的报告目录）返回文本文件内容，越界 404。

### GET /api/runs/{id}/epub
返回 `application/epub+zip` 附件（`Content-Disposition: attachment`）。没有则 404。

### GET /api/runs/{id}/manifest
返回 `manifest.json`（没有返回 `{}`）。前端「这次是怎么跑出来的」面板直接展示。

## 6. 状态码约定

| 场景 | 状态码 |
|---|---|
| 参数非法 / 契约不符 | 400 |
| 请求体或上传 PDF 超过上限 | 413 |
| run 不存在 | 404 |
| 有 job 正在跑，重复启动 | 409 |
| 等裁决表锁超时（另一进程正占着，10 s 未拿到） | 409 + 说清「稍后重试即可」 |
| 裁决表被别的持有者锁着（租约冲突 / 提交或回填时 token 不匹配） | 409 + `detail: "持有者：X"` |
| `revision` 不一致（你的视图过期了） | 409 + `detail: "revision 2 -> 5"` |
| 租约参数非法（owner 空、role 不在 human/agent、ttl <= 0） | 400 |
| 租约接口但还没有裁决表（租约住在它顶层） | 404 |
| 裁决表存在但 JSON 读不出来（损坏/无权限） | 500 + 说清「读不出来」 |
| 后端内部异常 | 500 + `{"error": ...}` |
