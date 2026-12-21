# AGENTS.md — Bookflow 项目级开发与协作规则

> 本文件是 Antigravity 在本项目内**常驻上下文**的工程规则与防线。
> 调用本项目的完整 **CLI / JSON schema / 退出码 / WebUI API / 租约契约**见 [docs/AGENT_CONTRACT.md](docs/AGENT_CONTRACT.md)（执行任务、改动接口字段或退出码前先查阅并同步）。

---

## 0. 环境与高频入口

- **先核解释器再下结论**：本机装好 OCR 依赖的是 `E:\ocr-venv\Scripts\python.exe`（PATH 上的 anaconda 缺 `rapidocr`/`rapid_layout`/`jieba`）。任何依赖断言前先跑 `doctor` 核对第一行解释器路径，清单见 [docs/ENVIRONMENT.md](docs/ENVIRONMENT.md)。
- **高频命令**：
  ```powershell
  python bookflow.py doctor                                  # 环境与解释器自检
  python bookflow.py status --work runs/lacan [--json]       # 状态汇总与下一步（唯一事实源）
  python bench.py --fixture --json                           # 7 页脱敏成书基准（不污染 fixture）
  python tests/run.py --all                                  # 全量回归测试（fast + slow）
  ```

---

## 1. 头号铁律（防「静默错误」）

| 不许 | 为什么 |
|---|---|
| 用 `ls`/`dir` 判断阶段是否跑完 | 目录存在 ≠ 阶段跑完（如 `ocr_text` 只剩 `_textlayer.meta`）；`manifest.json` 才是唯一事实源 |
| 自己数 OCR 目录页数当「覆盖全书」 | 覆盖率必须拿 `pages/` 页号集合比；1 页残桩压住全书会让正文静默消失且退出码仍为 0 |
| 手改 `decisions.json` 或 `ocr*/` 页 JSON | 裁决表不可重建；回填必须走 `apply_decisions.py`（备份 + 命中行替换 + 状态回写） |
| 只读 `report.json` 的 `qa.para_issues` 报总数 | 报告清单有上限（60/40 条）；真实数量看 `status.py` 重算或 `qa.issue_counts` |
| 另写一套「该读哪个 OCR 目录」的顺序 | 优先级、覆盖率换源、新鲜度与文字层派生逻辑统一在 `bookflow.ocr_dir()` |
| 跑 `--force` 重跑 OCR「试试看」 | 半小时起步且覆盖 `ocr/`；先看 `status` 给的 `why_not` |
| 用 `--new-run` 修局部问题 | 其语义是「换一本新书」，会作废旧页图/OCR/报告 |

---

## 2. 开发与修复原则

- **先权衡「源头改」与「消费端改」的净收益与副作用**：
  - 若上游产出的是明显脏数据或非规范结构，且在源头归一化能统一惠及多个下游、不破坏原始物理证据，优先在源头修并写清字段口径；
  - 若改动会破坏其他消费端依赖的原始事实（如页图真实像素坐标、原文本、真实文件页号），或只是为了迁就单个下游的启发式阈值，则优先在消费端显式识别结构特征，不篡改上游事实数据。
- **跨口径兼容必加显式标识**：
  - 调整持久化数据口径（如页码基准、字段语义）时，新写入数据必须附带显式标识（如 `page_basis: "file"` 或版本号）；歧义拦截只针对无标识历史数据，防止安全阀把新写入的合法数据一并锁死。
- **小步收敛并清理冗余**：
  - 每次修复聚焦少量高关联改动，完成核心逻辑后自查并删除死分支、永假条件与多余防御性补丁。
- **改完必同步契约与文档**：
  - 改动 CLI 参数、退出码、JSON 字段或 WebUI 接口，必须同步 [docs/AGENT_CONTRACT.md](docs/AGENT_CONTRACT.md) 与 [webui/API.md](webui/API.md)；改动用户常用 CLI 或操作流程时同步更新 [AGENT_GUIDE.md](AGENT_GUIDE.md)；改动前端 JS 必跑 `node --check webui/static/js/*.js`；改动版面必跑 `bench.py --fixture --json`。

---

## 3. 测试设计：攻击假设，而非验证实现

写完或改完代码后，新用例必须从以下维度主动“攻击”本次改动的核心假设（按改动类型选适用项，不必强凑）：

1. **真实入口保真（打「参数默认值假设」）**
   - 至少 1 条用例走真实入口默认值（真实 CLI `argparse`、HTTP handler、真实 `manifest` 读取），不用绕过默认值的测试构造器替代入口验证。
   - *案例*：`build_args()` 默认 `ocr_engine=""`，真实 CLI 默认 `"auto"`，单测曾因此漏掉选源沿用线上失效。
2. **负向防泄漏 / 越界反例（打「隔离与过滤假设」）**
   - 凡涉及源隔离、过滤、拦截、权限守卫，必须构造**「允许来源缺数据、禁止来源有数据」**的反例，断言返回空/拒绝，而不只测“允许来源有数据时能通”。
   - *案例*：`text_layer=only` 下仅测 `ocr_text` 有页能切图，漏掉了缺页时越界偷读 `ocr_layout`。
3. **冲突区间与双向误伤矩阵（打「单向修补假设」）**
   - 涉及分支优先级或兼容判定时，列出 **2×2 场景**（正向应触发 / 负向不应触发 / 反向残留误伤 / 新旧重叠冲突区），**故意挑选落在重叠混淆区的输入**，而不是挑最容易通过的极端值。
   - *案例*：去重书绑定测试若只挑超界的 `page=10`，会避开 `1..len(pages)` 冲突区间；文本回退改顺序若只测“该改的要改”，会漏掉“已改的误改别处残留行”。
4. **混合中间态（打「全开/全关二值假设」）**
   - 涉及多状态开关（如部分页有置信度 + 存在低置信行、`status=pending` + 人工已判 + 文本变动）时，优先测**非平凡的混合态**，不只测全 True 与全 False。
   - *案例*：仅测全有/全无置信度，漏掉了 `has_conf=True` 且 `low_score_pages < pages` 的死分支。
5. **下游穿透验证（打「局部字段正确即闭环假设」）**
   - 修改共享持久化结构（`decisions.json`、`report.json`、`pagedoc`）时，不只断言被改字段本身，还应把输出直接喂给**真正的下一个消费者**（如快采、回填、`qa.to_text`、`report_view`、`status.collect`）做穿透断言，捕捉残留副作用。
   - *案例*：`_merge_keep_status` 若只断言 `verdict == "?"` 而未把结果喂给快采，会漏掉残留旧词频 `note` 导致的二次反向误判。
6. **变异证伪自检（打「陪跑测试假设」）**
   - 提交前对核心改动做一次反事实检验：**“把刚加的核心条件删掉或反转，新用例会不会立刻失败？”**如果仍全绿，说明用例没有测到变更本身，必须重写断言。

---

## 4. 文档地图

| 想知道什么 | 看哪 |
|---|---|
| **CLI 命令、JSON 字段、退出码、协同租约与工作循环（开发契约）** | [docs/AGENT_CONTRACT.md](docs/AGENT_CONTRACT.md) |
| **依赖装什么、哪个解释器、缺了挡哪个阶段** | [docs/ENVIRONMENT.md](docs/ENVIRONMENT.md) |
| 系统目标、边界、模块清单、数据流、关键设计决策 | [docs/architecture.md](docs/architecture.md) |
| 面向使用者的 AI Agent 操作手册（打包后为便携包根目录 `agent.md`） | [AGENT_GUIDE.md](AGENT_GUIDE.md) |
| 做到哪了、下一步 | [docs/HANDOFF.md](docs/HANDOFF.md) |
| 长期工程铁律、反直觉真相与防误判速查 | [docs/MEMORY.md](docs/MEMORY.md) |
| WebUI 前后端接口契约（冻结） | [webui/API.md](webui/API.md) |
| 分级裁决策略与提示词（L0–L3） | [PROMPTS.md](PROMPTS.md) |
