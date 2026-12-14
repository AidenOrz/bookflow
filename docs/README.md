# bookflow — 扫描版 PDF → 电纸书 EPUB

把中文扫描书还原成**可跳转、可重排**的 EPUB 3.0。整条链路本地运行，不上传任何页面。

> 依赖与解释器见 [ENVIRONMENT.md](ENVIRONMENT.md)（**唯一事实源**）；
> 详细设计与决策见 [architecture.md](architecture.md)；
> 当前进度与下一步见 [HANDOFF.md](HANDOFF.md)；
> 踩过的坑与事实速查见 [MEMORY.md](MEMORY.md)；
> 目录分层与四类产物边界见 [architecture.md §2.1](architecture.md#21-工作目录布局三种并存)；
> 本地 Web 工作台的接口契约见 [../webui/API.md](../webui/API.md)。

## 为什么不是"一键转换"

PDF→EPUB 是两个异质任务：**像素→文字**（OCR，占 80% 工作量和 95% 的失败率）和
**文字→结构**（分章、合段、目录）。市面上的工具几乎都只做后半段，默认输入携带完好文字层。
这个工作流把前半段也做实，并且把"章节层级"交给**书里印好的目录页**决定，而不是靠字号猜测。

## 快速开始

~~~powershell
# 依赖、解释器选择与自检见 [ENVIRONMENT.md](ENVIRONMENT.md)（唯一事实源）
# 要点：PATH 上的 python 未必装了 rapidocr，先 doctor 确认再填 $py
# $py 换成**装好依赖**的解释器路径
$py = "python"
& $py bookflow.py doctor     # 退出码 0 = 必需依赖齐全

# 全流程
& $py bookflow.py all --work ./run1 --pdf "D:/books/某书.pdf" \
    --title "书名" --author "作者" --publisher "出版社"

# 只重排版（改了 layout.py 之后）
& $py bookflow.py md --work ./run1 --title "书名"

# 只重新打包
& $py bookflow.py epub --work ./run1 --title "书名" --author "作者"

# 清理中间产物（pages/ 一本 300 页的书约 450 MB）
& $py bookflow.py prune --work ./run1
~~~

## 阶段

| 阶段 | 命令 | 做什么 |
|---|---|---|
| render | `bookflow.py render` | PDF → 300dpi 灰度 PNG（`pdftoppm`） |
| **textlayer** | `bookflow.py textlayer` | **PDF 自带文字层 → 页级 JSON**（`pdftotext -bbox`，927 页 7.9 秒） |
| ocr | `bookflow.py ocr` | RapidOCR PP-OCRv6 small，行级坐标+文本+置信度 |
| **ocr2** | `run_ocr2.py --src ... --dst ...` | **第二 OCR：tesseract 5.4（LSTM）**，与 rapidocr 是两个不同实现。给 `disagree` 当独立第二侧用 |
| repair | `bookflow.py repair` | 整页识别退化行（整行丢字）逐行重识别 |
| layout | `bookflow.py layout` | **可选增强**：PP-DocLayoutV3 标出脚注/页眉/页码区域 |
| md | `bookflow.py md` | 版面清理 → 同行合并 → 目录解析 → 顺序匹配 → 合段 → 形近字修正 |
| audit | `bookflow.py audit` | 词表+形近字置换找替换型错字，**按 PDF 页码排序**出清单与对照图（不自动改） |
| epub | `bookflow.py epub` | EPUB3 + 三级目录 + **弹窗脚注** + 自校验 + 封面（`epub3.py`） |
| prune | `bookflow.py prune` | 删除可重生成的中间产物 |
| verify | `bookflow.py verify` | 文字层与 OCR 交叉验证（`disagree.py` 的 A=文字层 / B=OCR），分歧进 `decisions.json`。产物是 `report/verify.json`（**不再与 disagree 共用文件名**）。**纯扫描书没有文字层，这一步结构上跑不了**——那类书的候选来自 `disagree`（双引擎）与 `audit`（形近字） |
| disagree | `disagree.py --a <主 OCR> --b <第二 OCR>` | 双引擎交叉比对，产出候选清单并**自带分桶**（han 进人工队列 / symbol、align 只作诊断）。**不在 `all` 里**：需要第二版 OCR。与 `verify` 调的是同一个脚本，区别只在「A 侧是谁」——这是纯扫描书**唯一**能产出候选的比对通道 |
| decisions | `bookflow.py decisions --from disagree` | 把各路候选（disagree/audit/旧队列）归一成 `review/decisions.json` |
| 人工件 | 成书时自动读取 | `review/` 下除 `decisions.json` 外还有两份**人工覆写件**：`toc_overrides.json`（目录未命中条目的人工 `bind`/`rename`/`keep_unmatched`）与 `note_bindings.json`（孤立脚注的人工补挂）。两份都是 `{"version":1,"items":[...]}`，**由 WebUI 的 `POST /toc/override`、`POST /notes/bind` 写入**（走跨进程文件锁）。还没生效的条目会进 `report.json` 的 `review_warnings`——「人工改过但没生效」不许静默 |
| table | `bookflow.py table` / `--import` | 校对清单 ↔ **人填的 Markdown 表格**：只填「判定」「替换整行」两列，按词对分组、组头一次定一组 |
| **ui** | `bookflow.py ui` | **本地 Web 工作台**：任务列表、新建任务（三方案 + 参数确认）、处理进度（SSE）、键盘驱动校对（含租约锁定/接管、归属历史、L2 规则弹窗）、成品检视。不需要 `--work`，任务从界面里选 |
| **status / review / judge / doctor** | `bookflow.py status\|review\|judge\|doctor` | **人机协同与机器可读入口**：汇总进展与协同分布（支持 `--compare`）、切对照图与解析回复（`--pending`/`--group`/`--by`/`--parse`）、无头提交裁决、依赖自检（契约见 [AGENT_CONTRACT.md](AGENT_CONTRACT.md)） |
| manifest | 每个阶段自动记 | 把「这次是怎么跑出来的」写进 `<work>/manifest.json`：输入 sha256、全部参数、每阶段 status/耗时。**旁路记录，写不进去不影响出书**；WebUI 重跑阶段时反过来**从它恢复参数** |
| 运行记录 | 每次起作业自动记 | `<work>/commands.jsonl` 追加**实际执行的完整命令行**（WebUI 与 CLI 同格式）。`manifest.params` 是归一后的字段集合，看不出这次带的是 `--force` 还是 `--new-run` |

裁决闭环（人工/VLM 裁决后回填）：

~~~powershell
& $py run_ocr2.py --src ./run1/work/pages --dst ./run1/work/ocr_tess  # 第二 OCR（tesseract）
& $py disagree.py --a ./run1/work/ocr_fix --b ./run1/work/ocr_tess \
     --out ./run1/report/disagree.dual.json --txt ./run1/report/disagree.dual.txt
& $py bookflow.py decisions --work ./run1 --from disagree      # 归一成 review/decisions.json
& $py bookflow.py table --work ./run1                          # 渲染 review/decisions.md（给人填）
# ... 在 decisions.md 里填「判定」列（A 保留 / B 采用建议 / C 用整行覆盖 / ? 待定 / 留空=未裁决）...
& $py bookflow.py table --work ./run1 --import                 # 合回 decisions.json（校验失败整份不写）
& $py apply_decisions.py --work ./run1 --decisions out/decisions.json            # 默认 dry-run
& $py apply_decisions.py --work ./run1 --decisions out/decisions.json --src ocr_merged --apply    # 真正落盘
& $py bookflow.py layout --work ./run1 --force                # 必须：ocr_layout 存在时不重建，回填永远不生效
& $py bookflow.py md --work ./run1                            # 重新出书
& $py bookflow.py epub --work ./run1                          # 重打包
~~~

回填目标必须是 `ocr_merged`（不是 `ocr_fix`）：`md` 按
`ocr_layout > ocr_merged > ocr_text > ocr_fix > ocr` 选源，回填到别的目录等于白改。
完整语义（`A/B/C/?` 四种取值、跨行词与误报怎么补、备份活不过一次 `prune`、`book.md` 手改必丢）
见 `make_table.py` 渲染说明与 [PROMPTS.md](../PROMPTS.md)。

常用参数：`--dpi 300`、`--procs 5`、`--device auto|cpu|dml|cuda`、`--model small|medium|server`、
`--ocr-src`（指定 OCR 结果目录）、`--force`（重跑已有阶段）、`--no-layout`（跳过版面分析）、
`--ocr-alt`（第二版 OCR 目录）、`--conservative-fix`（形近字一律只出候选、正文不动）、
`--text-layer verify|only|off`（文字层用法，见下）、`--text-pages 1-60`（只抽这些页，仅 textlayer 单阶段）。

### 文字层（`--text-layer`）

PDF 里**自带的文字层**比 OCR 更快更准，但质量参差不齐，所以默认**两者都跑、交叉验证**：

| 值 | 行为 | 用在什么时候 |
|---|---|---|
| `verify`（默认） | 抽文字层 + 跑 OCR，`disagree.py` 比对（A=文字层、B=OCR），分歧先落 `report/verify.json` 再归一进 `decisions.json`；**正文用文字层** | 有可用文字层的书 |
| `only` | 只抽文字层，完全不跑 OCR | 确认有完好文字层的书（快 40 倍）；文字层覆盖不足 95% 会拒绝并给出改跑 `verify` 的提示 |
| `off` | 不碰文字层，行为与本功能上线前**逐字节一致** | 纯扫描书、复现旧结果 |

实测（927 页有文字层的书）：`pdftotext` **7.9 秒 / 623,310 汉字 / 672.4 汉字每页**，
OCR 同规模约 17.6 秒/页 × 927 ≈ 4.5 小时。抽样 13 页逐字对比，文字层与 OCR 相似度 **98.85%**。

**纯扫描书（本项目主力场景）没有文字层，`verify` 这一路是零产出**：它的 A 侧就是文字层。
实测四本里 `sengguan` 的文字层 10.0 汉字/页（`usable=false`）、`guixun`/`hegel` 连 `ocr_text/`
目录都没有，只有 `lacan`（488.9 汉字/页）真有料。这类书的校对候选来自 **`disagree`**
（两版独立 OCR 互证，需要 `run_ocr2.py` 的第二引擎）与 **`audit`**（形近字）。
`status` 会在 `usable=false` 时直接说明这一点（`problems.kind = verify_not_applicable`），
不要把这句读成「还没跑、重跑一次就好」。

选源优先级 `OCR_DIRS = ocr_layout > ocr_merged > ocr_text > ocr_fix > ocr`：
`ocr_layout` 多了 region 标签（脚注抽取要它）；`ocr_merged` 是**人工裁决过**的，
必须压住原始文字层；`ocr_text` 比 OCR 准但不可改（PDF 自带，没法回填）。

### 双引擎分歧与分桶

`disagree` 的前提是「**两个独立引擎**很少在同一位置犯同一个错」。所以第二侧必须是另一个实现：

| 做法 | 能不能用 | 为什么 |
|---|---|---|
| 同引擎换 small/medium | 不能 | 共享字形先验，共同犯的错完全隐形，只剩参数差异 |
| PDF 内置文字层 | 不能 | 文字层不是「一次识别」，没有识别错误；与它比得到的是断行/编码差异 |
| **tesseract（`run_ocr2.py`）** | **能** | LSTM，与 rapidocr 的 PP-OCRv6 是两个完全不同的实现 |

`disagree.py` 跑完直接落三份分桶文件，**只有 `han` 进人工队列**：

```
report/disagree.dual.han.json     实质文字候选（两侧差异段都是汉字）→ 人看这份
report/disagree.dual.symbol.json  符号/拉丁/数字（词表结构上判不出）→ 诊断
report/disagree.dual.align.json   断行错位（不存在「哪个字对」）→ 诊断
```

来源随数据走：`{"source": {...}, "candidates": [...]}`，source 记两侧目录与**引擎身份**
（producer + engine 参数）与命令行，`decisions.load_any` 会把它带进裁决表，界面上也能看到
「A 侧 rapidocr ｜ B 侧 tesseract」。

人工队列里每条都带：原页图裁切 URL、两侧引擎的原始片段、同页同词多处的 `occ`（第几处/共几处）。
**定位不可靠**（`need_line_confirm`）的条目在界面上禁用「采用 A/B」，只允许整行输入。

### 换书（同名不同内容的 PDF）

run 目录按 book-id 复用，WebUI 上传又是原地覆盖 `input/<id>/source.pdf`，所以
「换一本同名文件再跑」会拿旧书的页图和文字层排出别人的书——而日志和退出码全都正常。

判据只有**内容指纹**（`manifest.input.sha256`，路径相同 ≠ 内容相同）：

| 情形 | 行为 |
|---|---|
| 记不到旧指纹 / 指纹相同 | 放行 |
| 指纹不同 + 有派生产物 | **默认 `sys.exit`**，提示三条出路：`--force` 作废重跑 / 换书 ID / 确认是同一本 |
| 指纹不同 + `--new-run` | **当作新的一本书**：直接作废并在 `manifest.input_history` 留痕 |
| 指纹不同 + 还没有产物 | 放行（刚建好的 run 不算换书） |

`--force` 与 `--new-run` 行为相同（清空 `work/pages/`、各 `ocr*` 目录、`report/` 下的报告与
`images/`、以及 `manifest.stages`），**语义不同**：前者是「这些产物旧了，重做一遍」，
后者是「PDF 换成另一本，上一本结论全部不适用」。**`review/decisions.json` 不删**——
它是唯一不可重建的产物，挪进 `work/.backup/decisions/<时间戳>/`。

## Web 工作台（`bookflow.py ui`）

~~~powershell
& $py bookflow.py ui                  # 起服务并打开浏览器（默认 127.0.0.1:8765，占用则递增）
& $py bookflow.py ui --port 8800 --no-open
~~~

五个页面，**浅色主题**，都是纯静态文件（原生 ES module + fetch + EventSource，零 npm、零 CDN、可离线）。
界面规范（配色令牌、排版、校对页硬指标）见 [UI-DESIGN.md](UI-DESIGN.md)。

| 页面 | 路由 | 做什么 |
|---|---|---|
| **任务列表** | `#/tasks` | 每本书一张卡：书名、页数、9 个阶段点阵、待校对条数、是否已出成品；顶部合计与搜索 |
| **新建任务** | `#/new` | 三步：**上传 PDF** → **书目信息 + 选方案**（古籍扫描 / 现代排版 / 前 20 页打样）→ **确认**（把生效参数逐项列表核对） |
| **处理进度** | `#/task/:id` | 左栏 9 阶段时间线，右栏实时日志（SSE）；安全中断走 `kill_tree`；每个阶段行都有入口——能跑就给「运行/重跑」，跑不了就在行内写清为什么 |
| **校对** | `#/task/:id/proofread` | 左分组 / 中证据图（带上下文行、可缩放）/ 右判定；键位默认 `A``B``C``S`、`↑↓`、`Z` 切换整页、`1-4` 缩放（可在顶栏**设置**里逐项改绑）；组内可整组采纳 |
| **成品** | `#/task/:id/output` | EPUB 下载、目录树、脚注健康、质检问题、Markdown 预览、执行记录（manifest） |

**校对页的三条硬指标**（改样式时别破坏）：
1. 证据图容器不小于 420px 高、默认约视口 58%。**图太小就判不出形近字**。
2. 差异字用 **700 字重 + 2px 划线，无底色**。底色试过两版（3.33:1 的橙底棕字、
   5.24:1 的浅琥珀底深棕字）都撤了：它会在字周围铺一圈色，形近字的笔画反而糊在色块边缘，
   而行里出现多处差异时视线被色块牵走。现在文字色沿用正文色，只有黑与灰两级。
3. 判定按钮整行宽、44px 高、带键帽提示（显示**当前生效**的绑定）；提交必须走**预览 → 确认 → 执行**。

后端 `webui/server.py` 仍是**纯标准库**（`http.server` + 手写路由 + SSE），不引 FastAPI——
OCR 要跑在已经装好 GPU 依赖的那个解释器上，让用户为一个本地界面再动那套环境不划算。
契约定死在 [../webui/API.md](../webui/API.md)：**改动先改契约，再改两端**。前端字段名（`pending_decisions`
`verdict` `preset`）一律照抄契约，只把**显示文字**换成"任务 / 处理进度 / 校对 / 成品 / 方案 / 确认"。

### 确认闸门（这两处是刻意的，别顺手放开）

1. `POST /api/runs` 之前必须在界面上核对**最终生效参数**（方案 + 覆盖合并后的那一份）。
2. `POST /api/runs/{id}/apply` 必须带 `confirm: true`，否则 400。回填会**原地覆写页级 JSON**，
   一次误点不可逆；正确路径是 `apply/preview`（干跑）→ 人看 counts → 再 `apply`。

## 实测规模

| 书 | 页数 | OCR 耗时 | 成书汉字 | 目录条目 | 脚注 | 插图/表格块 |
|---|---|---|---|---|---|---|
| 黑格尔辩证法讲演录（2009 扫描） | 306 | 2.6 min（DML 2 进程） | 233,061 | 44/44 全命中 | 无脚注区 | 0 / 0 |
| 中国僧官制度史（2005 pdfFactory 扫描） | 350 | 2.6 min（DML 自动） | 163,425 | 103/103 全命中 | 453 条（165 可弹窗 + 288 页尾注） | 4 / 7 |
| 规训与惩罚（2012 三联修订译本） | 383 | 4.3 min（DML 5 进程） | 195,751 | 16/16 全命中 | 95 条（75 可弹窗 + 20 页尾注） | 0 / 0 |
| 拉康式主体（2024 上海文艺，**有文字层**） | 310 | 2.6 min（DML，文字层 + OCR 对账） | 147,808 | 15/23 命中 | 13 条（1 弹窗 + 12 页尾） | **78 / 16** |

僧官的「插图 4」指的是 `fig-p053/143/148/157-1.png` 四张真裁出来的图；「表格 7」是聚成
` ```table ` 块的表格区。**这两项都要有 `pages/` 才能裁图**：`pages/` 缺失时那 4 张图会
降级成 table 块（于是变成「插图 0 / 表格 11」），文字一个字不丢，但读者看到的是一堆散字。

## 模型与引擎选型（实测结论）

**识别引擎不要换。** 在同一批 12 页、人工判读真值上：

| 引擎 | CER↓ | 单页耗时 | 350 页全书 |
|---|---|---|---|
| **PP-OCRv6 small（现用）** | **2.85%** | **0.73 s**（DML） | **4.2 min** |
| PP-OCRv6 medium | 2.85% | 1.00 s | 5.9 min |
| PP-OCRv5 server | 4.27% | 1.26 s | 7.4 min |
| PaddleOCR 3.7 + PP-OCRv5 | 5.28% | 77 s（CPU） | 7.5 h |
| EasyOCR 1.7.2 | 40.0% | 36.5 s | 3.5 h |

加大模型不提精度，只增加耗时和显存。PaddleOCR 在 Windows 上官方轮子只有 CPU 版
（无 DirectML/CUDA），6GB 显卡完全用不上——本机是负收益。

**真正该补的是版面分析**：RapidOCR 只给行框，`layout.py` 只能靠位置猜脚注边界，
结果是脚注整段混进正文。PP-DocLayoutV3（0.30 s/页）能直接标出 `footnote` / `footer` /
`number` 区域。在 350 页样本上：加版面分析后，被误判为正文的脚注从 19/20 降到 0/20。

### DocLayout-YOLO 实测：不换（2026-11-14）

`rapid_layout` 1.2.1 已内置 4 个 DocLayout-YOLO 模型（`model_type="doclayout_*"`），
**不需要新依赖**，所以「试一下」的成本几乎为零。实测结论是**不换、也不接入**。

| 模型 | 类数 | 脚注识别（规训 60 页 × 21 行真值） | 书眉 | 页码 |
|---|---|---|---|---|
| **pp_doc_layoutv3（现用）** | 25 | **21/21** | **50/50** | **49/49** |
| doclayout_docstructbench | 10 | 0/21（全塌缩为 `abandon`） | 塌缩为 `abandon` | 塌缩为 `abandon` |
| doclayout_docsynth | 11 | 0/21（有 `Footnote` 类但一次没触发，81% 判成 `Text`） | 仅 6% 正确（56% 判成 `Section-header`） | 仅 10% 正确 |
| doclayout_d4la | 27 | 0/21（判成 `Footer` 43% / `OtherText` 24% / 未标 33%） | 仅 4% 正确 | 86% 正确 |

四个模型单页耗时几乎相同（0.16~0.17 s/页，DML），所以**不是速度问题，是标签体系问题**。

**关键问题：DocLayout-YOLO 的「非正文」是一个类，不是三个。**
`layout.py` 要分别处理脚注（抽注文、做 `noteref`）、书眉（丢）、页码（做锚定），
三类语义完全不同。docstructbench 把这三类**全部塞进 `abandon`**（实测构成：
书眉 39.0% / 页码 38.4% / 脚注 19.2% / 未标 2.3% / 正文 0.6%），拿到 `abandon`
根本不知道该走哪条后续路径。

实测后果（规训与惩罚 60 页，把 DocLayout 结果**原样**喂给 `layout.extract_notes`）：

~~~
PP-DocLayoutV3  脚注 11 条   正文行字数 34,894
DocLayout-YOLO  脚注  0 条   正文行字数 35,948     ← 正文膨胀 +3.0%，书眉页码脚注全回流
~~~

**唯一的正面发现**：把标签压成「正文 / 非正文」二值后，它和现网的一致率是 **99.49%**
（规训 120 页 3115 行，分歧仅 16 行 = 0.51%）。但分歧**两个方向都有**：

| 方向 | 行数 | 内容 | 谁对 |
|---|---|---|---|
| 现网丢、它留 | 11 | 封面页出版社信息、页码 OCR 残片（`18`/`44`/`102`）、一处脚注 | 现网对（这些确实该丢） |
| 现网留、它丢 | 5 | 全部在封面页 p-001：「术前沿」「THE FRONTIERS OF ACADEMIA」「福柯作品」「生活·讀書·新知三联书店」、一个孤立 `4` | 它更激进，勉强算对 |

净收益 = 5 行 / 120 页，且只在封面页。代价是第二个 72 MB 模型 + 一套新标签映射
+ 一个「`abandon` 到底当什么」的不可判定问题，**不值得**。

若要再评估，先决条件是：出现某本书 PP-DocLayoutV3 把**正文**误标成 `header` 或
`footnote`（而不是反过来），此时 DocLayout-YOLO 的 `plain text` 可以充当独立投票。
目前三本书里没有这种情况。

**现有的那类误判它救不了**：PP-DocLayoutV3 会把居中大字的章级标题标成 `header`
（`参考书目`出现在 5 个页面顶部、`译者后记`等），这是 `layout.py` 用「位置证据优先于
区域标签」专门绕开的已知坑。拿这 6 行去问 DocLayout-YOLO：**5 行判 `abandon`、
仅 1 行判 `title`**——它也认为这 5 行该丢，投不出反对票。所以它不能用来交叉验证
这个坑，而交叉验证恰恰是引入第二个模型唯一的正当理由。

## 弹窗脚注

EPUB3 有专门的脚注语义，主流阅读器（Apple Books / Thorium / Kobo）会**浮层弹出**注文：

~~~html
<a epub:type="noteref" role="doc-noteref" href="#fn-fn3" id="fnref-fn3">1</a>
…
<aside epub:type="footnote" role="doc-footnote" id="fn-fn3">
  <p><a role="doc-backlink" href="#fnref-fn3">1</a> 《旧唐书》卷七九。</p>
</aside>
~~~

`layout.py` 负责产出 Pandoc 的 `[^id]` 引用语法，`epub3.py` 负责渲染成上面这对标记。

锚定原则是**宁可少连，不能错连**：只有"本页正文恰好出现一个该编号的注号、
且脚注区恰好有一条同号注"才内联。对不上的注不会丢，整章排在末尾成为页尾注
（`epub:type="endnote"`）——学术书的注是正文的一部分，丢掉比不弹窗更糟。

两种注号走两条通道：

| 注号形态 | 判定方式 | 实测 |
|---|---|---|
| 圈号 ①②③ | 正文与注区双侧严格配对（同页唯一） | 僧官制度史 453 条 → 165 弹窗 |
| 星号 * ** *** | 注区按缩进切块，块数须等于正文星号数且每块收句 | 规训与惩罚 95 条 → 75 弹窗 |

星号注不能靠"注文里数星号"配对：扫描件的注区星号**大量丢失**（规训与惩罚 168 行
注文里只剩 6 行带星号）。所以改成从正文侧数、注区侧按缩进切，再用两条独立证据
互校（块数相等 + 非末块以句末标点收尾），都过才配对，否则整页降级为页尾注。

降级的主因是扫描件的注号**根本没被 OCR 认出来**（僧官制度史有 110 页整页找不到
圈号），不是匹配算法的问题。

## 设备与速度（RTX 3060 Laptop 6GB）

| 配置 | 每页 | 306 页耗时 |
|---|---|---|
| CPU 5 进程 ×4 线程 | 2.13 s | 10.9 分钟 |
| CPU 单进程 | 4.00 s | 20 分钟 |
| DirectML 1 进程 | 0.96 s | 4.9 分钟 |
| **DirectML 2 进程** | **0.51 s** | **2.6 分钟** |

## 版面规则（layout.py）

这些规则来自中文书籍的印刷惯例，不是针对某一本书的硬编码：

1. **书眉/页码/水印**：先按"跨页重复 ≥5 次"学习版式文本（含整行水印），命中即删；
   再按版心上下带状区兜底，**带的高度由数据学出来**（书眉实测只到 7.8% 页高，
   写死 10.5% 会把正文首行当书眉删掉）。
   学习窗口是**页顶 18% + 页底 10%**，其中页顶另加「窄行守门」（`宽 > 0.55×页宽` 的行
   不参与学习）：书眉坐多低因书而异（规训与惩罚的章节书眉到 13.4% 页高），窗口小了会漏学；
   而学到的文本在清洗时**不看位置一律删**，所以必须靠宽度挡掉正文整行。
2. **书脊竖排字**：高宽比 >2 且贴左右边缘 16% 内的框直接丢弃。
3. **同行合并**：同一视觉行被切成多个框时按水平间距合并（间距 <1.6 字宽），
   合并时置信度取最小值（否则低置信片段被掩盖，qa 报不出来）。
4. **合段**：以页内 x0 的 10% 分位为基准（不用众数——页内大段引文会让众数偏移），
   首行缩进 >1.2 字宽起新段；跨页时缩进优先、上一页末行标点兜底。
5. **章节**：先解析印刷目录页，再在正文中**顺序单调**匹配，精确文本一致优先；
   标题折行时把相邻行拼起来再比。层级不按前缀直接判——`第X章` 和 `第X节` 都
   命中同一个前缀模式，直接判会把章与节拍平成一级。做法是先给前缀排"名次"，
   再映射成本书实际出现的几档（实测僧官制度史 10 章→47 节→各级小节）。
   名次表里 `第X部/编/卷/篇` 单独占一档且比章高——不分部时它不出现，映射回退到
   章/节/一、三档，两部书共用同一套规则。

   **页码锚定优先**：条目自带印刷页码时，先按"PDF 页序 = 印刷页码 + 偏移"落到
   目标页再找标题，找到（相似度 ≥0.80）即采信。偏移由 `number` 区域的行学出来，
   要求样本 ≥20 页且主偏移覆盖 ≥80%。这条不是锦上添花：规训与惩罚每个部分扉页
   都把该部分的章名重列一遍，纯文本搜索会让整部分的三章全撞到扉页上，正文被
   整段吞掉（实测命中 11/16 → 16/16，层级 2/9 → 4/12）。
6. **标题文本归一**：目录与正文命中行取更完整者；一侧是另一侧子串时取长的那侧。
7. **标题残片**：折行的标题其余部分要**前后都扫**并消费掉，判据是「是标题子串 +
   字号明显大于正文」，缺一条都会误吞正文。
8. **重复页**：内容完全相同的页连续出现 ≥3 次时只保留第一页（扫描件常见整段重复）。
9. **图/表**：版面分析给出 `image`/`table` 区后，图裁成 `out/images/fig-p<页>-<n>.png` 插进正文，
   表把区内的行聚成一个 table 围栏块（**不还原列结构**，只求别散成一堆碎片段）。
   裁不出图（例如 `pages/` 已被 `prune`）时**退回 table 块**，宁可难看也不丢字。
   整页图版（没有任何正文区标签 + 全是符号短行）也按图处理，僧官 p053 是唯一实测命中。

10. **页顶/页底边缘带只拦「非文字碎片」**（孤立页码、OCR 吐出的符号），不用它判书眉。
    早先用 `宽 < 0.55×页宽 且 ≤16 字 且 在页顶18%/页底10% 内` 当书眉判据，僧官实测因此
    丢掉 **61 行 / 453 汉字**——正文折得短又落在页顶就中招（`基层僧官之自然是没有疑义的。`）。
    试过「再加与书名/章名的相似度」这条路：这 61 行与书眉/标题/书名的最大相似度只有 **0.60**，
    阈值 0.75 一行都过不了，**救回 0 行**。真书眉在上游已被「`region=header` 标签 + 跨页重复
    学习 + 自适应带状区」三重删净（实测三重都没拦下的边缘窄短行 87 / 8 / 805 行，逐行看过全是正文），
    所以这一层只做碎片守卫——那些碎片留在流里会粘进上一段末尾（`……都归他管11`）。

## 分级裁决

完整规则与提示词见 [../PROMPTS.md](../PROMPTS.md)。

| 级别 | 触发 | 谁做 |
|---|---|---|
| L0 | 有确定性规则、反例风险≈0 | 脚本自动 |
| L1 | 要看印刷字形 / 读语义 | 多模态模型，一屏 20~40 条 |
| L2 | 同一错误反复出现 | 模型归纳成规则 |
| L3 | 改动影响含义、或原书自身可能有误 | 人 |

## 状态汇总（`bookflow.py status`）

~~~powershell
& $py bookflow.py status --work runs/lacan        # 人读
& $py bookflow.py status --all-runs --json        # 机器读：stdout 只有一份 JSON
& $py bookflow.py doctor                         # 环境自检
~~~

一条命令回答「跑到哪、卡在哪、下一步做什么」。它是**给人和 agent 共用的同一份事实**，
字段与退出码写在 [AGENT_CONTRACT.md](AGENT_CONTRACT.md)——那里是契约，改这里要同步那里。

三件只有它做得到的事，都是踩过的坑：

1. **清单截断**：`report.json` 的 `qa.para_issues` 最多存 60 条、`short_lines`/`low_score` 各 40 条，
   而**没有**对应的全量计数。实测 lacan 存 60 条、重算 `book.md` 是 **619** 条。
   `status` 两支都报，并把差值标 `truncated`。
2. **行号 → PDF 页码**：段落异常本来只有 `book.md` 的行号，翻不回原书页就等于没有。
   `status` 用 `layout.page_map` 二分换算（与 `audit.page_of` 同一口径）。
3. **目录存在 ≠ 覆盖全书**：实测 `ocr_layout` 可能只 1 页却按优先级压住有全书的 `ocr_fix`。
   `status` 按 `pages/` 的页号集合算每个目录的覆盖率，并标出 md 实际会读哪一份（复用 `bookflow.ocr_dir()`，不另写一套顺序）。

## 质检（qa.txt / report.json）

每次运行都会输出：汉字数与总字符数、空缺页、异常稀疏页、单字行/极短行、
置信度 <0.86 的行、重复段落、无句末标点的短段、跨页可疑处（段落被页尾切开 / 疑似连读）。

**用这些清单做二次核对，而不是通读全书。**

`audit.txt` 的每处疑点都带 **PDF 页码**，按页码排序——校对的人顺着 PDF 翻一遍即可，
不用在成书里逐段找。页码来自 `layout.py` 的 `page_map`（块级「md 偏移 → PDF 页」），
由 `to_markdown_with_pages()` 产出、随 `report.json` 落盘，`audit.py` 二分查找换算。

> ⚠️ `report.json` 里那几份清单**有上限**（段落异常 60 条、短行/低置信各 40 条），
> 它们是**样本**不是全量。要看全量用 `bookflow.py status`。

## 测试

~~~powershell
# 统一入口（默认缓冲通过用例的噪音打印，仅失败时输出捕获日志）
python -X utf8 tests/run.py --fast          # 快速单元测试（跳过 HTTP 服务 / CLI 子进程 / 重型图像用例）
python -X utf8 tests/run.py --slow          # 仅运行 @slow 集成与外部边界用例
python -X utf8 tests/run.py                 # 全量回归（默认 --all）
python -X utf8 tests/run.py --json          # 机器可读输出（schema = bookflow.test_run）
python -X utf8 tests/run.py --list          # 仅预览匹配到的模块与分层统计
python -X utf8 tests/run.py tests.test_lease -v --raw   # 单模块排障：逐条打印 + 实时原始日志

# 标准库 unittest 兼容入口（建议加 -b 缓冲正常用例告警输出）
python -X utf8 -m unittest discover -s tests -q -b
~~~

`tests/run.py` 退出码：`0` 全部通过 ｜ `1` 有失败或报错 ｜ `2` 参数错误或未匹配到任何用例。
默认所有新增测试都自动归入 `fast`；只有启真实 `ThreadingHTTPServer`、拉 CLI 子进程或做图像裁切拼图的类才在 `tests/_tiers.py` 用 `@slow(...)` 标出，不按“文件数量”切分，也不影响标准 `unittest discover`。

用例数**不写死在这里**（每轮都在加，写一个数第二天就过期）——以命令输出为准。
需要基线时看当轮 `docs/HANDOFF.md` 的记录，那里是**当时**的快照，不是今天的承诺。

用例数少不代表查得少：同一判据的正例/反例/边界合进一个方法用 `subTest` 分跑。
2026-11-20 那轮精简时，**303 个用例执行 2483 次断言**，比合并前 450 个用例的
2473 次还多 10 次。之后新增的用例按「一个真实缺陷一个用例」加，不再追求压缩。

全部来自真实踩过的坑（正文首行被当书眉删、标题残片漏消费、重复页、
空输入静默成功、fix 规则误伤、脚注误连、EPUB 断链、单页目录判不出、
「第X部分」被压平到与「第X章」同级、章节撞到分部扉页、星号注错配、
校对页码因漏算换行符整体偏移、`taskkill` 挂死 / 失败后子进程逃逸、封面书名未转义、
空样本让统计函数先炸、产物裸 `open()` 写、**叠字图层让正文念两遍**、
**`print()` 中文按 GBK 编码崩在半路**、**下标让注号分类函数抛异常**、
**目录页码写成「标题 /页码」时整页解析崩成怪物**、**书签只有 3 条却压住 103 条目录**、
**「部分」被拆成「部　分」**、**公式区漏进正文** 等）。

## 已知限制

- 双栏、表格、公式不做结构化重建，会按行流式输出；这类书建议改用 MinerU/PP-StructureV3。
  插图能裁、表格能聚块，但都不还原行列结构。
- **裁图依赖 `pages/`**：`prune` 删掉页图后重跑 md，图会降级成 table 块（文字不丢、图没了）。
- ~~页顶/页底窄短行规则会丢真正文~~ **已修**（2026-11-16，僧官 61 行/453 汉字回归正文），判据见「版面规则」第 10 条。
- ~~`notes.linked` 比实际弹窗数多 1~~ **已修**：多出的 1 条正是上面那条规则丢掉的锚点行，修完自动对齐（165 = 165）。
- 目录页缺失或为图片的扫描件，会退化为"按字号猜标题"，准确率显著下降。
- 版面分析不是 100% 准，作为辅助判据。典型误判：把居中大字的章标题标成 `header`
  （规训与惩罚的「参考书目」y=20.4% 页高）。代码里位置证据优先于区域标签，
  但模型换成别的书仍可能冒出新花样。
- 脚注锚定率受 OCR 制约：扫描件的上标注号（①②③）本来就小，漏识别后无法在正文里
  定位，只能降级成页尾注。僧官制度史实测 36%（165/453）；想提高得先把注号识别
  出来，而不是改匹配规则。
- 星号注要求"块数恰好等于正文星号数"，块数对不上就整页降级。规训与惩罚 83 页
  注区里 63 页配对成功、20 页降级，主要原因是注文折行后缩进丢失、切块数不准。
- 页码锚定依赖 `number` 区域。版面分析漏标页码的书（或印刷页码缺失的扫描件）
  会退回到纯文本匹配，遇到"分部扉页重列章名"的排版仍可能错配。
- 不支持 EPUB3 弹窗语义的阅读器（如部分老版多看）会把注文就近显示、不弹窗，
  内容完整但体验下降。
- **叠字图层的识别靠几何判据，不是文本判据**：同一页两套完整文字（整行框 + 逐字框）
  能自动合并，实测《拉康式主体》从 26.1 万汉字（+80.6%）回到 14.8 万（+0.6%）。
  但如果某本书的**两套文字字号相同**，字高拆行不触发，仍会重复。
  看到成书汉字数明显偏大（>每页 600 字）先怀疑这个。
- **目录页码支持三种写法**：右侧独立列（靠位置）、引导点结尾（`…… 113`）、
  斜杠分隔（`标题 /113`、`总序 /III`）。都没有的排版仍会退化成「按字号猜标题」。
- **PDF 书签优先于目录页，但只在它更详细时**：书签是数字文本（标题不会错、
  页码精确、层级就是嵌套深度），本地 111 个 PDF 实测 59 个带书签。但相当一部分
  书签只有「封面/正文」这种跳板——《中国僧官制度史》书签 3 条、目录页 103 条，
  判据是「书签至少和目录页一样细」。少于此数仍走目录页 OCR。
  用书签需要 `pip install pypdf`（纯 Python，无编译依赖）。
- **列数乱跳的表格会改成裁图**：`table_quality()` 判视觉行列数是否一致
  （门槛 0.7），对不上说明单元格框被拆散或认残了，读成文字是**假信息**
  （表10.1 会读成 `·F　F 第3行　T`）。《拉康式主体》13 块走裁图、3 块走文字。
- OCR 仍有 1% 左右的字级错误（「人/入」「己/已」这类形近与漏字），
  **引用原文前请对照原书**。