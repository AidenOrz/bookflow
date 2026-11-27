# bookflow WebUI API 契约（v1，已冻结）

> 本文件是**前后端唯一的接口约定**。后端按它实现，前端按它消费。
> 改动必须先改这里，再改两端。
> 服务只绑 `127.0.0.1`，默认端口 8765（占用则递增）。

## 0. 运行方式

```powershell
python bookflow.py ui            # 起服务并打开浏览器
python bookflow.py ui --port 8800 --no-open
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
    {"id": "scan", "name": "古籍与纯扫描本", "description": "无文字层，全程 OCR，形近字只出候选",
     "params": {"text_layer": "off", "conservative_fix": true, "no_layout": false}},
    {"id": "modern", "name": "现代学术排版", "description": "文字层可用，抽出来与 OCR 对账",
     "params": {"text_layer": "verify", "conservative_fix": false, "no_layout": false}},
    {"id": "sample", "name": "前 20 页极速打样", "description": "只渲染前 20 页，几分钟出样书",
     "params": {"text_layer": "verify", "conservative_fix": false, "no_layout": false, "limit_pages": 20}}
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
      "stages": [
        {"stage": "render", "status": "ok", "at": "2026-11-15T20:41:03", "count": 310,
         "detail": "", "can_run": true, "why_not": ""}
      ],
      "progress": {"done": 7, "total": 10, "percent": 70.0, "current": "epub"}
    }
  ]
}
```

- `layout`：`"tiered"`（`work/ report/ review/` 三层）或 `"flat"`（旧的单层 `pages/ out/`）。
- `stages`：**固定顺序** `render,textlayer,ocr,repair,layout,md,verify,audit,epub`；
  状态取 `ok | degraded | failed | skipped | missing`；`missing` 表示还没跑。
- `can_run` / `why_not`：**现在**点「运行/重跑」会不会当场失败，以及跑不了的人话理由。
  它与 `status` 正交——`status=ok` 也可能 `can_run=false`（产物齐全，但源 PDF 已不在本机，
  重跑必然失败；实测四本书的 `render` 都是这种）。判据在 `runs.stage_runnable()`：
  纯文件系统检查、绝不抛异常，因为 `/api/state` 会对每本书、每个阶段调它。
  前端必须给每一行都画操作入口，并把 `why_not` **写在行内**（只放 tooltip 等于没写）。
- `pending_decisions`：`decisions.json` 里 `verdict == "?"` 的条数；没有裁决表时为 0。

### POST /api/upload
`multipart/form-data`，字段名 `file`（PDF）。落盘到 `input/<book-id>/source.pdf`。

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
 "stages": ["all"], "params": {"dpi": 300, "device": "auto", "model": "small"}}
```

- `book_id` 只允许 `[a-z0-9-]+`；`pdf_path` 可以是 `upload_id` 生成的路径，也可以是绝对路径。
- `stages`：默认 `["all"]`；也可以传子集如 `["render","ocr","md"]` 逐段跑。
- 返回 `{"run_id": "lacan", "job_id": "job-1", "resolved": {"text_layer":"verify", ...}}`
  —— `resolved` 是把 preset 与显式 params 合并后的**最终生效参数**，
  前端必须在「审批」步骤把这整份原样展示给人看。

### POST /api/runs/{id}/stages/{stage}
只跑某个阶段（重跑用）。请求体 `{"params": {...}, "pdf": "...", "title": "..."}`，**可空**。

```json
{"job_id": "job-7", "resolved": {"text_layer": "off", "dpi": 300},
 "argv": ["bookflow.py", "md", "--work", "...", "--text-layer", "off", "--dpi", "300"]}
```

- **参数一律从 manifest 恢复，请求体只是覆盖**。重跑界面上没有参数表单，前端发的就是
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

### GET /api/jobs/{job_id}
非流式状态：`{"job_id":"job-1","status":"running|done|failed|killed","rc":0,"lines":120}`。

## 4. 裁决（核心）

### GET /api/runs/{id}/decisions?only=eyes
`only` ∈ `eyes|noise|all`，默认 `eyes`。

```json
{
  "total": 1515, "pending": 716, "revision": 2,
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
        "crop_url":"/api/runs/run-lacan/crop?page=p-021.png&y0=1436.3",
        "page_url":"/api/runs/run-lacan/page?page=p-021.png"}
     ]}
  ]
}
```

- `groups` 按条数降序，`unlocated` 永远单独给、永远排在最前（`groups` 里不含它们）。
- `diff[].op` ∈ `equal|replace|insert|delete`。
- **`revision` 是并发基线**：前端提交时必须原样带回（见 POST）。
- `source` 是这份队列**是哪两个引擎**对出来的（由 `disagree.py` 落盘）：`a_engine`/`b_engine` 里
  是 `{producer 描述: 命中页数}` 与 `{engine 参数字典: 次数}`。界面上要显示「A 侧 X ｜ B 侧 Y」——
  人判之前必须先知道这两个候选是谁读出来的。
- `occ` 表示「这一条是同一行里的第几处」（`total > 1` 时界面显示「本行第 N 处 / 共 M 处」）。
- **`need_line_confirm: true` 的条目必须禁用一键 A/B**：机器认不出是哪一处，只允许整行输入。
  只禁按钮不够，键盘快捷键也要在同一处拦住。

### POST /api/runs/{id}/decisions
提交裁决。**这是审批动作**，只允许在用户确认后调用。

```json
{"base_revision": 2,
 "updates": [{"key":"p-021.png@1436.3","verdict":"B"},
             {"key":"p-031.png@994.0","verdict":"C","replacement":"整行原文改好后的完整一行"}]}
```

返回 `{"changed": 4, "skipped": 21, "errors": [], "revision": 3}`。

- **`base_revision` 必填**：必须是拉取清单时拿到的那个 `revision`。缺了直接 400——
  把「没带」当成「不设防」是唯一能绕过并发保护的姿势，而绕过它的人恰恰不知道有这层保护。
- 与磁盘不一致 → **409** 且一个字节都不写（`detail` 里带 `revision 2 -> 5`）。
  这是用来挡「人打开页面后 AI 提交了一批结果、人再提交旧页面里的结果」的：
  整批拒绝而不是逐条合并——两边都改过同一条时该由人决定谁对，不该由代码替人挑一边。
- 前端收到 409 **不许清空本地未提交的判定**（人刚敲的几十条不能因为一次冲突就消失），只提示刷新后重提。
- 校验失败（key 不存在、C 缺 replacement、B/C 缺 y0）→ 400，`errors` 里逐条说明，**一个字节都不写**。

### GET /api/runs/{id}/crop?page=p-021.png&y0=1436.3&height=70
按行 y 坐标从 `pages/p-021.png` 裁一条高分辨率切片（上下各留 8px 视觉留白）。
返回 `image/png`。`height` 缺省按行高，可给上限。

### GET /api/runs/{id}/page?page=p-021.png
整页原图，`image/png`。可选 `box=x0,y0,x1,y1` 只取一块。

### POST /api/runs/{id}/apply/preview
**干跑**，不写盘。返回回填计划：

```json
{"counts": {"apply": 4, "already": 21, "missing": 2, "skip": 233},
 "items": [{"kind":"apply","key":"p-021.png@1436.3","old":"…已…","new":"…己…","reason":""}]}
```

### POST /api/runs/{id}/apply
真正回填并重建成书。请求体：

```json
{"confirm": true, "then": ["layout", "md", "epub"]}
```

`confirm` 必须为 `true`，否则 400（防止误点）。
返回 `{"job_id": "job-9"}`，用 SSE 看进度。
默认 `then` 就是 `["layout","md","epub"]`——**缺了 layout 那一环裁决成果会被静默丢弃**。

## 5. 检视与成书

### GET /api/runs/{id}/report
`report.json` 的精简投影：

```json
{"book": {"title":"","author":"","publisher":""},
 "pages": 310, "cjk_chars": 233812,
 "fix": {"fixed": 12, "candidates": 3},
 "toc": {"entries": 103, "matched": 101, "source": "bookmarks",
         "tree": [{"level":1,"title":"第一部分 酷刑","page":15,"printed_page":3,"score":0.98}]},
 "notes": {"total": 243, "linked": 110, "orphan": 133, "pages": 88},
 "qa": {"issues": [{"level":"warn","page":52,"text":"整页空缺"}]},
 "figures": {"made": 121, "files": 121}}
```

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
| run 不存在 | 404 |
| 有 job 正在跑，重复启动 | 409 |
| 后端内部异常 | 500 + `{"error": ...}` |
