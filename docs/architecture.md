# bookflow 架构

把中文扫描书还原成可跳转、可重排的 EPUB 3.0。整条链路本地运行，不上传任何页面。

## 1. 目标与边界

**做**：像素 → 文字（OCR 与查漏补缺）→ 结构（去版式噪声、合段、目录驱动分章）→ EPUB。
**不做**：双栏、表格、公式的结构化重建（这类书请改用 MinerU / PP-StructureV3）。
**不做**：全自动修错——凡是"两种写法都成立"的地方只出候选清单，交人裁决。

核心判断：**章节层级由书里印好的目录决定，不靠字号猜。**目录有两个来源，
取更详细的那一份：**PDF 书签（`/Outlines`，数字文本）优先，印刷目录页（要过 OCR）兜底**。
书签标题原样使用（不拿 OCR 出来的正文行去"补齐"它）。
PDF→EPUB 其实是两个异质任务，像素→文字占 80% 工作量与 95% 失败率，
市面工具大多只做后半段（默认输入有完好文字层）。本流水线把前半段也做实。

## 2. 流水线

~~~
PDF ──render──► pages/*.png              300dpi 灰度（pdftoppm）
        │
      ──textlayer──► ocr_text_raw/*.json + ocr_text/*.json   PDF 自带文字层（pdftotext -bbox）【默认 verify】
        │
      ──ocr──► ocr/*.json                行级 {x0,y0,x1,y1,t,s}（RapidOCR PP-OCRv6 small）
        │
    ──repair──► ocr_fix/*.json           整页识别退化行逐行重识别
        │
   ──layout──► ocr_layout/*.json         版面分析打 region 标签（脚注/页眉/页码/图/表/公式）【可选】
        │
   ──outline──► PDF /Outlines            书签当目录（pypdf），比目录页 OCR 可靠
        │
        ▼  （以下给 make_md.py；下列为 tiered 默认路径，flat 旧目录为 out/）
   ──assemble──► report/book.md              版面清理 → 同行合并 → 目录（书签/目录页）→ 锚行 → 合段
        │                                    图/公式/图表裁图，表格按列数一致性决定裁图还是出文字
        │
     ──audit──► report/audit.txt + review.png   词表+形近字置换找替换型错字（不自动改）
        │
     ──epub──► dist/<book-id>/<书名>__<日期>.epub   EPUB3 + 三级目录 + 弹窗脚注 + 封面（epub3.py）
~~~

## 2.1 工作目录布局（三种并存）

~~~text
tiered（新书，runs/<book-id>/）        flat（四个既有工作目录，永远可读）
  manifest.json  本次运行的事实源        manifest.json  同样放这里（不参与布局判定）
  work/pages  ocr*  .backup/            pages/  ocr*/
  report/book.md  report.json  ...      out/book.md  report.json  ...
  review/decisions.json  toc_overrides.json  note_bindings.json   out/decisions.json（人工件与机器件同层）
交付物 -> dist/<book-id>/<slug>__<YYYYMMDD>.epub
~~~

路径一律走 `paths.py` 的**角色**函数（`work_dir` / `report_dir` / `review_dir` / 
`ocr_dir` / `decisions_path` / `backup_dir`），调用方不再手拼目录名。

判定只看 `work/` `report/` `review/` **三个目录在不在**，**不看 manifest.json**：
把 manifest 算进判定会导致「在 flat 目录上跑一次阶段 → 写下 manifest → 整棵树被判成 tiered
→ 下个阶段去 work/ 找 pages/，找不到」，而每一步退出码都是 0。

四类产物的边界（这是分层唯一的理由）：交付物只有 epub 阶段能写；机器报告谁都能删；
人工件（`decisions.json`）**只有人能写**且是全项目唯一不可重建的产物；中间产物由 `prune` 清。

## 3. 模块清单

| 文件 | 职责 | 关键点 |
|---|---|---|
| `bookflow.py` / `bookflow_lib/` | CLI 编排 | 阶段入口与兼容门面（子模块 `env` / `textlayer_ops` / `sources` / `stages` / `agent_cli` / `_facade`，`bookflow.py` 保留 CLI `main()` 与全量 re-export），含纯函数选源器 `resolve_ocr_source()`/`resolve_for_run()`（返回 `SourceResolution`，零 `print`/`sys.exit`）、`apply` 串联、`ocr2`、`disagree`/`decisions --from fix\|qa\|all [--with-dual]`、`all` 后置受保护 `decisions` 收敛、`stage_md` 持久化 `md_src` 与 `md_src_explicit`（重跑 `ocr`/`layout` 时清除，防默认重跑静默换源）、`judge` 快采/整组裁决、**按阶段**依赖自检、OCR 源新鲜度告警、`guard_disagree_source()` 源守卫（`stage_verify` 除外） |
| `page_id.py` / `contracts.py` / `imaging.py` | **基础事实源与纯裁图** | **单向分层底座（零 `webui`/UI 依赖）**：`page_id.py` 统一全仓页号/严格文件页号（`file_page_no`）/补零页图与页级 JSON 路径解析；`contracts.py` 以纯标准库 `TypedDict`/`Literal` 定义跨层数据结构契约；`imaging.py` 承载与界面无关的 `safe_rel` / `resolve_crop_dirs` / `find_line_for_crop` / `render_line_crop` / `crop_png` / `page_png`（供 `webui/crops.py` 与 `review_sheet.py` 共用，解除 CLI 对 WebUI 的逆向依赖） |
| `run_ocr.py` | 全量 OCR | 多进程；每进程一份引擎实例；GPU 自动用 DirectML |
| `run_mineru.py` | **MinerU `standard` 独立引擎** | 隔离调用独立环境的 `mineru-kit parse --tier standard`（支持 `--from-middle-json` 离线转换），输出带 `region`/`para_start`/`block_idx`/`has_confidence=False` 的页级 JSON 至 `work/ocr_mineru/`；`bookflow.py` 通过 `--ocr-engine auto\|mineru\|rapidocr` 路由（`auto` 沿用旧书引擎，新书全本在 MinerU 可用且单卡显存 ≥6000 MiB 时优先选 `mineru`，自动跳过 `repair`/`layout`） |
| `run_ocr2.py` | **第二 OCR（独立实现）** | 支持 `--engine auto\|winocr\|tesseract`：Windows 默认优先走原生 WinRT `OcrEngine`（`winocr`，零额外安装、持久 PowerShell 会话），不可用或显式指定时走 `tesseract` 5.4 LSTM，均与 rapidocr 的 PP-OCRv6 完全不同实现。词级结果按汉字及双中文标点去空格、拉丁与混排插空格规则聚行，产物走 `pagedoc` 契约，`producer` 记 `winocr`/`tesseract` + `engine` 参数。单页失败不中断整批，但失败比例超 20% 或全失败时非 0 退出。**换引擎重跑（small→medium）不算第二 OCR**：共享字形先验，共同犯的错完全隐形 |
| `repair.py` | 补识别 | 按「认出字数 ÷ 应有字数 < 0.62」找可疑行，同时对低置信行（`s < 0.85` 且 `elen >= 2`）加 12px 边距单行重识别（`new_score > old_score + 0.08` 且长度合理才采纳） |
| `run_layout.py` | 版面分析 | PP-DocLayoutV3，给每行加 `region` 字段，并写 `regions[]`（图/表/脚注区），可选增强；`tag_lines(lines, regions, pad=8)` 采用交并比 IoA ≥ 0.5（最小面积优先）+ 中心点兜底 |
| `textlayer.py` | 文字层抽取 | `pdftotext -bbox` → 页级 JSON；按 **yMax** 聚行、行内空格判据、重复框去重；**叠字图层按字高拆行再合并**（`split_mixed_height_row` + `collapse_duplicate_rows`）；stdout 末尾的 `SUMMARY` 行是 CLI 契约 |
| `outline.py` | **PDF 书签当目录** | `pypdf` 读 `/Outlines` → `{title, pdf_page, level}`。数字文本（标题不会错、页码精确、层级就是嵌套深度），本地 111 个 PDF 实测 59 个带书签。**只在书签比目录页更详细时才用**——大量书的书签只是「封面/正文」跳板（僧官制度史书签 3 条 vs 目录页 103 条）。不走自写解析器：书签常在 ObjStm 里，读不到时不会报错、只会安静返回空目录 |
| `layout/` | 版面与结构 | 包根 `__init__.py` 对外 API 零改动，内部按流水线切为无环子模块（`text` / `heads` / `figures` / `notes` / `toc` / `assemble`）：去页眉/页码/书脊、同行合并、目录解析（**书签优先、目录页兜底**；带 `para_start` 目录行免 `0.6*bh` 聚类且独立页码行并回 `pend`；`heading_score` 对 `doc_title`/`paragraph_title` 加分；未命中条目产出 Top-3 候选 `toc_unmatched` 并读取 `review/toc_overrides.json` 执行 `bind`/`rename`/`keep_unmatched`，允许同位置多标题共存）、顺序匹配/书签锚行、合段（同页支持 `para_start` 块首断段，跨页仍严格只看收句标点）；星号注支持行首星号（限非段首且前一行未收句，防项目符号误连）/`para_start`/缩进切块与双校验（星号接管同页同步清孤立注并去重 `fnN` 编号），孤立注按 4 类客观原因归因、统一使用去重前真实文件页号并读取 `review/note_bindings.json` 升级个别脚注为弹窗（`review` 读取及未生效项记入 `report.review_warnings`）；多框图元合并（`_merge_figure_boxes` 吸收内部/紧邻 `vision_footnote` 子标签并从脚注提取排除）、图题/表题去重绑定与 `gone` 消费、表格与插图命名隔离与 REG+OCR 并集裁框、表格可读性判定，并在 `report.layout.regions.items` 输出画廊索引 |
| `fix.py` | 形近字修正 | `AUTO_RULES`（整词级，错写法本身不是词）+ `CAND_RULES`（单字级，带排除表，非 `conservative` 时会落笔）；统计净改动；`--conservative-fix` 可让单字级只出候选。另有 `dash_candidates()`：破折号被认成「一一」的候选，**单独一组、任何模式都不落笔**（「一一」本身是合法词，误改风险高） |
| `qa.py` | 质检闸门 | 空缺页、短行、低置信、段落异常、跨页断裂；`check_dashes()` 做破折号比例体检（「一一」反超「——」一个量级时标 `DASH_SUSPECT`，只告警不改正文）。合法搭配按**位置**扣除、每个「一一」至多扣一次（按词逐个 `count` 会让「一一数出」被扣两次，把真破折号一起吞掉） |
| `audit.py` | 替换型错字候选 | 词表归属 + 形近字置换（`CONFUSE` 已去重并扩充高频形近字对）+ 边界判据 + 全书高频否决 |
| `make_review.py` | 候选图 | 把可疑行从原图裁出拼成对照图，供人工/VLM 裁决 |
| `disagree.py` | **双引擎**分歧 | 两版 OCR 交叉比对（默认 `--align line` 走 `_align_lines_by_y` 几何行对齐；`--align page` 走整页汉字序列对齐并反向定位回 A 侧 `page@y0`，专治 MinerU 块级与行级 OCR 跨粒度互证），词频强弱比判胜负。跑完**内置分桶**（复用 `split_disagree.classify`）：`.han` 进人工队列、`.symbol`/`.align` 只作诊断。输出 `{"source":..., "candidates":[...]}`，source 记两侧目录/引擎身份/命令行，`load_any` 会带进裁决表；两侧同引擎时 `warn_if_not_two_engines()` 告警 |
| `apply_decisions.py` | 裁决回填 | 读 `decisions.json`，`key=page@y0` 稳定主键；**默认 dry-run**；整行覆盖支持多差异段；三层定位（① `y0` 精确命中，同 `y0` 多框按 `A`/`bound_text`/目标消歧；② 坐标漂移时仅当同页 `A` 或目标唯一精确匹配才自动定位，绝不静默模糊改写；③ 仍未命中时产出结构化 `diag{code,causes,candidates}` 供人工重绑或标失效 `status="invalid"`）；时间戳备份目录；三态判定（apply/already/missing）保证幂等 |
| `decisions.py` / `decisions_core/` | 裁决表适配与协同内核 | `decisions.py` 保留 CLI 入口（含 `stdio.utf8_stdio()` 与门面 patch 透传）及 re-export，`decisions_core/` 按职责拆为 `schema` / `store` / `sources` / `collab` / `rules`：`from_disagree`/`from_audit`/`from_fix_candidates`/`from_qa`（含 `_group_visual_lines` + `_match_merged_low_score` 对同行拆框的 QA 低置信行聚合定位）/`from_queue`/`homoglyph_candidates`/`merge`，把候选统一成 `decisions.json`；`find_cross_line()` 与 `_pick_instance()` 定位具体行与实例；`locked()` 跨进程锁文件 + 线程互斥；`submit()`、`accept_confident()`、`apply_group_verdict()` 执行 revision/lease 并发检查、`history` 记录与两次改判自动升 `L3`/`conflict_locked`、停止条件遥测；`preview_rule()`/`apply_rule()`（支持 `scope="decisions"\|"book"` 并持久化至 `book_rules.json`）与 `collab_stats()` |
| `make_table.py` | 裁决表 ⇄ 人填表格 | `decisions.json` → Markdown 表格（按词对分组、组头一次定一组），回读只认「行 y0／判定／替换整行」三列；`--import` 校验失败整份不写 |
| `paths.py` | **代码/数据根与布局解析** | 拆分 `code_root()` 与 `data_root()`/`data_root_mode()`（`BOOKFLOW_HOME` > `.portable` 可写 `data/` > 源码 `.git` 开发态 > 系统用户数据目录），三种布局判定 + 角色到路径的映射。`is_tiered()` **不看 manifest**（见 §2.1）；`backup_dir()` 把备份从被备份目录内部搬到 `work/.backup/` |
| `manifest.py` | **本次运行的事实源** | `manifest.json` 读写：`input.sha256` 是唯一输入身份、`stages[*].status` 取 ok/degraded/failed/skipped、`params` 供 WebUI 重跑时恢复。缺失/损坏一律返回空骨架，**绝不抛** |
| `stage_manifest.py` | 阶段记录层 | 把阶段包一层：跑前记 running、跑完按结果记 ok/failed。记录失败只告警，不挡路。换书检测已移到 `bookflow.guard_pdf_identity()`（会 `sys.exit`，不适合放在这一层） |
| `runs.py` | run 发现与进度 | run id 白名单校验（拒绝绝对路径与路径穿越）、9 阶段状态（manifest 权威 / 旧书推断且标 `inferred`）、进度计算（**failed 不算做完**）、`summary()` 按关键目录/小文件 mtime+size 的线程安全缓存（返回深拷贝）、`stage_runnable()`（含 `ocr2`/`disagree`/`decisions`）算「这一阶段现在点运行会不会当场失败」（纯文件系统检查、绝不抛，结果进 `stages[*].can_run/why_not`） |
| `webui/`（`server.py` / `jobs.py` / `crops.py` / `views.py`） | **本地 Web 薄转发壳** | 纯标准库 `http.server` + 路由表分发 + SSE；`jobs.py` 承接后台作业队列、`kill_tree`、服务退出 `shutdown_all()` 收尸、多阶段 SSE 进度推进（`RE_PAGE_PROGRESS` 锚定行首防误匹配）与 `record_command()`；`crops.py` 委托 `imaging.py` 承接页面/裁切图响应；`views.py` 承接流式分块上传 `stream_multipart_upload()`、状态汇总、分歧/裁决视图、图廊投影、EPUB 章节上下文投影（`GET /api/runs/{id}/epub/context` 含 `EPUB_CONTEXT_MAX=60` 窗口上限与剩余段数）及包内图片兜底（`GET /api/runs/{id}/epub/asset`）与 `build_argv()`/`restore_params()`；`server.py` 拆分 `_run_api()` 路由表、提供 `GET /api/version`、支持 `--app` 独立应用窗口模式并注册 `atexit`/信号收尸。契约见 `webui/API.md` |
| `webui/static/` | **本地 Web 前端** | 原生 ES module，零构建零依赖，浅色主题。五页：任务列表（含顶栏环境自检胶囊）/ 新建任务（支持上传与本机路径探测）/ 处理进度（顶部 `status` 建议卡 + 「校对与质检工具」一键串联主按钮与「仅…」单步操作及副 OCR 就绪态联动）/ 校对（`js/proofread.js` 协调 `js/proofread/{actors,diff,evidence,decide,modals}.js`，租约锁定接管、`by`/`at`/`history`/`L3`、整组采用 A/B、高置信快采、全书 L2 规则、网格快扫灵活调列数/卡宽/图高/每页条数、未定位自动回退整页原图、写回预览支持三层定位诊断与重绑/标记失效）/ 成品（`js/output.js` 协调 `js/output/{markdown,gallery,toc_notes,report}.js` 子模块，目录未命中可操作任务、脚注 4 类归因与原页对照个别绑定弹窗、一键重编 `md → epub`、图示与表格画廊三栏对照与 EPUB 上下文阅读预览、QA 页码跳转、Markdown 排版预览/源码切换） |
| `start-ui.bat` / `bookflow.ps1` | **Windows 一键启动器** | 自动探测 `BOOKFLOW_PYTHON` / `runtime\python` / `.venv` / `venv` / `python` 并前置注入内置 `runtime\poppler` PATH，启动 WebUI 或透传 `bookflow.py` CLI 参数 |
| `tools/build_portable_win.py` | **Windows 绿色便携包构建器** | 按白名单收集运行期代码与资源（含 `README.md`、`AGENT_GUIDE.md -> agent.md`、`bookflow.env.example`、`assets/bookflow.ico`，排除 `tests/`、`tools/`、`docs/`、`AGENTS.md`），写入 `.portable` / `Bookflow.bat` / `Bookflow.vbs` / `Bookflow-CLI.bat` / `创建桌面快捷方式.vbs`；可选集成 Python Embeddable + Poppler（默认 `directml`，可选 `cpu`）与 `--bundle-models` 离线预热，并提供清空外部 PATH 的隔离冒烟验收（`doctor` + `bench` + WebUI HTTP）及 `SHA256SUMS.txt`；配合 `.github/workflows/release.yml` 打 tag 自动发版 |
| `tools/migrate_layout.py` | 布局迁移 | 平铺 → 分层，默认预演；`--apply` 写 `.migration-<ts>.json`，`--rollback` 按记录搬回 |
| `tools/split_disagree.py` | **裁决候选三分类** | 把候选拆成 `han`（汉字差异，进人工队列）/`symbol`（符号、拉丁、数字，词表结构上判不出）/`align`（两版断行错位，不存在「哪个字对」）。判据复用 `make_table.segs`，阈值与 `disagree.judge()` 同口径（>3 跳过）；默认预演，`--prune` 只摘 `status=pending` 且 `verdict='?'` 的条目并先备份 |
| `cover.py` | 封面 | 从首页裁封面，按墨迹密度去水印带；不合适的页返回 None；`alt` 属性走 `epub3.esc_attr` |
| `make_md.py` | md 阶段入口 | 调 layout → fix → qa，三个产物原子写 |
| `epub3.py` | EPUB3 构建 | 章节切分、nav/ncx、封面、**弹窗脚注渲染**、带图注 `<figure class="book-figure"><figcaption>`、对齐表格转 `<table class="book-table">`（非对齐保留 `<pre class="table-block">`）、自校验 |
| `make_epub.py` | epub 阶段入口 | `epub3.py` 的 CLI |
| `qa.py` / `check_epub.py` | 校验 | 成书前闸门（含脚注完整性）/ EPUB 包结构自校验 |
| `stdio.py` | 输出编码 | `utf8_stdio()`：把 stdout/stderr 强制成 UTF-8 且 `errors="replace"`。**所有会打印用户文本的脚本入口都要调**（有测试扫源码）。Windows 子进程默认 GBK，一个非 GBK 字符就能让脚本崩在半路 |
| `jsonio.py` | IO 工具 | with 包住句柄；写临时文件再 rename。**所有**产物写入都该走它（含 `audit` / `disagree` / `cmp_ocr`），页级 JSON 走 `pagedoc.write` |
| `pagedoc.py` | **数据契约** | 页级 JSON 与 report.json 的 `schema`/`schema_version`/`producer`；老文件兼容、新版本拒绝；`stamp`/`read`/`check`/`describe` |
| `runtime_guard.py` | **运行时契约守卫** | 受 `BOOKFLOW_STRICT=1` 控制：`check_pagedoc`/`check_decisions_doc`/`check_manifest_doc`/`check_review_item`/`warn_fallback` 在严格模式（测试默认开启）下将契约越界与静默回退直接放大为异常；生产默认 `0` 仅按告警/静默容错处理 |
| `status.py` | **状态汇总与自检（给人与 agent 共用）** | 一条命令回答「跑到哪、卡在哪、下一步做什么」。提供 `book_status()` 与 `doctor()` 供 CLI 与 WebUI 共用。数据来源逐项复用 `runs.stage_list()` / `paths` / `decisions` / `bookflow.ocr_dir()`，**不重写任何判据**。除了两支对比 report.json 与 book.md、行号转 PDF 页码之外，还汇总 `decisions` 的人/AI/规则协同分布（`collab`/`levels`/`high_freq_groups`），并支持 `--compare <快照>` 输出回填/重编前后验收差值。**只有必经阶段（`ESSENTIAL`）的 failed 才置 `blocked`**，可选阶段失败报 `optional_stage_failed`/warn；纯扫描书报 `verify_not_applicable` 并指出候选的两条真出路；无裁决表但有 `audit`/`fix_candidates` 时 `next` 指向 `decisions`。`--json` 时 stdout 只有一份 JSON；退出码 0/2/3 各有语义 |
| `review_sheet.py` | **待裁决项 → 一屏 N 条对照图 + P1 解析** | 竖拼 `review-NNNN.png` + 索引 `review-NNNN.json`（`tiles[].no` 与图上编号一致、附带 `group`/`level`/`need_line_confirm`/`occ`/`by`，`skipped[]` 记定位失败及原因）。支持 `--pending`/`--group`/`--by` 协同过滤；裁图**直接调用 `imaging.crop_png()`**、选源走 `resolve_for_run()`（不反向依赖 `webui`），并优先 `decisions.source.a` 目录；`parse` 子命令（`bookflow.py review --parse`）把模型 P1 文本/JSON 回复结合索引转成 `judge` 提交 JSON（`need_line_confirm` 命中 A/B 自动降级 `? + L3`） |
| `lease.py` | **裁决表交接锁** | `decisions.json` 顶层可选 `lease{owner,role,token,since,expires,ttl_minutes,keys,took_over_from}`。语义边界：租约回答「谁在改」，`revision` 回答「内容改过几次」，**两者正交**（acquire 不推高 revision）。过期视为无人持有但如实报 `expired`，`force` 抢占记 `took_over_from` |
| `bench.py` | **端到端成书基线基准** | 在临时目录运行 `layout.build` + `fix.apply` + `qa.run` + `epub3.build` + `epub3.validate`，支持 `--fixture`（内置 `tests/fixtures/sample_book` 7 页合成脱敏集）、`--work`、`--json`、`--compare`，输出耗时、规模、脚注、图表、全量 QA 计数与 EPUB 校验结果 |
| `tools/diff_cov.py` | **增量与核心分支覆盖率脚本** | 双引擎：`--engine auto` 在检测到 `coverage` 时自动以 `--branch` 统计相对 `--base` 的增量变更行/分支覆盖与 `--core` 核心决策模块覆盖率，无依赖环境自动退回标准库 `trace` 行覆盖；支持 `--markdown`（适配 CI Step Summary）、`--json` 与 `--min-line`/`--min-branch` 阈值 |
| `tests/run.py` / `tests/_tiers.py` | **统一测试入口与快慢分级** | 封装 `UnifiedResult`（统一缓冲通过用例的 stdout/stderr，仅失败时吐捕获日志与 traceback），默认开启 `BOOKFLOW_STRICT=1` 并将 `ResourceWarning` 升格为失败（可用 `--no-strict` 退回非严格对比）。支持 `--fast`/`--slow`/`--all`/`--gate`（依次执行 `mypy`、`node --check`、`bench.py --fixture` 与 `--fast`）、`--json`（`bookflow.test_run`）、`-k`、`--list`、`--raw` 与 `--top` 最慢模块统计。涵盖 `test_core_matrix.py`（核心决策核参数化组合矩阵）、`test_property_invariants.py`（`hypothesis` 属性与协同状态机测试）及 `test_webui_e2e.py`（Playwright 无头浏览器冒烟测试）；GitHub Actions 工作流 `.github/workflows/ci.yml` 自动运行 `--gate` 与增量/核心分支覆盖；`tests/__init__.py` 保证双口发现兼容 |

## 4. 数据契约

页级 JSON（`ocr/*.json`、`ocr_fix/*.json`、`ocr_layout/*.json`、`ocr_text/*.json` 同一 schema）：

~~~json
{
  "schema": "bookflow.pages", "schema_version": 1,
  "producer": {"name": "rapidocr", "version": "3.10.0"},
  "name": "p-020.png", "w": 2480, "h": 3509,
  "lines": [
    {"x0": 443, "y0": 767, "x1": 2168, "y1": 836,
     "t": "佛教势力发展…", "s": 0.9968, "region": "text", "r": 0.937}
  ],
  "regions": [{"x0":359,"y0":2787,"x1":2147,"y1":3072,"cls":"footnote","s":0.893}]
}
~~~

`region` / `r` / `regions` 是 **可选字段**，只有跑了 `run_layout.py` 才有。
`layout.py` 对缺失字段的行为与旧版完全一致。

### 4.1 版本字段（`pagedoc.py`）

四个写入方（`run_ocr.py` / `repair.py` / `run_layout.py` / `textlayer.py`）都必须调用
`pagedoc.stamp(doc, pagedoc.producer(name, version))` 再写盘。`producer.name` 取值：
`rapidocr` / `rapidocr-repair` / `pp_doc_layoutv3` / `pdftotext`。

`out/report.json` 用 `pagedoc.stamp_report()`，schema 为 `bookflow.report`。其中 `layout.regions.items` 记录全书图/表清单，结构为：
`[{"kind": "fig"|"tbl_img"|"tbl_text", "page": <1基页号>, "name": "<裁图文件名或''>", "caption": "<去重图注/表注>", "bbox": [x0, y0, x1, y1]}]`，供 WebUI 画廊与回归核对使用。

**两条硬约束**：

1. **向后兼容**：没有 `schema` / `schema_version` 的老 JSON 必须照常读，
   `pagedoc.check()` 返回空列表。三本验证书工作目录里几千个老文件不能因此跑不动。
2. **版本不认识就拒绝**：`schema_version` 不等于当前值是**错误**而不是警告。
   本项目头号风险是静默出错，宁可停下来让人升级代码或降级数据。

`producer` 表达**真实生成来源**，任何加载/加工/回填步骤都不得改写它——
它是判断「这份数据该不该信」的唯一依据（文字层可信度 1.0，OCR 约 0.985）。

**因此「一个目录一种 producer」是错的**：`ocr_text` 正文来自文字层，缺文字层的页由
`ensure_textlayer_coverage` 拿 OCR 结果补齐（页数守恒），于是同一目录里两种 producer 并存
（实测 `runs/lacan` = 286 页 `pdftotext` + 24 页 `rapidocr-repair`）。
凡是要答「这份正文是谁产的」，都必须**逐页统计**而不是抽样前几页——
抽样 8 页恰好报了少数派，把 A 侧说成 OCR（详见 `docs/MEMORY.md` 第 93 条）。

为什么不引 Pydantic：只有 4 个写入方、字段少，严格校验会把「兼容旧数据」变成负担。
只校验版本号能不能认，其余交给各阶段自己的断言。

## 5. 关键设计决策

| 决策 | 理由 |
|---|---|
| 目录用 **PDF 书签优先于印刷目录页**，取更详细的那份 | 字号猜测不稳，目录是权威；而目录页要过 OCR——它恰好是 OCR 最难的版面（字号大、行距紧、引导点和页码挤一行）。书签是数字文本，一条不差。但大量书的书签只是「封面/正文」跳板，所以判据是「书签至少和目录页一样细」：僧官制度史书签 3 条 vs 目录页 103 条，用书签会把 103 条全扔掉 |
| 书签标题**原样使用**，不过 `unify_title` | `unify_title` 的语义是「目录条目从 OCR 来、可能残缺，拿正文补齐」。书签是出版方原文，拿 OCR 结果覆盖只会更差：「附录1：无意识语言」会被改成「附录 11：无意识语言: 无意识语言」 |
| **不要自写 PDF 解析器**读书签 | 书签对象可能藏在对象流（ObjStm）里，自写解析器读不到时**不报错、安静返回空目录**——本项目最怕的静默出错。走 pypdf（纯 Python），没装就明确告警并退回目录页 |
| 「部分」是一个词，分隔空格不能按字符类插 | 把「第X部」和后面内容隔开的规则匹配到「部」就停，于是「第1部分结构」被插成「第1部　分结构」。正则是按字符写的，而这里是词 |
| 叠字图层选层：**碎词数 > 字数** | 两套文字字符数常常相同（Klein vs K le in），光比字数在 285 页里挑错一半。唯一「必然一真一假」的信号是拉丁碎词：整行那套不会把单词切碎。实测编辑距离 18595 → 17709、碎词 563 → 162 |
| 图形区**包含 `display_formula` / `chart`** | 这两类既不在 `DROP_REGIONS` 也不在 `FIG_REGIONS`，两条路都不走，OCR 结果原样进正文（tt+1 情况B、父亲 3x<t>x Sj）。并进裁图路径；**不直接删**——删了成书里凭空空一块，读者不知道原处有什么 |
| 表格可读性按**视觉行列数一致性**判 | 表10.1 的乱码不是 OCR 错，是文字层把单元格框拆散了；同一张表的 OCR 结果反而全对。不去猜哪侧对，而是判「这块能不能当文字读」：真表格每行同样几列、列数乱跳说明被拆碎。门槛 0.7 落在实测分布的空白处（真表格 0.67~1.00、被打散 0.25~0.43）。不可读的裁图 |
| 章标题**即使等于书眉文字也保留** | 「附录2 追踪原因」「索引」本身就是该章的书眉，按文本删会让整章凭空消失。修法与 header 免责同源：位置证据优先于文本证据（书眉在页眉带、章标题不在），再要求区域标签是标题区 |
| 同一 (页,行) 允许挂**多条标题** | 分部扉页是空白页、没有文字层，出版方把分部书签落到了章首页。「第一部分 酷刑」和「第一章 犯人的肉体」同页同行，用 dict 存会让后者覆盖前者，四个「第X部分」全部静默消失（规训 16 → 12 个标题） |
| 顺序**单调匹配** + 允许二次补搜 | 章节在正文中必然有序；一次漏配不该拖垮后面全部 |
| 目录匹配优先**精确文本一致** | 相似度相近时，"去掉标点后完全相同"是最硬的证据 |
| 页眉带阈值**自适应** | 写死 10.5% 曾把正文首行当书眉删掉（实测 5 行）；改为从数据学 |
| 标题残片**双向**消费 + 字号判据 | 折行标题可能命中中间一行；只看长度会误吞正文的「的。」 |
| 脚注用**版面分析**而非位置猜 | 位置猜不准脚注与正文的分界；PP-DocLayoutV3 直接给出 footnote 区 |
| 脚注锚定**宁可少连不可错连** | 按顺序盲配会把正文并列项 ①②③ 错接成脚注，读者点开看到不相干引文；对不上就降级成页尾注 |
| EPUB 自己拼 XML，**不用 pandoc** | 弹窗脚注需要精确控制 `noteref`/`aside[epub:type]`，且章级切分按本书目录层级而非 `#` 数量；见第 7 节 |
| 目录页判定加**行尾页码严格递增** | 只有一页目录的书拿不到「相邻页」证据，旧规则永远判不出来（规训与惩罚整本只有 1 页目录）；版权页也有 7 个行尾数字，但顺序乱，这条恰好分开两者 |
| `第X部/编/卷/篇` **单独一档名次** | 与 `第X章` 共用名次会把整本目录拍平成一级；不分部的书不出现这档，映射自然回退 |
| 章节匹配**优先按印刷页码锚定** | 分部扉页会重列该部分的章名，纯文本相似度必然撞车，三章起始页被算成同一页、正文整段被吞；页码偏移实测 295/297 页吻合 |
| **位置证据优先于区域标签** | 版面模型会把居中大字的章标题标成 `header`（「参考书目」y=20.4%），照标签丢会让整章消失 |
| 星号注与圈号注**走两条通道** | 星号注的「编号」是星号个数，且注区星号大量丢失（168 行只剩 6 行）；只能从正文侧数、注区按缩进切块，再用「块数相等 + 非末块收句」双校验 |
| fix 只在**确定性规则**上自动改 | 两种写法都成立的场景，误改比漏改更伤 |
| fix 的**单字级规则靠排除表兜底** | 「X+人+动词」是开放集，排除表必然漏项：实测漏了「人胜/怀疑/说」，把成书里 3 处正确原文改错。现在补掉已知漏洞，并留 --conservative-fix 一键退回只出候选 |
| `引人` 排除表用**字符类**而非词组分支 | 看似笔误，实为更安全：OCR 常认错词的第二字（「注目」→「注日」），字符类按第二字拦得住，词组分支拦不住会改坏正文。代价是白名单外搭配被放过 = 漏改，不伤书 |
| 裁决**生成端与回填端共用 `page_path()`** | 生成端有补零容错、回填端直接拼 `page + ".json"`，会出现「能生成裁决、回填全 missing」。两边口径必须同源 |
| 跨页合段**只看标点，不引入缩进判据** | 实测「缩进优先」在三本书上翻转 22/32/53 处，且会把章标题（规训 p199「第二章」、p207「规范化裁决」）和页末注文并进上一段。根因是 left 逐页独立计算，跨页时等于拿两页各自的零点相减（黑格尔 75.7% 的页 left 偏离全书基准 >0.6 字宽） |
| 依赖自检**按阶段**列表 | 一个大元组会让 md 阶段被 rapidocr 误拦，而它根本不 import；layout 阶段真正缺的 rapid_layout 又没检查，用户只看到内部 traceback |
| OCR 源加**新鲜度告警** | 先跑 layout 再回填 ocr_merged 时，优先级顺序不变但选中的仍是旧 ocr_layout，裁决成果被静默丢弃。顺序不能乱改（会改变两本验证书的选源），所以只加告警 |
| 裁决表用 **page@y0 稳定主键** | 旧版按列表下标取条目，队列顺序一变裁决整体错位；且多差异段会被静默跳过（20 条硬编码里 2 条从未生效） |
| 裁决回填**默认 dry-run** | 它会原地覆写 OCR，而重跑一本 383 页的书要 4.3 分钟；一次误跑不可逆的成本远高于多打一个 --apply |
| 重复页**按内容去重** | 扫描件常见整段页重复；不去重会成段重复正文（实测 19 页） |
| 叠字图层**按字高拆行 + 按几何合并** | 逐对比较（`dedupe_words`）在这类 PDF 上永远判不出来：两套小框同基线并列、文本各不相同，整行大框与紧邻小框又不等长。改成「一行有两簇字高」+「两条候选 x 跨度几乎完全重合」两个纯几何判据。实测成书从 26.1 万汉字（+80.6%）回到 14.8 万（+0.9%） |
| 打印用户文本的脚本**自己修 stdio 编码**，不靠调用方 | 实测 `repair.py` 崩在 `print()` 上时已写完 129/310 页，退出码 1 让 `bookflow.py all` 判整个阶段失败、剩余 181 页一个字没写。业务全对、话说不出口，结果等于全错。用测试扫源码保证 14 个入口都调了 |
| `mark_value` 之类的字符分类函数**认不出就返回 None，不抛** | `NOTE_HEAD` 的 `[\u2070-\u209c]` 里有下标 ₀-₉、上标 i、上标运算符，全不是数字。旧实现 `表.index(s)` 遇到 S₁ 直接 ValueError，整本 `make_md` 失败。一个正区间当成「字符集」用，就埋下这颗雷 |
| 目录页码判据既要**位置**也要**文本形态** | 这本书整页是「标题 /页码」：整行一个框、x0 在版心左边、没有引导点，旧的「右半侧 + 引导点」两条全不成立，13 条目录被压成 12 条怪物、命中 0、成书无章节。补充「斜杠+数字 / 斜杠+罗马数字」，并加负向断言「斜杠前不能紧贴数字」挡住「比例 3/4」 |
| 产物**原子写** | 中途崩溃不能留下「book.md 有、report.json 没有」的半成品 |
| 清理路径**必须带超时且有兜底** | `taskkill` 卡在 WMI/RPC 上会让「Ctrl+C 收尸」永远回不来（比子进程变孤儿更糟）；而 `check=False` 又会让权限不足/进程已消失时静默什么都不做。两个失败方向相反，所以既要 `timeout`，也要在非 0 时补一次 `proc.kill()` |
| 属性位转义**只有一个入口** | `epub3.esc_attr()`。`cover.py` 曾自己 `format(title=...)` 拼进 `alt=""`，书名带引号就产出坏 XML；`esc()` 刻意 `quote=False`，专供文本节点，两者不能混用 |
| 「空样本」当成必然事件 | `statistics.median` / `max()` / `[0]` 都假设非空。`repair.median_char_width` 收不到样本时抛 `StatisticsError`，把 `main()` 里那句友好提示截胡了。统计函数返回 `None`，由调用方决定报错还是降级 |
| 文字层默认 **verify**（抽 + 跑 OCR 对账），而非只抽或不用 | 书的文字层质量参差不齐：完好的那批快 40 倍且有 0 识别错误，残缺的那批（只有页眉页码）直接用会让正文清空。对账是唯一同时拿到「快」和「不静默出错」的办法；`only` / `off` 留给确认过质量的书 |
| **核对（verify）不是必经阶段，失败也不许挡出书** | 它只给人工裁决备料，`md` 已经能出成品。上一版状态汇总把「可选阶段 failed」当成走不动：实测 `runs/lacan` 的 EPUB 3.1 MB 早已产出、716 条待裁决等着人，只因为缺 `jieba` 让 verify 记了一条 failed，`status` 就退出 3、`next` 指向 verify。判据只有一条：`_next_action` 的 failed 分支只扫 `ESSENTIAL`，可选阶段的失败降为 warn |
| **纯扫描书的候选来自 `disagree` 与 `audit`，不来自 `verify`** | verify 的 A 侧是 PDF 文字层，扫描件没有——实测 `sengguan` 文字层 10.0 汉字/页、`ocr_text/` 只有一个 meta，`guixun`/`hegel` 连目录都没有。这条不是配置问题，是代码路径决定的零产出（`active_dirs()` 会排除不可用的 `ocr_text`）。纯扫描书（本项目主力场景）要走 `disagree`（需要第二套引擎）或 `audit`（形近字），状态命令在 `usable=false` 时直接这么说 |
| **每个阶段写自己的产物名，不复用被调脚本的默认名** | `stage_verify` 与 `stage_disagree` 都调 `disagree.py`，上一版都写 `report/disagree.json`，于是「文件在」被当成「verify 跑过」——实测 `runs/hegel` 的 verify 显示 `ok`，而它连 `ocr_text/` 都没有。现改为 `verify.json`，`runs._infer_stages` 按本阶段自己的产物判；读候选的三处按 `disagree.dual.json` → `disagree.json` → `verify.json` 回退（同 schema，只差 A 侧是谁） |
| 交叉验证的 **A 侧必须是文字层** | `disagree.py` 的 verdict 是「倾向哪侧对」，`apply_decisions` 的 verdict=A 是「保留 A 侧不动作」。两侧对调会让更准的来源被判成该被覆盖 |
| 只有 **≥95% 页有正文**的书才让 `ocr_text` 参与选源 | 「部分页有文字」当正文 = 另一半页直接消失；且两套分行口径混在一本书里，跨页合段会在混源页边界误判 |
| 图/表**裁不出来就退回文字块**，不丢行 | 静默丢图只是「少了张图」，静默丢字是「少了段正文」。实测 p053 整页图版原样保留 45 行乱码当 table 块，虽难看但不丢 |
| 「书眉」的判断放在**学习阶段**，丢弃阶段只认「学到与否」 | 曾在丢弃阶段用「窄+短+在边缘」补判书眉，实测吃掉僧官 61 行/453 汉字、《黑格尔辩证法讲演录》20 行。用「与书眉/章名/书名的 Dice 相似度」去救也救不回来——这 61 行最高相似度只有 0.60（阈值 0.75 一行都过不了），全是正文。真书眉在上游已被 `region=header` 标签 + 跨页重复学习 + 自适应带状区三重删净，三重都没拦下的边缘窄短行实测 87/8/805 行（僧官/规训/黑格尔），逐行看过全是正文 |
| 书眉学习窗口取 **0.18H + 窄行守门**，而非 0.11H | 书眉坐多低因书而异：《规训与惩罚》章节书眉 y1 到 13.4% 页高，0.11H 只学到 2 条、漏 9 条，而 `head_band` 有 0.09 硬上限兜不住，残片（「第二章 断头台的场面第一章」）会拼进正文。但 0.18H 里绝大多数行是正文，所以顶部必须配「`w > 0.55W` 的行不参与学习」——学到的文本在 `clean_page` 里不看位置一律删，误学一个正文长句就是全书丢句 |

### 5.1 分层与可观测（2026-11-18 新增）

| 决策 | 理由 |
|---|---|
| **先并存、后统一迁移**，不用一次性改造 | 四个既有工作目录里有 `run-lacan` 的 2825 条裁决表（唯一不可重建）和四本黄金 `book.md`，一次失误没有第二次机会。所以先把 `paths.py` 做成两种布局都认，迁移工具默认只预演、带哈希守卫、可回滚；等工具被验证过，再一次性把四本搬进 `runs/<id>/`。**现在仓库里只剩 tiered 一种**（见 §2.1）。 |
| 布局判定**不看 manifest.json** | 实测：在 flat 目录跑一次阶段写下 manifest，整棵树立刻被判成 tiered，下个阶段去 `work/` 找 `pages/` 找不到。跑一次 `md` 之后 `run-lacan/out/` 会“整个消失”，而每一步退出码都是 0 |
| `input.sha256` 是**唯一**输入身份 | 旧代码只比 `realpath`：同名不同版的 PDF 换进来，所有下游产物看起来仍然“正常”。这是本项目头号风险（静默出错）的又一形态。**2026-11-27 落地**：`bookflow.guard_pdf_identity()` 在 `stage_manifest.inputs()` 之前比指纹，不同且有派生产物就默认 `sys.exit`（`--force` 才作废 `pages/`、`ocr*`、报告与 `manifest.stages`；`review/decisions.json` 挪进 `work/.backup/decisions/<ts>/` 不删）。早先的 `stage_manifest.check_pdf()` 只打印一句提示就放行，已被删除——**有了判据却只用来提示，等于没有** |
| 阶段状态 `ok/degraded/failed/skipped`，**failed 不算做完** | 没有这条，「目录存在」就等于「阶段跑完」。实测 `run-sengguan/ocr_text` 只剩一个 `_textlayer.meta`，与「还没跑」在文件系统上一模一样；而进度条把 failed 算进 done 会在一个阶段失败时仍显示 100% |
| 备份从 `<src>/.bak/` 搬到 `<work>/.backup/<src>/` | 旧路径是**被备份的目录内部**：`prune` 删掉整个 `ocr_merged` 时会连备份一起删（实测过），而只看顶层的统计完全看不见它 |
| 交付物出到 `dist/<book-id>/`，名字带日期段 | 原名字只有 `<title>.epub`：两次运行直接覆盖，回滚只能靠回忆时间点 |
| 页图名**容忍补零差异**（三个模块同一口径） | `pdftoppm` 按页数决定位宽（9 页的书出 `p-1.png`），页级 JSON 一律 `p-001.png`。实测 9 页的书：`make_review` 直接 `FileNotFoundError` 让整轮 `all` 在最后一步失败；`run_layout` 全部「跳过（缺页面图）」而**退出码 0**，脚注静默降级 |
| 表格列数必须**恰好等于**表头 | 多列时旧版照读前 7 列，C 的「替换整行」里有一个未转义的 `|` 就会静默截断，而回填是整行覆盖——等于删正文 |
| 重跑 `verify` **保留人工裁决** | 旧版只恢复 `status`，`verdict`/`replacement`/`note` 被机器新候选整条覆盖。更糟的是会产出「人工整行替换消失、机器新建议却标成已应用」这种自相矛盾的状态 |
| 渲染/选源按**页号集合**判完整，不按“非空” | 渲染中断后 `pages/` 可能只有前若干页，续跑不会补齐；`ocr_layout` 只成功一页也会按优先级压住拥有全书的 `ocr_fix`。下游按现存文件枚举，**发现不了从未生成的页**。另：渲染前 `_clear_page_images()` 清旧页图——换书后新书更短时，旧书多出来的尾页 PNG 会一直留着、变成别人的正文 |
| WebUI 重跑阶段**从 manifest 恢复参数**，请求体只作覆盖 | 重跑界面上没有参数表单，前端发的就是空对象。若直接用请求参数，任务用 `text_layer=off` 跑的书重跑 `md` 会退回默认 `verify`，`ocr_text` 重新参与选源，重排结果和上一次不一样；`render/ocr/textlayer` 还会因缺 `--pdf` 当场 `sys.exit`（PDF 是在「新建任务」里传的）。`server.restore_params()` / `restore_input()` 负责，manifest 缺失时退回显式参数 |
| 第二 OCR 必须换**实现**，不是换档位 | 同引擎的 small/medium 共享字形先验，共同犯的错完全隐形，比出来的只是参数差异；PDF 文字层更不是「一次识别」，与它比得到的是断行/编码差异（lacan 旧队列 39.1% 行差异、45% 是 align 噪音）。只有 tesseract 这类不同实现才是 `disagree` 判据成立的输入。实测同页图跨引擎 3946 处分歧，分桶后 han 1515 / symbol 1449 / align 982 |
| 分歧**默认分桶**，只有实质文字候选进人工队列 | 「待办数量」若把断行错位与符号差异混进来，既不能比也不能做（两本书差 14.4 倍里大部分是这类）。`han` 进队列、`symbol`/`align` 作诊断，判据复用 `split_disagree.classify()`（纯函数、有测试），不重写一份 |
| 裁决表用 **revision** 做并发闸门 | `/decisions` 是「读—改—整份写回」：人打开页面后 AI 提交一批、人再提交旧页面里攒下的判定，就会把 AI 的新裁决整条覆盖掉，而双方都以为写成功了。revision 的语义是「**内容**改过几次」——按内容是否变化决定前进，否则 `table --import` 的幂等断言当场红。POST 缺 `base_revision` 直接 400（把「没带」当「不设防」是唯一能绕过保护的姿势） |
| 同页同词多处必须记 `occ`，认不出就**禁用一键采纳** | `audit` 的 `pos` 是 book.md 偏移，回填在 OCR 目录里做，中间隔着合段/删页眉/裁图区——对不上。可用的是候选自带 `ctx`，且**锚点固定在第 20 字符**（不能用 `find`，ctx 里可能有第二个同词）。认不出实例就标 `need_line_confirm`，界面禁用 A/B 并拦住快捷键：猜错位置比不给建议糟得多 |
| 换书用 `--new-run` 表达「这是另一本书」 | `--force` 与 `--new-run` 行为相同（作废重跑）但语义不同：前者是「产物旧了重做」，后者是「PDF 换成另一本，上一本结论全不适用」，会在 `manifest.input_history` 留痕。半年后看目录才知道它曾经住过另一本书 |
| audit 候选**按上下文定位到具体实例** | 同页出现多处同一个错词时，旧代码取「第一个含该词的行」再改「行内第一次出现」，于是第二条候选指向前一个实例——裁决是 B（整行覆盖），回填时改坏本该保留的那一处。现在用候选自带 `ctx`（命中点前 20 字 + 后 18 字，锚点固定在第 20 字符）与每处实例的等长窗口比相似度，最高分领先 `INSTANCE_MARGIN` 且过 `INSTANCE_MIN_SCORE` 才采信；认不出就降级成 `?` + L3 |
| WebUI 后端用**纯标准库**，不引 FastAPI | OCR 要跑在已装好 OCR/GPU 依赖的 Python 解释器或便携包内置运行时上。为了一个本地界面让用户再动那套环境，代价远大于收益；单用户工具只需要一个线程化 HTTP server + SSE |
| 前端**零构建**（原生 ES module） | 无 npm/无 CDN/可离线，`bookflow.py ui` 一条命令就能起完整界面。代价是没有组件生态——对这个规模的界面不值得 |
| 回填**必须** `confirm: true` + 先干跑 | 回填会原地覆写页级 JSON，一次误点不可逆。界面强制走「预览 → 确认 → 执行」，且预览复用 `apply_decisions.plan()`，不重写判定逻辑 |
| 阶段入口按**现在点下去会不会失败**给，不按「跑过没有」给 | 两个实测：所有未跑阶段原来连按钮都没有（死行）；而「有产物」并不等于「还能重跑」——四本书的 `render` 都是 `ok` 但源 PDF 已不在本机，hegel 的 `verify` 是 `ok` 但 `ocr_text` 里一页 JSON 都没有。判据统一成 `stage_runnable()`，跑不了的把理由写在行内 |
| `stage_runnable()` **纯文件系统检查、绝不抛** | 它挂在 `/api/state` 的渲染链上（对每本书、每个阶段调一次），读大 JSON 或跑子进程会拖慢整页；而一个列不出目录的权限问题没有资格让整页报错，所以异常一律降级成「不可运行 + 理由」 |
| 键盘绑定**抽成 `js/keys.js`**，视图只认动作 id | 视图里写 `if (k === "a")` 时，改键就必须改视图，而按钮上的键帽还得另找地方同步——两处一旦不同步，按钮上写着 A、按下 A 却什么都没发生。现在 `matchKey(ev)` 返回动作 id，键帽取 `keyLabel(keys().useA)`，同一个事实源 |
| 一个动作一颗键，**不收双绑** | 原先 `↑↓` 与 `j/k` 双绑。双绑让「设置面板里当前生效的是哪颗」说不清，也让人没法只改掉自己不想用的那颗。缩放保留 4 颗独立键而不是「一颗键循环」：一次按到 300%，不用按三次还盯着画面数 |
| 改键偏好**存不住只降级不报错** | 隐私模式下 `localStorage.setItem` 会抛异常。存不住偏好是小事，为它白屏是大事 |
| 画廊 EPUB 上下文只读解析 + `has_more` 严格含上限语义 | 后端直接解析当前 run 最新 EPUB 的 OPF spine 与 XHTML，按图片 `basename` 精确匹配并返回结构化块投影（前端零 `innerHTML`）；`has_more_before/after` 仅在「仍有剩余块且未触达 `EPUB_CONTEXT_MAX=60`」时为 `true`，触顶改返 `remaining_before/after` 显示静态提示，杜绝点击无反应的死按钮 |
| 禁用按钮**不写 `pointer-events: none`** | `.btn[disabled]` 一旦设 `pointer-events: none` 会同时杀死 `cursor: not-allowed` 与原生 `title` 提示；改为 `:not(:disabled):not([aria-disabled="true"])` 保护 hover/active，并在需要跨浏览器稳定提示的控件（如未定位回退后的「单行切片」与缺副 OCR 时的「仅双引擎交叉比对」）上使用 `aria-disabled="true"` + 点击拦截 |
| `decisions --with-dual` **区分中断与降级**，SSE 页进度正则**锚定行首** | `sh()` 在 Ctrl-C 时 `sys.exit(130)`，`--with-dual` 降级分支必须按 `_is_interrupt_exit()` 放行中断（不吞 Ctrl-C、不继续写清单）并经 `stage_manifest.note()` 如实落盘 `ocr2` 状态；`jobs.py` 的 `RE_PAGE_PROGRESS` 锚定行首 `^\s*(?:页\s*)?(\d+)\s*/\s*(\d+)(?:\s|$)`，防止步骤标签或日期被误当页进度推送 |

## 6. 为什么不用 pandoc

pandoc 3.8 本机可用，实测同一份 `book.md`（556 KB EPUB，0.68 s）它能正确产出
`epub:type="noteref"` / `aside[epub:type="footnote"]`，这一点和自建构建器等价。
但有三处必须自建才能控制：

| 差异 | pandoc | 自建 `epub3.py` |
|---|---|---|
| 脚注作用域 | `footnotes-end-of-document`：注文堆在**文件末尾**，长章要翻很远 | 按引用顺序就地渲染，`aside` 紧跟该章正文 |
| 页尾注（无锚点的注） | 不支持。`> ① …` 被当成**引用块**，其中以数字开头的还会被误判成**有序列表**（实测 41 处） | `aside[epub:type="endnote"]`，与弹窗脚注语义区分 |
| 章切分 | 按 Markdown `#` 数量（`--split-level`），章级别写死 | 按本书印刷目录给的层级，讲/章=1、节=2 |
| 输出目录 | `EPUB/text/`、`EPUB/styles/`，另加 `com.apple.ibooks.display-options.xml` | 扁平根目录，与 `cover.py` 的注入路径一致 |

结论：pandoc 在**纯文档转换**上更强（表格、公式、交叉引用、`--reference-doc`），
但本书流水线需要的是"按已确定的层级切章 + 精确的脚注语义 + 页尾注兜底"，
三样都要改它的默认行为，成本高于自己拼 600 行 XML。**如果将来要支持双栏/表格
结构化，应当考虑接 pandoc 而非继续自建。**

## 7. 已知限制

- 双栏与复杂数学公式不做语义级重建（公式与不规则表格按区域裁图保留原貌）。列数一致（≥2×2 全角空格分列）的可读表格在 EPUB3 中渲染为 HTML `<table class="book-table">`；列数乱跳或带复杂框线的表格按 REG+OCR 并集框线裁成 `tbl-*.png`，确保边框完整且不与同页插图撞名。
- 同带多框合成示意图由 `_merge_figure_boxes()` 合并，内部或紧邻 `vision_footnote` 子标签一并吸收并从脚注通道剔除，图题/表题去重绑定并消费至 `gone`，不再漏成孤立脚注或粘进正文。
- **插图裁切依赖 `pages/`**：`prune` 阶段删掉页图后重跑 `md`，图会降级成 table 块（文字不丢，图没了）。
- ~~页顶/页底窄短行规则会丢真正文~~ **已修**（2026-11-16）：删掉位置判据、只拦「非文字碎片」；
  判据与实测见第 5 节。修前僧官丢 61 行/453 汉字，修后回归正文。
- ~~`notes.linked` 比实际弹窗数多 1~~ **已修**：多出的那 1 条正是上面那条规则丢掉的锚点行
  （p278 `光绪帝，数年后"转僧录司正印"①。`），规则修好后自动对齐（165 = 165）。
- 目录页缺失或为图片的扫描件，会退化为按字号猜标题，准确率显著下降。
- 段落跨页时若正文首行无缩进，可能与上一段错误合并或断开。
- OCR 仍有 1% 左右的字级错误（人/入、己/已），引用原文前请对照原书。
- 版面分析（PP-DocLayoutV3）不是 100% 准，作为辅助判据而非真值。
- 脚注锚定率受 OCR 制约，不是算法问题：新书 110/243 个有脚注的页面，正文里
  一个圈号都没被识别出来，这些注只能整章排在末尾。

## 8. 大模块拆分架构（已完成）

原 5 个超千行单体文件均已按「对外门面兼容、内部单向无环子模块」原则完成拆分，所有生产代码单文件均收敛至 1000 行以内：

| 原模块 | 拆分后结构 | 对外门面与兼容约定 |
|---|---|---|
| `layout.py` | `layout/` 子包：`text` / `heads` / `figures` / `notes` / `toc` / `assemble` / `__init__` | 包根 `__init__.py` 全量 re-export `elen`/`norm`/`build`/`load_pages` 等公共与测试依赖符号，`build()` 默认数据源路径仍指向仓库根目录 |
| `decisions.py` | `decisions.py`（CLI + 门面）+ `decisions_core/`：`schema` / `store` / `sources` / `collab` / `rules` | 保留顶层 `stdio.utf8_stdio()` 与门面属性代理，确保测试对 `decisions.locked`/`submit` 的 `mock.patch` 与 CLI 入口零改动兼容 |
| `bookflow.py` | `bookflow.py`（CLI `main()` + 门面）+ `bookflow_lib/`：`env` / `textlayer_ops` / `sources` / `stages` / `agent_cli` / `_facade` | `HERE` 指向仓库根目录；通过 `_facade` 让内部调用透传顶层 `bookflow` 模块上的测试打桩 |
| `webui/server.py` | `webui/` 包内解耦：`jobs.py` / `crops.py` / `views.py` / `server.py` | `server.py` 保留 HTTP 路由、SSE 与全量 re-export；子模块统一通过 `webui.xxx` 导入并通过动态解析共享 `ROOT`/`PY`/`BOOKFLOW` 与唯一 `HUB` |
| `webui/static/js/proofread.js` | `proofread.js` + `proofread/` 原生 ES 子模块：`actors` / `diff` / `evidence` / `decide` / `modals` | 顶层零 DOM/存储副作用并持续导出 `holdsLease`/`actorStringOf` 等纯函数（`tests/test_webui_js.py` Node 直测），零构建成本 |
