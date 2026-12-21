# MEMORY — 工程铁律与长期认知库

> **本文件的定位**：提炼**不可违反的工程原则与反直觉真相**（去日期化、删去已由单测锁死的过时流水账）。
> 版本演进看 [HANDOFF.md](HANDOFF.md)，架构与模块看 [architecture.md](architecture.md)，环境看 [ENVIRONMENT.md](ENVIRONMENT.md)，开发契约看 [AGENT_CONTRACT.md](AGENT_CONTRACT.md)，使用者 AI 手册看 [../AGENT_GUIDE.md](../AGENT_GUIDE.md)，开发与测试规则看 [../AGENTS.md](../AGENTS.md)。

---

## 1. 输入身份、选源与单一事实源（防静默出错）

- **物理存在 ≠ 阶段完好**：进度与覆盖率以 `manifest.json` + `pages/` 页号集合为准（详细规则见 [../AGENTS.md](../AGENTS.md)）。
- **输入身份只认内容哈希**：路径、文件名、页数相同不代表同一本书。WebUI 同 ID 重传或 CLI 换书必须由 `guard_pdf_identity()` 比对 `input.sha256`（且须在删除旧文件或覆写 `manifest` 之前计算）；渲染前清旧页图，否则旧书多出的尾页会变成新书正文。
- **选源按用途隔离，不信表面元数据**：
  - 出正文：显式 `--ocr-src`（`stage_md` 持久化 `md_src_explicit`，重跑 `ocr`/`layout` 时清除）> `active_dirs`（MinerU 书 `ocr_merged > ocr_mineru > ocr_text`；传统书 `ocr_layout > ocr_merged > ocr_text > ocr_fix > ocr`）；加新鲜度告警，避免旧 `ocr_layout` 静默覆盖新回填的 `ocr_merged`。
  - `disagree --align page` 遇漏字（`delete`）、衍字（`insert`）与长替换时只统计进 `align_stats` 而不生成整行覆盖候选（整行覆盖会吞字/补字），这是已知取舍而非漏报。
  - 双引擎比对（`disagree`）：禁止文字层冒充第二 OCR，用与 `ocr_text` 的正文重合率（`>= 0.95`）守卫——`ocr_layout` 的 `upstream_producer` 可能仍写着 `rapidocr`。
  - 混血目录（如 `ocr_text` 含文字层 + OCR 补齐页）必须**逐页统计** `producer`，不可抽样前几页。
- **凡写盘必须排在布局判定之后**：`is_tiered()` 只认 `work/report/review` 三目录，不认 `manifest.json`；任何写 `commands.jsonl` 或落盘操作必须在 `ensure_tiered()` 之后，防止把新目录或 `flat` 目录判错。
- **CLI 是唯一事实源，WebUI 只做薄壳转发**：重跑阶段必须从 `manifest.params` 与 `manifest.input` 恢复参数（排除 `force`/`new_run` 一次性意图），禁止在 WebUI 复制执行流、状态判断或裁图坐标逻辑。
- **选源纯函数化与五入口一致性**：正文选源唯一事实源是 `bookflow_lib.sources.resolve_ocr_source()` / `resolve_for_run()`（返回结构化 `SourceResolution`，禁止 `print`/`sys.exit` 副作用）；CLI `ocr_dir()`、`status._chosen_source()`、`webui/views._apply_target()`、`imaging.resolve_crop_dirs()`、`review_sheet` 全部同源并经 `tests/test_source_consistency.py` 矩阵回归守卫。
- **正常选源与异常兜底严格分离**：`imaging.resolve_crop_dirs` 等消费方正常路径只查 `resolve_for_run` 返回的 `chosen` + `candidates`（`text_layer != "only"` 时允许补充非文字层引擎目录 `ocr_mineru`，按精确坐标 `<= 0.05` 优先匹配防跨源误撞），严禁无条件追加全量 `OCR_DIRS` 击穿 `--text-layer only/off` 隔离；仅在选源抛出非预期异常（`is_error_fallback=True`）时启用常量兜底并透出 `X-Crop-Warning` 告警。
- **去重书页码与路径统一走 `page_id`**：页号/严格文件页号（`file_page_no`）/补零页图与 JSON 查找全部收敛至 `page_id.py`（禁止各模块手写正则）；对外页码统一按文件名 `p-NNN.png` 提取真实文件页号，页名无法解析时置 `None` 并在 `review_warnings` 留痕（不猜 `idx+1`）；WebUI 写入 `toc_overrides`/`note_bindings` 必带 `page_basis: "file"`，无标识旧件若与 `idx+1` 指向冲突则落 `unapplied` 交给人看。

---

## 2. 版面还原与图表证据优先级

- **证据优先级：几何/位置 > 区域标签 > 纯文本启发式**：版面模型会把居中章标题标成 `header`（「参考书目」在 `y=20.4%`），必须用位置带（`y0 > max(band_top, 0.14)`）免责；书眉只靠自适应重复学习删除，禁止在丢弃阶段仅凭「边缘窄短行」删行。
- **双文字层PDF先按字高聚类选层**：字数对比在同字数碎词上准确率仅 50%；用字高聚类 + x 跨度重合度可稳定剔除碎词层。
- **目录与分章**：
  - PDF 书签与印刷目录页取更详细者，**书签标题原样使用**不经 `unify_title`；不自写 PDF 解析器（ObjStm 会静默返回空），用 `pypdf`。
  - 目录页判定需兼顾「行尾页码严格递增」与「斜杠+页码」形态；目录页与表格几何相似，须整页跳过表格聚类。
  - 章节匹配优先用 `page_offset()` 印刷页码锚定（防分部扉页重列章名吞正文）；同一 `(页,行)` 允许挂多条标题；折行标题须前后双向消费并带字号判据。
- **跨页合段只看标点，禁引入缩进优先**：逐页独立计算的版心左边界在跨页时零点漂移，缩进优先会把章标题和页末注文并入上一段正文。
- **图示、子标签与表格还原**：
  - `image` / `figure` / `display_formula` / `chart` 统一走裁图（宁可保留难看表块也不静默丢图）；`>80%` 整页过滤仅限 `p["idx"] < 2` 封面/扉页，保留正文整页图。
  - 同带复合多子图按 `_merge_figure_boxes()`（垂直间距 `<= 2.6 * bh` 且无正文/标题阻断）聚合成整图，并吸收内部/紧邻 `vision_footnote` 子标签（同步从脚注抽取中剔除）。
  - 双文字层图注/表注去重绑定并加入 `gone`，未绑定 `figure_title`/`table_title` 强制分段防粘连。
  - 表格按视觉行列数一致率（`0.7`）区分文本聚块与裁图；裁图独立命名 `tbl-pNNN-k.png`（防与 `fig-` 撞名）且取 `table` region 与行框并集保边框；列齐的文本表在 EPUB 中渲染为响应式 `<table>`。

---

## 3. 纠错与脚注保守边界（宁漏不错）

- **自动修正仅限「错写法根本不是词」的整词规则**：开放语法集（如 `X+人+动词`）一律进候选；排除集优先用字符类前瞻（如 `引人(?![…])` 可挡住「引人注日」类次字错）。统计必计净改动，长串优先防互逆规则抵消。
- **文字层没有识别错 ≠ 没有编码错**：PDF 字体映射会把 `——` 编成两个「一」，归一化后相同，且「一一」自身合法，必须独立出候选且**永不自动落笔**；体检按位置最长前缀去重扣除。
- **同页同词去歧义**：`audit` 候选的 `ctx` 锚点固定在第 20 字符（不可 `find`），靠等长窗口相似度明显领先才定位；同词或跨行切断词认不出即标 `need_line_confirm` 并锁死 `? + L3`，跨行词先判错在前半截还是后半截。
- **第二 OCR 必须真异构**：同引擎换档位共享字形先验；推荐 Windows 原生 WinRT（`winocr`，需对汉字及双中文标点去空格、`（一） A` 留空格，按 `round(y0/10), x0` 排序）或 Tesseract 5；`disagree` 默认只将 `.han` 送入人工队列，`.symbol`/`.align` 作诊断。
- **跨引擎比较必须用页级字符对齐，禁止用行级坐标配对**：`disagree._align_lines_by_y` 假设两侧行框同源。块级引擎（如 MinerU）转换出的等分伪行 y 坐标与行级引擎不对齐，强行按 y 配对不仅字级可判率极低，还会因错位配对 + 词频仲裁导致**结论方向反转**；必须先做页级字符对齐（`disagree --align page` + `audit.load_dict`），或绕开走独立证据源。
- **段落断句依赖行级 x0，块级引擎天然不满足**：按块高等分造出的伪行 x0 全相同，依赖「首行缩进 > 0.9 字宽」的断段规则会把整块甚至跨块文字并成超长段。此类引擎原生块就是段落，必须在 `pagedoc` 携带块级 `para_start` 标记而非猜缩进。
- **脚注宁可少连不可错连**：仅当本页正文恰 1 个该注号且注区恰 1 条同号时内联弹窗，否则降级章末 `endnote`；星号注靠正文计数 + 注区缩进切块双校验，且从圈号通道剔除防重复。`epub3` 内引用 ID 须文件内唯一，属性位必须走 `esc_attr()`（转双引号）。

---

## 4. 人机协同与并发不变式

- **`revision` 与 `lease` 正交**：`revision` 统计裁决内容变化（幂等写盘不递增），`lease` 表达协作持锁（领锁不推高 `revision`）；非领释放写盘（回填/导入/合并）必须 `keep_lease=True`。
- **锁归属认 `token`，权限认白名单**：前端持锁判定 `holdsLease()` 只比 `lease.token`（容许持锁期间改名）；后端 `_is_agent_actor()` 仅放行 `人:`/`human:` 前缀或活跃 `human` 租约，前端输入须反复剥除姓名中的角色前缀，防提权绕过 `conflict_locked`。
- **防覆写与状态完整性**：
  - `POST /decisions` 与规则写盘必须携带 `base_revision`（缺失直接 400，不一致返回 409 且前端不清空本地未提交判定）；`apply_decisions.writeback()` 在文件锁内必须重新读盘再叠加 `status`。
  - 合并候选（`_merge_keep_status`）无条件继承 `by`/`at`/`history`/`level=L3`/`conflict_locked`；L3 首次锁定事件仅上报一次。
  - 可选字段（`occ`/`by`/`at`/`history`/`lease` 等）缺失时不补 `null`，确保零改动写盘逐字节幂等；同行多列用 `page@y0#n` 去重主键。
- **裁决 `status` 语义统一收口到 `decisions_core/schema.py`**：外部模块严禁再手写 `status != "invalid"` 或重复定义 `("applied", "missing", "invalid")` 白名单，一律调用 `schema.is_invalid()`、`schema.is_human_protected()`、`schema.is_active_pending()`、`schema.is_locatable()`（由 `tests/test_invariants.py::TestArchitectureInvariants` AST 守卫强制拦截）。
- **回填遵循 `page_path()` 与整行覆盖**：生成端与回填端共用补零容错路径，默认 dry-run + 时间戳备份落在 `work/.backup/`。

---

## 5. WebUI 零构建与前端防呆

- **所有渲染口径由后端给齐**：差异高亮 `diff[]` 只含偏移片段，前端按区间回拼整行；进度条统计全书 `total/pending` 而非当前子集；`report_view()` 从真实 QA 键投影并显式标注 `lower_bound` 与 `truncated`。
- **可逆容器与防竞态**：切换分类遇到空集（如「标点空白」为 0）时必须使用可逆切换（`showBodyEmpty` / `showBodyPanes`），绝不能 `clear(body)` 后不再挂回三栏；异步拉取清单必须携带递增请求号 `loadSeq` 与入参快照 `reqOnly`，丢弃过期响应。
- **键盘绑定单一事实源**：所有动作经 `js/keys.js` 映射动作 ID，禁用按钮（如 `need_line_confirm`）必须同步拦截对应快捷键；偏好写入降级容错防隐私模式白屏。

---

## 6. Windows 工程、编码与测试红线

- **UTF-8 与句柄安全**：Windows 子进程默认 GBK，所有打印中文的脚本入口必调 `stdio.utf8_stdio()`（测试扫源码守卫）；JSON/产物写盘一律走 `jsonio` 或 `.tmp` + `os.replace` 原子替换；子进程清理 `kill_tree()` 必带超时与兜底 `proc.kill()`。
- **页图命名补零容错与坐标换算**：`pdftoppm` 对 <100 页书不补零，JSON 与页图一律按页号对齐（`page_path` / `_page_image`）；裁图须按页图实际宽高与 JSON `(w, h)` 等比换算。
- **可选阶段不阻塞成书与自检**：`ESSENTIAL` 仅含 `render/ocr/md/audit/epub`；`textlayer`/`layout`/`verify`/`ocr2` 失败仅告警或降级，绝不将整书置 `blocked`。
- **快慢分级测试与基准回归**：新单测默认归 `fast`（起子进程/HTTP/PIL/Node/WinRT 标 `@slow`）；`bench.py` 保留单字段 `book_md_sha256` 捕捉同长度换字（不设 `page_map_sha256`），门禁命令见 [../AGENTS.md](../AGENTS.md)。

---

## 容易误判的地方（速查）

- **「成书汉字变少」≠ 丢正文**：段落合并、版权页去重与图注去重都会减少字数；核对须用不重叠定长切片包含检查。
- **脚注弹窗率低 ≠ 算法差**：扫描件极易漏识上标小字号，强行顺序匹配只会高概率错配。
- **目录解析失败 ≠ 无目录页**：先查 `detect_toc_pages` 与印刷页码递增性。
- **`book.md` 哈希口径**：Windows 文件含 `\r\n`，磁盘字节 SHA256 与内存 `\n` 字符串 SHA256 不同。
- **「裁不出图」先查 `pages/`**：`prune` 删除页图后重跑 `md`，图片会按设计降级为文本块保字。
