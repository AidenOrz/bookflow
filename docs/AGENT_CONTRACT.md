# AGENT_CONTRACT — 在一个 agent 手里怎么用这个项目

> 这份文件是**给 AI agent 的接入与接口契约**（CLI、JSON 字段、退出码、WebUI API、租约与工作循环）；
> 本项目常驻开发与测试规则见 [../AGENTS.md](../AGENTS.md)，给人看的教程见 [../README.md](../README.md)。
> 它是契约：下面每条命令、每个字段、每个退出码都可以被脚本依赖，改动要同步这里。
> 人机共用同一套事实来源，所以人读 [README.md](README.md) 与这里**不许说两套话**。

---

## 0. 三十秒版本

> 下面的 `python` 指**装好依赖的那个解释器**（本机是 `E:\ocr-venv\Scripts\python.exe`，
> PATH 上的 anaconda 缺 OCR 依赖）。先跑第一条 `doctor`，它会打印自己用的是哪个解释器。
> 依赖清单见 [ENVIRONMENT.md](ENVIRONMENT.md)。

```powershell
python bookflow.py doctor                        # 环境能不能跑，缺什么会让哪个阶段跑不了
python bookflow.py status --work runs/lacan      # 这本书到哪一步、卡在哪、下一步做什么
python bookflow.py status --all-runs --json      # 同上，机器可读（stdout 只有一份 JSON）
python bookflow.py review --work runs/lacan --pending --n 20 --json   # 领一批未裁决项（切片图 + 索引）
python bookflow.py review --parse --sheet runs/lacan/report/review-0001.json --input reply.txt --json  # P1 回复转提交 JSON
python bookflow.py judge --work runs/lacan --input parsed.json --actor agent:claude --json            # 无头提交（带锁+L3守卫）
python bookflow.py apply --work runs/lacan --apply --then layout,md,epub --json                       # 回填并重跑下游阶段
python bench.py --fixture --json                                                                      # 端到端脱敏基准测试（不污染 fixture）
```

**不要**用 `ls` 翻 `work/` 目录判断进度，也不要自己写脚本解析 `report.json` /
`qa.txt` / `decisions.json`。理由见第 2 节——那三件事都有已知的坑，而且坑都踩过。

---

## 1. 铁律（违反会产生「静默错误」，这是本项目的头号风险）

| 不许 | 为什么 |
|---|---|
| 用 `ls`/`dir` 判断某阶段是否跑完 | **目录存在 ≠ 阶段跑完**：`runs/sengguan/work/ocr_text` 只剩一个 `_textlayer.meta`，与「还没跑」在文件系统上一模一样；manifest 才是唯一事实源 |
| 自己数 OCR 目录里的页数就当「覆盖全书」 | 覆盖率要拿 `pages/` 的页号集合比。实测 `ocr_layout` 可能只有 1 页却按优先级压住有全书的 `ocr_fix`，缺的页就是整段正文消失，退出码还是 0 |
| 手改 `decisions.json` 或 `ocr*/` 里的页 JSON | 裁决表是全项目**唯一不可重建**的产物；回填必须走 `apply_decisions.py`（它会先备份、只改命中的行、回写 status） |
| 只读 `report.json` 的 `qa.para_issues` 就报「有 60 个段落异常」 | 那个清单**有上限**（60 条 / 40 条）。实测 lacan 存了 60 条，重算 book.md 是 **619** 条。用 `status.py`，它两支都报 |
| 自己写一套「该读哪个 OCR 目录」的顺序 | 优先级 + 覆盖率换源 + 新鲜度告警 + 文字层派生判定全在 `bookflow.ocr_dir()` 里。抄一份就会得到「状态说能跑、md 实际读了另一份」 |
| 跑 `--force` 重跑 OCR「试试看」 | 半小时起步，而且会覆盖现有的 `ocr/`。要重跑先看 `status` 给的 `why_not` |
| 用 `--new-run` 修任何问题 | 它的语义是「这个 PDF 是**另一本书**」：会作废旧页图/OCR/报告。只是产物旧了要用 `--force` |

---

## 2. 标准入口

### 2.1 `bookflow.py status` — 状态汇总

```powershell
python bookflow.py status --work <run-id|目录>        # 人读
python bookflow.py status --work <...> --json         # 机器读
python bookflow.py status --all-runs --json           # 全部书目
python bookflow.py status --work <...> --check        # 附带环境自检
python bookflow.py status --work <...> --compare <before.json> --json  # 对比回填/重编前后指标
```

**退出码**：`0` 无阻塞项 ｜ `2` 找不到 run ｜ `3` 有阻塞项（**必经阶段** failed，或下一步做不了）｜ `1` 参数错。

**JSON 顶层字段**（`schema = "bookflow.status"`）：

| 字段 | 内容 |
|---|---|
| `run` | `id/path/layout/title/pages/progress{done,total,percent,current}/source_pdf/input_sha256` |
| `stages` | 固定 9 项（`manifest.STAGES`），每项 `stage/status/at/count/detail/can_run/why_not/inferred`。`status ∈ ok\|degraded\|failed\|skipped\|missing`；`can_run=false` 时 `why_not` 是**人话理由**（不是「缺文件」） |
| `ocr` | `dirs[]`（每项 `name/pages/covered/want/coverage/updated/producers/in_priority`）+ `chosen`（md 实际会读哪个）+ `chosen_reason` |
| `decisions` | `present/total/pending/stats{A,B,C,?}/status/locatable/unlocatable/invalid/source{a,b,queue_from,a_engine,b_engine,bucket}/by/levels{L0,L1,L2,L3}/l3_pending/escalated/need_line_confirm/collab{unjudged,machine,agent,rule,human}/high_freq_groups/lease/revision/path`（其中 `status ∈ pending\|applied\|missing\|invalid`，`total == locatable + unlocatable + invalid`） |
| `qa` | `stored`（report.json 里存了什么，含每份清单的 `kept` 与上限 `cap`）+ `recount`（重算 book.md 的全量，`para_total/para_kinds/para_sample[{kind,line,page,text}]/notes/dashes`）+ `delta{para_report,para_recount,truncated}` |
| `artifacts` | `report[]`（文件名/字节/路径）、`epub`、`sheets[]`（已有的切片图批次） |
| `next` | **唯一**的下一步：`{stage,status,can_run,why_not,say}` |
| `blocked` | 布尔。为真时退出码是 3 |
| `problems` | `[{level,kind,say}]`，`level ∈ error\|warn\|info`。`kind` 是稳定枚举：`ocr_coverage / ocr_source / ocr_source_mismatch / stale_source / qa_truncated / note_broken / note_anchor / dash / review_warning / stage_failed / blocked / optional_stage_failed / verify_not_applicable / no_source_pdf`。只有 `error` 才让 `blocked=true` |
| `compare` | 仅 `--compare <before.json>` 时出现，含 `metrics{pending,applied,missing,cjk_chars,para_total,note_broken}` 前后差值 |
| `doctor` | 仅 `--check` 时出现，见 2.2 |

`next.stage` 的**必经集合**只有 `render/ocr/md/audit/epub`（`ESSENTIAL`）。
`textlayer/layout/verify` 不算——实测四本里三本的文字层不可用、黑格尔的 layout 一条页 JSON 都没有，
但四本都出了 EPUB。把它们算成必经，这个命令就会永远说「下一步：跑 textlayer」，第二天就没人信了。

这条不止影响「缺了要不要催」，也影响 **failed 算不算走不动**：只有必经阶段的 failed 才进
`next`、才置 `blocked`、才给退出码 3。可选阶段（`textlayer/layout/verify`）失败只报
`level=warn / kind=optional_stage_failed`，正文照出。
实测教训：`runs/lacan` 的 EPUB 3.1 MB 早已产出、716 条待裁决等着人，却因为缺 `jieba`
让 `verify` 记了一条 failed，命令报「先修 verify」并退出 3——**防线被自己的状态汇总判成故障**。
`stage_verify_guarded` 的 docstring 与 `ESSENTIAL` 的注释都写着「失败也不能挡住出书」，
状态汇总必须遵守同一条。

纯扫描书（主力场景）的 `verify` 是**结构性跑不了**：A 侧要靠 PDF 文字层，而扫描件没有。
这时 `problems` 里会出现 `kind=verify_not_applicable`（`level=info`），明说「不是故障」，
并指出候选其实来自另外两条路——`disagree`（双引擎互证）与 `audit`（形近字清单）。
判据是 `work/ocr_text/_textlayer.meta` 的 `usable=false`（跑过并判定不可用），
与「还没跑」不是一回事。
当 `decisions.json` 尚不存在或为空、而 `audit.json` 或 `report.json` 的 `fix_candidates` 已存在时，
`next.stage` 会提示运行 `decisions` 收敛校对清单。

### 2.2 `bookflow.py doctor` — 环境自检

```powershell
python bookflow.py doctor [--json]
```

退出码 `0` 必需依赖齐全 ｜ `3` 缺必需项。

每项带 `optional`：`pypdf`（书签/元信息，缺了退回目录页识别）、`winocr`（Windows 原生 WinRT 第二 OCR）与 `tesseract`（跨平台第二 OCR，只被 `ocr2`/`disagree` 用）是**可选**的，缺了不算「阶段跑不了」。这条刻意分开：
第一版把它们算进 `blocked_stages`，于是自检在一台一切正常的机器上说「epub 跑不了」——
自检说一次假话，人就再也不看它了。

**先确认解释器，再断言依赖缺失。** `doctor` 第一行会打印它正在用的解释器路径；
一台机器上常有多个 Python，PATH 上那个未必装了 rapidocr。实测教训：在 anaconda 上得出
「本机没装 jieba」的结论并 `pip install` 进去，而项目真环境里 jieba 早就装好了——
既误判了环境，又污染了一个不该改的环境。判据：**换解释器重跑 `doctor` 再下结论**。

依赖清单、各依赖挡哪个阶段、外部程序（poppler / tesseract）怎么装，见
[ENVIRONMENT.md](ENVIRONMENT.md)——那是唯一事实源，本节不重复。

### 2.3 `bookflow.py review` / `judge` — 领一批待裁决项、解析回复与无头提交

```powershell
python bookflow.py review --work runs/lacan --pending --n 20 --json   # 只切未判项，输出索引 JSON
python bookflow.py review --work runs/lacan --list-only               # 只做批次规划，不出图
python bookflow.py review --work runs/lacan --group "已→己" --by agent # 按词对与归属过滤
python bookflow.py review --work runs/lacan --start 20 --n 20 --from audit --tiles  # 切 audit 来源并导出单条图
python bookflow.py review --work runs/lacan --only eyes|noise|all     # 按差异类型过滤（默认 eyes）
python bookflow.py review --parse --sheet runs/lacan/report/review-0001.json --input reply.txt --out parsed.json --json
python bookflow.py judge --work runs/lacan --input parsed.json --actor "agent:claude" --json
python bookflow.py judge --work runs/lacan --accept-confident --min-ratio 10 --only eyes --dry-run --json
python bookflow.py judge --work runs/lacan --group-verdict B --group "已→己" --base-revision 2 --json
python bookflow.py decisions --work runs/lacan --from all --merge [--with-dual]
python bookflow.py apply --work runs/lacan [--src ocr_fix] [--apply] [--then layout,md,epub] [--json]
python bookflow.py ocr2 --work runs/lacan [--engine auto|winocr|tesseract] [--dst ocr_win|ocr_tess] [--lang chi_sim] [--psm 3] [--procs 5] [--limit-pages 20] [--force]
python decisions.py rule --work runs/lacan --pattern "已经" --replacement "己经" --exclude "自己" [--scope decisions|book] [--apply --base-revision 2 --json]
```

产物成对落在 `report/`：

```
report/review-0001.png     # 竖拼的对照图（一屏 N 条，模型看图用）
report/review-0001.json    # 索引：图上第 k 条 <-> 裁决 key 的唯一桥梁
```

索引 `tiles[].no` 从 1 开始，**与图上的编号一致**，顺序与 `decisions.json` 一致，且每条附带
`group / level / need_line_confirm / occ / by / note`。`filters` 记录本次生效过滤条件；
**定位失败的条目全部进 `skipped[]` 并带原因**——不许静默丢（那是丢证据）。

`review --parse` 同时支持 `PROMPTS.md` P1 行格式（`1) A ...` / `2) B ...` / `3) 待定` /
`4) C 原字是「...」`）与 JSON 数组；命中 `need_line_confirm=true` 时会自动降级为 `? + L3`
并警告。输出可直接喂给 `bookflow.py judge`（与 WebUI 共用 `decisions.submit()` 与跨进程文件锁），
退出码 `0` 成功 / `1` 参数或校验错 / `2` `revision` 或 `lease` 冲突。

### 2.4 单条切片图直达

```
GET /api/runs/{id}/crop?page=p-021.png&y0=1436.3&context=1
GET /api/runs/{id}/page?page=p-021.png[&box=x0,y0,x1,y1]
```

`context` 是上下各带几行（默认 5）。实测体积：`context=5` → 2087×2452 / 168 KB，
`context=1` → 2087×732 / 73 KB，`context=0` → 1762×396 / 101 KB。
逐条拉 1500 条 ≈ 250 MB，所以**批量裁决一律用 `review` 阶段**，不要循环打 `/crop`。

### 2.5 `bench.py` — 端到端成书基线基准

```powershell
python bench.py --fixture --json                        # 跑内置 7 页脱敏测试集（输出纯 JSON）
python bench.py --work runs/lacan --json                # 跑指定工作目录（产物落临时目录，不污染原目录）
python bench.py --fixture --json --compare base.json    # 对比各项指标差值
```

运行 `layout.build` + `fix.apply` + `qa.run` + `epub3.build` + `epub3.validate`，作为**结构与质量指标回归闸门**（输出 `schema = "bookflow.bench"`，保留单字段 `book_md_sha256` 与 `compare.book_md_unchanged` 捕捉「同长度换字」，不产出 `page_map_sha256`）：
含 `elapsed_ms` / `stage_ms`、`book_md_sha256`、`pages`、`cjk_chars`、`toc_entries`、`matched`、
`notes{total,linked,orphan}`、`regions{figures,tables,garbled_tables,plates,images_made,images_failed}`、
`qa_counts`、`epub{chapters,notes,nav,files,validate_errors}`，以及可选 `compare{baseline,book_md_unchanged,delta}`。

### 2.6 `bookflow.py apply` / `decisions` / `ocr2` / `mineru` — 统一闭环命令

- `bookflow.py all|ocr --work <dir> --pdf <path> --ocr-engine auto|mineru|rapidocr`：
  引擎路由优先级为 **显式 `--ocr-engine` > 环境变量 `BOOKFLOW_OCR_ENGINE` > `manifest.params.ocr_engine` > `auto` 探测**；`auto` 沿用原书引擎（不破坏老目录），新书全本在独立环境 `mineru-kit` 就绪且单卡显存 ≥6000 MiB 时优先选 `mineru`（调用 `run_mineru.py` 走 `--tier standard` 产出 `work/ocr_mineru/`，并在 `all` 中自动 `skipped` `repair`/`layout`）；`manifest.params.ocr_engine == "mineru"` 时默认选源 `ocr_merged > ocr_mineru`，显式 `--ocr-engine rapidocr` 可覆盖；`stage_md` 会记录 `md_src` 与 `md_src_explicit` 并在无新显式覆盖时持续沿用（直至重跑 `ocr`/`layout`）；`disagree.py --align page` 支持块级与行级 OCR 跨粒度页级汉字对齐（`stage_disagree` 遇 MinerU 源自动启用）。
- `bookflow.py apply --work <dir> [--src <dir>] [--decisions <path>] [--apply] [--then layout,md,epub] [--json]`：
  默认 dry-run；带 `--apply` 时调用 `apply_decisions.py --apply`，若给 `--then`（逗号分隔阶段），
  自动从 manifest 恢复参数/输入并按序通过 `stage_manifest` 执行（缺 `rapid_layout` 或 `--no-layout` 时告警跳过 `layout` 并继续 `md`/`epub`）；`--json` 输出纯 JSON（`schema = "bookflow.apply"`）。
- `bookflow.py decisions --work <dir> --from <disagree|audit|queue|fix|qa|all> [--merge] [--out <path>]`：
  `fix` 来自 `report.json` 的 `fix_candidates` + `dash_candidates`；`qa` 来自 `qa.low_score` + `qa.short_lines`；
  `all` 合并可用候选并保留已有人工裁决与 `L3`/`conflict_locked` 锁。`bookflow.py all` 在 `audit` 之后会自动跑受保护的 `--from all --merge`（失败只告警，绝不阻塞 `epub`）。
- `bookflow.py ocr2 --work <dir> [--engine auto|winocr|tesseract] [--dst <dir>] [--lang chi_sim] [--psm 3] [--tessdata ...] [--procs 5] [--limit-pages N] [--force]`：
  包装 `run_ocr2.py` 并记录 `commands.jsonl` 与 `manifest.stages.ocr2`；默认 `auto` 在 Windows 上优先使用零安装 WinRT 原生 OCR（输出 `ocr_win`），不可用时退回 Tesseract（`ocr_tess`）。

---

## 3. WebUI 接口（需要"人也在场"时用）

服务：`python bookflow.py ui`（`127.0.0.1`，默认端口 8765，占用则递增）。契约全文在
[../webui/API.md](../webui/API.md)，agent 主要用这几条：

| 用途 | 请求 |
|---|---|
| 环境自检 | `GET /api/doctor`（等价于 `status.doctor()`） |
| 探测本地 PDF | `POST /api/probe-local`（传 `pdf_path`，返回 `{path, pages, meta}`，免大文件上传） |
| 拿全仓或单书状态 | `GET /api/state` 或 `GET /api/runs/{id}/status`（等价于 `status.book_status()`） |
| 领待裁决清单与协同分布 | `GET /api/runs/{id}/decisions?only=eyes` 或 `GET /api/runs/{id}/collab` |
| 提交裁决 | `POST /api/runs/{id}/decisions`，**必须带 `base_revision`**（可选 `lease_token` / `actor` / `force_l3`）；不一致 409 且一个字节不写 |
| 人工重绑 / 标记失效 | `POST /api/runs/{id}/decisions/relocate`（`action="rebind"\|"invalidate"`，需 `base_revision`）与 `GET /api/runs/{id}/page-lines?page=p-021.png[&src=...]` |
| 批量快采 / 整组裁决 | `POST /api/runs/{id}/decisions/batch`（`action="accept_confident"` 或 `"group_verdict"`，转发至 `decisions.accept_confident` / `apply_group_verdict`） |
| L2 规则预览 / 应用 | `POST /api/runs/{id}/rule/preview`、`POST /api/runs/{id}/rule/apply`（需 `base_revision` + `confirm: true`，支持 `scope="decisions"\|"book"`） |
| 干跑回填 | `POST /api/runs/{id}/apply/preview`（返回全部 `missing` 及结构化 `diag{code,causes,candidates}` 与 `counts.text_fallback`） |
| 真正回填 | `POST /api/runs/{id}/apply`，**必须 `confirm: true`**，转调 `bookflow.py apply --apply --then layout,md,epub` |
| 目录覆盖 / 个别脚注绑定 | `POST /api/runs/{id}/toc/override`（写入 `review/toc_overrides.json`）、`POST /api/runs/{id}/notes/bind`（写入 `review/note_bindings.json`），随后重跑 `md` + `epub` 生效 |
| 图示与表格清单 | `GET /api/runs/{id}/figures`（取 `report.json` 的 `layout.regions.items`，缺省扫 `images/`） |

409 不是"重试就好"：它意味着**另一个人或 agent 在你读完之后改过这张表**。
正确动作是**重新拉清单、重新判断**，不是拿新 revision 把旧判定再提交一遍。

---

## 4. 人机协同：谁在改这本书

多 agent / 人机同时校对同一本书时，用**租约**避免互相覆盖（`decisions.json` 顶层的
`lease` 块，见 [../webui/API.md](../webui/API.md) §4「租约」）：

```powershell
python lease.py --work runs/lacan status
python lease.py --work runs/lacan acquire --owner "agent:claude" --role agent --ttl 60 --json
python lease.py --work runs/lacan extend --token <T> --ttl 60
python lease.py --work runs/lacan release --token <T>
```

五条约定：

1. **租约不推高 `revision`**。`revision` 的语义是「裁决**内容**被改过几次」，租约是协作状态。
2. 过期的租约视为无人持有，但 `status` 会如实报 `expired: true` 与原持有者——
   这样你能看出「上一个 agent 卡住了」，而不是以为自己被永久锁在外面。
3. 人是最终裁决者：`acquire --force` 可以接管，并在 `lease.took_over_from` 留下原持有者。
4. **锁的归属看 `token`，不看署名。** 署名的语义是「谁写这条判定」（进 `by`），
   `token` 的语义是「这批活谁领的」——两者会分叉：WebUI 里持锁期间改一次校对者姓名，
   `owner` 还是旧的、`token` 没变。拿署名比就判成「被别人锁住」，只能 force 抢回自己的锁。
   判据：`holdsLease()` 在 `webui/static/js/proofread.js`（有纯函数用例），后端是 `lease.check()`。
5. **WebUI 领锁时的 `role` 跟校对者类别走**：类别「人工」发 `role="human"`，「AI 助手」发
   `role="agent"`。以前这里写死 `human`，等于让一个自称 AI 的界面拿到了人的权限。

---

## 5. 裁决的分级：什么时候该让 agent 上场

详见 [../PROMPTS.md](../PROMPTS.md)。对 agent 只有一句话：**只输出「哪一处、该用哪个字」的结构化判定，
改由脚本执行**。不要输出改写后的全文——一旦输出全文就无法确认它只改了该改的地方。

```
L0 确定性规则（脚本自动）→ L1 看图裁决（多模态模型，一屏 20~40 条）
→ L2 归纳规则（模型提炼，落成规则）→ L3 人（人名/术语/引文、原书自身可能有误、结构判断）
```

停止条件（`PROMPTS.md` 定死的三条，现已由 `decisions.submit()` 自动回传与拦阻）：本轮候选 < 5 停（`stop_hints`）；
确认率 < 30% 停（`confirm_rate`）；同一处被改两次自动记录 `history` 升级为 `level="L3"` 并设 `conflict_locked=true` 拦截 agent 再次覆盖（仅人工或 `--force-l3` 可改）。

**"谁是人"是白名单**：只有 `actor` 以 `人:`/`human:` 开头、或当前活跃租约 `role="human"` 才算人；
其余一律按 agent 处理——包括你不传 `--actor` 时得到的默认值 `cli` / `webui` / `rule:l2`。
所以 `conflict_locked` 条目上想改字，要么改用人的身份，要么显式 `--force-l3`（那是一次需要你负责的确认）。

---

## 6. 一份典型的 agent 工作循环

```
1. status --json            -> 读 next / decisions.high_freq_groups / pending
2. review --pending --n 20  -> 拿到 tiles[]（含 crop 图、A/B 文本、need_line_confirm/occ）
3. 看图/读文，逐条判 A/B/C/?  -> 高频组可先走 decisions.py rule 干跑 + --apply
4. review --parse -> judge  -> 或 POST /decisions（带 base_revision / lease_token / actor）
5. POST /apply/preview      -> 看 counts：apply / already / missing 各多少
6. POST /apply（confirm）   -> 回填 + 自动重跑 layout/md/epub
7. status --compare <快照>  -> 回来确认 blocked=false、pending 减少、epub 更新与指标变化
```

第 5 步的 `missing` 不为 0 时要停下来看：它意味着裁决表里有条目的 `y0` 在当前正文源里
找不到对应行（常见原因：先回填了、没重跑 layout）。继续往下走不会报错，只会让那几条裁决
静默失效——这正是本项目最不能接受的事。

---

## 7. 文档地图

| 想知道什么 | 看哪 |
|---|---|
| **依赖装什么、哪个解释器、缺了挡哪个阶段** | [ENVIRONMENT.md](ENVIRONMENT.md) |
| 系统目标、边界、模块清单、数据流、关键设计决策 | [architecture.md](architecture.md) |
| 命令、实测数据、已知限制 | [README.md](README.md) |
| 做到哪了、下一步 | [HANDOFF.md](HANDOFF.md) |
| 长期知识、约定、踩过的坑（每条都有真实案例） | [MEMORY.md](MEMORY.md) |
| 项目常驻开发、修复与强测试规则 | [../AGENTS.md](../AGENTS.md) |
| WebUI 契约（冻结） | [../webui/API.md](../webui/API.md) |
| 分级裁决策略与提示词 | [../PROMPTS.md](../PROMPTS.md) |
