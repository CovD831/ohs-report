<p align="right">
  <a href="./README.md">English</a> · <strong>简体中文</strong>
</p>

# ohs-report

**零幻觉、确定性优先的 EHS / 职业卫生评价与合规报告引擎** —— 将多源异构工程收资编译为携带坐标级溯源的统一底座 **`CanonicalProjectGraph`**，由纯 Python 法规引擎对照 `27` 张表只读标准知识库完成量化计算与隐蔽产害识别，叠加 `G-01..G-14` + `CG-01..CG-07` 双重防幻觉门禁与受 `HTTP 409` 硬锁保护的 8 步 React 18 工作台导出备案级 `.docx` 报告。

> 在职业卫生评价（`GBZ/T 196—2025`）等强法规场景中，100–200 页的备案报告一旦出现废止国标、编造限值、漏判热分解毒物或表正矛盾即面临专家评审退回。`ohs-report` 将资深工程师通常耗时 **1 周以上** 的人工核表、算量与成文压缩为确定性自动核算 + 受控成文 + 关键闸口轻量签批（`50` 个 Python 模块 · `51` 个 React/TSX 前端文件 · `30` 套测试 / `187` 项自动化用例）。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/architecture-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./assets/architecture-light.svg" />
    <img src="./assets/architecture-dark.svg" width="100%" alt="OHS-Report 确定性优先架构图" />
  </picture>
</p>

<p align="center">
  <img src="./assets/stage3-editorial.png" width="820" alt="03 三栏纸面精修与合规核查边栏" />
  <br />
  <sub><b>03 三栏纸面精修工作区：</b>按状态着色的全书目录、公文/无衬线纸面改写 Diff 与段落锁定、右侧实时挂载确定性判定卡与现行国标依据</sub>
</p>

<table>
  <tr>
    <td align="center" width="50%">
      <img src="./assets/stage1-inbox.png" alt="01 收资裁决与跨文件冲突仲裁" />
      <br />
      <sub><b>01 收资裁决（Gate 1）：</b>多格式嗅探、跨文件口径冲突仲裁与 OCR 缺口分诊</sub>
    </td>
    <td align="center" width="50%">
      <img src="./assets/stage2-contract.png" alt="02 方案契约与隐蔽产害源防漏雷达" />
      <br />
      <sub><b>02 方案契约（Gate 2）：</b>评价单元边界固化、风险分类与隐蔽产害源防漏雷达</sub>
    </td>
  </tr>
</table>

---

## 通用 RAG / 大模型写作方案 vs. `ohs-report`

在严肃工程备案领域，“写得通顺”反而比报错更危险——大模型会在无缝叙事里夹带错误限值、旧版标准或自相矛盾的定量数字。`ohs-report` 通过系统边界彻底做到 **算写分离、零幻觉托底**：

| 工程失败模式 | 通用 RAG / LLM 生成方案 | `ohs-report` 确定性工程防线 |
| :--- | :--- | :--- |
| **标准幻觉与错算** | 凭模型记忆背诵 `GBZ 2.1/2.2` 限值、混入已废止旧国标、单位换算失真 | 全部核算与现行标校验走确定性 Python + `27` 张表（`14,970` 行）只读 `standards_kb.sqlite`（[`repository.py`](src/ehs_eval/knowledge/repository.py)、[`engineering_calculators.py`](src/ehs_eval/plugins/ohs_pre_eval/engineering_calculators.py)、[`risk_models.py`](src/ehs_eval/plugins/ohs_pre_eval/risk_models.py)） |
| **隐蔽危害因素漏判** | 只按原料表字面枚举毒物，漏掉混合物组分、热分解产物、公辅与检维修 | **隐蔽产害源防漏雷达**（[`hazard_inference.py`](src/ehs_eval/plugins/ohs_pre_eval/hazard_inference.py)）+ [`GraphSanitizer`](src/ehs_eval/plugins/ohs_pre_eval/graph_sanitizer.py) 自动穿透括号组分、热裂解、RTO/公辅及受限空间载体 |
| **缺资与跨表口径冲突** | 缺材料时自行脑补“低于限值”，对可研与 MSDS 口径打架视而不见 | 坐标级 `TracedValue` 溯源（`VERIFIED \| DERIVED \| PENDING_SUPPLEMENT \| NOT_APPLICABLE \| UNDETERMINED_BY_STD`）（[`provenance.py`](src/ehs_eval/domain/provenance.py)）+ Gate 1 跨文件冲突仲裁 |
| **正文幻觉与公文 AI 味** | 误引不存在表号 `表X.Y-Z`、跨厂名串味、无数据编造实测值、空洞 AI 套话 | 四层防御：槽位优先成文（[`segmented_writer.py`](src/ehs_eval/authoring/segmented_writer.py)）+ 24 模式总工去 AI 味（[`humanizer.py`](src/ehs_eval/authoring/humanizer.py)）+ **`G-01..G-14`**（[`audit_gate.py`](src/ehs_eval/authoring/audit_gate.py)）+ **`CG-01..CG-07`**（[`quality_gates.py`](src/ehs_eval/authoring/quality_gates.py)）+ 跨模型盲审 |
| **不可控黑盒导出** | 一键吐出整篇 Word，技术负责人无从签批把关与逐数核原件 | **8 步诚实状态工作台**（`S1–S8`，五态零虚假百分比）+ 3 道 `HTTP 409` 硬锁签批闸口（[`workflow_engine.py`](src/ehs_eval/web/workflow_engine.py)）+ 程序化绘图与全链路溯源档案导出（[`docx_renderer.py`](src/ehs_eval/export/docx_renderer.py)） |

---

## 五大核心工程支柱

### 1. 一源多报工程数字底座（`CanonicalProjectGraph`）与坐标级溯源
可研报告、MSDS、类比检测报告、体检扫描件与设备表格经多格式嗅探与 Vision-OCR 引擎解析（[`raw_pack_ingestor.py`](src/ehs_eval/ingestion/raw_pack_ingestor.py)、[`vision_extractor.py`](src/ehs_eval/ingestion/vision_extractor.py)、[`upload_sniffer.py`](src/ehs_eval/ingestion/upload_sniffer.py)）进入 Pydantic v2 领域图谱（[`project_graph.py`](src/ehs_eval/domain/project_graph.py)）：
- **一源多报插件解耦**：同一底座图谱解耦适配 `ohs_pre_eval`（`GBZ/T 196—2025`）、`ohs_control_eval`（`GBZ/T 197`）、`ohs_status_eval`、`safety_pre_eval`（`AQ 8001/8002`）与 `safety_status_eval` 五类评价文种（[`protocol.py`](src/ehs_eval/plugins/protocol.py)）。
- **坐标级 `TracedValue`**：关键工程字段自带来源文件、页码与表格行列坐标；资料缺失自动归集为《待补充资料清单》，严禁模型编造补全。

### 2. 确定性法规内核、`27` 张表知识库与隐蔽产害源雷达
所有法规查表与定量工程计算均完全隔离在确定性 Python 中执行，严禁大模型自算：
- **去污审计的 `27` 张表标准知识库（[`kb_manifest.json`](data/knowledge/kb_manifest.json)）**：共 `14,970` 条结构化记录 —— 含 `2,229` 条国家/行业标准（`standard_db`）、`638` 条 OEL 职业接触限值、`3,001` 条 GHS 危害分类、`2,828` 条危化品名录、`2,800` 条国民经济行业分类、`1,060` 条 IARC 致癌物记录及 `197` 条 GBZ 188 监护规则，剔除旧库单项目混杂表与错误模糊映射。
- **全套定量工程算子（[`engineering_calculators.py`](src/ehs_eval/plugins/ohs_pre_eval/engineering_calculators.py)、[`risk_models.py`](src/ehs_eval/plugins/ohs_pre_eval/risk_models.py)）**：涵盖 `GBZ/T 298—2017` 风险矩阵与 Brief-Scala 班制接触调整系数 `RF`、`GBZ/T 223` 有毒气体报警设定值及安装半径/高度、局部与全面通风换气量核算、护听与防毒 PPE 选型、卫生特征分级辅助用室定员计算、职业病防护设施投资拆解以及 `GB 30871` 受限空间六步闭环规范。
- **隐蔽产害源防漏雷达（[`hazard_inference.py`](src/ehs_eval/plugins/ohs_pre_eval/hazard_inference.py)）+ [`GraphSanitizer`](src/ehs_eval/plugins/ohs_pre_eval/graph_sanitizer.py)**：自动穿透混合物括号组分、工艺高温热分解产物、公辅系统（RTO 焚烧/锅炉/制冷）与检维修受限空间载体，在 Stage 02 提前补全潜在毒害因素与关键控制点（CCP）。

### 3. 四层纵深防幻觉与总工级“去 AI 味”成文闭环
报告正文从起稿到落地 Word 经历四道递进式机械守门：
1. **槽位优先分段撰写（[`segmented_writer.py`](src/ehs_eval/authoring/segmented_writer.py)）**：按章节拓扑与差异化篇幅预算（检查表短评 160–300 字 vs. 工艺因果专节 600–1,100 字）受控成文，事实锚定 `EngineeringVerdictCard`。
2. **总工级去 AI 味润色（[`humanizer.py`](src/ehs_eval/authoring/humanizer.py)）**：5 种资深总工起笔切入模式确定性轮换（邻节不重样）、`24` 模式中文 AI 套话检测、确定性手术刀拆分长段结论，并由 `verify_fact_and_certainty_lock` 执行保事实/保确定度零漂移回退。
3. **机械合规门禁（`G-01..G-14` 与 `CG-01..CG-07`）**：[`ReportAuditGate`](src/ehs_eval/authoring/audit_gate.py)（含确定性自愈修复）、`WholeBookConsistencyGate`、[`ClaimGroundingGate`](src/ehs_eval/authoring/quality_gates.py) 与 `RenderedArtifactGate` 对正文及回读的成品 `.docx` 联合执法。
4. **解耦跨模型复审与盲审**：支持开启跨模型 [`FactAuditCritic`](src/ehs_eval/authoring/fact_critic.py) 与流式整本盲审 [`ExternalAuditor`](src/ehs_eval/authoring/external_auditor.py) —— 审前注入本地限值白名单，审后确定性验真 `quote` 原文锚点防审查幻觉。

<details>
<summary><b>展开查看全部 21 条机械防幻觉规则：<code>ReportAuditGate (G-01..G-14)</code> 与 <code>ClaimGroundingGate (CG-01..CG-07)</code></b></summary>

**章节与全书合规门禁（`ReportAuditGate` · [`audit_gate.py`](src/ehs_eval/authoring/audit_gate.py)）**
- `G-01_PLACEHOLDER_LEAK`：拦截正文中残留的模板脱敏占位符 `{{...}}`。
- `G-02_MARKDOWN_SYNTAX`：清除混入正式公文的 `#` 标题、`*` 加粗与竖线表格语法。
- `G-03_VAGUE_OR_GAP_TOKEN`：禁绝“详见相应章节表格”等糊弄套话及裸露的“待补充”字样。
- `G-04_DANGLING_TABLE_REF`：核验正文所有 `表X.Y-Z` 引用 100% 闭合于当前确定性表格清单。
- `G-05_REPEALED_STANDARD / UNVERIFIED_STANDARD`：对照 `standards_kb.sqlite` 拦截已废止旧版本国标与未收录伪标准号。
- `G-06_OUTDATED_REGULATION / RAW_FILENAME_LEAK`：拦截已修订旧法规文号及 `.pdf`/`.docx` 原始磁盘文件名泄漏。
- `G-07_LOCKED_VALUE_DRIFT`：拦截正文关键数值与判定卡 `EngineeringVerdictCard.locked_numbers` 发生漂移或矛盾。
- `G-08_MISSING_MOUNTED_TABLE_REF`：确保本节挂载的每张确定性表格均在正文中显式引出。
- `G-09_REGULATORY_CONCEPT_REDLINE / RISK_CLASS_CONFLICT`：封杀已废止法规概念（如旧分类“较重”、GBZ 188—2025 已取消选检项）、竖排直角引号、软件黑话及全书风险分级倒挂。
- `G-10_AI_SLOP_TELL`：拦截典型 AI 套话标志词、讲义预告句及非末章滥用“综上所述”。
- `G-11_FOREIGN_ENTITY_OR_CONTRADICTION`：拦截跨厂工程实体/异地地名幻觉、受限空间伪载体与表正达标/风向矛盾。
- `G-12_ZERO_RECORD_FABRICATION`：无逐点原始实测表时，严禁正文自行编造具体浓度或声级读数。
- `G-13_PREEVAL_SELF_MEASUREMENT`：预评价工程尚未建成，严禁宣称由“本次现场勘查”实测拟建项目。
- `G-14_UNGROUNDED_NUMERIC`：基于工程底座与标准常数构建受控数字白名单，拦截脱离底座的无根据测量读数。

**全书证据接地门禁（`ClaimGroundingGate` · [`quality_gates.py`](src/ehs_eval/authoring/quality_gates.py)）**
- `CG-01_UNGROUNDED_HIGH_CONC`：全部检测点均 `<LOD`（低于检出限）时，严禁宣称“实测偏高/超标”。
- `CG-02_UNGROUNDED_NOISE_BAND`：实测最高噪声 `< 80 dB(A)` 时，拦截编造“80~85 dB(A) 占一定比例”。
- `CG-03_UNGROUNDED_MISSING_FACTOR`：数据集无高温 WBGT 或呼尘实测记录时，严禁宣称对应因素“实测合格”。
- `CG-04_UNBUILT_MEASURED`：预评价尚未建成的洗眼器、装车鹤管等设施，严禁写成“实测约 X m”或“现场已采样”。
- `CG-05_UNGROUNDED_EXAM_CLAIM`：拦截无原件支撑的“上岗前/离岗时”外延及虚假噪声体检覆盖声明。
- `CG-06_ZERO_RECORD_FABRICATION`：无逐点类比监测记录时，严禁在 `3.3` / `4.3` 正文编造具体实测数值。
- `CG-07_PREEVAL_SELF_MEASUREMENT`：严格隔离“类比现场实测”与预评价项目本身“现场勘查实测”边界。

</details>

### 4. 8 步诚实状态 React 18 工作台与三道 `HTTP 409` 硬闸
工作台彻底摒弃误导性的“92% 完成”进度条，由 [`workflow_engine.py`](src/ehs_eval/web/workflow_engine.py) 在服务端计算五态诚实状态（`DONE | ACTION_REQUIRED | LOCKED | BLOCKED_COMPANY | AUDIT_GAP`）并强锁三道签批闸口（`frontend/`）：
- **Gate 1（`S1` 收资入库与冲突确认）**：完成跨文件冲突仲裁与 OCR 复核方解锁下游；若卡企业缺件则切换 `BLOCKED_COMPANY` 并支持导出催收单。
- **Gate 2（`S2` 方案界定 / `S3` 工程底座 / `S4` 三色危害 / `S5` 类比体检 / `S6` 卫生分级与 CCP）**：未签署 Gate 1 & Gate 2 时调用 `/generate` 直接返回 `HTTP 409`。
- **Gate 3（`S7` 受控撰写审阅 / `S8` 终审锁与导出）**：全书尚存任何 `ReportAuditGate` 违规或技术负责人未签 Gate 3 时，正式备案稿导出硬锁返回 `HTTP 409`。

### 5. 程序化专业图件、规范 `.docx` 与全链路溯源档案
- **矢量/工程图件渲染（[`diagram_renderer.py`](src/ehs_eval/export/diagram_renderer.py)）**：从 `CanonicalProjectGraph` 直接生成评价程序图、质控流程图、风向玫瑰图、单元工艺产害流程图与厂区卫生分区分级图。
- **`.docx` + 四层全链路溯源档案（[`docx_renderer.py`](src/ehs_eval/export/docx_renderer.py)）**：输出符合 `GBZ/T 196—2025` 版式的正式报告与伴生 `*_全链路数据溯源审计档案.md`，审阅沉淀反哺经验飞轮（[`experience_store.py`](src/ehs_eval/flywheel/experience_store.py)）。

---

## 目录结构

| 目录 | 核心职责 |
| :--- | :--- |
| [`src/ehs_eval/domain/`](src/ehs_eval/domain/project_graph.py) | `CanonicalProjectGraph` 与 `TracedValue` Pydantic v2 领域模型 |
| [`src/ehs_eval/ingestion/`](src/ehs_eval/ingestion/raw_pack_ingestor.py) | PDF / 扫描件 Vision-OCR / DOCX / 表格多通道解析与逆向清洗 |
| [`src/ehs_eval/knowledge/`](src/ehs_eval/knowledge/repository.py) | 只读 SQLite 法规标准与毒理限值查询层（`27` 张表 / `14,970` 行） |
| [`src/ehs_eval/plugins/`](src/ehs_eval/plugins/protocol.py) | `GBZ/T 298` / `223` 算子、隐蔽产害雷达、`GraphSanitizer` 与 5 文种插件协议 |
| [`src/ehs_eval/authoring/`](src/ehs_eval/authoring/segmented_writer.py) | 槽位成文、24 模式去 AI 味润色、`G-01..G-14`、`CG-01..CG-07` 与跨模型盲审 |
| [`src/ehs_eval/export/`](src/ehs_eval/export/docx_renderer.py) | 程序化工艺/风向/分区图渲染与备案级 `.docx` + 全链路溯源档案导出 |
| [`src/ehs_eval/web/`](src/ehs_eval/web/workflow_engine.py) & `frontend/` | FastAPI 8 步 `HTTP 409` 硬锁后端与 React 18 / Tailwind / shadcn/ui 工作台（`51` 文件） |
| `tests/` & `deploy/` | `30` 套单元测试、门禁回归与 Web E2E 用例（共 `187` 项）+ Docker/Caddy 部署 |

## 快速启动与验证

```bash
# 1. 安装依赖并准备环境模板
uv sync --extra dev
cp .env.example .env

# 2. 启动一体化 FastAPI + SPA 本地工作台（默认 http://127.0.0.1:8000）
uv run python scripts/run_workbench.py

# 3. 前端独立调试与静态构建（可选）
cd frontend && npm install && npm run typecheck && npm run build

# 4. 运行全量自动化回归测试（187 项用例）
uv run python -m unittest discover -s tests
```

> **说明**：本公开仓库为脱敏后的 V2 工程主线与匿名化参考知识库（`standards_kb.sqlite`），不含真实企业收资包、敏感原件截图与内部旧版归档。
