# HANDOFF — 交接现状

更新时间：2026-12-26

## 2026-12-26：WebUI 新增全量中英双语切换与双栏工作台设置面板

- **轻量零依赖 i18n 架构（`webui/static/js/i18n.js`、`webui/static/js/i18n/en.js`）**：
  - 采用中文源键 + `EN_DICT` 英文词典（983 条，全量覆盖 5 大视图、顶栏、弹窗、参数与状态、内置方案与 `doctor` 常见依赖说明）；缺失键自动回退中文，用户自定义书名/方案名/原始日志保持原样，`proofread/actors.js` 落盘署名仍保留 `人:` / `agent:` 前缀协议；
  - 新增 `translatedMap()`（`Proxy` 动态包装既有导出标签表）、`translatePreset()`、`translateDoctorItem()`、`dataModeLabel()` 与 `localStorage` 持久化（`bookflow.lang.v1`）。
- **双栏四分区设置面板重构（`webui/static/js/settings.js`、`webui/static/css/settings.css`）**：
  - 720px 双栏弹窗（`< 640px` 自动切为顶部横向页签），统一使用单色 SVG 图标与 `base.css` 令牌，分为「通用与语言 / 校对快捷键 / 校对偏好 / 关于与环境」4 个分区；
  - 快捷键重排为 3 组（判定 / 导航与过滤 / 原页视图与缩放），新增已改蓝点与单键恢复；校对偏好直连署名（`bookflow.actors.v1`）与网格默认布局（`bookflow.proofread.gridPrefs.v1`）并通过事件实时同步校对页；关于与环境首次接入 `GET /api/version`（版本、目录模式、路径一键复制与环境自检直达）。
- **顶栏快捷切换与脏状态保护（`webui/static/js/main.js`、`webui/static/js/proofread.js`、`webui/static/js/new.js`、`webui/static/js/progress.js`）**：
  - 顶栏新增轻量 `中 / EN` 一键切换按钮，同步更新 `<html lang>`、`document.title`、面包屑与设置弹窗；背景页无脏状态时静默重绘整页且不关闭设置弹窗，存在未提交校对/新建草稿/活跃 SSE 流时保留现场并温和提示。
- **打包与测试**：`pyproject.toml` 补齐 `static/js/i18n/*.js`；`tests/test_webui_js.py` 新增双语纯函数、署名协议不变量、快捷键分组/单键重置与全仓 `en.js` 完备性静态扫描（零缺失、零死键、零空译文、占位符一致）。

## 2026-12-25：新增 MinerU 解析档位（`mineru_tier`）CLI 与 WebUI 选择器

- **实测依据**：`E:\workspace\mineru\REPORT-20261213-MinerU多档位帕累托与算力评估.md`（45 页跨 3 本扫描样书、RTX 3060 Laptop 6 GB）确认 `standard` 为唯一高质量帕累托最优点（词级胜率 89.2%，保留原生 `index` 目录块，峰值显存 3433 MiB）；`flash`/`basic` 纯 ONNX 省显存但字准略输 RapidOCR；`advanced` 慢 29% 且丢失原生 `index` 目录块。
- **底层与 CLI 链路（`run_mineru.py`、`bookflow_lib/env.py`、`bookflow.py`、`bookflow_lib/stages.py`）**：
  - 新增 `--tier` / `--mineru-tier`（`flash` / `basic` / `standard` / `advanced`，默认 `standard`），持久化至 `manifest.params.mineru_tier` 并同步透传至术语页补跑调用；
  - `check_env()` 仅对 VLM 档位（`standard`/`advanced`）强制校验 `>= 6000 MiB` 显存，`flash`/`basic` 在 `mineru-kit` 可用时放行；非 `standard` 档位写入 `engine.tier`。
- **WebUI 前后端（`webui/jobs.py`、`webui/views.py`、`webui/static/js/params.js`、`webui/static/js/new.js`）**：
  - 内置方案、自定义方案、参数校验、`resolve_params()`、`restore_params()` 与 `build_argv()` 全量支持 `mineru_tier`；
  - 「新建任务」第 2 步在「OCR 引擎」旁并排新增 **MinerU 档位** 下拉框与动态速度/显存/目录块提示（选 `rapidocr` 时自动禁用，选 `advanced` 时醒目提示风险），`mineruAvailabilityState(doctorData, tier)` 同步支持纯 ONNX 档位免 6 GB 显存判定。
- **测试与文档**：扩充 `tests/test_mineru_pipeline.py`、`tests/test_webui.py`、`tests/test_webui_js.py`，同步 `webui/API.md`、`docs/AGENT_CONTRACT.md`、`AGENT_GUIDE.md`、`README.md`。
- **默认引擎回调为自动选择**：新建任务页默认 `ocr_engine` 调整为 `auto`（MinerU 就绪时优先使用，未安装或显存不足时自动回退内置 RapidOCR 防报错）；后端 `resolve_ocr_engine()` 同步按 `mineru_tier` 判定显存要求（`standard`/`advanced` 需 ≥6 GB 显存，`flash`/`basic` 在 `mineru-kit` 可用时放行，缺失时统一回退 `rapidocr`）。

## 2026-12-24（续）：基于六本真书实测升级 `audit.py` 与 `fix.py` 错字审核规则

- **根因定位（`runs/` 6 本书全量扫描 + 双引擎分歧对照）**：
  - `audit.py` 原 `--veto 5` 一刀切吞噬了系统性高频错字（`lacan` `插人`/`卷人`/`介人`/`人侵`、`book-1hrklo` `落人`、`sengguan` `僧宫`）；
  - 缺少全局分词边界与 4 字词典覆盖，既误报成语/跨词边界（`引人注目`/`先入为主`/`据为己有`/`自相矛盾`），又被弱邻词误拦真错字（`把这个人侵者`/`限制出人的高墙`/`把实在编人关于`/`那未在他直接`）；
  - 混淆字表缺口大（漏掉 `自/目`/`弓/引`/`市/币`/`晴/睛`/`迁/迂`/`悸/悖`/`裹/衷`/`煊/渲`/`嗨/晦`/`殷/骰`/`靓/觑`/`鑫/蠢`/`郐/刽`/`县/昙`/`宫→官`/`学→字`/`日→目`/`山→由`/`瘾/瘴/瘠/痣/癒→癔` 等），仅支持双向对称与固定 `min_alt=200`，未扫描 4 字成语，也未利用书内高频词自举；
  - `fix.py` 缺少一批零歧义整词规则与 `X人→X入`/`人X→入X` 等带边界防护的上下文规则。
- **`fix.py` 规则升级**：
  - `AUTO_RULES` 新增 39 条零歧义整词错字（`儿乎`/`眼晴`/`索弓`/`不由裹`/`热裹`/`悸论`/`嗨暗`/`嗨涩`/`煊染`/`各啬`/`不容小靓`/`愚鑫`/`掷殷子`/`郐子手`/`侧隐之心`/`暖昧`/`不分轩轻`/`茕茕子立`/`估恶不悛`/`通遢`/`懒情`/`饥俄`/`县花一现`/`政洽`/`千扰`/`釆取`/`自甶`/`引人注日`/`引人注自`/`僧宫`/`具休`/`未尾`/`迫不得己`/`嵌人`/`风毛麟角`/`瘠症`/`痣症`/`声名狼籍`/`学符串`），长串优先且在 `conservative=True` 下依然确定生效；
  - `CAND_RULES` 新增 21 条带前后向排除的上下文规则（补齐 `插人`/`卷人`/`介人`/`落人`/`归人`/`闯人`/`列人`/`吸人`/`编人`/`投人`/`注人`/`渗人`/`人侵`/`人狱`，以及 `自的地`/`展并`/`硬市`/`僧倡`/`司伴`/`不得己`/`辨证`）。
- **`audit.py` 审核引擎升级**：
  - 拆分 `CONFUSE`（双向对称，+47 对）、`ONE_WAY_CONFUSE`（单向防反向噪声，22 对）与 `RARE_ONE_WAY`（稀有专指低阈值集，33 对）；
  - 抽出纯函数 `build_dp_boundaries(text, dic)`（轻量 Viterbi 最大概率分词边界）与 `scan_text(text, dic, ...)`（4→3→2 字长串优先去重、虚词保护的书内高频词自举、`4月1日的` 日期守卫、智能 `--veto` 保留书内有正词佐证的系统性错字与稀有字错字并仍拦住低频真词/固定上下文专名）。
- **六本真书只读复测（不改动 `runs/`）**：
  - `book-1hrklo`：`old audit=6` → `new audit(raw)=9`，新 `fix.apply` 修复 7 处（`落人`5/`介人`1/`辨证`1），修后 `audit=3`；
  - `guixun`：`old audit=9` → `new audit(raw)=17`，新 `fix.apply` 修复 2 处（`郐子手`2），修后 `audit=15`；
  - `hegel`：`old audit=1` → `new audit(raw)=1`，新 `fix.apply` 0 处；
  - `lacan`：`old audit=27` → `new audit(raw)=185`，新 `fix.apply` 修复 78 处，修后 `audit=115`（召回 `瘾症→癔症`60、`瘴症→癔症`7、`自前→目前`5、`自的→目的`5、`弓用→引用`3、`学母→字母`3 等）；
  - `sengguan`：`old audit=45` → `new audit(raw)=74`，新 `fix.apply` 修复 6 处（`僧宫`5/`声名狼籍`1），修后 `audit=68`（新增 `县曜→昙曜`3、`晋贤→普贤`2 等）；
  - `领导权与社会主义的策略_走向激进民主政治-拉克劳`：`old audit=4` → `new audit(raw)=4`，新 `fix.apply` 修复 1 处（`介人→介入`1），修后 `audit=4`。
- **回归测试与基准**：新增 `tests/test_audit.py`，扩充 `tests/test_fix.py`（`TestAutoAndCandRules`）；`bench.py --fixture --json` `validate_errors=0`、`book_md_sha256` 保持不变。

## 2026-12-24：修复 `--text-layer off` 显示 8/9 阶段、重命名方案、默认 MinerU 与自定义方案持久化

- **修复 `--text-layer off` 全流程跑完仍显示 `8/9` 阶段（`bookflow.py`、`runs.py`）**：
  - `bookflow.py` 在 `all` 阶段 `a.text_layer == "off"` 分支补记 `stage_manifest.note(a.work, "textlayer", "skipped", detail="--text-layer off")`；
  - `runs.stage_list()` 对历史 `manifest.json`（`params.text_layer == "off"` 且缺 `stages.textlayer`、同时下游 `ocr/md/audit/epub` 已有终态）自动推断 `textlayer` 为 `skipped`，`runs/领导权与社会主义的策略_走向激进民主政治-拉克劳` 实测恢复 `9/9（100.0%）`。
- **方案重命名与 MinerU 默认调整（`webui/jobs.py`、`webui/static/js/params.js`、`webui/static/js/new.js`）**：
  - 内置方案名更新为「扫描本」「带文字层书籍」（保留「前 20 页极速打样」）；
  - `mineru_ocr_mode` 默认由 `terms` 改为 `auto`（保留「术语页视觉 OCR」选项但去掉「（推荐）」）；
  - 新建任务 OCR 引擎默认选中 `mineru`；未检测到可用 MinerU 时展示醒目提示与「切回 RapidOCR」「改为自动选择」按钮，点「开始处理」时弹窗确认自动回退 `auto`。
- **自定义方案持久化与 UI（`webui/jobs.py`、`webui/views.py`、`webui/server.py`、`webui/static/js/api.js`、`webui/static/js/new.js`、`webui/static/css/view-new.css`）**：
  - 新增 `GET /api/presets`、`POST /api/presets`、`DELETE /api/presets/{id}`，原子持久化至 `<data_root>/presets.json`（已加入 `.gitignore`），并在 `resolve_params()` 中支持 `"custom"` 与已保存自定义方案 ID；
  - 新建任务方案区增加「自定义」自由配置卡片（内联展开文字层策略、保守修改、跳过版面还原）及「保存为方案」/ 删除功能。
- **文档与测试**：同步 `webui/API.md`，并在 `tests/test_stage_run.py`、`tests/test_webui.py`、`tests/test_webui_js.py` 补齐回归测试。

## 2026-12-23（三续）：修复 `pyproject.toml` 安装入口、上传 `413` TCP RST 竞态与文档漂移

- **`pyproject.toml` 平铺布局显式打包清单**：补齐 `[build-system]`、`[tool.setuptools]`（显式 4 个 `packages` 与 37 个 `py-modules`，屏蔽 `runs`/`input`/`promo`/`assets` 等非包目录）与 `[tool.setuptools.package-data]`（携带 `webui/static/**`），修复 `pip install .` 与 `pip install -e ".[layout,cpu]"` 报 `Multiple top-level packages discovered in a flat-layout`。
- **上传超限 `413` 优雅半关闭防 TCP RST（`webui/server.py`）**：`_send_bytes()` 在 `close_connection=True` 时自动附 `Connection: close` 并 `flush()`；新增 `_drain_and_close_after_error()`，提前返回 `413`/`400` 后先 `shutdown(SHUT_WR)` 发送 `FIN` 再限时排空客户端在途请求体，消除 Windows 上偶发 `ConnectionAbortedError: [WinError 10053]`。
- **文档漂移清理**：更新 `AGENTS.md`、`docs/ENVIRONMENT.md`、`README.md`、`bookflow.env.example`、`webui/API.md`、`docs/architecture.md`，统一清除过时的本机硬编码路径 `E:\ocr-venv` 与旧示例字段（`progress.total: 10` → `9`、补全 `413` 与 `runnable`/`total_decisions`、`WinRT OCR / Tesseract` 与 tiered 路径等）。
- **回归测试**：在 `tests/test_packaging_paths.py` 增加 `pyproject.toml` 校验与真实 `setuptools.build_meta` 元数据构建检查；在 `tests/test_webui_shell.py` 增加 10 轮 4 MiB 超限 `POST /api/upload` 稳定返回 `413` 且无 TCP RST 实测。

## 2026-12-23（再续）：完成 P2 体验、性能与 6 项 Medium 后端修复

- **P2 #14 前端进度页 rAF 日志批渲染与 404 关流（`webui/static/js/progress.js`）**：
  - 导出纯函数 `createLogBatcher()`，将高频 SSE 日志按帧合并并用 `DocumentFragment` 一次性挂载、裁剪与更新行数/活动栏/滚动条，终态事件（`done`/`job`/`doAbort`）同步 `flush()`，销毁与 `showNoJob()` 调用 `reset()`；
  - `jobStatus(jobId)` 返回 404 的 `catch` 分支补调 `closeStreamSafely()` 彻底释放 EventSource 与定时器。
- **P2 #15 `runs.summary()` 轻量 mtime/size 缓存（`runs.py`）**：
  - 新增线程安全缓存（`_SUMMARY_CACHE` + `clear_summary_cache()`），基于关键目录与小文件 `os.stat()` 指纹缓存结果并返回深拷贝，压低多书并发 `GET /api/state` 延迟，并随文件变更立即失效。
- **P2 #16 核心后端 6 项 Medium 修复**：
  - `bookflow_lib/sources.py`：二次换源选中 100% 完整目录后不再误报「缺 0 页」；MinerU + `verify` 下跳过 `ocr_mineru` 相对 `ocr_text` 的 `stale_source` 误报。
  - `layout/assemble.py`：`_clean_with_offsets()` 改为整段清洗 + `difflib.SequenceMatcher` 精确映射行级偏移（消除跨行噪声漏洗），并在行首 `#` 转义后同步将后续行偏移 `+1`。
  - `page_id.py` / `layout/__init__.py`：新增 `page_sort_key()`，统一 `page_jsons()` 与 `load_pages()` 按自然数值页序排序（修复千页以上字典序错乱）。
  - `layout/notes.py`：`apply_note_bindings()` 校验 `body_y0` 为有限浮点数，防脏数据崩溃 `md` 阶段。
  - `status.py`：`qa_snapshot()` 修正回退读取嵌套键 `stored.lists.para_issues.kept`；`stale_source` 与 `sources.py` 同步排除 MinerU `ocr_text` 误报。
  - `runs.py`：`_stage_runnable("layout")` 遍历 `OCR_PRIORITY` 覆写补齐 `ocr_text`/`ocr_merged` 等有效输入源。
- **回归测试**：在 `tests/test_webui_js.py`、`tests/test_stage_run.py`、`tests/test_textlayer_cli.py`、`tests/test_fix.py`、`tests/test_paths.py`、`tests/test_toc_and_note_binding.py`、`tests/test_status.py` 补齐全套回归测试。

## 2026-12-23（续）：修复核心后端 P0/P1 数据一致性、并发锁与版面缺陷

- **P0 后端修复（`page_id.py`、`bookflow_lib/textlayer_ops.py`、`bookflow_lib/stages.py`）**：
  - `page_id.page_image_index(work)` 改走 `paths.pages_dir(work)`，修复分层布局 `<run>/work/pages` 下 `<100`/`>=1000` 页 PDF 的 `verify` 阶段静默 0 页比对。
  - `textlayer_ops.copy_usable_pages()` 将 `keep.add(name)` 移至 `overwrite=False` 分支与 `page_has_text` 过滤之后，避免 `--text-layer only` 切回 `--text-layer verify --force` 时旧空桩阻塞 `complete_textlayer` 补页。
  - `stages._restore_apply_args()` 补齐 `clean_typography` 恢复逻辑（显式 `--no-clean-typography` 优先），修复 `apply --then md,epub` 静默覆盖关闭排版清洗设置。
- **P1 后端修复（`disagree.py`、`layout/__init__.py`、`decisions_core/{sources,rules,store}.py`、`apply_decisions.py`、`jsonio.py`、`make_table.py`、`tools/split_disagree.py`、`bookflow_lib/stages.py`）**：
  - `disagree._page_candidates()` 在外文 2 词合并/拆分前校验两词间隙仅含空白或连字符，防止吞掉中间中文夹注（如 `self（自我）image`）。
  - `layout/__init__.py` 在星号注接管页时先收集被移出圈号注 ID，并同步清理相邻页 `subs` 中所有悬空跨页圈号引用，消除 `FN_NO_DEF`。
  - `decisions_core/sources.py`（`from_audit` / `from_fix_candidates`）与 `decisions_core/rules.py`（`scope="book"`）修复同页同 `y0` 多框碰撞，并在 `preview_rule(..., include_judged=True)` 下跳过 `is_invalid(e)` 条目。
  - `apply_decisions.writeback()` 在锁内回写前核对磁盘 `verdict`/`replacement` 是否仍与快照一致，防并发改判被误标 `applied`；`decisions_core/store._decision_signature()` 纳入 `A`/`B`；`jsonio.py` 临时文件名改用 PID+TID 并在异常时清理；为 `stage_verify`、`stage_decisions --merge`、`make_table --import`、`tools/split_disagree.prune_pending` 补齐 `dec.locked()`。
- **回归测试**：在 `tests/test_textlayer_cli.py`、`tests/test_stage_run.py`、`tests/test_toc_and_note_binding.py`、`tests/test_cli_unify_and_fastfix.py`、`tests/test_decisions.py` 补充全部 8 处修复的 2×2 边界、并发与下游穿透用例。

## 2026-12-23：修复校对页「选 A / 选 B」丢改动状态与 WebUI 并发/样式缺陷

- **校对页状态丢失全链路修复（`webui/static/js/proofread.js`、`proofread/evidence.js`、`settings.js`、`main.js`）**：
  - **R1/R2 200ms 延迟跳转竞态**：`judge()` 改为单句柄 `advanceTimer` + `cancelAdvance()`；连按或点击下一条/切换分类/提交/销毁前先取消或立即兑现待跳转，彻底消除快速选 A→B 覆盖第 1 条丢第 2 条及手动翻页被旧定时器踢走。
  - **R3 提交期间新选被清空**：导出纯函数 `pruneSubmittedLocal(localMap, sentList)` 替代无条件 `local.clear()`，仅移除与本次提交值完全一致的条目；若提交期间新增判定则保留待提交队列并提示。
  - **R4 进度/统计口径与性能**：新增 `byKey` 索引与跨分类 `knownWasPending` 缓存，抽取 `totalDoneWithLocal()` 同时驱动顶部进度条与「全部」分组右下角「已处理」计数，消除切到「标点空白」时顶部已校对数倒退。
  - **R5 改键/刷新保护**：`main.js` 改键改为派发 `bookflow:keys-changed` 事件原地刷新键帽（不再调用 `route()` 自动关闭设置弹窗并清空 `local`）；注册 `beforeunload` 与 `ctx.setDirtyCheck` 保护顶栏「刷新」；`settings.js` 将按键捕获清理函数挂入弹窗 `onClose` 彻底修复监听泄漏；`parseRoute()` 增加 `safeDecode()` 防畸形 Hash 抛 `URIError`。
  - **R6 整组采纳**：`adoptWholeGroup()` 支持覆盖组内已有不同本地判定，不再静默跳过。
  - **R7 网格快扫同步**：网格卡片 `quickSet()` 命中当前右栏条目时同步刷新右栏；网格模式下拦截 `useA`/`useB`/`useC`/`skip` 快捷键防误改。
- **UI 基础层与 WebUI 后端修复（`ui.js`、`base.css`、`view-progress.css`、`view-proofread.css`、`webui/jobs.py`、`webui/server.py`）**：
  - `ui.js` 导出 `cssPropName()` 将 `style` 对象 camelCase 转为 kebab-case，恢复成品页多级目录缩进及全站内联样式。
  - `view-progress.css` 修复时间线「去校对」主按钮蓝底蓝字；`view-proofread.css` 新增 `.pr-shot.is-zoomed` 解除 `max-width: 100%` 使 150%–300% 缩放生效；`base.css` 补齐 `.badge-err` / `.btn-warn` / `.banner-warn` / `.row-gap`。
  - `webui/jobs.py` 新增原子方法 `Hub.start_if_idle()`（并兼容单测 patch `HUB.start`）并在锁内写入 `j.proc` 防 `abort` 漏杀，消除 6 并发 `POST /stages/{stage}` TOCTOU；`webui/server.py` 为 `HEAD` 跳过响应体、显式拒绝负 `Content-Length`、补全捕获 `ConnectionResetError` / `ConnectionAbortedError`。
- **回归测试**：在 `tests/test_webui_js.py`、`tests/test_webui_shell.py`、`tests/test_webui_e2e.py` 新增纯函数、并发原子性、HTTP 协议与 Playwright 端到端回归用例。

## 2026-12-22（九续）：修复页尾新起句子前几字被误判为「可疑短行」

- `run_mineru.py`：`split_lines()` 在切句时若句末后剩余尾巴非空、长度 `<= 4` 且未以句末标点（`。！？；…`）完结，则不再将其单独切为短伪行，消除页尾句首如 `就像`、`因`、`然而`、`这是` 被拉成异常高框的问题；拼接仍精确守恒原文。
- `qa.py`：`check_pages()` 对多行正文页的最后一条未完结短行（`i > 0 and i == len(ls) - 1 and t[-1] not in END`）且下一页存在正文承接时跳过 `SHORT_LINE` 误报，覆盖已有旧书与非 MinerU 引擎；页中短字、单行页、带句末标点短行、末页或下一页为空时仍照常告警。
- `tests/test_mineru_pipeline.py`、`tests/test_toc_and_note_binding.py`：新增 `split_lines()` 与 `qa.check_pages()` 2×2 边界矩阵及 `from_qa()` 下游穿透回归测试。

## 2026-12-22（八续）：写回确认弹窗自动关闭 & 将「校对」纳入时间线

- `webui/static/js/ui.js`、`webui/static/js/main.js`：导出 `closeAllModals()` 并在 `route()` 切换路由前统一清理残留弹窗。
- `webui/static/js/proofread/modals.js`、`webui/static/js/proofread.js`：移除 `showPreviewModal()` 确认按钮的 `return false` 使点击后弹窗立即关闭；`doApply()` 增加 `applying` 防重入锁。
- `webui/static/js/progress.js`：保持后端 `manifest.STAGES` 与 `ui.js:STAGES`（9 阶段）不变，在进度页时间线固定插入「校对（`proofread`）」步骤（位于审核与成品之间，共 10 步），新增导出纯函数 `proofreadTimelineInfo()` 与 `proofreadRow()`；支持未生成 / 待校对 / 已校对 / 已写回 / 无需校对 / 写回中全部状态，且任何状态下均可点击进入或「再次查看」。
- `tests/test_webui_js.py`：补齐 `proofreadTimelineInfo()` 全状态回归与弹窗关闭/路由清理断言。

## 2026-12-22（七续）：修复 WebUI 阶段时间线「数量 0 / 0.0%」不更新

- `runs.py`、`bookflow.py`：`_infer_stages()` 未运行阶段 `count` 改为 `None`（不再发 `0`）；`stage_list()` 对 `ok` 但 manifest 缺 `count` 的计数型阶段回退磁盘实际页数；`bookflow.py` 单阶段与 `all.textlayer` 补齐 `count_of`。
- `webui/jobs.py`、`webui/server.py`：新增 `StageProgressParser` 解析常规页进度/`预计剩余` ETA 以及 MinerU 多窗口与 tqdm 子阶段单调进度（节流推送）；新增 `_poll_stage_disk_progress()` 在 `Hub._run()` 中每秒轻量轮询磁盘产物页数（支持 `--limit-pages` 封顶与 `--force` 下按 `mtime` 隔离旧文件）；阶段切换 `ok` 事件保留上一阶段 `page`/`total`；`Job.snapshot()` 与 SSE 重连回放透出 `eta_seconds`。
- `webui/static/js/progress.js`：导出纯函数 `stageMetaParts()`、`computeHeadProgress()`。不再把未运行/无确定进度的阶段显示为 `数量 0` 或 `0.0%`；运行中显示实时百分比、页进度、已产出页数及预计剩余；执行期每 5s 静默轮询并在阶段状态切换时防抖 400ms 刷新 `/api/state`，顶部总进度条随已完成阶段与当前阶段百分比平滑推进，已落盘终态阶段交回持久化数据接管。
- `tests/test_webui_shell.py`、`tests/test_webui_js.py`、`webui/API.md`：补齐进度解析、磁盘轮询、阶段切换保留、数量回退与前端纯函数回归用例并同步 API 契约。

## 2026-12-22（六续）：优化双候选增删差异高亮语义（多出加粗下划线 / 缺字淡色删除线）

- `webui/static/js/proofread/diff.js`：新增导出纯函数 `diffSegments()` 并由 `renderDiffSide()` 复用。多出字符一侧（A 侧 `delete` / B 侧 `insert`）不再打删除线，改为 `mark.d-extra`（加粗 + 下划线）；缺少字符一侧在缺口处内联渲染 `.d-missing`（淡色删除线、`aria-hidden="true"`、`user-select: none`，复制文本仍保持纯净），纯空格缺口不插占位。
- `webui/static/css/view-proofread.css`：移除 `mark.d-delete` 删除线规则，新增 `.pr-cand-body .d-missing, .pr-grid-text .d-missing`。
- `tests/test_webui_js.py`：新增 `test_diff_segments_extra_and_missing_semantics` 覆盖 `Criminal`/`Crimal` 双向增删、`replace`、纯空格缺口及 CSS 规则断言。

## 2026-12-22（五续）：无损排版清洗、MinerU 术语页视觉 OCR 与外文学术术语交叉对比

1. **MinerU 吃字修复与术语页定向视觉 OCR（`run_mineru.py`、`bookflow.py`、`bookflow_lib/stages.py`）**：
   - `flatten_text()` 改为仅剥离合法 HTML/XML 标签，避免误删 `<国家化>` 等中文尖括号内容。
   - 新增 `find_term_pages()` / `compress_page_ranges()` / `parse_pages_spec()` 与 `--ocr-mode` / `--pages-spec`，记录 `engine.ocr_mode="ocr"` 实现幂等刷新。
   - 新增 `--mineru-ocr-mode terms|ocr|auto`（默认 `terms`）：在 `text_layer=verify` 时先常规产出全书 MinerU 结果，再自动仅对含外文/学术术语页补跑 `--ocr-mode ocr`。
2. **无损中文排版清洗（默认开启、可开关）与文字层重音粘连修复（`fix.py`、`layout/assemble.py`、`make_md.py`、`textlayer.py`）**：
   - 新增 `fix.clean_typography()` 与 `--no-clean-typography`（默认开启）：自动清理正文汉字/中文标点间多余单空格（保护标题、章节号、署名后缀、多空格与英文）、中文半角冒号/逗号/分号及混用括号（排除 URL/时间/英文/千分位数字），按 `lines_pg` 切片清洗保证 `page_map` 偏移精确对齐。
   - 新增 `fix.halfwidth_dot_candidates()`，汉字间半角句点仅出候选不盲改。
   - `textlayer.join_words()` 针对带变音符拉丁字母小负重叠（实测 `-0.094em`）放宽补空格阈值，修复 `hérédité humaine` 等粘连。
3. **外文/学术术语交叉对比与校对可见性（`disagree.py`、`make_table.py`）**：
   - `disagree._page_candidates()` 新增非中文词元对齐通道，检出外文/变音符/希腊词拼写与断词差异。
   - `make_table.classify()` 将含拉丁/希腊字母的差异归入 `eyes`，不再混入 `noise` 隐藏。
4. **WebUI 参数接入与回归测试**：同步 `webui/jobs.py`、`webui/views.py`、`webui/static/js/params.js`、`webui/static/js/new.js`、`AGENT_GUIDE.md`、`docs/AGENT_CONTRACT.md`、`webui/API.md`，并新增 `tests/test_fix.py` 与相关用例。

## 2026-12-22（四续）：修复单候选 QA 条目错误划线与空 B 候选误判

1. **修复差异与分组（`webui/views.py`、`make_table.py`）**：
   - `views._diff_of()` 在 `A` 或 `B` 任一侧为空时返回 `[]`，避免对 QA 低置信/可疑短行（`B=""`）生成覆盖整行的伪 `delete` 差异导致全文被划删除线；双侧非空的局部删字仍保留精确 `delete` 高亮。
   - `make_table.group_of()` 对单侧为空条目归并至 `QA 低置信行` / `QA 可疑短行` / `待人工核对（无建议）` / `待人工核对（无原文）`；`highlight()` 与 `row_of()` 不再输出 `【原文】` 与 `目录→∅`。
2. **前后端防空 B 误判与统计过滤（`decisions_core/collab.py`、`make_table.py`、`webui/static/js/proofread/*`、`view-proofread.css`）**：
   - `collab._apply_updates_in_memory()` 与 `make_table.merge_into()` 拦截空 `B` 条目判 `B`；`collab_stats()` 将单侧条目排除出 `high_freq_groups`。
   - 前端 `diff.js` 导出 `hasCandidateB()` / `shouldHighlightDiff()`；`decide.js` / `evidence.js` 对无 `B` 候选隐藏空白 B 框、保留说明文案、禁用「采用 B」并隐藏无有效 B 项的「整组采用 B」；`proofread.js` 快捷键 `judge("B")` 与 `adoptWholeGroup("B")` 同步拦截。
   - `view-proofread.css` 补齐 `.pr-btn:disabled` 禁用态样式及网格 `.pr-grid-text mark.d-delete` 删除线样式。
3. **文档与回归测试**：同步 `webui/API.md`，新增 `tests/test_webui.py`、`tests/test_make_table.py`、`tests/test_webui_js.py` 回归用例。

## 2026-12-22（再再续）：修复 MinerU 空白页 `KeyError: 'blocks'` 与阶段误跳变

1. **修复 `run_mineru.py` 解析空白页崩溃**：
   - MinerU 4.4.4（`docvortex.schema.PageInfo`）序列化默认 `exclude_defaults=True`，空白页（`blocks == []`）会省略 `"blocks"` 键；此前 `runs/book-1hrklo`（341 页）推理完成后在 `run_mineru.py:147` 触发 `KeyError: 'blocks'`。
   - `convert()` / `_page_doc()` / `_estimate_line_h()` / `block_segments()` 统一改用 `.get()` 并跳过缺 `bbox` 残缺块，空白页正常输出空 `lines=[]`、`regions=[]` 的合法 `pagedoc` 保证页数守恒。
2. **修复 `webui/jobs.py` 日志阶段误跳变**：
   - 新增 `Job.stage_transition_hint()` 仅匹配明确的脚本调用名（`_SCRIPT_STAGE_HINTS`）或 `-> 后继阶段：<stage>` 标记，避免 MinerU 日志 `ONNX session ready: kind=layout` 提前将 `ocr` 标为完成并跳到 `layout`。
3. **补充回归测试**：`tests/test_mineru_pipeline.py` 与 `tests/test_webui_shell.py`。

## 2026-12-22（再续）：安装 `jieba`/`rapidocr`、修复 WebUI 日志刷新/卡渲染/中断与一键续跑

1. **本机默认 Python（`E:\anaconda3\python.exe`）补齐依赖**：安装 `jieba`、`rapidocr`、`rapid_layout`、`pypdf`，`bookflow.py doctor` 必需项全绿。
2. **后端作业跟踪与安全中断（`webui/jobs.py`、`webui/server.py`）**：
   - `RUNNABLE` 加入 `"all"`，支持 `POST /api/runs/{id}/stages/all` 续跑剩余阶段（`force=false`）或从头重跑（`force=true`），缺源 PDF 返回 `400`。
   - `Job` 增记 `cur_stage`、`percent`、`page`、`total`、`last_line`；`Hub` 增记 `last_by_run` / `last_of()`。
   - 修复 `Hub._run()` 覆盖 `killed` 态与失败未推送 `stage=failed` 导致的永久转圈；`Hub.abort()` 改为安全清理 `bookflow_lib.env.kill_tree` 并即时推送终止态。
   - `GET /api/state` 与 `GET /api/runs/{id}/status` 透出 `active_job` / `last_job`；SSE `/stream` 重连时立即补发当前运行阶段进度。
3. **前端体验修复（`new.js`、`tasks.js`、`progress.js`、`view-progress.css`）**：
   - `new.js` 创建任务后先刷新全局 state 再带 `?job=<job_id>` 跳转；`tasks.js` 显示「运行中 · <阶段>」徽标并带 `?job=` 直达。
   - `progress.js` 自动挂接 `active_job` / `last_job` 日志回放，新增顶部「运行状态栏」（显示正在执行阶段、页进度、耗时、最新日志摘要或失败退出码），终止/中断时立即收口所有转圈态，并新增「继续跑完剩余阶段」与「从头重跑全部」按钮。
4. **文档与回归测试**：同步 `webui/API.md` 与 `tests/test_webui_shell.py`。

## 2026-12-22（续）：中文安全目录名、WebUI 可选 MinerU 与 `doctor` 联动

1. **支持中文安全目录名（统一 `input/` 与 `runs/`/`dist/`）**：
   - `runs.py` 新增 `is_valid_id()` 与 Windows 保留设备名黑名单，放宽 `RE_ID` 支持中文/Unicode 字母数字与 `._-`（仍严拒首尾点、空格、路径分隔符与非法字符）；`tools/migrate_layout.py` 复用 `runs.is_valid_id()`。
   - `webui/views.py:_sanitize_id()` 与 `webui/static/js/new.js:slugifyBookId()` 同步支持中文安全目录名；`webui/server.py:_upload()` 放行 2 字及以上中文名（不再打回 `book-<hash>`）。
   - 新建任务页（`new.js`）优先复用 `upload_id` 并增加可编辑「目录名（书籍编号）」输入框，保持 `input/`、`runs/`、`dist/` 一致。
2. **WebUI 完整支持指定 `ocr_engine`（`auto` / `mineru` / `rapidocr`）**：
   - `webui/views.py` 在 `RERUN_PARAM_KEYS`、`build_argv()`、`resolve_params()` 接入并校验 `ocr_engine`；`webui/jobs.py` 补入 `run_mineru.py -> ocr` 进度提示。
   - `webui/static/js/params.js` 补全 `ocr_engine` 标签/值翻译与 `ocr_mineru` 来源名；`new.js` 在第 2 步显式提供「OCR 引擎」下拉框并实时展示 `doctor` 的 MinerU 就绪状态。
3. **`status.py:doctor()` 对 MinerU 就绪环境的兼容判定**：
   - 当 `detect_mineru()` 返回可用且显存达标时，`rapidocr` 与 `rapid_layout` 降级为可选（不再阻断 `ocr`/`layout`）；缺失 Python 依赖提示补充 `bookflow.env` 的 `BOOKFLOW_PYTHON` 设置指引。
4. **文档与测试同步**：更新 `webui/API.md`、`docs/AGENT_CONTRACT.md` 以及 `tests/test_{paths,migrate_layout,webui,webui_shell,status}.py`。

## 2026-12-22：默认 DirectML 发版与开发/使用者 Agent 文档彻底分离

1. **Release 与便携包构建器默认后端切至 `directml`**：
   - `.github/workflows/release.yml` 默认 `backend` 改为 `directml`（手动触发仍可选 `cpu`）。
   - `tools/build_portable_win.py` 默认 `--backend` 改为 `directml`（Windows 独显/核显通用，无 GPU 时自动回退 CPU）。
2. **分离开发用与使用者用 Agent 文档**：
   - 将原根目录 `agent.md` 迁回 [AGENT_CONTRACT.md](AGENT_CONTRACT.md)（源码开发契约，不打进便携包），`AGENTS.md` 仅作源码开发规则（不打进便携包）。
   - 移除 `docs/README.md`，在仓库根目录重写面向使用者的精简命令手册 [../AGENT_GUIDE.md](../AGENT_GUIDE.md)（零开发废话、零历史实验、命令逐条校对自源码），并由 `tools/build_portable_win.py` 通过 `ROOT_META_RENAMES` 在打包时重命名为便携包根目录 `agent.md`。
   - 同步更新 `README.md`、`AGENTS.md`、`docs/ENVIRONMENT.md`、`docs/MEMORY.md`、`docs/architecture.md` 及代码/测试注释引用，并在 `tests/test_build_portable.py` 增加默认 `directml` 与开发/用户文档隔离防泄漏回归测试。

## 2026-12-21：桌面打包发布前置改造（分支 `feat/desktop-packaging`）

按「先做阶段 1 + 阶段 2」推进，在不破坏源码开发态与既有契约的前提下完成桌面打包底座：

1. **阶段 1（提交 `564429e`）—— 代码/数据目录解耦与硬编码清理**：
   - `paths.py` 新增 `APP_VERSION = "1.0.0"`、`code_root()`、`data_root_mode()`、`data_root()`（优先级：`BOOKFLOW_HOME` > `.portable` 可写 `data/` > 源码 `.git` 开发态 > 系统用户数据目录），`repo_root()` 委托 `data_root()`。
   - `bookflow_lib/env.py` 新增 `inject_bundled_runtime_path()` 与 `detect_onnx_backend()`；`status.doctor()` 附加版本、数据根模式与推理后端信息。
   - 清除 `start-ui.bat`、`bookflow.ps1`、`run_ocr2.py` 中硬编码的 `E:\ocr-venv` 路径，支持内置 `runtime/python`、`runtime/poppler` 与 `runtime/tessdata`。
2. **阶段 2（提交 `2ce0aa8`）—— 大文件流式上传、退出收尸、版本接口与 `pyproject.toml`**：
   - `webui/views.py` 与 `webui/server.py` 将 `POST /api/upload` 改造为流式分块落盘（单遍写盘 + 增量 SHA-256 + `%PDF-` 文件头校验 + `BOOKFLOW_MAX_UPLOAD_MB` 上限返回 `413`），非上传请求受 `MAX_JSON_BYTES = 16 MiB` 限制。
   - `webui/jobs.py` 新增 `Hub.shutdown_all()`，并在 `webui/server.py:serve()` 注册 `atexit` 与 `SIGTERM`/`SIGBREAK` 清理子进程树。
   - 新增 `GET /api/version` 接口与根目录 `pyproject.toml`（声明 `1.0.0` 及 `layout`/`gpu-win`/`cpu`/`dev` 可选依赖）。
3. **阶段 3 —— `--app` 独立应用窗口与 Windows 绿色便携包构建器**：
   - `bookflow.py ui --app` / `webui/server.py:_open_app_window()` 支持以本机 Edge/Chrome 独立无地址栏窗口打开工作台（不可用时自动退回默认浏览器）。
   - 新增 `tools/build_portable_win.py`：白名单收集运行期文件（排除 `tests/`、`tools/`、`.git/`、`runs/`、`__pycache__/`），生成 `.portable`、`Bookflow.bat`、`Bookflow.vbs`、`Bookflow-CLI.bat`、`使用说明.txt`、`runtime/python`、`runtime/poppler`、`.zip` 与 `SHA256SUMS.txt`，内置清空 PATH 隔离验收；新增 `tests/test_build_portable.py`。
4. **阶段 4（`73f3b21`）—— GitHub Release 自动发版工作流**：
   - 新增 `.github/workflows/release.yml`：支持 `v*` tag 自动发版与 `workflow_dispatch` 手动选择 `cpu`/`directml` 和 `--bundle-models`，在 `windows-latest` 构建并隔离验收便携包后上传产物与 Release（已在 Run `50818385609` 实测全绿并产出 170.4 MB Artifact）。
5. **发布打磨（分支 `feat/release-polish`）—— 应用图标、`bookflow.env`、根目录 `agent.md` 与合并版 `README.md`**：
   - 新增矢量与多尺寸位图品牌图标（`webui/static/favicon.svg`、`favicon.ico`、`icon-192.png`、`icon-512.png`、`manifest.webmanifest`、`assets/bookflow.ico`），接入 `index.html`、静态 MIME 类型与便携包 `创建桌面快捷方式.vbs`。
   - `paths.py` 新增 `read_local_env()` / `load_local_env()` 支持根目录与 `data/` 下 `bookflow.env` 配置（新增 `bookflow.env.example` 并忽略 `bookflow.env`）；`detect_mineru()` 与 `run_mineru.py` 改为实时读取并输出清晰的可选引擎配置指引。
   - 将 `docs/AGENT_CONTRACT.md` 迁至根目录 [../agent.md](../agent.md) 并补充环境识别、`bookflow.env` 配置与 FAQ，同步全仓引用；重写 [../README.md](../README.md) 合并便携包使用说明与开发说明；`tools/build_portable_win.py` 改为直接打包 `README.md`、`agent.md`、`bookflow.env.example` 与 `创建桌面快捷方式.vbs`（移除旧简化版 `使用说明.txt`）。

## 2026-12-16：架构硬化与可维护性全量改造（分支 `refactor/architecture-hardening`，已合入 `main` `9a5c357`）

针对「新加功能反复引发跨模块分叉与非预期回归」的六个结构性根因，按 P0/P1/P2 分 4 个独立提交落地改造（对外 CLI / JSON / WebUI HTTP 契约 100% 兼容）：

1. **阶段 1（P0，提交 `0d49d89`）—— 三大单一事实源落地**：
   - **页号/路径统一（`page_id.py`）**：收口 `page_no`、`file_page_no`、`page_name`、`norm_page_name`、`page_jsons`、`page_json_path`、`page_image_path`、`page_image_index`，原散落在 `textlayer_ops.py`、`decisions_core/schema.py`、`layout/toc.py`、`status.py`、`runs.py`、`repair.py`、`run_layout.py`、`make_review.py`、`webui/crops.py` 的实现全部委托至 `page_id.py`。
   - **裁决状态机谓词（`decisions_core/schema.py`）**：新增 `HUMAN_PROTECTED_STATUSES`、`is_invalid()`、`is_human_protected()`、`is_active_pending()`、`is_locatable()` 并在 `decisions.py` 导出；替换 `collab.py`、`stages.py`、`runs.py`、`status.py`、`views.py`、`apply_decisions.py` 的散落手写判断。
   - **纯函数选源器（`bookflow_lib/sources.py`）**：新增 `SourceResolution`、`resolve_ocr_source()`（零 `print`/`sys.exit`）、`resolve_for_run()`（自动继承 `manifest.params.text_layer` 与 `ocr_engine`，保留 `is_error_fallback` 严防 `--text-layer only` 缺页时越界偷读其他源，同时兼容测试对 `bookflow.ocr_dir` 的 patch）；同步消除 `status._chosen_source()`、`webui/views._bf_args/_apply_target()`、`webui/server.py` rule 接口、`webui/crops.py` 的选源分叉。
2. **阶段 2（P1，提交 `84ce833`）—— 边界契约、入口归一化与自动化门禁**：
   - 新增 `contracts.py`（纯标准库 `TypedDict`/`Literal`），定义页级 JSON、裁决表、`manifest.json` 与人工覆盖件数据结构；为核心边界模块补充类型注解。
   - 新增 `pagedoc.producer_name()` / `pagedoc.page_has_confidence()`（无 `has_confidence` 的历史 MinerU 页 JSON 自动判 `False`，`qa.py` 已切换调用）、`manifest.read_params()`；`stages._merge_keep_status()` 的 `invalid` 分支补全保留 `occ`/`need_line_confirm`/`bound_text`。
   - 新增 `tests/test_invariants.py::TestArchitectureInvariants`（状态机谓词、OCR 目录硬编码、`resolve_ocr_source` 无 `print`/`sys.exit` 守卫）与 `tests/test_source_consistency.py`（5 入口 2×3×2 选源一致性矩阵 + 负向防泄漏反例；真实抓出并修复 `resolve_for_run` 传入 `ocr_engine` 跳过 `md_src_explicit` 的分叉）。
3. **阶段 3（P2-A，提交 `3b778e4`）—— 后端解环与热点拆瘦**：
   - 新增 `imaging.py`（零 `webui` 依赖），将 `crop_png` 拆为 `safe_rel` / `resolve_crop_dirs` / `find_line_for_crop` / `render_line_crop` / `crop_png` / `page_png`，`webui/crops.py` 变为薄壳，`review_sheet.py` 移除 `_server()` 逆向导入（`test_invariants.py` 已加单向分层守卫）。
   - 将 `webui/server.py:_run_api()`（397 行）拆分为声明式路由映射与分组 handler，并提取共享 `_conflict_response` 与 `_resolve_rule_scope_and_ocr`。
   - 将 `layout/assemble.py:assemble()` 拆瘦为 `AssembleInput` + `_build_heading_index` / `_build_note_buckets` / `_should_start_new_para`（保持 13 参数原签名与逐字节输出不变）。
   - 清理 `bookflow_lib/` 中未被测试 patch 的 10 处多余 `facade()` 反射，在 `_facade.py` 集中说明保留的测试兼容性钩子。
4. **阶段 4（P2-B，提交 `c2638ff`）—— 前端拆分、文档同步与全量验收**：
   - 将 `webui/static/js/output.js`（1420 行）拆分为协调器 + `webui/static/js/output/{markdown,gallery,toc_notes,report}.js` 四个原生 ES 子模块，升级 `tests/test_webui_js.py` 覆盖全集安全扫描与子模块纯函数探测。
   - 补丁 `fix(contracts)`（`cf3a146`）：为 `contracts.StageStatus` 补充 `"missing"` 合法阶段状态并覆盖契约不变量。

### 动态测试、静态类型与运行时检测落地（同分支续做）

在架构硬化之上落地三阶段自动化防护网：

1. **阶段 A（提交 `f5d3715`）—— 运行时严格守卫、`mypy` 类型门禁与零依赖增量覆盖率**：
   - 新增 [runtime_guard.py](../runtime_guard.py)（由 `BOOKFLOW_STRICT=1` 控制：`check_pagedoc`/`check_decisions_doc`/`check_manifest_doc`/`check_review_item`/`warn_fallback`），并接入 `pagedoc.py`、`decisions_core/store.py`、`manifest.py`、`imaging.py` 与 `webui/views.py`；生产默认 `0` 不破坏既有容错，测试默认开启。
   - 新增 [mypy.ini](../mypy.ini) 覆盖核心边界模块，修复 `pagedoc.py`/`decisions_core/store.py`/`imaging.py` 6 处静态类型隐患（`python -m mypy --config-file mypy.ini` 0 error）。
   - 新增 [tools/diff_cov.py](../tools/diff_cov.py)（基于 stdlib `trace` 计算相对 git 基线的增量变更行覆盖率）；升级 `tests/run.py` 默认开启 `BOOKFLOW_STRICT=1` + `ResourceWarning` 升格错误（支持 `--no-strict`），并新增 `--gate` 串联 `mypy`、`node --check`、`bench.py --fixture` 与 `--fast`。
2. **阶段 B（提交 `7a0ba5a`）—— `hypothesis` 属性测试与状态机测试**：
   - 新增 `tests/test_property_invariants.py`：检验 `apply_decisions.plan()` 幂等与坐标防越界不变量、`DecisionsMachine`（`RuleBasedStateMachine` 覆盖 `submit` / `acquire` / `force` / `release` / 改判升级 `L3` / `apply_group_verdict` / `merge` 不丢已裁决等时序约束）以及 `layout/toc.resolve_page_binding()` 跨口径绑定保护。
3. **阶段 C（提交 `ed0aa37`）—— Playwright 无头浏览器 E2E 冒烟、别名分叉修复与文档同步**：
   - 新增 `tests/test_webui_e2e.py`（`@slow("e2e")`）：基于 `sample_book` 夹具在临时工作区生成 `book.md`/`report.json`/`epub`/裁决表并拉起本地 `ThreadingHTTPServer`，用无头 Edge 验证 `#/tasks`、`#/task/runs/sample_book`、`#/task/runs/sample_book/proofread`（含「标点空白」空态与三栏恢复）、`#/task/runs/sample_book/output`（统计/目录/画廊三栏弹窗/Markdown 切换）与 `#/new` 五大核心路由，强制零 `pageerror`、零 `console.error`、零 HTTP >= 500。
   - 统一 `webui/server.py` 单实例模块别名（解决 `from webui import server` 与 `import server` 双加载导致的 `ws.ROOT` patch 失配与目录泄漏），并在 `tests/test_webui_shell.py` 补回归用例。
   - 同步更新 `docs/architecture.md`、`docs/ENVIRONMENT.md` 与本文件；门禁命令详见 `tests/run.py --gate`、`tests/run.py --all` 与 `tools/diff_cov.py --base main -- --fast`。

### 参数化组合矩阵、增量分支覆盖率与 GitHub Actions CI（同分支续做）

1. **核心决策核参数化组合矩阵（`tests/test_core_matrix.py`）**：基于 `unittest` + `subTest` 覆盖 `apply_decisions.plan()`（status/verdict/多段开关 + 坐标漂移/同页 A 与 B 共存冲突/bound_text + 幂等回查）、`decisions_core/collab`（租约×revision 并发、条目保护、`accept_confident`/`apply_group_verdict` 拦截矩阵）、`bookflow_lib/stages._merge_keep_status()`（保态/重置/防老词频误判穿透 `accept_confident`）与 `layout/toc.resolve_page_binding()`/`layout/notes.apply_note_bindings()`（去重冲突区与别名防重绑）。
2. **增量分支覆盖率（`tools/diff_cov.py`）**：升级支持 `--engine auto|coverage|trace`（`coverage` 可用时开启 `--branch`）、`--core` 核心模块汇总、`--markdown`（适配 CI Step Summary）与 `--min-line`/`--min-branch`；`tests/test_runner.py` 新增 `TestDiffCov` 单元测试。
3. **CI 工作流（`.github/workflows/ci.yml`）**：在 `ubuntu-latest` 上安装纯 CPU 依赖运行 `python tests/run.py --gate`，并通过 `tools/diff_cov.py --engine coverage --core --markdown -- --fast` 将增量与核心决策模块行/分支覆盖率写入 Job Summary。

## 2026-12-14：审阅报告 23 项修复收口（分支 `feat/mineru-standard-adapter`）

围绕 [REVIEW-20261214-两天改动审阅.md](REVIEW-20261214-两天改动审阅.md) 提出 23 项，本批提交了第一轮修复。

> **该轮修复经独立复核后判为「只到位三分之一」**，23 项里有 12 项只修了一半、M6/M20 未生效、
> M11 反而引入新的静默写错路径。完整结论与返工清单见
> [REVIEW-20261214-审阅复核.md](REVIEW-20261214-审阅复核.md)。第二轮修复（分支 `fix/review-20261214-p0`）
> 针对 P0 四条重做，现状见该文档 §4 与本节末尾的「第二轮」。

第一轮内容（**注意：其中 M6 / M20 当时并未真正生效**）：

1. **裁决表与状态口径一致性（`906f717`，M1–M5, M12, M23）**：
   - `apply_decisions.plan()` 严格禁止 `y0 is None` 自动落盘（统一走 `missing(code="no_y0")`），并修正同页同时含 `targets` 与 `originals` 时的判据顺序（`originals` 唯一时走 `apply` 而非误判 `already`）；
   - `decisions_core/collab.py`、`bookflow_lib/stages.py`、`runs.py`、`status.py` 全面同步 `status="invalid"` 保护与计数：`relocate(rebind)` 记录 `rebound_from` 防 `--merge` 重复生成；`_merge_keep_status()` 保留 `invalid` 且在 `A/B` 变动或换源时将旧 `A/B` `verdict` 重置为 `"?"`；`submit()` 禁止直接覆盖 `invalid`；`pending_decisions()` 与 `collab_stats()` 排除 `invalid`；`status.py` 增报 `invalid` 确保 `total == locatable + unlocatable + invalid`，并统一 `_note_broken_count()` 消除 `recount.notes.issues[:20]` 截断分歧；`from_audit` 邻页回溯写进 `note`。
2. **选源事实源、MinerU 离线校验与页级多段聚合（`6c7d8f1`，M6–M11）**：
   - `paths.WORK_DIRS`/`FLAT_MARKERS`/`stage_prune` 补入 `ocr_mineru`；`stage_md` 持久化 `md_src` 与 `md_src_explicit`，`sources.ocr_dir()` 按覆盖率达标沿用上次 `--ocr-src`，`status.py` 对 `report.params.src != chosen` 增报 `ocr_source_mismatch`；`webui/crops.py` 与 `_resolve_apply_src()` 统一复用 `ocr_dir`/`active_dirs` 源序；
   - `run_mineru.py` 的 `--from-middle-json` 按真实 `pages/` 缺页阻断、`--pdf` 先查 `"pages"` JSON 再判退出码、`detect_mineru()` 区分无 `nvidia-smi` 与显存不足；
   - `disagree.py` 页级对齐统计 `skipped_insert`/`skipped_delete`/`skipped_long_replace` 进 `source.align_stats`，并将同一 `A` 行多处替换聚合成单条整行覆盖（混合 verdict 降 `"?"`）。
3. **版面、文件锁与去重页码口径（`3c2eb9a`，M13–M22）**：
   - `layout/toc.py` 移除按 `pos` 全局去重（恢复同位置多级标题共存），独立页码行并回 `pend` 消除 `para_start` 丢页码，全链路使用真实文件页号 `_page_file_no` 处理去重删页后的展示与回绑并记录 `unapplied`；
   - `layout/notes.py` 为行首星号补充 `_prev_ends_sentence` 句末守卫（保留《规训与惩罚》108/110 弹窗率同时拒绝项目符号列表项 `*`），`classify_orphans`/`apply_note_bindings` 按文件页号建索引且兼容历史 `pi + 1` key；
   - `layout/__init__.py`、`make_md.py`、`bench.py` 修复 `review_dir` 逃逸至 `%TEMP%\out` 并在 `report["review_warnings"]` 留痕损坏/未生效人工件；`qa.py`/`status.py` 增加 `low_score_applicable` 标记；`webui/views.py` 为 `save_toc_override`/`save_note_binding` 加 `dec.locked()` 文件锁。
4. **全量验证**：全部 JS `node --check` 0 错、只读抽验《规训与惩罚》`ocr_mineru` 弹窗率保持 **108/110**、`bench.py --fixture --json` `validate_errors=0`、`tests/run.py --all` **671 passed**（`fast=539 | slow=132`）。

### 第二轮：复核后返工（分支 `fix/review-20261214-p0`，提交 `3caa224` 起）

针对 [审阅复核](REVIEW-20261214-审阅复核.md) 判定的 P0/P1 项重做。**每条都先验证「回滚后新用例会失败」**，避免再出现第一轮那种「测试全绿但修复没生效」：

1. **选源沿用真正生效（M6）**：`sources.ocr_dir()` 的门禁原本是 `if not a.ocr_engine`，而 argparse 给 `--ocr-engine` 的默认值是 `"auto"`、`build_args()` 给的是 `""` —— 于是 status/WebUI 沿用生效、**真实 `bookflow.py md` 完全不生效**，分叉方向还被反转。改为按「本次是否显式重新选过引擎」判；`stage_md` 保留 `md_src` 粘性（无 `--ocr-src` 但选中同一份源时不把 `md_src_explicit` 打回 False）；`--text-layer off` 排除文字层；`pages/` 被 prune 后明确打印「无法校验覆盖率」告警后再沿用。回归用例改用**真实 CLI 默认值**（`ocr_engine="auto"`）断言。
2. **文本回退不再误改（M1）**：A 侧（原文唯一）与 B 侧（目标唯一）同时命中时，改按「谁离裁决 `y0` 更近」判定——第一轮把 `already` 无条件排后，造出了「原行已应用、页上另有 A 残留、坐标漂移时去改残留那行」的反向错误。补了 7 组合矩阵用例。
3. **多段合并禁止快采（M11）**：同行多处差异聚合成整行覆盖后，若各段结论不一致即降 `"?"` 并往 `note` 打标记；`decisions_core._confident_verdict_of()` 见到标记直接返回 `(None, None)`，快采的 `skipped_reasons` 单列 `merged_segments`。原缺陷是「`?` 被快采按第一对词频重新判成 A/B 再整行覆盖」，会写出携带新错字的整行。
4. **换源不再冲掉人工判定（M12）**：`A/B` 一变就重置 `verdict`，不再挂在 `old.status in _HUMAN_STATUSES` 下面（`submit()` 写完盘到 `apply` 之前，人工判定的 status 恰恰还是 `pending`）；重置时保留新条目的 `note` 不再覆盖旧词频，防止快采按旧词频反转误判。
5. **bench 闸门恢复（M20）**：经确认保留**单字段** `book_md_sha256` 与 `compare.book_md_unchanged`（不保留 `page_map_sha256`），解除 `tests/test_bench.py` 的 `assertNotIn` 负向冻结，并同步更新 `AGENTS.md` §2.5。
6. **断链计数与 `qa.txt` 收口（M3/M19/M22）**：`status.py` 人类可读输出改用不截断的 `recount.notes.broken`；修复 `qa.to_text` 中 `cross_page_sample` 页码少 1（`p000→p001`）与混合来源有低置信行时部分页提示的死分支；`check_coverage` 改用真实 0 基文件页号。
7. **去重书新绑定与选源隔离收口（M22/M7/M18）**：WebUI 写 `toc_overrides`/`note_bindings` 时写入 `page_basis: "file"`，`resolve_page_binding` 仅对无标识历史记录做新旧口径冲突拦截，避免中间去重书拦截新绑定；`webui/crops.py` 仅在选源失败时启用 `fallback`，不再击穿 `text_layer=only/off` 隔离；`layout/toc.py` 直接按同 `block_idx` 分离 MinerU `toc` 伪行，移除 `run_mineru.py` 篡改坐标的 `_separate_toc_rows`；`status.py` 与 `webui/static/js/output.js` 补齐 `review_warnings` 展示。
8. **文档补漏**：`docs/ENVIRONMENT.md` 更正 MinerU 接入方式、`docs/README.md` 补两个人工件、`webui/API.md` 补齐 `low_score_applicable` / `low_score_pages` / `review_warnings` / `page_basis` 契约、`AGENTS.md` 同步 `bench.py` 与 `review_warning`。

## 2026-12-13（再续）：脚注校验假阻断修复、星号续行配对与 WebUI 告警直达/人工补坐标（分支 `feat/mineru-standard-adapter`）

针对真实书目《规训与惩罚》暴露的四类痛点完成全链路修复与回归验收：

1. **脚注引用/定义不闭合假阻断修复（`qa.py`, `status.py`, `webui/views.py`）**：
   - `qa.check_notes()` 改为按行区分行首定义（`^\[\^([^\]]+)\]:`）与正文引用（`\[\^([^\]]+)\]`），与 `epub3.parse_md()` 100% 同口径，彻底消除正文中 `[^fn52]:卷入骚乱`（引用紧跟半角冒号）误报 `FN_NO_REF` 导致的假阻断；
   - `status.py` 优先按实时 `book.md` 重算结果判定 `note_broken` 并修正错别字「阅读器」；`unlocatable`/`pending` 与 `decisions_view()` 统一剔除 `status="invalid"` 条目。
2. **星号注自动匹配率与 audit 跨页定位提升（`layout/notes.py`, `decisions_core/sources.py`）**：
   - `layout/notes._star_page()` 允许非段首续行行首的 `*`/`**` 参与匹配（保留对段首列表项 `para_start=True` 的过滤），《规训与惩罚》`ocr_mineru` 弹窗率从 **62.1%（54/87）跃升至 98.2%（108/110）**，`lacan`/`sengguan` 零回归；
   - `decisions_core/sources.from_audit()` 新增严格唯一上下文邻页回溯（覆盖章末未关联注文跨多页偏移），《规训与惩罚》19 条 audit 候选中未定位数降为 **0**。
3. **WebUI 告警一键直达 + 校对页未定位人工补齐坐标闭环（`decisions_core/collab.py`, `webui/{server,views}.py`, `webui/static/js/{progress,output,proofread,proofread/decide}.js`）**：
   - `relocate()` 与 `/decisions/relocate` 支持可选 `page` 跨页重绑，并在原 `A` 为空时自动补齐为所选行文本；
   - 进度页告警按 `error` 优先展示并附直达按钮（`去定位脚注` / `重跑版面` / `查看质检` / `去补齐坐标`）；成品页支持 `?focus=notes|qa|toc` 自动滚动高亮并在脚注卡顶部醒目展示 `notes.broken[]`；
   - 校对页支持 `?group=未定位`、banner「立即去定位」与顶栏「成品/脚注」直达；未定位条目右栏改为可跨页翻页/跳页（联动左栏原页图）、搜索高亮推荐行、一键「绑定此行」与「标记为失效」的完整面板。
4. **全量验证**：全部 JS `node --check` 0 错、`bench.py --fixture --json` `epub.validate_errors == 0`、`tests/run.py --all` **661 passed, 0 failed, 0 errors, 0 skipped**（`fast=531 | slow=130`）。

## 2026-12-13（续）：校对三层定位、目录未命中任务、脚注四类归因与 WebUI 个别绑定（分支 `feat/mineru-standard-adapter`）

在 MinerU `standard` 一等适配基础上，完成 3 批精准增强（均由 Codex 实现、主控逐行审核修整并提交）：

1. **移除冗余双 SHA256 比对（`853cf4f`）**：清理 `bench.py` 与 `tests/test_bench.py` 中的 `book_md_sha256` / `page_map_sha256` / `hashes_match`，回归追踪回归 Git。
2. **校对行三层定位与 WebUI 重绑闭环（`db1a470`）**：
   - `run_mineru.py` 为伪行保留最小整数 `block_idx`（不引入字符串 URI locator）；
   - `apply_decisions.py` 落地三层定位：① `y0` 精确命中；② 仅当同页 `A` 或目标文本唯一精确匹配时自动定位（重复或相似绝不静默改写）；③ 未命中项产出结构化 `diag{code,causes,candidates}`（Top-3 相似候选）；
   - `decisions_core/{schema,collab}.py` 正式纳入 `status="invalid"` 并新增 `relocate()`（`rebind` 记录 `bound_text` 保留原 `A`，`invalidate` 标失效，带 `base_revision` + `lease` 守卫）；
   - `webui/{views,server}.py` 与 `proofread/modals.js` 新增 `GET /api/runs/{id}/page-lines` 与 `POST /api/runs/{id}/decisions/relocate`，在写回预览弹窗直接提供 `[查看整页]`、`[查看全页行]`、`[绑定此行]`、`[标记失效]`。
3. **目录未命中可操作任务、脚注 4 类客观归因与 WebUI 个别脚注绑定（`c8e588c`）**：
   - `layout/toc.py`：`heading_score` 对 `doc_title`/`paragraph_title` 加分；新增 `unmatched_entries()`（召回 Top-3 候选及原因）与 `apply_toc_overrides()`，持久化至 `review/toc_overrides.json`；
   - `layout/notes.py` + `layout/__init__.py`：同步修复星号页接管残留孤立注及混排 `fnN` 编号冲突；新增稳定指纹 `note_key()`、4 类客观孤立原因 `classify_orphans()`（`no_body_mark` / `ambiguous_body_mark` / `missing_note_mark` / `star_page_mismatch`）与 `apply_note_bindings()`，持久化至 `review/note_bindings.json` 并在成书时升级为弹窗脚注；
   - `webui/{views,server}.py` 与 `output.js` 新增 `POST /api/runs/{id}/toc/override`、`POST /api/runs/{id}/notes/bind`，在成品页提供目录未命中任务卡、脚注 4 类统计与原页对照个别绑定弹窗（复用 `/page-lines`），以及串行重跑 `md → epub` 的「重新生成成品」按钮（监听 SSE `job` 事件消除快任务竞态）。
4. **全量验证**：全部 JS `node --check` 0 错、`bench.py --fixture --json` `epub.validate_errors == 0`、`tests/run.py --all` **657 passed, 0 failed, 0 errors, 0 skipped**（`fast=531 | slow=126`）。

## 2026-12-13：MinerU `standard` 一等适配与跨粒度互证（分支 `feat/mineru-standard-adapter`）

在完成 MinerU 4.4.4 全四档（`flash`/`basic`/`standard`/`advanced`）帕累托前沿与算力负荷评估（报告见 `E:\workspace\mineru\REPORT-20261213-MinerU多档位帕累托与算力评估.md`）并经全量 1039 页实测证伪“页级混合模式”后，按**整本级二选一**策略完成了两阶段适配：

### 阶段 1：契约扩展与 `layout/` 版面适配（`aa68990`）
- `pagedoc.py`：登记 `mineru` producer，明确可选字段 `para_start: bool` 与顶层 `has_confidence: bool`；不改 `SCHEMA_VERSION` 与老数据兼容性。
- `layout/assemble.py`：同页合段优先认 `para_start`，跨页合段严格保持只看收句标点。
- `layout/notes.py`：`extract_star_notes()` 新增按块首标记、行首星号或左缩进切块（兼顾 RapidOCR 部分星号残存页）；`extract_notes()` 遇到无号 `para_start` 独立起条。
- `layout/toc.py`：带 `para_start` 的目录条目独立成视觉行，不再被 `0.6 * bh` 聚类粘连。
- 三本样书全量重转验收（同步更新 `E:\workspace\mineru\tools\mineru_to_pagedoc.py` 修复切行断注号与脚注拆块）：
  - **规训与惩罚**：段落 `257 → 842`（最长段 `13993 → 1895`），星号脚注弹窗 `54 → 108/111（97.3%）`，目录 `16/16`；
  - **黑格尔辩证法讲演录**：段落 `94 → 472`（最长段 `11678 → 2254`），目录 `34/40 → 44/48`；
  - **中国僧官制度史**：段落 `1078 → 1195`（最长段 `3077 → 1003`），圈码弹窗 `249 → 334`（基线 165 的 2 倍），目录 `103/103`；三本 EPUB 校验均为 0 错误。

### 阶段 2：引擎编排、页级跨粒度互证与证据裁图
- `run_mineru.py`：子进程隔离调用 `mineru-kit parse --tier standard`（支持 `--from-middle-json` 离线转换 `.json`/`.zip`），内置完整 `REGION_MAP`、自适应行高、注号防切断与目录纯页码合并。
- `bookflow.py` / `bookflow_lib/{env,sources,stages,textlayer_ops}.py` / `runs.py` / `status.py`：
  - 新增 `--ocr-engine auto|mineru|rapidocr` 与 `detect_mineru()`（探测 CLI 与单卡 ≥6000 MiB 显存）；`auto` 沿用旧书引擎、仅对新书全本在条件满足时启用 `mineru` 并自动 `skipped` `repair`/`layout`；
  - `uses_mineru()` 尊重显式 `--ocr-engine rapidocr` 覆盖，MinerU 书选源优先 `ocr_merged > ocr_mineru` 而不改动旧书优先级；`doctor` 增列可选 `mineru` 检查项；`apply --then` 遇 MinerU 源自动跳过 `layout`。
- `disagree.py`：新增 `--align page`（整页汉字 `SequenceMatcher` 对齐 + 词频仲裁 + 反向落位回 A 侧 `page@y0`），`stage_disagree` 遇 MinerU 源自动启用；规训全本 383 页实测 `入/人` 方向为 `A=40 / B=3`（彻底消除行级对齐反转）。
- `webui/crops.py`：支持检索 `ocr_mineru`，并在 `producer == "mineru"` 时按所属最小 `region` 块框扩展上下裁图边界。
- 回归基线：`bench.py --fixture --json` 连续两次运行**结构指标完全一致**（`853cf4f` 起不再产出 SHA256，逐字节差异追踪交给 Git），`tests/test_mineru_layout.py` 与 `tests/test_mineru_pipeline.py` 及全仓回归均已验收。

## 2026-12-12（续）：MinerU vs 现有基线 —— 三本样书全量对比

在同一天部署跑通之后，把 MinerU 与 bookflow 现有最优源（rapidocr 系）做了逐项对比，
报告落在 **`E:\workspace\mineru\REPORT-20261212-引擎对比.md`**。**bookflow 侧仍然零改动。**

### 结论

| 维度 | 谁更好 | 关键数字 |
|---|---|---|
| OCR 字准 | **MinerU** | 页级字符对齐 + 词表仲裁：规训 93.9%、黑格尔 92.9%、僧官 85.4% 判 MinerU 对 |
| 目录 | 平手 | 命中率一致；MinerU 是原生 `index` 结构化，可省掉 `layout/toc.py` 那 250 行正则猜测 |
| 脚注 | **MinerU** | 僧官注文 542 vs 453、可弹 249 vs 165；规训正文星号与注文星号 145:145 完全配对（基线注文只剩 28） |
| 段落 | **基线** | MinerU 平均段长 1.6~4.5 倍、最长段 9.2 倍（规训 761 vs 168 字） |
| 速度 | **基线** | MinerU 慢约 9 倍（21.6 min vs 2.5 min / 本） |
| 第二引擎 | **不适合** | 跨粒度互证等长候选可判率 16.8%，真双引擎（vs WinOCR）是 44.8% |

### 三条会长期影响判断的发现

1. **对齐方式会反转结论**。同一批 `入/人` 数据，行级 y 坐标配对得出「MinerU 错 53 处」，
   页级字符对齐得出「MinerU 对 53 处、基线对 3 处」。**跨引擎比较必须用页级字符对齐**，
   不能用 `disagree.py` 的行级通道——它的 `_align_lines_by_y` 对跨粒度引擎天然失效。
2. **段落塌陷是接口问题，不是识别问题**。MinerU 只给块框不给行框（`middle_json` 与
   `structured_content` 都没有行级 bbox），转换器按块高等分造行后，同块内所有行 x0 相同，
   bookflow 的「首行缩进 > 0.9 字宽起新段」判据失效。规训 76.5% 的页正文行 x0 种类 <= 2（基线 2.9%）。
   反过来，MinerU **原生 markdown** 的段落数是对的（规训 978 块 vs 基线 1167 段），
   是转换器按行切开破坏了它。
3. **选源优先级改了不等于生效**。`runs.OCR_PRIORITY` 里加 `ocr_mineru`，只要不排首位就永远选不上
   （其余目录覆盖率均 100%）。三本成书是 `--ocr-src ocr_mineru` 显式指定的。

### 今天新踩的四个转换器坑（已定位，两处修正未写回磁盘）

| # | 坑 | 修法 | 效果 |
|---|---|---|---|
| 4 | 目录块按块高等分，行距 26 px << 实际 87 px，行聚类把两条并一条 | `band = max(band, 0.75 * bh)` | 黑格尔目录 34/40 → 40/44 |
| 5 | 目录块里纯页码元素（`… (1)`）被当成新条目 | 上一条无页码时并回上一条 | 条目数不再虚高 |
| 6 | 块内所有行 x0 相同 → 段落塌陷 | 无完全修法，块首行合成 2 字缩进只能部分缓解（规训 257 → 717 段） | 待改 `pagedoc` 契约 |
| 7 | 行级比对给出方向相反的结论 | 方法论坑：改用页级字符对齐 | 见上「发现 1」 |

### 建议（未执行）

分两步，不要一次做完：

1. **低风险**：MinerU 当独立证据源，不进 `disagree.py`。写页级字符对齐的对照脚本，
   产出清单直接喂 `decisions`。绕开行框粒度问题，不动生产代码。
2. **需改代码**：要让 MinerU 当主引擎，得给 `pagedoc` 契约加「块即段落」可选标记
   （如块首行带 `para: true`），让 `layout.assemble` 认标记直接 flush，而不是靠 x0 缩进猜。
   **有测试覆盖风险，未动。**

## 2026-12-12：部署 MinerU 4.4.4 并跑通三本样书

在 `E:\workspace\mineru` 建独立 venv 部署 MinerU 4.4.4（Python 3.12.13，模型 1.95 GB，
standard 档 = ONNX/DirectML 小模型 + llama.cpp VLM），把三本样书全量解析并接进 bookflow 出书。
**bookflow 侧零改动**：没有动任何生产代码，只在 `docs/ENVIRONMENT.md` 加了一节说明。

### 做了什么

1. **独立环境** `E:\workspace\mineru\.venv`：与 `E:\ocr-venv` 隔离——MinerU 4.x 要
   Python `>=3.11,<3.15` 且自带 onnxruntime-directml + llama.cpp，会和 bookflow 的
   rapidocr/rapid_layout 互相顶。
2. **转换器** `mineru\tools\mineru_to_pagedoc.py`：MinerU `middle_json`（`docvortex.middle` v2.0，
   bbox 是 0~1 归一化）→ bookflow 页级 JSON（像素坐标 + `region` 标签 + pagedoc schema 章）。
3. **三本全量解析**（RTX 3060 Laptop 6 GB，串行，不能并行）：
   规训与惩罚 383 页 21.6 min ｜ 黑格尔辩证法讲演录 306 页 22.1 min ｜ 中国僧官制度史 350 页 22.5 min
4. **三本成书**：`bookflow.py md --ocr-src ocr_mineru` + `epub`，三本 EPUB `validate()==0`。

### 实测结果

| 指标 | 规训 | 黑格尔 | 僧官 |
|---|---|---|---|
| 页数 | 383 | 305 | 332（原 350，末尾 19 页扫描重复已去重） |
| 汉字 | 195,608 | 230,690 | 165,190 |
| 目录 条目/命中 | 16/16 | 40/34 | 102/100 |
| 层级 | 1:4 2:12 | 1:4 2:15 3:15 | 1:11 2:35 3:54 |
| 脚注（可弹窗） | 87（54） | 0 | 542（249） |
| EPUB 校验错误 | 0 | 0 | 0 |

### 三个真实踩过的坑（写进转换器注释与 `mineru\README.md`）

1. **`ref_text` 不能映射成 `footnote`**：参考文献被当脚注后，`learn_running_heads` 把
   「参考书目」学成页眉，`band_top` 扩到 0.1，整片参考书目被当页眉清掉、残片泄漏到 `book.md` 开头。
   映射成 `text` 后正常。
2. **块粒度**：整块当一行 → 章标题与正文粘成「第一章 犯人的肉体 第一部分 酷刑 第二章 断头台的场面」，
   目录 16 条只命中 5 条、层级全塌；按固定 40 字硬切 → 假行导致相邻块 y 交错、合段全乱。
   正解是按「块高 / 正文行高」估行数、在句末标点断开（383 页 → 6679 行，与原 ocr_layout 10249 行同量级）。
3. **目录块 `index` 必须逐条拆**：MinerU 把一个目录页所有条目塞进同一个块的 `content` 数组，
   一起 flatten 会拼成一整行，`parse_toc` 一条也匹配不到。

### 下一步（可选）

- 黑格尔目录仍有 6/40 条「上一条末行 + 下一条首行」被粘在一条上（如
  `三、努斯精神的形成 …第二讲 黑格尔哲学的开端`）。**根因已在同日对比中定位**：
  转换器按块高等分目录行，行距只有 26 px（实际约 87 px），bookflow 的行聚类判据
  `0.6 * bh = 93.8 px` 把两条并成一条。修法是 `band = max(band, 0.75 * bh)`，
  实测黑格尔目录 34/40 → 40/44。**修正尚未写回磁盘**，详见
  [`E:\workspace\mineru\REPORT-20261212-引擎对比.md`](../../mineru/REPORT-20261212-引擎对比.md)。
- 僧官 542 条脚注里有 293 条孤立，可对照原 ocr_layout 版本评估 MinerU 的注号切分是否更碎。

## 2026-12-10（续 2）：修复 `9dbdc53` 审阅指出的 4 项问题

1. **修复 `decisions --with-dual` 写 `manifest` 的 API 调用（`bookflow_lib/stages.py`）**：
   - 将不存在且被 `except Exception: pass` 静默吞掉的 `stage_manifest.record(...)` 改为真实接口 `stage_manifest.note(...)`（成功记 `ok` + `count` + `detail` + `elapsed`，环境缺失降级记 `skipped`，中断记 `failed`），移除静默吞异常代码。
2. **修复 Ctrl-C 中断退出码被降级分支吞掉（`bookflow_lib/stages.py`）**：
   - 新增 `_is_interrupt_exit()`（覆盖整数退出码 `130`/`143`/`3221225786`/`<0` 及 `sh()` 包装字符串里的中断退出码），在 `stage_decisions --with-dual` 与 `stage_decisions_guarded` 中遇到中断直接 `raise`，绝不继续执行 `disagree` 或写出 `decisions.json`。
3. **修复 `RE_PAGE_PROGRESS` 误吃 `[1/3]` 分步标签（`webui/jobs.py`、`bookflow_lib/stages.py`）**：
   - 日志分步前缀改为 `步骤 1：` / `步骤 2：` / `步骤 3：`，并将 `webui/jobs.py` 的 `RE_PAGE_PROGRESS` 收紧为行首锚定 `^\s*(?:页\s*)?(\d+)\s*/\s*(\d+)(?:\s|$)`，避免 `[1/3]`、日期或文案分数污染 SSE 进度条。
4. **同步架构文档与回归测试（`docs/architecture.md`、`tests/test_cli_unify_and_fastfix.py`、`tests/test_webui_shell.py`）**：
   - 更新 `docs/architecture.md` 模块清单与设计决策；补充 `manifest.stages.ocr2` 落盘断言、Ctrl-C `SystemExit(130)` 透传断言以及 `RE_PAGE_PROGRESS` 正负样本测试。

## 2026-12-10（续）：校对与质检工具串联改造与深度自审修复

1. **进度页「校对与质检工具」功能性改造（`bookflow.py` / `bookflow_lib/stages.py` / `webui/{views,server}.py` / `webui/static/js/progress.js` / `webui/static/css/view-progress.css` / `webui/API.md` / `AGENTS.md`）**：
   - `bookflow.py decisions` 新增 `--with-dual`（WebUI `POST /api/runs/{id}/stages/decisions` 透传 `with_dual=true` 并以 `["ocr2", "disagree", "decisions"]` 推进多阶段 SSE），依次执行补跑第二引擎 OCR（自动跳过已识别页）→ 双引擎交叉比对 → 汇总并合并校对清单；若环境无第二 OCR 引擎则告警降级继续汇总现有来源。
   - 进度页卡片改为清晰主/次层级：顶部显示副 OCR 与校对清单现状徽标；主按钮「生成/合并校对清单」一键串联三步；分隔线下单步按钮统一改名为「仅运行第二引擎 OCR」、「仅双引擎交叉比对」（缺副 OCR 时 `aria-disabled="true"` 并给出行内/悬停提示）与「仅汇总已有结果到清单」。
2. **深度自审发现的 4 处细节缺陷一并修复（`webui/static/js/proofread/evidence.js` / `webui/static/js/output.js`）**：
   - 网格快扫 `quickSet("?")` 不再误拦 `need_line_confirm: true` 条目的「跳过」操作；网格卡片新增 `L3锁定` 标记，且未定位条目不再渲染空白 A/B 行而是展示 `suggestion` / `why` 与「看整页」按钮。
   - 校对页无选中条目（`!item`）时不再给「单行切片」误挂「未定位到具体行坐标」提示。
   - 画廊 EPUB 上下文点击「↑ 展开前文 / ↓ 展开后文」时改为按钮态「加载中…」并原地保持阅读滚动位置，不再整块闪白跳回顶部。

## 2026-12-10：代码审阅 3 项缺陷修复

1. **强化同 `y0` 文本消歧测试区分能力（`tests/test_cli_unify_and_fastfix.py`）**：
   - 将同 `y0=2775.0` 的右侧正文框排在第 0 位、左侧注号框 `[2]` 排在第 1 位，双向验证 `apply_decisions.plan()` 对第 1 位注号与第 0 位正文均能按 `A` 精确命中，确保旧版仅按 `y0` 取首行的逻辑必然失败并被拦截。
2. **修复 EPUB 上下文「展开前文 / 展开后文」触顶死按钮（`webui/views.py` / `webui/API.md` / `webui/static/js/output.js` / `webui/static/css/view-output.css` / `tests/test_webui_shell.py`）**：
   - 将单侧上下文上限提升至 `EPUB_CONTEXT_MAX = 60` 并透传 `max_window`、`remaining_before`、`remaining_after`；`has_more_before` / `has_more_after` 严格仅在「尚有剩余块且未触顶」时为 `true`。
   - 前端按 `res.max_window` 步进展开（每次 `+6` 段），触顶且仍有剩余段落时将按钮替换为静态提示（「前文/后文仍有 N 段（已达单次预览上限，完整阅读请下载 EPUB）」），彻底消除点击无反应的死按钮。
3. **修复禁用按钮 `title` 提示与禁用样式失效（`webui/static/css/base.css` / `webui/static/js/proofread/evidence.js` / `tests/test_webui_js.py`）**：
   - 移除 `.btn[disabled], .btn:disabled` 上的 `pointer-events: none`（改用 `:not(:disabled):not([aria-disabled="true"])` 保护悬停样式），使全站禁用按钮正常展示 `cursor: not-allowed` 与原生 `title` 提示。
   - 为 `.segmented button:disabled` / `[aria-disabled="true"]` 补齐禁用样式，并将「单行切片」不可用态改为 `aria-disabled="true"` + 点击拦截，保障跨浏览器稳定触发提示。

## 2026-12-09（续 4）：未定位条目证据图自动整页回退与 `from_qa` 同行定位修复

1. **校对页未定位条目证据图自动回退整页（`webui/static/js/proofread/evidence.js`、`webui/static/js/proofread.js`）**：
   - 新增纯函数 `resolveEvidenceView(item, mode)`：当条目缺少 `y0`（如 `y0=null` 的未定位项）但有 `page` 时，在单条精校模式下自动回退为整页原图并禁用「单行切片」按钮（不修改全局 `mode` 偏好，切回已定位条目仍恢复切片模式）；切片加载失败时区分原因并附带「查看整页原图」入口。
2. **`from_qa()` 同视觉行拼接匹配与 `apply_decisions` 同 `y0` 消歧（`decisions_core/sources.py`、`apply_decisions.py`）**：
   - 解决脚注编号（如 `[2]`、`[11〕`）与正文在 OCR JSON 中被拆成同视觉行两个文本框时 `from_qa()` 无法匹配 `LOW_SCORE` 片段的问题：单行未命中时调用 `_group_visual_lines()` + `_match_merged_low_score()` 合并同视觉行文本再匹配并定位至对应置信度子框。
   - `apply_decisions._nearest_line()` 在同一 `y0` 容差内存在多个未占用文本框时，优先选择文本与 `A`（或目标 `want`）匹配的子框，防止同 `y0` 邻框误改。
3. **实测快照**：
   - `node --check webui/static/js/proofread.js` / `webui/static/js/proofread/evidence.js` 通过（exit 0）。
   - `python -X utf8 -m unittest tests.test_webui_js tests.test_decisions tests.test_cli_unify_and_fastfix -v` 全部通过。
   - 对 `runs/guixun` 只读实跑 `decisions.from_qa('runs/guixun/report/report.json', 'runs/guixun/work/ocr_layout')`：`55` 条全部精准定位，`unlocated` 从 6 条降为 `0`。

## 2026-12-09（续 3）：画廊 EPUB 上下文预览与网格快扫大小调节

1. **成品页「图示与表格画廊」EPUB 上下文预览（`webui/views.py` / `webui/server.py` / `webui/API.md` / `webui/static/js/{api,output}.js` / `webui/static/css/view-output.css`）**：
   - 新增只读接口 `GET /api/runs/{id}/epub/context?name=<image_name>[&before=3&after=3&match=0]` 与 `GET /api/runs/{id}/epub/asset?path=<rel>`：按 OPF spine 顺序扫描当前 run 最新 EPUB 章节 XHTML，按图片文件名精确匹配命中块并返回前后文块投影（`heading|p|figure|table|pre|endnote|blockquote`）及关联脚注；图片优先走本地 `images/`，缺失时自动回退 `/epub/asset` 从 EPUB 包内读取，所有路径参数均做目录穿越与扩展名白名单校验。
   - 画廊弹窗（`openPageCompareModal`）升级为「三栏对照 / EPUB 上下文 / 原页对照」切换视图，支持自动滚动定位并高亮当前图片、`↑ 展开前文` / `↓ 展开后文`、多处匹配切换以及脚注点击跳转高亮；全程使用 `el()` 安全建树（无 `innerHTML`）。
2. **校对页「网格快扫」灵活大小调节（`webui/static/js/proofread/evidence.js` / `webui/static/js/proofread.js` / `webui/static/css/view-proofread.css`）**：
   - 网格工具栏新增快捷大小预设（`紧凑` / `标准` / `大图`）、列数切换（`自动列` / `1~6 列`）与连续尺寸滑块（自动列调卡宽 `180–560px` 并联动图片高度，固定列调图高 `72–280px`）；拖动滑块通过 `applyGridStyle()` 仅原地更新 CSS 变量与 `gridTemplateColumns`，不重建卡片 DOM、不触发切片图重新请求。
   - 网格顶部分页栏新增每页条数选择（`12/24/36/60/100`），通过 `remapGridPage()` 保持当前浏览条目位置；所有网格偏好持久化到 `localStorage`（`bookflow.proofread.gridPrefs.v1`）。
3. **测试与验证（本轮实跑）**：
   - `node --check` 全部改动 JS（`api.js` / `output.js` / `proofread.js` / `proofread/evidence.js`）通过（exit 0）。
   - `python -X utf8 -m unittest tests.test_webui_shell.TestWebuiShellFast tests.test_webui_shell.TestBuildArgvAndHub tests.test_webui_js -v`：30 passed, 0 failed。
   - `webui.views.epub_context_view('runs/lacan', 'runs/lacan', 'fig-p033-1.png', before=2, after=2)` 真书实测命中 `c001.xhtml` 并返回前后正文块。

## 2026-12-09（续 2）：五大单体模块结构拆分

分 6 个独立可验证提交完成仓库内 5 个超千行单体模块的包化/子模块拆分（零新增外部依赖，全部公共 API / CLI 参数 / 测试打桩点兼容）：

- **过期文档断链清理（`b23b3d7`）**：清理 `AGENTS.md` / `README.md` / `docs/` / `make_table.py` 中对 6 份已删除旧文档的引用。
- **`layout` 子包化（`3864ea0`）**：删除原 `layout.py`（2803 行），拆为 `layout/{__init__,text,heads,figures,notes,toc,assemble}.py` 无环 DAG 子包，`__init__.py` 全量 re-export。
- **`decisions` 核与门面分离（`840353e`）**：将 `decisions.py`（2531 行）核心迁入 `decisions_core/{__init__,schema,store,sources,collab,rules}.py`，`decisions.py` 保留 CLI、`stdio.utf8_stdio()` 与 patch 透传门面。
- **`bookflow` CLI 与阶段逻辑分离（`b10feb9`）**：将 `bookflow.py`（2671 行）内部逻辑迁入 `bookflow_lib/{__init__,_facade,env,textlayer_ops,sources,stages,agent_cli}.py`，`bookflow.py` 保留 CLI `main()` 与全量门面。
- **`webui/server.py` 服务子模块拆分（`a942486`）**：按职责拆出 `webui/jobs.py`、`webui/crops.py` 与 `webui/views.py`，`webui/server.py`（775 行）收敛为 HTTP 路由/SSE 分发与门面，统一 `webui.server`/`server` 双路径共享状态。
- **`proofread.js` 原生 ES 子模块拆分（`0be7bdb`）**：将 `webui/static/js/proofread.js`（1976 行）拆出 `webui/static/js/proofread/{actors,diff,evidence,decide,modals}.js`，`proofread.js` 收敛为 824 行并保持顶层纯函数对 Node 零 DOM 依赖导出。
- **全仓收敛状态与验证**：全仓生产代码已无 >1000 行单体文件（最大前五：`status.py` 926 行、`run_ocr2.py` 852 行、`proofread.js` 824 行、`bookflow_lib/stages.py` 804 行、`webui/server.py` 775 行）；`bench.py --fixture --json` 成书双 SHA256 与拆前完全一致且 `epub.validate_errors == 0`，`bookflow.py doctor`、`node --check`（递归全部 JS）与 `tests/run.py --all`（611 passed）全绿。

## 2026-12-09（续）：接入 Windows 原生 WinRT 第二 OCR、修复校对空分类切换 Bug 与精简 `MEMORY.md`

- **Windows 原生第二 OCR（`run_ocr2.py` / `pagedoc.py` / `bookflow.py` / `status.py` / `runs.py` / `webui/` / `tests/test_winocr.py`）**：
  - `run_ocr2.py` 新增 `--engine auto|winocr|tesseract`（`auto` 在 Windows 上若目标语言已安装且未显式给 `--exe`/`--tessdata` 时优先选 `winocr`），通过持久 PowerShell WinRT 会话批量识别，并输出合规 `pagedoc`（`producer="winocr"`）；`_join_words()` 补全双中文标点不插空格；`bookflow.py ocr2` 未指定 `--dst` 时自动落 `ocr_win`（`winocr`）或 `ocr_tess`（`tesseract`），`stage_disagree` / `runs.stage_runnable` / `status.doctor` / WebUI 同步支持。
- **校对页切换「标点空白」空态 Bug（`webui/server.py` / `webui/static/js/proofread.js`）**：
  - 修复切到 0 条的 `noise` 分类时 `clear(body)` 不可逆卸载三栏、以及异步慢响应读闭包 `only` 覆写页面导致的条目全部消失问题；新增 `kind_counts`、`showBodyPanes()`/`showBodyEmpty()` 与递增 `loadSeq` 防竞态。
- **`docs/MEMORY.md` 精简重构**：
  - 从 560 行 95 条按时间堆砌的流水账精炼为 6 大主题的长期工程铁律库，剥离与 `HANDOFF.md` 重复的过程记录及已被单测锁死的过时小 Bug。

## 2026-12-09：图表/表格质量修复、CLI 统一闭环、WebUI 薄壳与基线基准

本轮四条线同步收口并合入验证：

1. **图表、图注、表格与 EPUB3 渲染修复（`layout.py` / `run_layout.py` / `epub3.py` / `assets/style.css` / `tests/test_diagrams_tables.py`）**：
   - `layout.py`：`_region_boxes()` 将 `>0.80 * page_area` 丢弃限制到封面页（`p["idx"] < 2`）；新增 `_merge_figure_boxes()` 合并同带（间隔 `<= 2.6 * bh` 且无正文/标题阻断）的多框图元，并吸收内部或紧邻（`<= 1.5 * bh`）的 `vision_footnote` 子标签（同时从 `extract_notes()` / `extract_star_notes()` 排除，避免生成假孤立脚注）；图题/表题去重绑定并全部写入 `gone` 防止泄入正文；复杂表格以 REG+OCR 并集框线裁成 `tbl-p%03d-%d.png`（与插图 `fig-p%03d-%d.png` 命名隔离），并输出 `report.layout.regions.items`（`kind/page/name/caption/bbox`）。
   - `run_layout.py`：`tag_lines(lines, regions, pad=8)` 升级为交并比 IoA `>= 0.5` 优先（最小面积、最高 IoA 决胜），中心点兜底。
   - `epub3.py` & `assets/style.css`：`MD_IMG` 捕获 alt/caption，非空时渲染 `<figure class="book-figure"><img .../><figcaption>...</figcaption></figure>`；全角空格分列且列数一致的 `>=2x2` 表格渲染为 `<div class="table-wrap"><table class="book-table">...</table></div>`，其余保持 `<pre class="table-block">`。
2. **CLI 统一与低层预过滤/对齐（`bookflow.py` / `decisions.py` / `repair.py` / `audit.py` / `disagree.py` / `run_ocr2.py` / `status.py` / `runs.py` / `tests/test_cli_unify_and_fastfix.py`）**：
   - `bookflow.py` 新增 `apply`（默认 dry-run，`--apply --then layout,md,epub` 从 manifest 恢复参数串联后续阶段，`--json` 输出 `schema="bookflow.apply"`）与 `ocr2` 子命令；`decisions --from` 扩展支持 `fix` / `qa` / `all`（保留人工判定与 `L3` 锁），并在 `all` 流程 `audit` 后自动执行受保护的 `stage_decisions_guarded`；`judge` 新增 `--accept-confident` 与 `--group-verdict`。
   - `decisions.py` 新增 `from_fix_candidates()`、`from_qa()`、`homoglyph_candidates()`、`accept_confident()`、`apply_group_verdict()`，并扩展 `preview_rule()` / `apply_rule()` 支持 `scope="decisions"|"book"`（全书扫描规则持久化至 `book_rules.json`）。
   - `repair.py` 对低置信行（`s < 0.85` 且 `elen >= 2`）补做 12px 边距单行重识别；`audit.py` 对 `CONFUSE` 去重并补充高频形近字对；`disagree.py` 增加 `_align_lines_by_y()` 几何行对齐；`run_ocr2.py` 调整 `tessdata_candidates()` 探测优先级；`status.py` / `runs.py` 在无裁决表但有 `audit.json` 或 `fix_candidates` 时引导 `next=decisions`。
3. **WebUI 薄转发壳、前端增强与一键启动器（`webui/server.py` / `webui/static/` / `start-ui.bat` / `bookflow.ps1` / `tests/test_webui_shell.py`）**：
   - `POST /api/runs/{id}/apply` 改为调用 `bookflow.py apply --apply --then ...`，`Job.stage_hint()` 与 `Hub._run()` 支持多阶段 SSE 动态推进；`build_argv()` 透传 `--limit-pages <N>`；`RUNNABLE` 纳入 `ocr2`、`disagree`、`decisions`。
   - 新增 `GET /api/doctor`、`POST /api/probe-local`、`GET /api/runs/{id}/status`、`GET /api/runs/{id}/figures`、`POST /api/runs/{id}/decisions/batch`，`/rule/preview` 与 `/rule/apply` 支持 `scope="book"`。
   - 前端新增顶栏环境状态胶囊、新建页本机路径探测、进度页 `status` 建议卡与质检工具按钮、校对页空态引导/整组采用 A/高置信快采/全书 L2 规则/网格快扫、成品页图示表格画廊与 Markdown 排版预览切换；新增 `start-ui.bat` 与 `bookflow.ps1`。
4. **脱敏合成测试集与端到端基准工具（`bench.py` / `tests/fixtures/sample_book/` / `tests/test_bench.py`）**：
   - 新增 7 页合成脱敏 `ocr_layout` + PNG 测试集（覆盖封面、目录、带圈脚注正文、含重复 `figure_title` 与内部 `vision_footnote` 的多框示意图、可读表格、复杂框线表格，总计约 33 KB < 150 KB）。
   - 新增 `bench.py`（支持 `--fixture` / `--work` / `--json` / `--compare`），在临时目录跑通 `layout.build` + `fix.apply` + `qa.run` + `epub3.build` + `epub3.validate`。

**实测快照（本轮实跑）**：
- `python -X utf8 bench.py --fixture --json`：`pages=7`，`cjk_chars=459`，`toc_entries=3`，`matched=3`，`notes={total:3, linked:3, orphan:0}`，`regions={figures:2, tables:1, garbled_tables:1, images_made:2, images_failed:0}`，`epub.validate_errors=0`，连续两次运行结构指标完全一致，fixture 目录无残留。
- `python -X utf8 tests/run.py tests.test_bench`：`5 passed, 0 failed`。
- `node --check webui/static/js/*.js`：全部通过（exit 0）。
- `python -X utf8 tests/run.py --fast`（沙箱内默认 Python）：`477 passed, 0 failed, 1 errors`（唯一 error 为 `tests.test_textlayer.TestRealPdf` 访盘受沙箱权限拒绝 `E:\Downloads\...pdf`）；全仓测试统计 `fast=480 | slow=122`（共 602 条）。

## 2026-12-05（续）：测试统一输出与快慢分级（`tests/run.py`）

全仓测试从最初几十条长到 24 个文件 / 565 条后，直接跑 `unittest discover` 会喷出约 19 KB 正常告警噪音，
且真实 HTTP Server（`test_webui` / `test_lease` / `test_stage_run`）、CLI 子进程与 Pillow 拼图
（`test_review_sheet` / `test_textlayer_cli` / `test_manifest_stage` / `test_status`）拉长了日常反馈周期。

已落地最小侵入式的分级与统一入口（不破坏 `unittest discover -s tests` 兼容性）：

- **[tests/_tiers.py](../tests/_tiers.py)**：提供 `@slow("http"|"cli"|"pil+cli"|"env")` 与 `tier_of()`；**默认归 `fast`**，新加单测无需登记即进快速回归，仅外部边界重型测试类标 `@slow`。
- **[tests/run.py](../tests/run.py)**：统一缓冲通过用例的 stdout/stderr（失败/subTest 失败才回放捕获日志与 traceback），支持 `--fast` / `--slow` / `--all`、`--json`（`schema = "bookflow.test_run"`）、`-k`、`--list`、`--raw`、`--top`。
- **[tests/test_runner.py](../tests/test_runner.py)** + **[tests/__init__.py](../tests/__init__.py)**：7 条自测钉住分级继承、数量守恒、未命中退出码 2 与 `--json` stdout 纯净性；补充 `__init__.py` 解决 `discover(start_dir=tests, top_level_dir=ROOT)` 的可导入性。

**实测快照**：
- `tests/run.py --fast`：450 passed（`30.29s`，缓冲静音无噪音；注：冷导入 `rapidocr` 与密集临时文件操作在慢盘上会波动）
- `tests/run.py --slow`：115 passed（`44.03s`）
- `tests/run.py --all --json`：565 passed（`67.085s`，stdout 仅一份合法 JSON）

## 2026-12-05：WebUI 校对者列表的返工（两个真机复现的缺陷）

上一个提交（`58568f4` 校对者列表）功能做完了，但审阅时在无头 Edge 里跑出两个逻辑缺陷，
都已修复并有纯函数用例钉住（`tests/test_webui_js.py`，14 条，node 缺席时 skip）。

### 1. 持锁后改名 = 被自己锁住（该提交引入的回归）

`isLockedByOther()` 拿 `lease.owner !== actor` 判「别人的锁」。`owner` 是领锁那刻的署名，
`actor` 是**现在**的署名——持锁期间改一次名就必然不等。实测：

```
A 上锁后: 解除锁定 | 🔓你已锁定编辑权（人:校对）
B 改名后: 接管编辑 | 🔒当前正由 人:校对（人工）锁定处理，暂不能提交    ← token 就在手里
```

恢复只能点「接管编辑」做一次 force，`took_over_from` 里留下一条**自己抢自己**。
`main` 上的旧判据（`ls.role !== "human"`）与名字无关，所以这是这轮改出来的。
修法：判 `leaseToken === lease.token`（`holdsLease()`）；缺 `token` 字段的老数据才退回比署名。

### 2. 姓名藏 `agent:` 前缀可绕过 L3 防线

`cleanActorName(rawName, kind)` 按**类别**剥前缀，于是「人工」+ 姓名 `agent:claude`
拼出 `人:agent:claude`，被白名单判成**人**。用真实 `decisions.submit()` 验过同一份
`conflict_locked` 条目：`agent:claude` 被拦、`人:claude` 写进去了。
第二个入口是旧身份迁移：旧版存的是整串署名，裸名（`claude`/`webui`/`cli`）原来一律迁成人工，
而它们正是后端的默认 actor——升级后一批原本按 agent 拦的条目会集体升格。
修法：姓名一律剥前缀（身份只由类别决定，剥了给提示）；迁移时裸名 → **AI 助手**。

### 其余（文案收口）

- 方案/执行记录里的**参数值**原来是英文原样（`文字层策略：off`、`设备：auto`），
  现在键与值合成一份 [webui/static/js/params.js](../webui/static/js/params.js)，两处共用。
  实测：`文字层策略 = 完全不用文字层`、`OCR 设备 = 自动选择`、`正文来源 = 版面还原后的 OCR`。
- 三处漏网文案：`report.json` tooltip、进度页「回填」、审核阶段提示（把 audit 说成
  「检查排版异常」，那是 `md` 阶段 `qa.py` 的事）。
- 任务卡的 `tiered/flat` 从「新版目录/旧版目录」改回「**新版布局/旧版布局**」：
  它说的是磁盘目录怎么分层，不是书的目录，而旁边就并排着「页数」。

**验收（全部实跑）**：`unittest discover` → 554 OK（原 540 + 新 14）；
`node --check` 全部 JS 通过；无头 Edge 打五个页面控制台零报错；
P1-1 / P1-2 两条都在真机按原复现路径重跑并确认行为已改；
三处变异（退回按署名比、迁移判成人工、按类别剥前缀）都能让用例变红。

## 2026-12-03：核对阶段的定位与 status 的通俗化

起因是一个判断：「既然已经有校对阶段，核对还必要吗？对纯扫描书完全没用。」
实测后这个判断成立，而且它比「没用」更糟——**它正在反向挡路**。

### 结论（四本书实测）

| 书 | 文字层 | 核对能否出料 |
|---|---|---|
| sengguan | 10.0 汉字/页，`usable=false`，`ocr_text/` 只有一个 meta | 结构上不可能 |
| guixun / hegel | 没有 `work/ocr_text` 目录，从未跑过 | 不可能 |
| lacan | 488.9 汉字/页，301/310 页有字 | 唯一有 A 侧的一本（真跑后见下文补记） |

`active_dirs()` 在 verify 模式发现文字层不可用就排除 `ocr_text`，`all` 流程里
`tl_ok=False` → `note(verify, "skipped")`。所以扫描书的核对是**代码路径决定**的零产出。
纯扫描书的候选来自另外两条路：`disagree`（双引擎互证，lacan 1515 条即此）与
`audit`（形近字，四本分别 20 / 2 / 27 / 93 条）。两者都调同一台引擎，区别只在 A 侧是谁。

### 改了什么（P0→P3 全做了）

1. **P0 可选阶段的 failed 不再挡路**（`status._next_action`）：原实现遍历全部 stages 找
   failed，于是 lacan 的 EPUB 3.1 MB 已产出、716 条待裁决等着人，命令却报「先修 verify」、
   退出码 3。现只扫 `ESSENTIAL`，可选阶段失败改报 `optional_stage_failed`/warn。
   **这是契约改动**：退出码表已同步 `AGENTS.md §2.1`。
2. **P1 产物与 provenance 分开**：`stage_verify` 改写 `report/verify.json`（disagree 保持
   `disagree.json`），`runs._infer_stages` 按各自文件判。hegel 那种假 `ok` 消失。
   读候选的三处（decisions / review_sheet / split_disagree）按 dual→disagree→verify 回退。
3. **P2 扫描书给一句人话**：`usable=false` 时出 `verify_not_applicable`（info），
   明说「不是故障」并指出 disagree / audit 两条路。
4. **P3 status 通俗化**：阶段名、状态、level、下一步全部换成中文人话；
   九个阶段表加 ※ 标出「只是多一道保险」；「当前在做」只在**能跑**的阶段上显示
   （sengguan 原来会显示「当前在做：核对」，而它跑不了）；多行 detail 压成一行并对齐。

**验收（全部实跑）**：`python -X utf8 -m unittest discover -s tests -q` → OK（skipped=2）；
四本书 `status --work runs/<id>` 退出码全部 0（改前 lacan 是 3）；
`runs/hegel` 的 verify 从 `ok(inferred)` 变成 `missing`；`stage_decisions` 与
`review_sheet._candidate_path` 的回退各有一条用例。

### 补记：真机跑通 verify 时揪出的身份错误（同日）

上面的验收一直停在「四本书 status 都 0」，**没人真跑过一次 verify**。补跑之后暴露两件事：

1. **这台机器的解释器有两套，项目用的是 `E:\ocr-venv`**（rapidocr / rapid_layout /
   jieba 齐全，`doctor` 退出码 0）。PATH 上的 `E:\anaconda3\python.exe` 缺 OCR 依赖，
   `docs/MEMORY.md`「环境事实」早写明「别用它跑本项目」。之前把「没装 jieba」当成环境缺失，
   是在错误的解释器上得出的结论——**先确认解释器，再断言依赖缺失**。
   一次 `pip install jieba` 因此装进了 anaconda base，已 `pip uninstall` 还原。
2. **`source_identity()` / `_producers()` 抽样 8 页判 producer，把 A 侧身份说反**：
   `runs/lacan` 的 `ocr_text` 是混血目录（286 页 `pdftotext` + 24 页 OCR 补齐），
   而排序后前 8 页里 5 页是补齐页，于是日志印「A 侧引擎：rapidocr-repair 3.10.0」——
   与 verify 的「A 侧 = 文字层」语义直接冲突。两处都改为逐页统计
   （310 页 0.05 秒；热缓存下六个目录 0.29 秒），混血时**全报**两边页数。
   修后实测输出：
   ```
   A 侧引擎：pdftotext 26.09.0（286 页） + rapidocr-repair 3.10.0（24 页）（共 310 页）
   B 侧引擎：rapidocr-repair 3.10.0（共 310 页）
   ```
   新增用例 `test_mixed_producer_dir_is_counted_over_whole_dir`：照真实形状造
   「前 5 页补齐、后 7 页文字层」，断言两边的页数都如实。**旧代码下实测 FAIL（报 3 而非 7）**。

真跑 verify 的产出（lacan，310 页）：`report/verify.json` 2529 处分歧
（A 对 233 / B 对 251 / 需裁决 2045），其中 `.han.json` 656 条才是该进人工队列的
（其余是纯标点与对齐诊断）。它与既有的 `disagree.dual.han.json`（1515 条）**只有 2 条重叠**——
两条通道抓的是不同东西，所以 A 侧一旦可用，verify 仍是有增量的，不是重复劳动。

## 2026-12-02：审阅复查后的防线修正（P1×2 + P2×4）

上一轮（2026-11-30）的协同闭环功能面已达成，但审阅时实测发现**两处把 L3 防线自己打开**
的真缺陷，以及四处文档/异常/死代码问题。本轮只修这些，不加新功能。

1. **P1-1「默认写入者被当成是人」**（`decisions._is_agent_actor`）：原判据是黑名单
   （只认 `agent:` 前缀），于是 CLI 默认 `"cli"`、WebUI 默认 `"webui"`、规则
   `"rule:l2:*"` 全部绕过 `conflict_locked`——实测同一份锁定条目下 `agent:claude`
   被拦、`cli`/`webui` `ok=True`。改为白名单：只有 `人:`/`human:` 前缀或活跃租约
   `role="human"` 算人，其余一律按 agent。`_actor_kind()` 统计口径同步同源。
2. **P1-2「合并把锁解封」**（`bookflow._merge_keep_status`）：`conflict_locked` 原来
   根本没被保留、`level=L3` 挂在 verdict 分支里，于是 `? + L3`（`review --parse`
   对 `need_line_confirm` 的降级产物）跑一次 `verify` 就退回 L1。改为协同元信息
   `by/at/history/level=L3/conflict_locked` **无条件继承**，并让已锁条目按"人工领地"处理
   （机器重跑不许改其结论）。附带修掉 `escalated_l3` 在锁定后每次改动都重复上报。
3. **P2 清理**：`lease.py` 与 `HANDOFF` 里"跨进程没有文件锁"的过时说明已改写；删掉
   `webui/server.py` 里零调用方的 `apply_updates()`（其行为已由 `decisions.submit()` 承担）；
   `decisions.LockTimeout` 让锁超时映射为 **409**（原先落 500「后端异常」），CLI 退出码 2；
   `apply_rule()` 的 `base_revision` 由"CLI 侧自觉"改为**库内硬约束**；
   `preview_rule()` 增加 `items_total/items_truncated`，前端明说"表里只列前 20 条、
   写入的是全部 N 条"。`apply_decisions.writeback()` 补上"以磁盘为准"的理由文档 + 2 条用例。

**验收（全部实跑）**：`python -X utf8 -m unittest discover -s tests -q` → OK（skipped=2）；
`node --check webui/static/js/{proofread,api,output}.js` 全过。
本轮新增 7 条用例，每条都对应上面一个具体缺陷，失败时会指出"哪种静默错误又回来了"。

## 2026-11-30：人机协同闭环完善（跨进程锁、L2/L3 升级、回复解析与前端交互）

在 2026-11-29 接入层基础上，补齐了人机多轮协同的闭环短板与真实前端缺陷：

1. **协同闭环缺陷修复**：
   - `status.py` 将 `blocked` 问题提升为 `error` 级，使 `next.can_run=False` 时退出码真实为 `3`；
   - `bookflow.py`：`_merge_keep_status()` 保留 `by`/`at`/`history`/`L3`，`render` 阶段补齐 `count_of`，`review` 补转发 `--from` 与 `--tiles`；
   - `review_sheet.py` 兼容裸 run id（如 `lacan`）且切图 `prefer_src` 优先 `decisions.source.a`，防止 `ocr_layout` 窄框盖掉 `ocr_fix`；
   - `make_review.py` 按 `key` 去重保留同行多列 `#n` 条目；`test_pdf_robust.py` 纳入 `run_ocr2.py`/`status.py`/`review_sheet.py`/`lease.py`/`decisions.py`。
2. **跨进程锁、改判 L3 升级与无头提交**：
   - `decisions.locked(path)`（线程互斥 + `O_CREAT|O_EXCL` 锁文件 + 陈旧锁回收）统一保护 `decisions.submit()`、`lease.acquire/extend/release()`、`apply_decisions.writeback()`；
   - `decisions.submit()` 写盘时自动追加 `history[]`，两次改判自动升为 `level="L3"` + `conflict_locked=True` 并阻止覆写（**默认按 agent 处理**，只有 `人:`/`human:` 归属或持 `role="human"` 租约算人，其余一律要 `--force-l3` 才能改；见 2026-12-02 修正）；回传 `escalated_l3` / `confirm_rate` / `remaining_pending` / `stop_hints`；
   - 新增 `bookflow.py judge` 与 `decisions.py submit` 无头提交入口。
3. **切片图协同过滤与 P1 回复解析**：
   - `review_sheet.py` 与 `bookflow.py review` 支持 `--pending` / `--group` / `--by`，`tiles[]` 附带 `group/level/need_line_confirm/occ/by/note`；
   - 新增 `review_sheet.py parse` / `bookflow.py review --parse`，把 P1 文本或 JSON 回复转为 `judge` 输入，强制拦截 `need_line_confirm` 的 A/B 判定并降级 `? + L3`。
4. **L2 规则归纳与状态协同统计**：
   - `decisions.py`（`collab_stats`/`preview_rule`/`apply_rule`/`rule_cli`）与 WebUI `/collab`、`/rule/preview`、`/rule/apply` 实现基于 `exclude` 与 `conflict_locked`/`need_line_confirm` 保护的批量规则写入；
   - `status.py` 增加 `levels`/`l3_pending`/`escalated`/`collab`/`high_freq_groups` 与 `--compare <snapshot>` 前后验收对比。
5. **WebUI 校对/成品前端升级**：
   - 修复 `proofread.js` 原 `need_line_confirm` 多行未闭合字符串语法错误；
   - 校对页支持 `lease` 锁定提示、强制接管、自身持锁/释放、校对者列表（选用/新建/改名/改类别，见 [UI-DESIGN.md](UI-DESIGN.md) §5.6.1）、`409` 租约/revision 区分且不丢本地改动、归属与改判历史展示、阶段筛选 pills、L2 规则批量弹窗；
   - `output.js` 在 `qa.lower_bound` 非空时标出「至少 / ≥ / 下界」。

---

## 2026-11-29：补齐「人机协同」这一层 —— 状态命令、切片图、交接锁

用户判断上一轮审阅的结论成立：项目做完了「人单独用」的大半，但「配合 agent 一起校对」
基本没开始。本轮只做**接入层**，不动流水线算法（改一行 layout.py 的验收成本太高，
而且现在还没有 bench 兜底）。

### 1. 为什么先做接入层（三条实测依据）

| 缺口 | 实测证据 |
|---|---|
| agent 只能自己翻目录 | `runs/` 下四本书、每本 3~6 个 OCR 目录，而「目录存在 ≠ 阶段跑完」（`sengguan/work/ocr_text` 只剩一个 `_textlayer.meta`），也 ≠ 覆盖全书（`ocr_layout` 可能只 1 页却压住有全书的 `ocr_fix`） |
| agent 只能自己解析报告 | `report.json` 的 `qa.para_issues` **最多 60 条**且**没有全量计数**。实测 lacan 存 60 条，重算 `book.md` 是 **619** 条（SHORT_PARA 182 / NO_END_PUNCT 406 / DUP_PARA 31）；sengguan 542、guixun 216 |
| 待裁决队列给不了模型 | `make_review.py` 只能吃 `audit.json`（list），喂 `decisions.json` 当场 `KeyError: slice(0, None, None)`。真实队列（lacan 1515 条）**没有任何批量切片图**；单条 `/crop` 默认 `context=5` 是 2087×2452 / 168 KB，1500 条约 250 MB |

### 2. `status.py` + `bookflow.py status|doctor|review`

新增 `status.py`（纯标准库）。`--json` 时 stdout **只有一份 JSON**，人读信息走 stderr；
退出码 `0/2/3` 分别是「无阻塞 / 找不到 run / 有阻塞项」。

它做三件 report.json 做不到的事：
1. **两支都报**：`stored`（report.json 存了什么，含每份清单的 `kept` 与上限 `cap`）
   ＋ `recount`（重算 book.md 的全量）＋ `delta.truncated`。重算实测 1~12 ms/本，值得现算。
2. **行号 → PDF 页码**：用 `layout.page_map` 二分（与 `audit.page_of` 同口径）。
3. **OCR 目录覆盖率 + 选源**：选源直接调 `bookflow.ocr_dir()`，不重写顺序
   （抄一份就会出现「状态说能跑、md 读了另一份」，本项目栽过两次）。

`next.stage` 的必经集合只有 `render/ocr/md/audit/epub`。**textlayer/layout/verify 不算**：
实测四本里三本文字层不可用、hegel 的 layout 一条页 JSON 都没有，但四本都出了 EPUB。
算进必经，命令就会永远说「下一步：跑 textlayer」——第一版正是这么错的，四本里三本给出假待办。

`doctor` 区分**必需**与**可选**（`pypdf`、`tesseract` 是可选的）。第一版把它们算进
`blocked_stages`，于是在一台一切正常的机器上说「epub 跑不了」，而 `epub3.py` 是纯标准库。

### 3. `AGENTS.md`

新建。它不是教程，是**契约**：铁律（不许 ls 判进度、不许手改 decisions.json、
不许只读截断清单）、三个入口的字段与退出码、五个 WebUI 端点、租约约定、L0~L3 分级与停止条件、
一份典型的 agent 工作循环（status → review → 判 → 提交 → preview → apply → 回 status）。

### 4. 并发与协同（详见 `lease.py` 与 `webui/API.md` §4）

`decisions.json` 原有的 `revision` 只解决「同时写」的原子性，回答不了「现在谁在改」。
新增顶层可选 `lease` 块 + 每条裁决可选 `by`/`at`：

- 语义边界：**租约回答「谁在改」，`revision` 回答「内容改过几次」，两者正交**——
  acquire 不推高 revision（有测试逐字节钉住）；
- 过期租约视为无人持有，但 `state()` 如实报 `expired: true` 与原持有者；
- `force` 抢占记 `took_over_from`（人接管卡住的 agent）；
- 裁决表此前**没有任何归属信息**，事后无法区分人判的与模型判的，
  `PROMPTS.md` 那条「同一处被改两次就停下转人工」因此从未可执行。

### 5. 顺带修的真 bug

`report_view()` 返回 `qa.issues`，而 `make_md.py` 写进 report.json 的 `qa` 块**没有 `issues` 键**。
实测四本书 `GET /api/runs/*/report` 的 `qa.issues` 全是 **0 条**——成品页永远显示
「没有质检问题」，而 lacan 真实段落异常 619 条。这是本项目最怕的那种静默漏报，
现在从 `para_issues`/`short_lines`/`low_score`/`sparse_pages`/`cross_page_sample` 投影出 `issues`。

### 6. `review_sheet.py` —— 待裁决项 → 一屏 N 条

`make_review.py` 是唯一的批量对照图生成器，但它只能吃 `audit.json`（list），
喂 `decisions.json` 当场 `KeyError: slice(0, None, None)`（顶层是 dict）。于是**真实队列
（lacan 1515 条）一张批量图都没有**，四本 `report/review.png` 全是 audit 候选（lacan 只有 27 条命中）。

新增 `review_sheet.py`，产物**成对**：`report/review-NNNN.png` + `review-NNNN.json`。
索引里 `tiles[].no` 1 基、与图上红字号一致、顺序 = `decisions.json` 顺序——
这是「模型答『3) B』→ 回填到哪个 key」的唯一桥梁。定位失败进 `skipped[]` 带原因，
不再像旧实现那样静默 `continue`（那是丢证据）。

裁图**复用 `webui/server.py:crop_png()`** 而不是复制一份：8px 横 / 6px 纵外扩、上下带上下文、
目标行画框，这些口径只能有一份。

拼图参数实测选定 **`context=1` + 统一缩到 1200 宽 + RGB PNG**：

| 参数 | 单条中位 | 20 条一批 |
|---|---|---|
| `context=5`（crop_png 默认） | 2087×2452 / 165 KB | 1200×14501（模型吃不下） |
| `context=2` | 2087×478 / 114 KB | 1200×7861 / 2758 KB |
| **`context=1`（采用）** | **2087×269 / 73 KB** | **1200×4878 / 1719 KB** |

lacan 1515 条 → **76 批**（每批 20），批次高度实测中位 3801 px、最大 4946 px。
1200 宽的理由：2087 宽缩 ×0.575 后单字 35~46 px，「己/已/巳」这类靠出头与封口的字形仍可辨。

`make_review.py` 同步修好：吃 dict 输入时走 `decisions.load_any()` 归一，
audit 老用法**逐字节不变**（有 golden 用例）。

### 验收（全部实跑）

- `python -X utf8 -m unittest discover -s tests -q` → **OK（skipped=2）**。
  条数会随每轮新增用例变化，**不要在这里记死数字**：以命令的实际输出为准，
  下面这些是当时那一轮的构成（原 400 + status 22 + lease 44 + review_sheet 28 + report_qa 4）。
- `bookflow.py status --all` 四本逐本可读；`--json` 输出被 `json.loads` 直接吃掉（有子进程用例钉住）。
- `doctor` 在本机两个解释器上分别验过：anaconda（无 rapidocr/rapid_layout/jieba）如实报缺项且
  **退出码 3**；`E:\ocr-venv`（必需齐全、只缺可选的 tesseract）退出码 0，不误报。
- **真机验证租约**：`runs/lacan` 上 acquire → `revision` 仍是 2、1515 条裁决序列化不变；
  我方抢占后 `took_over_from=agent:test`；错 token release 返回 2 且文件一字节未动。
- **真机验证切片图**：`review_sheet --work runs/lacan --n 20` → 1200×4878 / 1719 KB，
  看图确认 20 个编号与行一一对应。
- **真机验证质检修复**：lacan `report_view().qa` 从 **0 条**变成 160 条明细 / 190 条计数
  （`truncated: true`，`lower_bound` 标出段落异常是下界）。

### 下一步

1. **1515 条真人过一轮**——这是第一份来源干净、口径明确的队列，值得验校对页的实际节奏
   （一屏能看多少条、5 行上下文够不够）。这条只能靠人。
2. ~~`bench.py` + 10 页 fixture 仍未做（IMPROVEMENT-PLAN §5.2 排最高优先级）。~~ **已落地**（2026-12-09）：见 `bench.py` 与 `tests/fixtures/sample_book/`（7 页合成脱敏集）。
3. 脚注 a′/c2（预期 +102 条弹窗）仍未做。

### 本轮留下的四个待定（都不影响现有功能，需要拍板）

| # | 事项 | 现状 | 两种选择 |
|---|---|---|---|
| 1 | `/report` 的 `qa.total` 是 `counts` 求和 = **下界**（段落异常真值要重算 book.md） | 用 `lower_bound` 标出哪些 kind 是下界 | 让接口直接给真值（每次 `/report` 多读一遍 book.md，实测 1~12 ms） or 保持下界 |
| 2 | `counts` 里没有 `CROSS_PAGE` 键 | 跨页全量（lacan 58 处）只在 `lower_bound` 里标下界 | 加独立字段，或前端别把它并进合计 |
| 3 | `decisions.write(keep_lease=True)`：无关写盘（回填 / `make_table --import` / decisions 重跑）**保留**磁盘上的锁 | 已实现，有 3 条用例 | 语义上是对的（不该在人家干活时拆门），但这是新增语义，需确认 |
| 4 | ~~跨进程没有文件锁~~ **已在 2026-11-30 解决**：`decisions.locked()` 用 `O_CREAT|O_EXCL` 锁文件（10 s 超时 + 60 s 陈旧回收）保护 `lease.acquire/extend/release`、`decisions.submit`、`apply_decisions.writeback` | 现有实现是**锁文件**而不是 `msvcrt.locking`/`fcntl`：跨平台一致、便于人肉排查（`*.lock` 文件摆在旁边），代价是进程被强杀后要等 60 s 才回收 | 若日后出现"锁文件残留导致卡 60 s"的实例，再换成平台原生锁；暂不改 |

### 本轮的口径分歧（已按「谁都别猜」处理）

- `review_sheet --only eyes|noise` 会**过滤掉未定位条目**（没有 y0 就画不出图，留着只会变成一堆
  `skipped` 把真条目挤出一屏）；`make_table.render` 则让它们永远排最前。`--only all` 时
  `review_sheet` 收进来并要求它们进 `skipped`。这是刻意的偏离，写在 docstring 与用例名里。
- `make_review.py` 喂 `decisions.json` 时仍需显式给 `--ocr/--pages`（没做从 `--work` 自动推导，
  那会动它的 CLI 契约）。

## 2026-11-28：lacan 分歧队列重做（第二 OCR 换实现）+ 并发与定位修正

用户判断：lacan 那份 2825 条的 disagree 队列**不能继续当可靠的 OCR 分歧队列用**——
它来自「文字层 vs OCR」，不是第二次独立 OCR，成因与校对价值都不同。结论是**删掉重跑**。

### 1. 第二 OCR 必须换实现，不能换档位、更不能拿文字层顶替

新增 `run_ocr2.py`：用 **tesseract 5.4（LSTM）** 识别同一批页图，与主 OCR 的
rapidocr（PP-OCRv6 / ONNX）是两个完全不同的实现。

| 做法 | 为什么不行 |
|---|---|
| 同引擎换 small/medium | 两边共享字形先验，共同犯的错**完全隐形**，只剩参数差异 |
| 用 PDF 内置文字层 | 文字层不是「一次识别」，没有识别错误这一说；与它比得到的是断行/编码差异 |

`run_ocr2.py` 与 `run_ocr.py` 同构（多进程、每页一个 JSON、已存在就跳过、`--force`），
输出走 `pagedoc` 契约，所以 `disagree` / `decisions` / `split_disagree` 一行不用改；
`producer` 记 `tesseract` + 版本，另写 `engine{name,version,lang,psm,tessdata}`——换语言包或
切页模式必然换结果，必须可追溯。单页失败不中断整批，但失败比例超 20% 或全失败时非 0 退出。

### 2. 分歧队列内置分桶，只有「实质文字候选」进人工队列

`disagree.py` 现在跑完直接落三份：`.han.json`（该人看）/ `.symbol.json`（符号、拉丁、数字，
词表结构上判不出）/ `.align.json`（断行错位，不存在「哪个字对」）。后两类是**诊断信息**，
默认不占人工裁决队列。判据复用 `tools/split_disagree.classify()`，不重写一份。

来源随数据走：输出是 `{"source": {...}, "candidates": [...]}`，source 记两侧目录/绝对路径/
引擎身份/命令行。`decisions.load_any` 认这个形状并把 source 带进裁决表。

### 3. lacan 实际重做（本轮唯一验收）

```
旧队列 2825 条 → 备份到 work/.backup/decisions-pre-reocr-20261128-001516/ 后删除
run_ocr2.py  tesseract 全本 310 页   195.8 秒   0 失败
disagree     ocr_fix(rapidocr-repair 3.10.0) vs ocr_tess(tesseract 5.4.0)   310 页
             3946 处分歧 → han 1515 / symbol 1449 / align 982
decisions    人工队列 = han 1515 条（? 716 / A 505 / B 294），validate 为空
```

逐条校验：1515 条全部能回到原页图与两侧页文件（缺 0/0/0），抽样的 A/B 都能在各自引擎的
页 JSON 里找到那一行。人工队列每条都带原页图裁切 URL + 两侧引擎名 + 两侧原始片段。

### 4. 顺带修的三处（都是「同类错误」的其它形态）

| # | 问题 | 修法 |
|---|---|---|
| 1 | 人工与 AI 同时改裁决会互相覆盖（读-改-整份写回，无版本检查） | `decisions.json` 加 `revision`；POST 必须带 `base_revision`，不一致 409 且一个字节不写；前端不清空本地判定，只提示刷新 |
| 2 | 同页同词多处时候选只记得「整行」，人看不出指第几处 | 裁决条目加 `occ{line,col,ordinal,total}` 与 `need_line_confirm`；后者在界面禁用 A/B 并拦住快捷键 |
| 3 | 表格页一行并列多列时两个词 y0 相同 → key 撞车，`validate` 拒绝整份 1515 条 | `_doc()` 给撞车的后几条补 `#n`（加 tag 而不是合并，两条是不同的字） |

另外：`/decisions` 与 `bookflow.main()` 都开始把**实际执行的命令行**追加进
`work/commands.jsonl`（同格式）——`manifest.params` 是归一后的字段集合，看不出这次到底带了
`--force` 还是 `--new-run`。

### 5. 换书从「拦下来」升级成「明确的语义」

新增 `--new-run`：把当前 PDF 当作**新的一本书**，指纹不同时直接作废旧页图/OCR/报告，并在
`manifest.input_history` 里留痕。`--force` 与它行为相同但语义不同——前者是「这些产物旧了，
重做一遍」，后者是「PDF 换成另一本，上一本结论全部不适用」。后者会留痕，半年后看目录才知道
它曾经住过另一本书。

### 验收（全部实跑）

- `python -X utf8 -m unittest discover -s tests -q` → **Ran 400 tests, OK (skipped=2)**。
  新增：`test_run_ocr2` 14 项、并发 5 项、occ/confirm 4 项、disagree source 3 项、
  命令记录 3 项。
- tesseract 单页约 0.6 秒（5 进程），全本 310 页 195.8 秒。
- lacan 人工队列 1515 条，`validate` 为空，逐条可回溯原页图。

### 下一步

1. **1515 条要真人过一遍**——这是第一份来源干净、口径明确的队列，值得验一轮校对页的
   实际操作节奏（一屏能看多少条、5 行上下文够不够）。
2. 旧队列已作废，但 `runs/lacan/report/` 下还留着旧的 `disagree.json` / `.han.json` 等，
   与新的 `disagree.dual.*` 并存。确认新队列可用后应删掉旧的，避免下次误读。
3. 破折号候选 315 条仍未处理；`symbol` 1449 条需要另一种检查器（词表结构上判不出）。

---
## 2026-11-27：四条缺陷修复（P1 换书 + 三条 P2）

一次静态审阅提了 1 条 P1、3 条 P2，**全部核实成立、全部修了**，每条都有回归用例。

| # | 级别 | 问题 | 修法 | 测试 |
|---|---|---|---|---|
| 1 | P1 | 重新上传同名 PDF 后继续用旧书页生成 EPUB：`stage_render` 只比页号完不完整（页数相同就跳过）、`stage_textlayer` 只比 realpath，而 `check_pdf()` 比了 sha256 却只提示一句 | `guard_pdf_identity()` 挂在 `stage_manifest.inputs()` **之前**；指纹不同且有派生产物 → 默认 `sys.exit` + 三条出路；`--force` 时 `invalidate_for_new_pdf()` 清空 `pages/`、`ocr*`、报告、`images/`、`manifest.stages`，`review/decisions.json` 挪进 `work/.backup/decisions/<ts>/` 不删 | `TestPdfIdentityGuard`（9 项） |
| 2 | P2 | 重跑阶段没沿用任务参数：`progress.js` 发空参数，后端直接用请求参数拼命令，`text_layer=off` 的任务重跑 `md` 会退回 `verify`（选源悄悄变），`render` 还会因缺 `--pdf` 当场失败 | `restore_params()` / `restore_input()` 从 manifest 恢复，显式覆盖优先；响应带 `resolved` 与 `argv` | `TestRerunKeepsParams`（4 项） |
| 3 | P2 | 破折号体检重复扣除：`DASH_KEEP_NEXT` 同时有「数」和「数出」，一处「一一数出」扣两次。10 处合法 + 20 处真破折号 → `(30, 0, False)`，整本书的告警被吞 | 按「一一」的出现位置扫一遍，每个位置至多扣一次（按长度降序试） | `TestDashHealthCheck`（+2 项） |
| 4 | P2 | audit 候选被回填到同页另一处同词实例：`decisions.from_audit` 取该页第一个含错词的行、再改行内第一次出现，同页重复词对时第二条候选指向前一个实例，裁决为 B（整行覆盖）→ 改坏正文 | 新增 `_page_lines()` / `_occurrences()` / `_pick_instance()`，用候选自带 `ctx` 认「是哪一处」（锚点固定在第 20 字符）；认不出降级成 `?` + L3 | `TestSamePageSameWord`（5 项） |

### 第 4 条的实测证据（这一条最隐蔽）

`runs/lacan/report/audit.json` 的 p-204 有 4 条命中、落在 3 行上：两处「分辩→分辨」
（y0 1012.4 与 1155.7）、两处「归人→归入」。旧实现第一条 B 落在 1012.4，第二条**仍落回
1012.4**，1155.7 那处从来没被改过；第二次回填时改掉的是本该保留的前一处。修完后三条
分别落在 1012.4 / 1155.7 / 2645.4。全本 27 条 hit 仍全部可定位（`validate` 为空）。

### 验收（全部实跑）

- `python -X utf8 -m unittest discover -s tests -q` → **Ran 371 tests, OK (skipped=2)**
  （原 350 + 新增 21）。
- 逐文件：test_decisions 40 / test_stage_run 38 / test_layout 48 / test_webui 19 /
  test_split_disagree 24 / 其余不变。
- 换书守卫在真实数据上验：同内容放行、换内容拦下且**不写盘**、`--force` 后派生目录全空、
  裁决表备份逐字节相同且落在 `work/.backup/decisions/<ts>/`（不在 `review/` 内部）。

### 过程中的两个自伤（都留了注释防复发）

1. 上传接口算新文件指纹时，`probe.pdf` 已经被 `rmtree` 删掉了 → `new_sha` 恒为空串，
   「同名换书」永远检测不到。指纹必须在删除之前取。
2. 上传测试没 patch `paths.repo_root`（`paths.input_dir()` 走的是模块级 `REPO_ROOT`，
   不是 `ws.ROOT`）→ 往**真实仓库**写了 `input/book-a/`，还连带把
   `runs.stage_runnable()` 的三条用例污染成「有源 PDF」。已清理，测试里改成 patch。

### 下一步

> lacan 的旧队列已在 2026-11-28 被作废重做，见下一节。这里的两条旧待办已过时。

1. 「同形不同码优先信 OCR」那个方案（守卫二）仍**没做**，见 `docs/MEMORY.md` 第 80 条。
2. 破折号候选（315 条）需要人工过一遍，或确认后批量替换。

---

## 2026-11-24：两本书待校对数量的当前核验与 Handoff 方案

> **已被 2026-11-28 取代**：这一节基于 lacan 的旧队列（文字层 vs OCR），那份数据已作废重做。
> 保留本节是为了记住「为什么当时算出来的数字不可比」，其中的诊断方法仍然成立。

这次比较必须把三种数量分开：生成的 `disagree` 分歧记录、已经写入
`review/decisions.json` 的条目、其中仍为 `pending` 的当前待办。

| 书 | 参与比较页 | 有候选页 | 原始分歧 | 原始分类（han / symbol / align） | 当前 decisions | 当前 pending |
|---|---:|---:|---:|---:|---:|---:|
| 拉康式主体 | 310 | 286 | 2826 | 610 / 933 / 1283 | 2825 | 2825 |
| 黑格尔辩证法讲演录 | 306 | 140 | 196 | 104 / 12 / 80 | 20 | 9 |

`han` 表示候选中至少有一个可定位的汉字差异段，`symbol` 表示没有汉字差异段，
`align` 表示行结构对不上。它们是候选条目分类，不是逐字符错误数；前两类也可
包含其他字符。拉康的落盘分类文件来自 2825 条 decisions，因此 `align` 为
1282；原始 `disagree.json` 重新分类为 1283。黑格尔的 20 条 decisions 中
11 条已经 `applied`，所以当前待办是 9 条（汉字 5、symbol 3、align 1），
不能把 20 条直接称为待校对。

逐候选对 A/B 文本做字符级 `SequenceMatcher`，只统计非 `equal` opcode 两侧
字符，插入、删除、替换分别按两侧计入。以下是两侧变化字符数；括号为每个共同
比较页的平均数。`align` 中的大段字符也在总数内，不能解释为错字数。

| 书 | A 侧：汉字 / 符号 / 拉丁 / 数字 | B 侧：汉字 / 符号 / 拉丁 / 数字 |
|---|---:|---:|
| 拉康式主体 | 3971 (12.81) / 5087 (16.41) / 1906 (6.15) / 1069 (3.45) | 3374 (10.88) / 3670 (11.84) / 1785 (5.76) / 883 (2.85) |
| 黑格尔辩证法讲演录 | 185 (0.60) / 50 (0.16) / 0 (0.00) / 16 (0.05) | 193 (0.63) / 62 (0.20) / 11 (0.04) / 21 (0.07) |

报告首行可复核黑格尔的旧输入是 `ocr_fix` 对 `ocr_alt`，两目录各有 306 页。
拉康旧报告首行写 `ocr_text` 对 `ocr_fix`，但 decisions 元数据写成
`ocr_fix` 对 `ocr_alt`，而 `runs/lacan/work/ocr_alt` 不存在；manifest/report
中的 `ocr_layout` 是成书输入，不能代替 disagree 的来源记录。因此拉康现有
2826 条按报告首行应标为“文字层 vs OCR 的旧分歧队列”，其历史命令无法由现存
产物完全复原，不能与黑格尔的独立 OCR 对比结果直接解释为质量差异。

### 可执行的交接步骤

1. 保留现有 `report/disagree.json`、`report/disagree.txt` 和
   `review/decisions.json`，新结果使用新文件名，不覆盖旧队列。
2. 为排除旧 OCR 目录的模型来源不明，两本书都从页图重新生成 PP-OCRv6 small
   和 medium 两份 OCR。命令、设备与进程数保持一致，输出到新的空目录：

       python -X utf8 run_ocr.py --src runs/lacan/work/pages --dst runs/lacan/work/ocr_cmp_small --model small --device auto --procs 5
       python -X utf8 run_ocr.py --src runs/lacan/work/pages --dst runs/lacan/work/ocr_cmp_medium --model medium --device auto --procs 5
       python -X utf8 run_ocr.py --src runs/hegel/work/pages --dst runs/hegel/work/ocr_cmp_small --model small --device auto --procs 5
       python -X utf8 run_ocr.py --src runs/hegel/work/pages --dst runs/hegel/work/ocr_cmp_medium --model medium --device auto --procs 5

   页级 JSON 记录 OCR producer 与版本；执行命令记录模型、设备和进程数。
   现有黑格尔 `ocr_alt` 的页 JSON 没有模型/设备记录，不能证明旧配置。
3. 两本书都显式比较新生成的 small 与 medium，输出到新报告：

       python -X utf8 disagree.py --a runs/lacan/work/ocr_cmp_small --b runs/lacan/work/ocr_cmp_medium --out runs/lacan/report/disagree.ocr-small-medium.json --txt runs/lacan/report/disagree.ocr-small-medium.txt
       python -X utf8 disagree.py --a runs/hegel/work/ocr_cmp_small --b runs/hegel/work/ocr_cmp_medium --out runs/hegel/report/disagree.ocr-small-medium.json --txt runs/hegel/report/disagree.ocr-small-medium.txt

4. 用明确输入路径分别分桶，避免脚本默认选中旧的 decisions：

       python -X utf8 tools/split_disagree.py --work runs/lacan --from runs/lacan/report/disagree.ocr-small-medium.json --out-dir runs/lacan/report/ocr-small-medium --apply
       python -X utf8 tools/split_disagree.py --work runs/hegel --from runs/hegel/report/disagree.ocr-small-medium.json --out-dir runs/hegel/report/ocr-small-medium --apply

   记录比较页交集、候选页、
   `han/symbol/align` 条数和页数。字符统计统一按 `SequenceMatcher` 的非
   `equal` 段计算，A/B 两侧分别计数；汉字沿用 `make_table.CJK`，数字按
   Unicode 数字类别，拉丁字母按 Unicode 名称中的 `LATIN`，其余归符号。
   `align` 的大段字符不并入“错字数”，只报告为结构错位。
5. 只有在两本书的新报告都确认了 A/B 来源、页数交集和分类口径后，才把需要
   人看的条目导入新的 decisions；现有人工裁决表不作为新报告的输入覆盖。

缺失证据很明确：拉康旧队列缺少可确认的第二独立 OCR 输入及其原始命令记录；
黑格尔旧 `ocr_alt` 也缺模型/设备信息。两本书按上述固定配置重跑后，才有能
直接比较的分歧规模；若要估计实际识别错误率，还需抽样对照原始页图人工判定，
因为两个 OCR 的分歧本身并不能指出哪一侧正确。

## 2026-11-20 晚：disagree 源守卫——拦掉「文字层冒充独立 OCR」

### 1. 问题

`stage_disagree()` 里 `src = ocr_dir(a)` 一行，按
`ocr_layout > ocr_merged > ocr_text > ocr_fix > ocr` 选源。
这个优先级**对出正文是对的**（文字层没有识别错误），但 disagree 要的是
**两个独立 OCR**。lacan 有文字层，`ocr_layout` 是文字层加标签派生的，
于是它实际比的是「文字层 vs OCR」：39.1% 的行不同、产出 2826 条；
hegel 比的是「OCR vs OCR」：3.0%、产出 196 条。**两本书的数字从来不可比。**

最关键的是元数据看不出来：`ocr_layout` 的 `producer` 是 `pp_doc_layoutv3`、
`upstream_producer` 是 `rapidocr`，**都指向独立 OCR**，而正文其实 100% 来自文字层。

### 2. 修法

`guard_disagree_source()`，判据用**正文重合率**（唯一可靠）：

| 目录 | 与 ocr_text 重合 | 判定 |
|---|---|---|
| lacan ocr_layout | 100.0% | 文字层派生 → 拦 |
| lacan ocr_fix | 53.6% | 独立 OCR → 放 |
| hegel/guixun | 无 ocr_text | 判不了 → 放 |
| sengguan | ocr_text 空目录 | 判不了 → 放 |

阈值 `TEXTLAYER_OVERLAP_MAX = 0.95`（100% 与 53% 之间有很宽的空白）。

三条放行路径：`--ocr-src` 显式指定 ‖ `--force`（放行+警告）‖ 判据返回 None。
拦下时报错带三条可执行出路和实测数字。

### 验收（全部实跑）

- `python -X utf8 -m unittest discover -s tests`：**350 个用例全绿**（新增 12）。
- 四本书真实数据验证判据：只有 lacan 的 `ocr_layout` 是 100%，
  hegel/guixun/sengguan 全部返回 None（守卫不适用，零打扰）。
- 守卫三态在真实路径上验证：lacan+ocr_layout 拦下、+--force 放行、
  +--ocr-src 放行；lacan+ocr_fix 放行；其余三本放行。
- 只读性有专门用例（算一遍不改任何文件）。

### 下一步

1. lacan 的裁决表仍未清理——**统一见文首 2026-11-27 一节的「下一步」**，
   不再在各轮里重复记。
2. 「同形不同码优先信 OCR」那个方案（守卫二）**至今没做**，只选了守卫一。
   它能把 lacan 的 72 处「一↔—」类差异标出来，仍然是只读候选方案。

---

## 2026-11-20 下午：破折号被文字层编码成两个「一」

### 1. 破折号：候选组，任何模式都不落笔

**问题**：《拉康式主体》成书 332 处「一一」、真正的「——」只剩 5 处。
根因是 PDF 文字层把 U+2014 映射成 U+4E00，而 `ocr_dir()` 优先选了文字层。

**做法**：`fix.dash_candidates()` 单独一组，**不进 CAND_RULES**
（那组默认模式会改正文）。四本书端到端验证，正文逐字节未变：

| 书 | 「一一」 | 「——」 | 候选 | 正文改动 |
|---|---|---|---|---|
| lacan | 332 | 5 | 315 | 无 |
| hegel | 4 | 2 | 3 | 无 |
| guixun | 1 | 75 | 0 | 无 |
| sengguan | 28 | 15 | 1 | 无 |

排除项：一一对应/列出/交代/数过… ‖ 卷/第/之 前缀 ‖ 后接数字 ‖ 编码示例串。

**体检**：`qa.check_dashes()` 在 qa.txt 打「破折号: 一一 N ｜ —— M」，
比例失衡标 `DASH_SUSPECT`（lacan 正确告警，其余三本不误报）。

**测试**：新增 11 个用例（`TestDashCandidates` / `TestDashHealthCheck`），
锁死「合法用法零候选」「任何模式不改正文」「两条规则不重复计数」
「不许混进 CAND_RULES」。

### 验收（全部实跑）

- `python -X utf8 -m unittest discover -s tests`：**338 个用例全绿**（新增 11）。
- 四本成书端到端跑 `fix.apply`，正文逐字节不变，破折号候选按预期产出。
- 旧规则无回归：形近字照常自动改（lacan 2 处「自已→自己」），破折号只出候选。

### 下一步

1. lacan 的 315 条破折号候选需要人工过一遍，或确认后可批量替换。
2. 更根本的一层：**文字层没有识别错误 ≠ 没有错误**，它的编码可能是错的。
   `ocr_dir()` 让 `ocr_text` 压过 OCR 这件事值得重新审视——
   至少可以对「同形不同码」的差异（一↔—、0↔O、1↔l）优先信 OCR。

---

## 2026-11-20：把「待校对」拆成三类，只留该人看的那份

起因是一个数据问题：`runs/lacan` 待校对 2825 条，`runs/hegel` 只有 20 条，
差 141 倍。查下来**不是 AI 预改、也不是保守修正**，是三类东西混装在一个计数里。

### 1. 诊断：三类混装 + 两条通道不同源

| 类别 | 是什么 | lacan | hegel |
|---|---|---|---|
| `align` | 两版**断行不同**导致的错位 | 1283 | 80 |
| `symbol` | 差异里没有汉字（符号/拉丁/数字） | 933 | 12 |
| `han` | 差异段两侧都是汉字，真正的错字候选 | 610 | 104 |

三个独立成因（细节见 `docs/MEMORY.md` 第 78 条）：

1. **lacan 的 disagree 拿的是「文字层 vs OCR」**，hegel 是「OCR vs OCR」。
   前者 39.1% 的行不同，后者 3.0%——召回上限差一个量级，数字不能直接比。
   lacan 根本没有 `ocr_alt` 目录，是 `ocr_dir()` 自动挑中了 `ocr_text`。
2. **断行口径不同**：文字层按 y 聚类、OCR 按检测框，同一行被切成不同段落，
   `SequenceMatcher` 配对整段错位。这就是 `disagree.judge()` 说的「无法定位差异」。
3. **词表只收汉字**（`audit.load_dict()` 的 `all(CJK.match(ch))`），
   任何拉丁/数字/符号差异两侧词频恒为 0，必然返回 `?`。

归一后真实差距 **9.2 倍**（都取 disagree 全量、按汉字数归一）：
lacan 40.3 处/万字，hegel 4.4 处/万字。这部分是真的——lacan 低置信行占比
4.12% vs hegel 1.85%，叠加通道差异就凑出 9 倍。

### 2. 新增 `tools/split_disagree.py`

    python tools/split_disagree.py --work runs/lacan           # 预演，只打印分布
    python tools/split_disagree.py --work runs/lacan --apply   # 写三份
    python tools/split_disagree.py --work runs/lacan --apply --prune  # 顺带摘噪音

输出到 `report/` 下三份（都是机器报告，可重生成）：

    report/disagree.han.json      <- 只有这份进人工队列
    report/disagree.symbol.json   <- 需另一种检查器
    report/disagree.align.json    <- 断行错位，重新对齐或丢弃

`--prune` 只摘 `status=pending` 且 `verdict='?'` 的条目——人判过的
（applied/missing 或 verdict != ?）一个都不动，摘之前备份到
`work/.backup/decisions/<ts>/`（挪出被备份的目录，见 LAYOUT.md 第 3 节）。

### 3. 判据的两个坑（都写进了测试）

- `mt.segs()` 把 insert/delete 表示成 `("", "XYZ")`，只判长度不判空串的话，
  56% 的 `align` 会被误判成可替换（实测 align 1112 → 189）。
- **必须先查超长段再挑可用段**。一行里同时有超长差异段（整行错位）
  和短合格段时，旧判据会拿短段把整行判成 han/symbol。
  实测 `"5 主体与大他者的欲望/68"` vs `"8 没有性关系这回事 /138"` 就是这么混进来的。

### 验收（全部实跑）

- `python -X utf8 -m unittest tests.test_split_disagree`：**24 个用例全绿**。
- `runs/lacan` 实跑：2825 条 → han 610 / symbol 933 / align 1282，合计 2825，
  按 key 去重 0 重复；三份互斥且并集等于原表。
- `runs/hegel` 实跑：20 条 → han 13 / symbol 5 / align 2。
- 三份内部不变量逐条校验：han 桶无超长段(0 违规)、symbol 桶无汉字差异段(0)、
  align 桶判据全部成立(0)。

### 下一步（按价值排序）

1. **lacan 的 disagree 应该重跑**：给它造一份真正的 `ocr_alt`（第二版 OCR），
   或者接受只有 40 行差异、直接跳过 disagree。现在的 2826 条里 45% 是 align。
2. 若重跑成本太高，用 `--prune` 把 align/symbol 摘掉，让待办落到 610 条。
3. ~~给 `stage_disagree` 加守卫~~ **已完成**（2026-11-20 晚，`guard_disagree_source()`）。

---

## 2026-11-19 傍晚：差异无底色、快捷键可改、未跑阶段能跑

用户三条：**候选区待修改文字改无背景、划线加黑**、**设置按钮可改快捷键**、
**僧官制度史「核对」未跑却无法在界面上做任何操作**。三条都改完了，全部截图验证。

### 1. 差异字：底色彻底去掉，只留加粗 + 划线

走过三段，最后一段才是对的：

| 版本 | 做法 | 为什么不行 |
|---|---|---|
| v1 | 橙底 `#ffb347` + 棕字 | 3.33:1，低于 4.5:1 阈值，字糊在色块里 |
| v2 | 浅琥珀底 `#fdf0d0` + 深棕字 | 5.24:1 达标，但**底色在字周围铺一圈，字形边缘被吃掉**；一行多处差异时视线被色块牵走 |
| v3（现在） | **无底色 + 700 字重 + 2px 划线**，文字色 `inherit` | — |

实现细节两条：
- `text-underline-offset: 3px`（不是 2px）。汉字下缘本来画到基线以下，2px 时划线贴住笔画，
  实测「已」上看起来像一坨黑边，反而更难认。
- `--diff-*` 六个颜色令牌**全部删除**，`base.css` 里留一段注释说明为什么不设。
  留着不用的令牌，早晚会有人以为「这里有开关」又打开它。

### 2. 快捷键可在「设置」里逐项改

顶栏新增「设置」按钮 → 弹窗里 12 个动作各一颗键帽，点击键帽后直接按新键。

- 新模块 `webui/static/js/keys.js`（绑定与持久化）+ `settings.js`（弹窗）。
  校对页只问 `matchKey(ev)`，不再写死 `if (k === "a")`。
- **按钮上的键帽显示当前生效的绑定**。改完键按钮上还是旧 `A`/`B`，等于界面对人说谎。
- 一个动作一颗键、一颗键只给一个动作。原先 `↑↓` 与 `j/k` 的双绑被收掉了：
  双绑让「设置里当前生效的是哪颗」说不清。缩放保留 4 颗独立键（一次按到 300%）。
- `Esc`/`Tab`/`Enter` 不开放绑定；带 `Ctrl`/`Alt`/`Cmd` 的组合键一律不匹配。
- `localStorage` 键 `bookflow.keys.v1`。存不下（隐私模式/配额）**只降级不报错**。
- 改键用捕获阶段 `addEventListener(..., true)` + `stopPropagation`，
  否则校对页的 document 级 keydown 会先把它当判定指令吃掉。

验证方式（不是「看着像对」）：无头浏览器里点键帽、派发 `KeyboardEvent`，读回
`localStorage` 确认落盘；再自定义 `{useA:"q",useB:"w",useC:"e",skip:"r"}`，
重新加载校对页 dump DOM，四个 `<kbd>` 读出 **Q / W / E / R**——绑定真的传到了按钮上。

### 3. 未跑阶段：能跑的给「运行」，跑不了的说清为什么

《中国僧官制度史》的「核对」原来是一行**死行**：没按钮、没理由。两个原因：

1. `progress.js` 只在 `status !== "missing"` 时画按钮 → 所有未跑阶段都点不了；
2. 更关键：**这本书的「核对」本来就跑不了**。文字层每页平均 10.0 个汉字，
   `_textlayer.meta` 判 `usable=false`，`ocr_text/` 里一页 JSON 都没有；
   而 `stage_verify` 要文字层与 OCR 两侧逐行对账，缺 A 侧必然 `sys.exit`。

**先补按钮会更糟**：点下去弹「verify 需要先跑 textlayer 阶段」，用户只会去重跑
textlayer——而那一步跑了还是 10 汉字/页。所以理由先算出来、先显示在行内。

- 新增 `runs.stage_runnable(run_root, stage) -> (bool, reason)`：
  纯文件系统检查（不读大 JSON、不跑子进程，因为 `/api/state` 对每本书都调它），
  **任何异常都降级成「不可运行 + 理由」**，绝不抛。
- `summary()` 的每个 `stages[]` 元素加 `can_run` / `why_not`（只加字段，不改既有字段）。
- **判据只有一条：现在点下去会不会当场失败**，不能按「跑过没有」分。
  实测四本书的 `render` 都是 `ok` 但源 PDF 已不在本机，重跑必然失败；
  `hegel` 的 `verify` 是 `ok`，可 `ocr_text` 里一页 JSON 都没有。
  给一个点了就报错的按钮，比不给按钮更浪费时间。
- 理由分两级强调：未跑 + 跑不了 = `--warn`（要人处理）；已跑 + 重跑不了 =
  `--fg-faint`（产物齐全，只是源文件不在了，不需要人去修）。

僧官「核对」行现在显示的实际文案：

> 跑不了：核对需要文字层与 OCR 两侧逐行对账，文字层不可用就没有 A 侧
> （ocr_text 里一页 JSON 都没有）：每页平均只有 10.0 个汉字（阈值 50）：
> 文字层要么是纯扫描件（实测 0），要么只剩页眉/页码（实测 10 汉字/页）

### 4. 测试精简：450 → 303 个用例，验证能力不减反增

450 个用例里 293 个只有 ≤2 条断言，大量「一个类一个方法」的散装类
（`test_epub3` 曾 12 个类、每类 1 个方法）。同一判据的正例/反例/边界被拆成
三四个方法，读的人得挨个点开才知道这一层保证什么。

按**判据**归并：同一判据的多组输入合进一个方法，用 `subTest` 分跑。
合并的是方法个数，不是断言。

**硬证据**（在运行期给 `TestCase.assert*` 打补丁统计实际执行次数，含 subTest 循环）：

| 项 | 改前 | 改后 |
|---|---|---|
| 用例 | 450 | **303**（−33%） |
| 实际执行断言 | 2473 | **2483**（+10） |

只数语句行数不算数——一个 `assertEqual` 放进 for 循环里执行 6 次，语句 1 行
但检查了 6 组输入。

合并过程中被逼出三个真问题（都不是数字好看的问题）：
`TestCoverTitleEscaping` 复用同一个 epub 时 `cover.inject` 对已存在 cover.xhtml
的包是**跳过而非覆盖**，断言读到的是上一个书名；`TestLayoutGuard` 一个用例里
seed 两轮时上一轮文件残留，**反例的前提根本没成立**（只有断言是绿的）；
`epub3.validate()` 被写到 `TemporaryDirectory` 的 with 块外，临时文件已删。

**刻意没做**：没删任何断言（少数字段反而是补齐的）；没动
`test_textlayer_cli` / `test_manifest_stage` / `test_migrate_layout`——
它们本来就是「一个方法一个场景」，没有同形可合并的。

### 顺手修的两个

- **空态被挤进 200px 分组栏**：`.pr-body` 是三栏 grid，`clear(body)` 后直接 append
  空态 div 会让它成为第一个格，标题竖排成一行三个字（僧官校对页实测）。
  加 `.pr-emptywrap { grid-column: 1 / -1 }`。
- **0/0 不能说「全书已校对完」**：僧官没有校对清单时顶栏原来显示
  「已校对 0 / 0 条 · 全书已校对完」——看着像干完了，其实还没开始。改为「还没有校对清单」。

### 验收（全部实跑）

```powershell
python -X utf8 -m unittest discover -s tests -q     # Ran 303 tests ... OK (skipped=2)
Get-FileHash runs\hegel\report\book.md,runs\lacan\report\book.md,runs\guixun\report\book.md,runs\sengguan\report\book.md -Algorithm SHA256
# 320A586E / 457413BA / E5053BDD / 0BA1E017（四条逐字节未变）
# runs/lacan/review/decisions.json = 87547EA9, 1157481 字节（未变）
```

五个视图重新截图（`docs/ui/*.png` 已全部更新为这一版）。
`keys.js` 的绑定逻辑在 Node 里单跑过一遍（12 个动作、冲突、保留键、大小写归一、
坏 JSON 容错、恢复默认），并在无头浏览器里验证了改键真的落盘、真的传到按钮上。

### 本轮的限制（诚实记录）

- **还是没做真人键盘连打**。快捷键可改绑了，但「一屏看几条、5 行上下文够不够、
  300% 够不够判字」这些只有真人连续裁几十分钟才知道。
- `runs.stage_runnable()` 对 `render`/`textlayer` 判「需要源 PDF」。四本书的源 PDF
  都不在本机（`input/<id>/source.pdf` 不存在，Desktop 上那本僧官 PDF 没被登记进去），
  所以这两行现在都显示「现在无法重跑」。**这是事实，不是缺陷**——把 PDF 放回
  `input/<id>/source.pdf` 并按「新建任务」登记，按钮就会自己变可点。
- `Shift+A/B/C/S` 撤销上一条：规范里曾写过，**从未实现**，本轮把规范改成「不做」
  而不是硬塞一个看着有、按了没反应的功能。

## 2026-11-19 上午：迁移到分层布局 + 浅色 WebUI 重做

用户这一轮要三件事：**把旧文件迁进分层体系并删掉旧的**、**用 OpenDesign 重新设计 WebUI
（现代简洁、浅色）**、**术语标准化 + 校对页重点重做**。三件都做完了，全部有无头浏览器截图验证。

### 1. 迁移：四本书全部进 `runs/<id>/`，旧目录已删除

| 书 | 新位置 | 原位置 |
|---|---|---|
| 黑格尔辩证法讲演录 | `runs/hegel` | 仓库根（仓库根本身就是工作目录） |
| 拉康式主体 | `runs/lacan` | `run-lacan/` |
| 规训与惩罚 | `runs/guixun` | `run-guixun/` |
| 中国僧官制度史 | `runs/sengguan` | `run-sengguan/` |

仓库第一层现在**没有任何数据目录**，只剩代码 / `docs/` / `tests/` / `tools/` / `webui/` /
`dist/` / `input/` / `runs/`。

**无损性用「迁移前后直接比对字节」证明**（不是用重跑证明）：
四本 `book.md` 哈希 `320A586E` / `457413BA` / `E5053BDD` / `0BA1E017` 与迁移前逐一相同；
`runs/lacan/review/decisions.json` = `87547EA9`、1157481 字节逐字节完好；各 `ocr*` 目录页数守恒。
迁移工具内置哈希守卫（搬前记 sha256、搬后复核，不一致就退出并提示回滚），本次 4 本 7 项全过。

**重跑 `md` 只有黑格尔能复现旧哈希，这是预期的**：基线由更早版本代码生成，
之后 `layout`/`fix`/`outline` 都有实质改动；尤其 lacan 的源 PDF 已不在本机，
书签通道读不到数据只能退回目录页解析，目录树条目数必然不同。**不是迁移造成的，也不该被"修"。**

### 2. WebUI 重做：浅色 + 术语标准化 + 校对页重排

新规范 [UI-DESIGN.md](UI-DESIGN.md) 是界面层的唯一依据（配色令牌、排版、五视图布局、校对页硬指标）。

**术语全站换掉**（只改显示层与前端路由，**后端 JSON 字段名与 HTTP 路径一个没动**，契约仍冻结在 `webui/API.md`）：

```
运行列表 → 任务列表    #/runs → #/tasks
流水线看板 → 处理进度  #/run/:id → #/task/:id
裁决台/裁决 → 校对     #/run/:id/triage → #/task/:id/proofread
成书检视 → 成品        #/run/:id/inspect → #/task/:id/output
预设 → 方案    审批 → 确认    待裁决 → 待校对    裁决表 → 校对清单
```

旧哈希路由（`#/runs` 等）在 `main.js` 里自动 301 到新路由，外部书签不会失效。

**结构从「一个 663 行 app.css」拆成** `css/base.css`（令牌 + 共用组件）+ 每个视图一个
`css/view-*.css`；`js/` 下每个视图一个模块，全部复用 `ui.js` / `api.js`。

### 3. 校对页重做（重点）

三栏：左分组 / 中证据 / 右判定。

**三条硬指标**（改样式时别破坏，都是踩过才定下来的）：

1. **证据图不小于 420px 高、默认约视口 58%**。图太小就判不出形近字，这是判字的前提。
2. **裁图带上下文**：`crop_png` 默认上下各带 5 行并用蓝框标出目标行。
   只裁一行会得到 40px 窄条，而判「已/己」恰恰需要看**同段其他字的字形**做参照。
3. **差异字用 700 字重 + 划线**。（此条已被最新一轮改掉：底色也去掉了，见文首 §1。）

判定按钮整行宽、44px、带键帽（键位可在「设置」里改，见文首 §2）；
`↑↓` 上下条、`Z` 切整页、`1-4` 缩放、`/` 聚焦过滤；
同型错误可整组采纳（二次确认）。提交强制走**预览 → 确认 → 执行**。

**本轮修掉的校对页缺陷**（都是截图后才发现的）：
- 只渲染 `diff[]` 导致一行只显示被替换的那个字（后端 diff 只带差异片段，不带相同文字）→ 改成把 diff 当区间标注套在全文上
- `"?"` 是真值 → 2380 条待校对全被算成"已校对" → 改用 `status` 区分"明确跳过"与"没判过"
- 顶栏进度按当前加载子集算 → 显示「已校对 999/999」而实际 2380 条没做 → 改按后端 `total/pending` 算全书
- 分类过滤锁死在 `eyes`，1826 条 noise 根本进不来 → 顶栏加「字形差异/标点空白/全部」切换
- 未定位条目没有 `y0`，点判定会让整次提交被后端拒绝 → 单独展示、禁用判定按钮并说明要补坐标
- `q.get("context")` 返回 `None` 覆盖了函数默认值 → 带上下文的裁图静默退回单行

### 4. 迁移工具 `tools/migrate_layout.py` 增强

新增 `--all` 批量模式（仓库根 + 所有 `run-*/`，每本独立写 `.migration-<ts>.json`、独立回滚）；
`dest_root_of()` 是**唯一一处**「文件该搬到哪」的判断；源目录空掉才删。
新增 `tests/test_migrate_layout.py` 20 项（plan/apply/rollback/仓库根特例/id 规则/批量发现）。
过程中发现并修了一个真实竞态：`manifest._migrated.at` 与迁移日志 `at` 各自调 `strftime`，
跨整秒时对不上，回滚删不掉 manifest、`runs/<id>/` 留空壳。

`.gitignore` 收成三条主干规则（`/runs/` / `/dist/` + `*.epub` / `/input/*/source.pdf`），
旧裸名规则（`/pages/` `/ocr*/` `/out/` `/run*/`）全删。

### 验收（全部实跑）

```powershell
python -X utf8 -m unittest discover -s tests -q     # Ran 421 tests ... OK (skipped=3)
Get-FileHash runs\hegel\report\book.md,runs\lacan\report\book.md,runs\guixun\report\book.md,runs\sengguan\report\book.md -Algorithm SHA256
# 320A586E / 457413BA / E5053BDD / 0BA1E017（四条逐字节未变）
```

无头浏览器（`msedge --headless=new`）逐页截图五个视图，全部非空、无横向溢出、无旧术语残留。
回填链路在迁移后的新路径上复验：`runs/lacan` 干跑 `apply 212 / already 0 / missing 19 / skip 2594`、`src=ocr_layout`。

### 下一步（按价值排序）

1. **校对页的键盘节奏还没被真人跑过一轮**。一屏能看多少条、5 行上下文够不够、缩放档位是否合手，
   这些只有真人连续裁几十分钟才知道。这是目前最值得验的一件事。
2. **`layout.py` 仍是 2374 行的单体模块**（`docs/architecture.md` §8 的拆分计划未动）。
3. 注号识别率（僧官 288 条注只能降级成页尾注）是**真实质量问题**，优先级高于拆分。
4. 校对页目前只在 `runs/lacan`（2825 条）上验过，另外三本没有分歧清单，走的是空态。

### 已知限制（诚实记录）

- **迁移工具的 `--all` 已在本机四本真书上跑过并通过哈希守卫**，但 **`--rollback` 没有在真书上验证过**
  （只在测试里用临时目录验过）。
- **校对页的 44px 按钮 / 字色对比度是按 WCAG AA 定的，没有做过真人可用性测试**。
- OpenDesign 那次设计运行只产出方案文本与配色令牌，**没有产出可用文件**（智能体把 HTML 写在思考流里、
  不落盘）。本轮的实现依据是我写的 `docs/UI-DESIGN.md`，不是 OpenDesign 的产物。

## 2026-11-16 晚：把 PDF 书签当目录 + 三处成书质量修正

用户试完《拉康式主体》的成书后提了四条意见，逐条对应到了根因。

### 1. 「这本书有目录的情况下应该默认直接搬过来」

上一轮把目录命中从 0 提到 15/23，剩下 8 条卡在**目录页自身的 OCR 质量**上
（「附录1：无意识语言 1219录2：追踪原因」把两条粘成一条）。

真正的答案不是继续修 OCR，而是**根本不走 OCR**：这本 PDF 自带 `/Outlines`，
23 条书签一条不差、页码精确、层级就是嵌套深度。

新增 `outline.py`（pypdf，纯 Python 无编译依赖）。为什么不自写 PDF 解析器：
书签对象可能藏在对象流（ObjStm）里，自写解析器在 ObjStm 上必然读不到，
**而读不到时它不会报错，会安静地返回空目录**——这正是本项目最怕的静默出错。

### 不能无条件优先书签：书签可能只是导航跳板

第一版写成「有书签就用」，立刻被参照书打脸：

| 书 | 书签 | 目录页 | 该用哪个 |
|---|---|---|---|
| 拉康式主体 | 23 条（一条不差） | 23 条（8 条没落到正文） | 书签 |
| 规训与惩罚 | 17 条（多一条「前言」） | 16 条 | 书签 |
| 中国僧官制度史 | **3 条**（封面頁/序/正文） | **103 条** | **目录页** |

大多数学术书的书签只有「封面/正文/附录」这种跳板。判据改成
**「书签至少和目录页一样细」**，而不是「有书签就用书签」。

### 书签标题原样使用，不跟正文行做 unify_title

`unify_title` 的语义是「目录条目是 OCR 出来的、可能残缺，拿正文那行补齐」。
书签是出版方原文，拿 OCR 出来的正文覆盖它只会更差。实测：
「附录1：无意识语言」被改成「附录 11：无意识语言: 无意识语言」
（正文那行 OCR 多认了一个 1、还把节标题粘了上来）。

### 2. 「第2部　分」中间多了空格

`assemble` 那条把「第X部」和后面内容用全角空格隔开的规则，假设标题是 OCR 出来的、
编号与标题黏在一起（对应「第一章犯人的肉体」）。但书签里作者写的就是
**「第1部分结构：异化与他者」——「部分」是一个词**，硬插空格就成了「第1部　分」。

拆出 `_body_title()` 只给目录页条目用，书签条目绕过它。

**同一条规则还有第二个 bug，被新写的测试逼出来**：即使走目录页，「部分」也会被拆——
正则 `[讲章节篇卷部编]` 匹配到「部」就停，后面的「分」留给分隔符。
改成 `(?:部分?|[讲章节篇卷部编])` 把「分」一起吃进标记里。
副作用是**改善了**《规训与惩罚》的标题：`第二部　分惩罚` → `第二部分　惩罚`。

### 3. 「有些图直接被 OCR 成混乱的字符」

版面分析把示意图/公式标成 `display_formula` / `chart`，而这两个类别**既不在
`DROP_REGIONS` 也不在 `FIG_REGIONS`**——于是它们的 OCR 结果直接进正文：

| 实际内容 | 正文里长这样 |
|---|---|
| 图 2.4 的加号矩阵 | `tt+1 情况B` |
| 图 2.4 左侧示意图 | `二：L z 情 A` |
| p183 的「父亲×S」图 | `父亲 3x<t>x Sj` |

把两者并进 `FIG_REGIONS`，走已有的裁图路径。**不并进 `DROP_REGIONS`**：
那样图还在页面上，成书里却凭空空了一块，读者不知道原处原本有什么。
裁图不丢信息，留在正文里才丢。

这本书裁图数：**78 → 121**（+43 张示意图/公式），失败 0。

### 4. 「最后一章表10.1」的乱码

这张表的乱码不是 OCR 的锅，是**文字层的锅**：两层文字把单元格的框拆散了，
`group_table_text` 按 x0 聚类时列序全错，读出来是
`A B A和B　A和B / T T T　第1行 / F F　第2行 / ·F　F 第3行　T`——
**这是假信息**，读者会以为书上就是这么排的。

同一份表格的 OCR 结果（`ocr/p-227`）反而是**完全正确**的：
`A B A和B / T T T / T F F / F T F / F F F`。

修法不猜哪一侧对，而是判"这块能不能当文字读"：新增 `table_quality()`，
看**视觉行的列数是否一致**。真表格每行同样几列，列数乱跳说明被拆碎或认残了。

| 书 | 可读表格 | 不可读（改裁图） |
|---|---|---|
| 僧官制度史 | 3 | 4 |
| 拉康式主体 | 3 | **13** |

门槛 `ratio ≥ 0.7 且 modal ≥ 2`，实测真表格一致率 0.67~1.00、被打散的框图 0.25~0.43，
中间几乎没有样本。不可读的按包围盒裁图，与插图同一条思路。

### 还修掉的一个：章标题等于书眉文字时被整条删掉

`learn_running_heads` 学「跨页重复的版式文本」，而**章首页的标题本身常常就是
那一章的书眉**（「附录2 追踪原因」「索引」）。于是这一章唯一的标题被当成书眉删掉，
成书里该章凭空消失。实测拉康 p266、p288 两章中招。

判据与 header 免责同源：**位置证据优先于文本证据**——书眉在页眉带里，章标题不在，
再要求区域标签是标题区，三条同时成立才留。

### 结果

| 项 | 上一轮 | 本轮 |
|---|---|---|
| 目录来源 | 目录页 OCR | **PDF 书签** |
| 章节/目录项 | 9 章 16 项 | **13 章 23 项（23/23 全部命中）** |
| 章标题 | 带 OCR 残渣（`第2部　分拉康式主体147`） | **与书签逐字相同** |
| 插图/公式 | 78 张 | **121 张**（+43 示意图/公式） |
| 表格 | 16 块文字（13 块是乱码） | 3 块文字 + **13 张裁图** |
| 成书汉字 | 147,808 | **147,662** |
| EPUB 校验 | 0 | **0**（142 条目 / 23 navPoint） |
| 测试 | 247 | **270**（+23，新增 `test_outline_robust.py`） |

参照书行为：

| 书 | 结果 |
|---|---|
| 规训与惩罚 | 改用书签（16 → 17 条，多了「前言」）；标题 `第二部　分惩罚` → `第二部分　惩罚` |
| 中国僧官制度史 | 书签仅 3 条，**仍走目录页 103 条**；4 块乱码表格改为裁图 |
| 拉康式主体 | 见上表 |

改动的文件：新增 `outline.py`、`tests/test_outline_robust.py`；修改 `layout.py`
（书签集成 + 表格可读性 + 图形区类别 + 书眉豁免 + 多标题同位置）、`textlayer.py`
（选层判据）。

### 本轮仍存在的问题

- **弹窗脚注 1/13**：全书只识别出 13 条注，注号基本没被认出来。这本书的注是
  页尾「註释」正文里夹阿拉伯数字，与僧官的圈号注、规训的星号注形态都不同，
  两条通道都套不上。需要先看具体页面的注号形状再设计第三条通道。
- **`symbols` 印成 `symols`**：这是 **PDF 文字层本身就缺字**（`pdftotext` 和
  RapidOCR 读到的是同一个 `symols`），不是识别错误。原始 PDF 的字符编码如此。
- **`tt+1 情况B` 这一行**：p60 上竖排公式的残余，它的行框高 313pt
  （跨了 5 行正文），落到图形区之外，所以没被裁图吃掉。属"文字层几何错误"，
  不是 OCR 错误。
- 图 2.4 / 图 2.5 的图注重复（`图2.4` 出现两次）：两层文字都有这一行且相似度
  低于合并门槛，属已知的叠字图层残余。

## 2026-11-16 下午：换一本书才暴露的四个缺陷

拿一本此前没跑过的书（《拉康式主体：在语言与享乐之间》，上海文艺 2024，
PDFPatcher 1.0.3 生成，310 页 8.2 MB）试转换，暴露了四个**与内容无关**的缺陷。
前三个是硬故障：这本书**根本跑不完 / 跑出来是错的**。第四个让成书没有章节结构。

三本老参照书（黑格尔 / 僧官 / 规训）一条都没触发——它们的覆盖不到这些形状。

### 1. 叠字图层让正文整段念两遍（成书膨胀 80%）

这本书的文字层里**每页都有两套完整文字**：

| 套 | 字体 | 字高 | 形状 |
|---|---|---|---|
| 排版真实文字 | Droid Sans Fallback | 16.5 pt | 整行一个框 |
| 同一行的碎片 | SimSun | 11 pt | 逐字/几个字一个框 |

`pdftotext -bbox` 把两套都吐出来。实测 310 页里 **288 页**中招，
成书 261,359 汉字，而 OCR 独立认出的真实值是 **146,866**——**膨胀 1.78 倍**，
读者看到的正文每句话都念两遍，中间还夹着两套的逐字差异（「一一般方法论」）。

`dedupe_words` 为什么判不出来：它比的是**相邻**两个 word（同文本 + 水平重叠
≥50%）。这里两套的小框是同基线并列的（「回」「到」「精」都在 y1=105.8），
相邻小框文本各不相同；整行大框夹在这串之后，与紧邻的小框又不等长。
**逐对比较在任何一对上都不成立**。

修法两级，缺一不可（两级各自的效果都实测过）：

| 只做 | 结果 |
|---|---|
| 只按字高拆行 | CJK 265,249（**完全没变**——两套都还在） |
| 只合并重合行 | CJK 167,053（+13.7%） |
| **拆行 + 合并** | **CJK 151,445（+3.1%）** |

- `split_mixed_height_row()`：一行里有两簇字高、间隙 > 小簇字高的 25%、
  且**两簇 x 跨度都 ≥ 行宽的一半**时拆成两条候选。最后那条跨度条件是关键：
  行尾上标注号只占几个字宽，没有它几乎每条带注号的正文行都会被拆开。
- `collapse_duplicate_rows()`：四条判据同时满足才合并——基线差 ≤10pt、
  x 跨度重叠率 ≥0.98、文本相似度 ≥0.50、两条都 ≥6 字。

**0.98 这个门槛是量出来的，不是拍的**：放宽到 0.90 只多合 36 对，
而且逐对看过**全是假的**（「1/0组合。」vs「1/0组合。」——把正确文本和漏字文本混在一起）。

**短行不合并**也是量出来的：残留的 428 对里几乎全是页码（VI vs VII、XIII vs XII），
所以加「两条都 ≥6 字」。

零回归验证：三本参照书 28,471 行正文，拆 0 行、合 0 行，`book.md` 逐字节一致。

### 2. 打印中文时按 GBK 编码，整个脚本崩掉

Windows 子进程 stdout 默认 GBK（cp936）。这本书正文里有 Übertragung 的 **Ü**、
Écrits 的 **É**、ça 的 **ç**、∅ ∀ ∃、下标 S₁ S₂——**全书 155 行**含这类字符，
一个都不在 GBK 里。

`repair.py` 把补识别对照行打给人看，崩在 `print()`：

~~~
UnicodeEncodeError: 'gbk' codec can't encode character '\xe4' in position 72
~~~

**崩溃点的恶劣之处**：它在业务逻辑已经跑完之后才炸。repair 已写完 129/310 页，
崩在打印上 → 退出码 1 → `bookflow.py all` 判定整个 repair 阶段失败 →
**其余 181 页一个都没写**。用户看到的是「识别失败」，实际上识别全都成功了。

新增 `stdio.py`，全项目一份 `utf8_stdio()`：
`reconfigure(encoding="utf-8", errors="replace")`。`errors="replace"` 是第二道保险——
即使调用方拿不走 UTF-8（`chcp 936` 老终端），也只是某个字显示成 `?`，**进程不死**。

14 个会打印用户文本的脚本全部在入口调用它，并且有一条测试**扫源码**验证
（少一个就红）——因为这不是约定，是实测漏过一次的东西。

为什么不在 `bookflow.py` 里设 `PYTHONIOENCODING`：那是**调用方的责任**，
而调用方自己都没设。谁要打印，谁负责把话说明白。

### 3. `mark_value` 遇到数学下标抛 ValueError，整本书出不来

拉康正文有 S₁ S₂、∅、∀、∃。`layout.NOTE_HEAD` 的正则范围
`[\u2070-\u209c]` 远宽于「上标数字 0-9」：

| 码位 | 是什么 | 落在范围内吗 |
|---|---|---|
| U+2070-2079 | 上标 0-9 | 是 |
| U+00B9/B2/B3 | ¹²³ 的另一种写法 | **不在**（拉丁补充区） |
| U+2080-2089 | **下标** ₀-₉ | 是（但不是数字注号） |
| U+2071 | 上标 i | 是 |
| U+207A-207E | 上标运算符 ⁺⁻⁼⁽⁾ | 是 |

旧实现用 `表.index(s)` 取下标，s 不在表里就**抛 ValueError**。
跑 OCR 路径的 md 直接死：`ValueError: substring not found`。

改成 dict 查表，认不出返回 `None`。顺带修了另一半：表里写了 ¹²³ 但区间判断
`0x2070 <= o <= 0x209C` 把它们挡在外面，于是「…movement）。²」这种真上标注号
反而不被认出来。

### 4. 目录页码写成「标题 /页码」时整页解析崩成怪物

这本书的目录页整页是「总序 /III」「第3部分拉康式对象：爱、欲望、享乐 /113」
「参考书目/255」。旧的两条页码判据都接不住：

- 判据①「页码列在页面右半侧（x0 > 0.5W）」，但整行是**一个** OCR 行框、
  x0 就在版心左边界（19% 页宽）；
- 判据②「页码前有引导点 .…．·」，但这本书根本没有引导点。

后果：每条都被当成「没有页码的折行」，一层层拼到下一条上——13 条目录压成
12 条互不相同的怪物，层级全错、**命中 0 条**，成书没有任何章节结构。

修法：加第三条判据「行尾是 <斜杠><数字>」和第四条「行尾是 <斜杠><罗马数字>」
（前言/序常编 I、II、III）。**斜杠前不能紧贴数字**——这条负向断言是测试逼出来的：
不加它，目录页上一行「比例 3/4」会把 4 当成页码。

误伤评估：三本书 28,471 行正文，行尾匹配「斜杠+数字」的只有 18 行，
**而且全部 18 行都在目录页**。

效果对比（同一份目录页）：

| | 条目 | 命中 | 层级 |
|---|---|---|---|
| 改前 | 10 | **0** | 全错 |
| 改后 | 23 | 15 | {1: 8, 2: 7} |

剩下 8 条未命中，逐条看过，原因是**目录页自身的 OCR 质量**（「附录1：无意识
语言 1219录2：追踪原因」把两条粘成了一条、「4 拉康式主体495 1685」把页码串进
了标题），不是判据问题。这本书的目录页字号大、行距紧，OCR 和文字层都啃得不好。

### 结果

| 项 | 改前 | 改后 |
|---|---|---|
| 能不能跑完 | **不能**（repair 崩在第 129 页） | 能 |
| 成书汉字 | 261,359（+80.6%） | **147,808（+0.6%）** |
| 章节 | 1（无目录） | **9 章 16 目录项** |
| 插图 | 0（降级为 table 块） | **78 张全部裁出** |
| EPUB 校验错误 | — | **0** |
| 测试 | 227 | **247**（+20，新增 `test_pdf_robust.py`） |

参照书零回归（`book.md` 逐字节一致）：

| 书 | 汉字 | SHA256 |
|---|---|---|
| 中国僧官制度史 | 163,425 | `0BA1E017FE87D13F…` |
| 规训与惩罚 | 195,751 | `E5053BDD02EBA571…` |
| 黑格尔辩证法讲演录 | 233,061 | `320A586E60445938…` |

### 这本书仍然存在的问题（不是本轮缺陷，是已知限制的体现）

以下数字来自完整的 `bookflow.py all` 实跑（`run-lacan/`，310 页 2.6 分钟）。

- **目录命中 15/23**：目录页自身 OCR 质量差（见上）。这本书字号大、行距紧，
  是 OCR 的弱项。未命中的 8 条里，「附录1：无意识语言 1219录2：追踪原因」
  这种是目录页把两条粘成了一条。
- **弹窗脚注 1/13**：全书识别出 13 条注（0 个圈号注），这个数字本身就说明
  注号没被认出来——这本书的注是页尾「註释」正文里夹阿拉伯数字，版式与僧官的
  圈号注、规训的星号注都不同，两条通道都套不上。要先看清具体页面的注号形状。
- **图 78 张全部裁出**（`out/images/` 78 个文件，`epub` 里 79 张含封面），
  失败 0。但其中相当一部分是公式截图（拉康书里有大量图示与公式），
  这些裁出来比留在正文里更合适。
- **跨页可疑 53 处**：都是 A 类「段落被页尾切开」，属正常分页。

## 2026-11-16 上午：六个「不会立刻炸但会咬人」的缺陷

上一轮之后的一份静态审阅提了 6 条。逐条都核过、都改了，且**每条新用例都在改前代码上实测通红**。

### 1. `kill_tree` 在受限 Windows 上会挂死，taskkill 失败时子进程还会逃逸

原实现两个洞：

- **`subprocess.run` 没有 `timeout`**：taskkill 一旦卡在 WMI/RPC 上（安全软件拦截、
  远程会话、RPC 被裁剪的沙箱），调用方那条「Ctrl+C 收尸」路径就**永远回不来**。
  比子进程变孤儿更糟——用户既停不掉也退不出。
- **`check=False` 且只捕 `OSError`**：taskkill 返回非 0（权限不足 / 进程已消失 /
  taskkill 根本不存在）时静默什么都不做，直接子进程照样活着逃逸。

改成 `_kill_tree_nt()`，四道保险：`timeout=TASKKILL_TIMEOUT`（10s）→ 非 0 走 `_reap`
兜底 `proc.kill()` → 返回 0 也要 `proc.wait(timeout=3)` 确认真的死了 → `kill_tree` 收尾
再无条件 `_reap` 一次。POSIX 分支同样把 `terminate` 超时后接上 `_reap`。

**顺序不能反**：必须先 taskkill /T 杀树、再兜底杀直接子进程。反了的话直接子进程先死、
树结构断开，`/T` 就找不到孙进程了——而 `pdftoppm` 派生的正是孙进程。
### 2. 那条测试本身也依赖了网络栈

`test_kill_tree_stops_child` 原来用 `ping -n 60 127.0.0.1` 当「不会自己退出的靶子进程」。
在禁用网络栈/虚拟适配器的沙箱里 ping 会**瞬间以 1 退出**（`Unable to contact IP driver.`），
于是断言在调用 `kill_tree` **之前**就挂了，测试永远红。

靶子改成 `[sys.executable, "-c", "import time; time.sleep(60)"]`——不依赖任何外部
系统工具，也不碰网络。

顺手把这一组从 4 个用例扩到 8 个，补上原先完全没覆盖的路径：

| 用例 | 验什么 | 改前代码 |
|---|---|---|
| `test_taskkill_is_called_with_timeout` | `subprocess.run` 收到 `timeout` | **FAIL**（kwargs 里没有 timeout） |
| `test_taskkill_failure_still_kills_direct_child` | taskkill 返 1 时子进程必须死 | **ERROR**（逃逸） |
| `test_taskkill_hang_does_not_hang_kill_tree` | taskkill 超时不能把调用方挂死 | **ERROR**（`TimeoutExpired` 直接冒出） |
| `test_kill_tree_also_kills_grandchild` | **孙进程**也要死 | 见下 |

孙进程那条是这组里唯一不 mock 的：拉一个「python 再拉 python」的两层进程，
`kill_tree` 之后用 `OpenProcess`+`GetExitCodeProcess` 查孙进程是否还活着。
**先证明它有鉴别力**：单独 `p.kill()` 父进程（等价于旧代码没走兜底的情形），实测孙进程
仍然存活（`活着 = True`），说明这条用例确实能抓住「只杀直接子进程」。

判断存活不能用 `os.kill(pid, 0)`：Windows 上它对任意合法 pid 几乎都不报错，拿它探活是假阳性。

### 3. 封面 `alt` 属性没转义（`cover.py`）

`COVER_XHTML.format(title=title)` 把书名直接塞进 `alt="..."`。书名里有双引号时属性被提前
闭合，`cover.xhtml` 是坏 XML；有 `&` `<` `>` 同理。

**转义口径不另起一套**：复用 `epub3.esc_attr()`——它本来就是本项目属性位的唯一入口
（`epub3.esc()` 刻意 `quote=False`，专供正文文本节点）。`cover.py` 自己再写一套只会分叉。

为了能单测 `inject()`（纯 zip/xml），把 `from PIL import Image` 挪进了 `make_cover()` 函数内。
顺手验了回归：真实扫描页 p-001 仍能裁出 283 KB 封面，三本 EPUB 重建后 `validate()` 仍为 0。
### 4. `repair.median_char_width` 对空列表抛未捕获异常

空样本不是不可能事件：目录页、整页插图、纯扫描件的行宽全都不满足「≥10 字 且 宽 > 0.55W」
条件时，一个样本都收不到。旧版直接 `statistics.median([])` → `StatisticsError`，
`main()` 里那句「找不到足够的长行，无法判断可疑行」的友好提示**根本轮不到执行**。
改成返回 `None`，提示语补上成因（源目录没有正文页 / `--src` 指错）。

### 5. `disagree.py` 三处裸写

`json.dump(cands, open(...))` 两处 + `open(...).write(...)` 一处：句柄不给 `with` 收
（Windows 上紧跟的改名/删除会 `PermissionError`），且没有原子写（中途崩就是半个 JSON，
下游 `decisions` 读到截断文件）。三处全改走 `jsonio.write` / `jsonio.write_text`，
回填那处改走 `pagedoc.write`（页级 JSON 该走契约层）。

**顺带扫出同一模式的两处**：`audit.py`（`audit.txt` + `audit.json`）和 `cmp_ocr.py`
（`cmp_medium.json`）。同一个病根，一起改掉，并在用例里用一条通用断言锁住这两个脚本。

**产物逐字节回归**（不能靠「看起来没问题」）：

| 脚本 | 输入 | 产物 | 前后 |
|---|---|---|---|
| `disagree.py` | 僧官 40 页，B 版每页改 3 行 | 42 个文件（json/txt/40 页回填） | **42/42 逐字节一致** |
| `audit.py` | 规训 `book.md` | `audit.txt` + `audit.json` | **两个都逐字节一致** |

### 6. `apply_decisions.py` 同一常量赋值两遍

`LEGACY_TABLE = "out/legacy_decisions.json"` 连写两行。改成一行，并用断言 `^LEGACY_TABLE\s*=`
只出现 1 次锁住——这类重复的害处是「早晚会有一次只改了其中一处」。

### 结果

- **227/227 测试通过**（改前 212，新增 15 个）。其中 **4 个在改前代码上实测 FAIL、
  2 个 ERROR**，不是「怎么改都绿」的假测试。`test_textlayer_cli` 34 → 38（+4 个 kill_tree 用例），
  新增 `tests/test_smallfixes.py` 11 个。
- **三本 EPUB 全部重建**，`epub3.validate()` 均为 0；`book.md` 三本哈希与上一轮完全一致
  （`0BA1E017…` / `E5053BDD…` / `320A586E…`），说明这一轮没碰任何版面/成书逻辑。
- `disagree.py` / `audit.py` 产物逐字节不变（见上表），是「纯写法改动、零行为变化」的硬证据。
### 遗留：`layout.py` 要拆，但不在本轮

`layout.py` 现在 **2013 行 / 41 个函数**，是全项目唯一的单体大模块。拆法和验收标准写在
`docs/architecture.md` 的「模块拆分计划」——按阶段切、`layout.py` 保留为门面（对外 API 不变），
分三步走，每步都能用三本书的 `book.md` 哈希验证零回归。**排在「注号识别率」之后**：
它属于结构调整，不影响任何当前产出，而按哈希对账的方式可以让它随时安全的做。

## 2026-11-16 更早：修掉「页顶短行吃正文」，顺带修好 notes.linked 口径

上一轮留了一个待办：`assemble()` 里 `w < 0.55·W and elen ≤ 16 and (y1 < 0.18H or y0 > 0.90H)`
这条「书眉残留」判据会丢真正文。本轮把它查清并修掉。

### 先证伪了「给判据加文本匹配」这条路

被这条规则丢掉的 61 行（僧官）逐行与「学到的书眉 + 全部 103 条目录标题 + 书名」做
字符二元组 Dice 相似度：**最高 0.60，阈值 0.75 一行都过不了**。在这 61 行上做匹配，
能救回 0 行——它们全是正文。真书眉在上游 `clean_page` 就已经被删干净了：

| 机制 | 僧官 | 规训 | 黑格尔 |
|---|---|---|---|
| `region=header` 标签 | 150 | 655 | 0 |
| `learn_running_heads` 跨页重复 ≥5 页 | 0 | 0 | 143 |
| `head_band` 自适应带状区 | 3 | 4 | 97 |
| 三重都没拦下（逐行看过，全是正文） | 87 | 8 | 805 |

### 改了两处

1. **`assemble()`**：删掉「窄+短+在边缘」的位置判据，只留**非文字碎片**守卫——
   `(y1 < 0.18H or y0 > 0.90H) and (not norm(t) or PAGE_NO.match(t) or elen(t) <= 1)`。
   它现在的实测价值是拦住 `11` / `°` / `4` 这类会被粘进上一段末尾的孤立碎片
   （`……都归他管11`）。
2. **`learn_running_heads()`**：顶部扫描窗口 **0.11H → 0.18H**，并加「窄行守门」
   （顶部且 `w > 0.55W` 的行不参与学习）。规训的章节书眉落在 y1=10.1%~13.4% 页高，
   旧窗口 11 条只学到 2 条，剩下 9 条在 `head_band` 的 0.09 硬上限之下也无处可拦，
   `第二章 断头台的场面第一章` 这种残片就是这么拼进正文的。放宽后学到 **11 条**。

### 结果

| 书 | 字符（前 → 后） | 汉字 | 弹窗脚注 | `book.md` 文件 SHA256 |
|---|---|---|---|---|
| 僧官 | 200,188 → **200,820** | 162,972 → **163,425** | 164 → **165** | `221EB453…` → **`0BA1E017…`** |
| 规训 | 250,812 → 250,812 | 195,751 → 195,751 | 75 → 75 | **`E5053BDD…`（逐字节不变）** |
| 黑格尔 | 263,295 → **263,494** | 232,904 → **233,061** | 0 → 0 | `49DA57DA…` → **`320A586E…`** |

- **僧官 +629 字符**：多出来的全是那 61 行回归正文（554 字符 + 分隔符 + 1 个脚注标记）。
  字符 Counter 对账：新增字符**没有一个是无法用「被丢行」解释的**。
- **`notes.linked` 首次与实际弹窗数一致**（165 = 165）。上一轮报的「165 vs 164」根因就是
  p278 的锚点行 `光绪帝，数年后"转僧录司正印"①。` 被这条规则整行丢弃，该注降级成页尾注。
  现在 noteref 165 / 页尾注 288 / 合计 453，EPUB 里 `footnote` aside 165 + `endnote` 288 = 453。
- **规训逐字节不变**：它的 1 行被丢的是孤立页码 `4`，新守卫照样拦它。这是「改动无副作用」的锚点。
- 黑格尔 +199 字符（20 行里 18 行回归正文，2 行 `一` 是碎片）。

### 验证

- **212/212 测试通过**（`python -m unittest discover -s tests`），比上轮多 7 个：
  `TestEdgeShortLines` 4 个 + `TestHeadLearnWindow` 3 个。
  这批用例**在旧代码上确实会失败**（实测 4 FAIL），不是「怎么改都绿」的假测试。
- **三本 EPUB 全部重建**，`epub3.validate()` 均为 0：
  | 书 | 大小 | 弹窗脚注 | 目录项 | check_epub |
  |---|---|---|---|---|
  | 僧官 | 842.5 KB | 165 | 103 | 条目 24 / spine 13 / XML 0 |
  | 规训 | 473.2 KB | 75 | 16 | 条目 12 / spine 5 / XML 0 |
  | 黑格尔 | 753.8 KB | 0 | 44 | 条目 16 / spine 9 / XML 0 |
- 三本书的 `report.json` 里 `regions` 不变（僧官仍是 4 图 / 7 table 块，其余两本 0/0），
  说明这轮改动没有碰图/表链路。

### 哈希口径（重要）

`book.md` 在 Windows 上以 `\r\n` 落盘，「文件字节 SHA256」与「内存字符串 SHA256」
**不是同一个值**。`MEMORY.md` 和本文档记的一律是**文件字节**哈希，
复算用 `Get-FileHash book.md -Algorithm SHA256`。上轮记的 `221EB453…` 也是文件字节口径。

### 遗留

- **规训仍有 1 条漏网书眉**：`彻底而严厉的制度` 出现在 p265 的 `paragraph_title`（y0=0.213），
  它是章节首页的标题而不是书眉，属正常。真正的问题是章节首页那行「第X章 + 章名」
  被匹配成标题后，紧跟着的书眉残片 `第二章　断头台的场面第一章` 仍会拼进正文——
  这是**标题折行残片消费**的问题（`assemble()` 里 `is_residue` 那条），与本轮无关。
- `run-sengguan/pages/` 仍要保留（373 MB，不进仓库），删了插图就裁不出来。
- EPUB 的 zip 字节不可复现（每构建一次生成新 `urn:uuid`），内容可复现。

## 2026-11-15：重跑僧官制度史，恢复 pages/ 后真出图

上一轮遗留的问题是「`run-sengguan/pages/` 已 prune，4 个 image region 裁不出图」。
本轮用源 PDF 重跑整本（`render` 起全流程），把这个问题实测解决并留下可复现基线。

**源 PDF**：`C:\Users\Lenovo\Desktop\Books\中国僧官制度史.谢重光.白文固.青海人民出版社.pdf`
（350 页，pdfFactory 2005，7.0 MB）。`pdfinfo` 确认 Pages: 350，与旧 `pages/` 页数一致。

### 结果：4 张图真裁出来了

| 项 | 旧（pages/ 已 prune） | 新（重跑，有 pages/） |
|---|---|---|
| 裁出的插图 | **0**（4 个区全失败） | **4**（`fig-p053/143/148/157-1.png`，失败 0） |
| `table` 块 | 11 | **7**（其中 4 块正是图降级来的） |
| ≤6 字碎片 | 26（1.5%） | **26（1.5%）**（不变） |
| `book.md` | 200,437 字符 / 163,123 汉字 | 200,188 字符 / **162,972 汉字** |
| SHA256 | `CFF53CFD…` | `221EB45351D8AAD13EF3C5133E0BDB53B165CFAC1D635168400877B3F7C9FDEC` |
| EPUB | 570,471 B | **862,019 B**（多 4 张图），validate **0** |

**内容零丢失**（这次是逐字验证的）：新旧 diff 只有 4 个 hunk，删掉 48 行（非空白 247 字符）、
加入 4 行 `![](images/…)`。把 4 个图区（p053 整页图版 + p143/148/157 的 image region）
内的 OCR 行拼起来做 Counter 比对：`被删 − 图区 = 空`，即**删掉的每一个字都落在图区里**。
（反向差集非空是正常的：图区里还有页眉「面」和底部水印「PDF 文件使用 pdfFactory…」，
它们是噪声，本来就该丢。）

**脚注不变**：EPUB 里 `footnote` aside **164** + `endnote` aside **289** = 453，
noteref 164，与旧版逐 id 一致。

### 耗时（350 页，300dpi，DML）

| 阶段 | 实测 |
|---|---|
| render（pdftoppm 350 页） | 13 min 15 s（20:48:49 → 21:02:04），373 MB |
| textlayer（pdftotext） | 0.43 s（判定不可用：10.0 汉字/页 < 阈值 50 → 自动退化跑 OCR） |
| ocr | 2 min 33 s |
| repair | 39 s |
| layout（350 页 PP-DocLayoutV3） | 2 min 13 s |
| md + audit + epub | 19 s |
| 全流程 | **约 19 min 35 s**（其中渲染占 2/3） |

### 两个可复现基线（改 `layout.py` 前必测）

| 场景 | `book.md` 文件 SHA256 前缀 | 字符 | 插图 | table 块 |
|---|---|---|---|---|
| 有 `pages/`（图能裁出来） | ~~`221EB453…C9FDEC`~~ → **`0BA1E017…`** | 200,820 | 4 | 7 |
| 无 `pages/`（图降级成 table 块） | ~~`CFF53CFD…`~~ → **`CA2B25F4…`** | 204,882 | 0 | 11 |

两档都在 2026-11-16 按新规则重测过。哈希是**文件字节**口径（Windows 下 `\r\n`），
复算用 `Get-FileHash book.md -Algorithm SHA256`——与「内存字符串 SHA256」不是一个值。

无 `pages/` 的版本**仍然要能逐字节复现**：它是「没跑 render 的老工作目录」这条路径的回归锚，
把 `run-sengguan/ocr_layout` 复制到别处、不给 `pages/` 跑 `make_md.py` 就能复现。

### 重跑暴露的两个既有问题 —— **均已在下一轮修掉**

1. ~~**`report.json` 的 `notes.linked` 比实际弹窗数多 1**~~（已修，见文首）
   根因是 p278 的锚点行 `光绪帝，数年后"转僧录司正印"①。` 被下面第 2 条的规则整行丢弃，
   该注降级成页尾注。规则修好后锚点自动恢复，`notes.linked` = 实际弹窗数 = **165**。
2. ~~**页顶/页底窄短行规则会丢真正文**~~（已修，见文首）
   `w < 0.55·W and elen ≤ 16 and (y1 < 0.18H or y0 > 0.90H)` 实测在僧官吃掉
   **61 行 / 453 汉字**（上一轮报的「51 行 / 429 汉字」是漏算了部分前置跳过之后的数）。
   注意：上一轮猜的修法「判据要加『与本书书眉文本相似』」**实测行不通**——那 61 行与
   书眉/标题/书名的最大相似度只有 0.60，加匹配救回 0 行。

### 本轮验证

- **205/205 测试通过**（`python -m unittest discover -s tests`）。
- `md` 阶段重跑一次，`book.md` 逐字节一致（`221EB453…` 复现）。
- EPUB 的 **zip 字节不可复现**（每次构建生成新 `urn:uuid`，`content.opf`/`toc.ncx` 里各一处），
  但**内容可复现**：两次构建逐文件对比，除 uuid 外完全相同。校验 `epub3.validate()` = 0。

### 遗留

- `run-sengguan/pages/` 已恢复（373 MB），**不进仓库**（`.gitignore` 里 `pages/`）。要保图就得留着它。
- 上面「重跑暴露的两个既有问题」**已在 2026-11-16 那一轮修掉**。
- `--text-pages` 只允许配合 `textlayer` 单阶段，与 `all` 组合会被入口拒绝。
- 中断 `all` 时子进程（如 `pdftoppm`）曾变孤儿继续跑 20 分钟，已加 `kill_tree`。

## 2026-11-14：文字层入口 + 数据契约 + 图片表格

回应「我们与 Marker / MinerU 比缺什么」。三件事全部落地，全量 **205 测试通过**。

### ① 文字层入口（收益最大）

**问题**：有完好文字层的 PDF，我们仍整页跑 OCR。实测一本 927 页的书——
`pdftotext` **7.9 秒 / 623,310 汉字**，OCR 约 **4.5 小时**；抽样 13 页逐字对比，
**文字层 vs OCR 相似度 98.85%**。即 98.85% 的字本来免费在那儿。

**做法**：`textlayer.py`（`pdftotext -bbox` → 我们的页级 JSON）+ `--text-layer` 三档。

| 值 | 行为 |
|---|---|
| `verify`（默认） | 抽文字层 + 跑 OCR，交叉验证，分歧进 `decisions.json`，正文用文字层 |
| `only` | 只抽文字层不跑 OCR；覆盖不足 95% 时**拒绝**并提示改跑 verify |
| `off` | 行为与本功能上线前**逐字节一致** |

选源优先级 `ocr_layout > ocr_merged > ocr_text > ocr_fix > ocr`：ocr_merged 是人工裁决过的，
必须压住原始文字层；ocr_text 又必须高于 ocr_fix/ocr（文字层没有识别错误）。

开发中实测出三个真问题（都已修，带分布依据写进注释）：分行要按 **yMax 基线**而不是 yMin、
行内空格**不能只靠 0.3em 阈值**（英文会黏成 `othercountries`）、**重复框去重**（双图层 PDF）。

### ② 数据契约 `pagedoc.py`

页级 JSON 与 `report.json` 统一盖 `schema`/`schema_version`/`producer`。两条硬约束：
**1651 个现网老 JSON 全部兼容**（坏 0 个）、**版本不认识必须拒绝**（验证过 apply_decisions
遇到 `schema_version=99` 会在 plan 阶段抛错，不会「用新坐标改旧行」）。

### ③ 图片与表格不再静默丢弃

僧官成书：`≤6 字碎片 97（5.3%）→ 26（1.5%）`、table 块 `0 → 11`、
**内容零丢失**（原始 table region 文字 − 成书 table 块文字 = 0 字符）、
目录 103/103、脚注 453 全部不变。规训、黑格尔 `book.md` **逐字节一致**。

> 这里的「table 块 11」是**在没有 `pages/` 的目录上跑出来的**，那 4 张插图裁不出来，
> 于是降级成了 4 个 table 块。恢复 `pages/` 重跑后的真实数字是 **4 张图 + 7 个 table 块**，
> 见文首本轮记录。

两个坑：**目录页和表格几何上分辨不出来**（规训目录页被判成表 → 章节结构静默消失，
改用现成 `toc_ids` 整页跳过）；**宽收句判据会把表切断**（`PEND` 含「）」，改用窄表）。

### 本轮数字

| 项 | 值 |
|---|---|
| 测试 | **205/205 通过**（原 84 → layout 48 +epub3 16 +decisions 34 +textlayer 56 +textlayer_cli 34 +pagedoc 17） |
| 黑格尔 | `book.md` 逐字节不变（C33CEB…） |
| 规训 | `book.md` 逐字节不变（E5053B…） |
| 僧官 | 碎片 97→26、table 块 0→11、内容零丢失 |
| 文字层性能 | 927 页 7.9 秒 / 623,310 汉字 / 672.4 汉字每页 |

### 遗留

- ~~`run-sengguan/pages/` 已 prune，僧官 4 个 image region 裁不出图~~ → **已在下一轮解决**
  （用源 PDF 重跑整本，4 张图真裁出来了，见文首 2026-11-15 记录）
- `--text-pages` 只允许配合 `textlayer` 单阶段，与 `all` 组合会被入口拒绝
- 中断 `all` 时子进程（如 `pdftoppm`）曾变孤儿继续跑 20 分钟，已加 `kill_tree`

## 2026-11-13：评估 DocLayout-YOLO（结论：不换，仅记录）

`rapid_layout` 1.2.1 已内置 4 个 DocLayout-YOLO，不需新依赖。实测结论**不换、不接入**：

- 它的「非正文」只有 `abandon` 一个类，`layout.py` 要分脚注/书眉/页码三条路走。
- 把结果原样喂给 `layout.extract_notes`：规训 60 页脚注 **11 → 0 条**，正文膨胀 **+3.0%**。
- 四个模型单页耗时都是 0.16~0.17 s，**不是速度问题，是标签体系问题**。
- 二值一致率 99.49%，但分歧两向都有，净收益 5 行且全在封面页。

没有改任何代码。评估过程与完整数据写进 `docs/README.md`「DocLayout-YOLO 实测」，
结论与「什么条件下才值得重评」写进 `docs/MEMORY.md` 第 37 条。

## 2026-11-12：代码审阅 3 项缺陷的复核（采纳 2、驳回 1）

docs/CODE_REVIEW_REPORT.md 对 P0/P1 改动集提出 3 处缺陷。逐条实测后：**采纳 2 项、
实证驳回 1 项**（那一条的建议改法会让成书变坏）。测试 84/84 通过。

| # | 审阅意见 | 处置 | 证据 |
|---|---|---|---|
| 1 | `fix.py` 排除表用字符类 `(?![...])` 而非词组分支 `(?!(?:...))`，属笔误，会过度排除 | **实证驳回，改为有意保留 + 补注释** | 换成分支后默认模式会把僧官成书「引人注日」改成「引入注日」（OCR 把「注目」认成「注日」，分支表里没有「注日」）。字符类按第二字「注」就挡住了。代价是「引人思乡/引人往返/引人思考」被顺带放过 = 漏改方向，不会改坏书 |
| 2 | `apply_decisions.plan()` 直接拼 `page + ".json"`，与 `decisions._page_path` 的补零容错不一致，会出现「能生成裁决、回填全部 missing」 | **采纳** | 复现：裁决页名 `p-1.png` + 磁盘 `p-001.png.json` → `missing`。`_page_path` 已提为公开 `page_path()`（留 `_page_path` 别名），`plan()` 改为复用并处理返回 None |
| 3 | `stage_layout` 的「排除 ocr_layout 自身」不该覆盖显式 `--ocr-src` | **采纳** | 加了 `not getattr(a, "ocr_src", "")` 前置判断；源与输出同为 ocr_layout 时提示需要 `--force`（run_layout 对已存在的页是跳过的） |

新增回归：`test_yinren_exclusion_is_char_class_not_phrase_alternation`（把"字符类是有意为之"
钉住，防止后人又"修正"回分支）、`test_page_path_tolerates_padding_mismatch`、
`test_missing_page_reports_not_crash`。三本书 `fix.apply` 输出仍逐字节一致。

## 更早一轮：按 IMPROVEMENT-PLAN 落地 P0 + P1（10 项）

以 [IMPROVEMENT-PLAN.md](IMPROVEMENT-PLAN.md) 为输入，完成 P0 全部 5 项与 P1 全部 5 项。
计划本身是对一份外部审阅意见**逐条核实**后重排的产物，其中 2 条建议被实测证伪
（跨页缩进优先、阈值外部化），详见该文 §5.1 / §5.3。

### P0（止血）

| # | 问题 | 修法 | 验证 |
|---|---|---|---|
| P0-1 | **fix.py 已把成书 3 处正确原文改错**：「引人人胜→引入人胜」「税收人说→税收入说」「不引人怀疑→不引入怀疑」，均已落盘在规训成书 | 规则分两级：AUTO_RULES（整词级，错写法本身不是词）+ CAND_RULES（单字级，带排除表）。默认两级都落笔但**先补掉排除表的已知漏洞**（新增「引人人胜」对子、「引人」排除表加「人/怀疑」、「收人」排除表加「说」）；--conservative-fix 可退回「单字级只出候选、正文不动」 | 规训重跑后三个错词均为 0；相对旧成书**只差 3 行，3 行全是修复** |
| P0-2 | ocr_layout 静默反压 ocr_merged；stage_layout 读自己上一次输出 | ocr_dir() 增加 mtime 新鲜度比较并告警；stage_layout 源排除 ocr_layout 自身；失败时列出每个候选目录的 [缺失]/[空]/[N json] | 造旧 mtime → 打印「ocr_layout 比 ocr_merged 旧」；layout 源自动改用 ocr_merged |
| P0-3 | check_env 漏检 rapid_layout，缺依赖时抛内部 traceback；md 阶段被误拦 | 改 BASE_PKGS + STAGE_PKGS 按阶段表；新增 check_dict()（jieba）与 check_pdftoppm() | anaconda 下 layout 得到人话提示（rc=1、无 Traceback）；md 不再被误拦（rc=0） |
| P0-4 | 无目录页时静默产出无章节结构的书，rc=0 | layout.build() 在 entries==[] 时打醒目告警并写入 report.json 的 toc_warning | 合成无目录书 → 告警 3 行 + toc_warning 字段存在 |
| P0-5 | --author/--publisher 在 md 阶段被丢弃 | make_md 传全三参数并把 book{title,author,publisher} 写进 report.json；stage_epub 缺参数时回落到它 | epub 不传 author/publisher 仍产出正确 dc:creator/dc:publisher |

### P1（结构）

| # | 事项 | 结果 |
|---|---|---|
| P1-1 | elen 统一 | repair.py / disagree.py 删本地副本，改 from layout import elen。实测统一后 repair 可疑行 49/33/15（唯一翻转在目录页、被 assemble 跳过），对成书零影响 |
| P1-2 | epub3 属性转义 + validate 扩展 + 独立测试 | 新增 esc_attr()，属性位（fnref href/id、img src、封面 alt）全部转义；validate() 补反向 fnref 配对、id 唯一、aside 注文非空、nav/ncx 锚点、img src 存在性。新建 tests/test_epub3.py 11 例 |
| P1-3 | apply_decisions 配置化 | 读 out/decisions.json，key=page@y0 稳定主键取代列表下标，verdict=C 支持整行覆盖（修掉 #3/#18 多差异段静默丢失），**默认 dry-run**，备份改时间戳目录只含本次改的页，三态判定（apply/already/missing）实现幂等 |
| P1-4 | disagree 接入 CLI | 新增 disagree 子命令 + --ocr-alt。**刻意不进 all**：需要第二版 OCR、带 --apply 会改 md 输入源、需 jieba。all 末尾检出 ocr_alt 时给提示 |
| P1-5 | decisions.py 适配层 | from_disagree/from_audit/from_queue/merge/load_any，把两套互不兼容的候选格式统一成 decisions.json；定位不到的 hit 保留为 ?+L3 不丢证据 |

### 本轮数字

| 项 | 值 |
|---|---|
| 测试 | **84/84 通过**（原 35 → layout 39 + epub3 11 + decisions 34） |
| 黑格尔 | 264,439 字符 / 233,812 汉字 / 44-44 目录 / EPUB 754.7 KB / validate 0 |
| 规训 | 250,812 字符 / 195,751 汉字 / 16-16 目录 / 95 注（75 弹窗 + 20 页尾）/ EPUB 473.2 KB / validate 0 |
| 僧官 | 200,230 字符 / 163,090 汉字 / 103-103 目录 / 453 注（当时报 165 弹窗 + 288 页尾）/ EPUB 557.1 KB / validate 0 |
| 三本书可复现 | 重跑 make_md.py 与现存 book.md **逐字节一致** |

### 清除的过时产物

out/book_before_fix.md、out/book_before_repair.md（旧 fix/repair 前快照，逻辑已换）、
out/review_ai.png（一次性人工裁决图，结论已进 decisions.json）、
out/review_queue.json（一次性队列，已由 out/decisions.json 取代）。
out/decisions.json 现为根目录那本书的正式裁决表（--export-legacy 从旧硬编码表迁移，20 条已逐条核对等价）。

### 下一步

1. **P2 未动**，优先级见 [IMPROVEMENT-PLAN.md](IMPROVEMENT-PLAN.md) §6：tools/bench.py（最高）→ 脚注 a′/c2 → logging 12 处 → 阈值常量集中。
2. out/report.json 现已是新版（含 page_map），旧书 audit 页码链路已恢复；建议顺手重跑一次 bookflow.py audit --work . 让 audit.json 也带上 PDF 页码。
3. --apply 会回写 decisions.json 的 status（幂等实现方式），CI 里复用同一份文件时要知道它有状态。

---

## 早前：《规训与惩罚》验证暴露的 6 个缺陷

用一本**排版结构完全不同**的 383 页扫描书（2012 三联修订译本，`Pdg2Pic` 制作，
无文本层，每个部分有扉页重列章名，脚注用星号 `*` 而非圈号）做端到端验证。
结果是：旧代码在这本书上**直接崩**，修完才能出书。这说明之前的"可复用"结论
只在两本同源扫描件上成立。

| # | 问题 | 位置 | 修法 / 验证 |
|---|---|---|---|
| 1 | `UnboundLocalError: W` —— 一页目录都没有时 `parse_toc` 直接崩溃 | `layout.py` | `W` 提到循环外并给 `assign_levels` 默认值 |
| 2 | 单页目录判不出来（旧规则要求"相邻页也是目录"） | `layout.py` | 加"行尾页码严格递增"作单页证据，避开版权页（版权页也有 7 个行尾数字，但顺序乱） |
| 3 | `第X部分` 与 `第X章` 共用层级名次，16 条目录全变一级 | `layout.py` | `第X部/编/卷/篇` 单独占一档（名次 5，高于章的 10） |
| 4 | 目录页上 1 位页码被"边栏单字"规则删掉 | `layout.py` | 边栏规则加 `not keep_nums` 前置条件 |
| 5 | **章节撞到分部扉页**，三章起始页算成同一页，正文整段被吞 | `layout.py` | 新增 `page_offset()` + 页码锚定：偏移 6 覆盖 295/297 页，命中 11/16 → 16/16 |
| 6 | 「参考书目」被版面模型标成 `header`，整章从成书消失 | `layout.py` | 位置证据优先：`header` 区域但 `y0 > 14%` 页高时保留 |
| 7 | 星号注完全无法弹窗（83 页 0 条） | `layout.py` | 新增 `extract_star_notes()`：注区按缩进切块 + 双重自校验 |
| 8 | 星号注与圈号注重复落盘（158 条 = 83+75） | `layout.py` | 星号通道接管的页，从圈号通道里剔除 |

**这一本的开箱质量**：383 页 / 195,751 汉字 / 16-16 目录全命中 / 95 条注
（75 弹窗 + 20 页尾）/ EPUB 473.3 KB / 校验 0 错误 / 30 测试全过。
旧书与僧官制度史的产出与改动前**逐字节/逐项一致**（回归已验证）。

## 早前：以 2026-11-12 审阅报告为输入的批量修复

## 这一轮做了什么

以 2026-11-12 那份审阅报告的结论为输入，完成第一批修复 + 实测驱动的改进，
并用一本**全新的 350 页扫描书**（《中国僧官制度史》，2005 年 pdfFactory 制作，
带书眉、脚注圈号、底部水印、末尾 19 页重复）做了端到端验证。

### 代码修复（全部有回归验证）

| # | 问题 | 位置 | 验证方式 |
|---|---|---|---|
| 1 | 页眉带阈值写死 10.5%，吃掉正文首行（旧书 5 行 145 字） | `layout.py` | 旧书汉字 233,688→233,812，差异恰好是恢复的 5 行 + 删除标题残片 |
| 2 | 标题残片只往前消费，漏「论的统一」 | `layout.py` | 成书里该残片消失 |
| 3 | 残片判据过宽，误吞正文「的。」 | `layout.py` | 新书汉字不再无故减少 |
| 4 | `fix.py` 两条规则互逆，报 2 处修正净改动 0 | `fix.py` | 29 条正负例测试全过 |
| 5 | `fix.py` 多条全局规则误伤 | `fix.py` | 同上 |
| 6 | 空输入静默成功、写出 0 字节成书 | `layout.py`/`make_md.py` | `TestCli.test_empty_src_exits` |
| 7 | `page=None` 时 `%d` 崩溃并留半成品 | `make_md.py` | 产物改原子写 |
| 8 | `ocr_dir()` 忽略 `ocr_merged`、缺目录崩溃 | `bookflow.py` | 新书验证选中 `ocr_layout` |
| 9 | `--force` 只对 render 生效 | `bookflow.py`/`run_ocr.py` | 透传 + 删除旧 JSON |
| 10 | `qa.py` DUP_PARA 永不触发 | `qa.py` | `TestQA.test_dup_para_detected` |
| 11 | qa 跨页断句 87.8% 无区分度 | `qa.py` | 267 → 17 条并输出明细 |
