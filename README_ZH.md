<p align="right">
  <a href="./README.md">English</a> · <strong>简体中文</strong>
</p>

# ohs-report — 确定性优先的 EHS / 职业卫生评价与自动化报告引擎

面向工业职业卫生与安全生产评价场景的全栈工程系统（`49` 个 Python 核心模块、`51` 个 React/TSX 前端工作台文件、`26` 套自动化测试）。将企业可研报告、MSDS、检测与体检扫描件等异构材料解析为统一工程数字底座 **`CanonicalProjectGraph`**，所有字段携带页码/表格坐标级溯源（`TracedValue`），由确定性法规引擎对照 `27` 张表只读标准知识库完成核算与判定，再经数值溯源门禁约束大模型生成符合备案规范的 `.docx` 正式报告。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/architecture-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./assets/architecture-light.svg" />
    <img src="./assets/architecture-dark.svg" width="100%" alt="OHS-Report 确定性优先架构图" />
  </picture>
</p>

<p align="center">
  <img src="./assets/workbench-preview.png" width="820" alt="职业病危害预评价报告四阶段工作台" />
  <br />
  <sub>React + Tailwind 四阶段工作台：企业材料归类收资、结构化合同核对、溯源校验与一键 Word 导出</sub>
</p>

---

## 核心设计原则

1. **一源多报（统一工程数据底座 SSOT）**（`src/ehs_eval/domain/`）  
   底层 `CanonicalProjectGraph`（Pydantic v2）严格刻画企业主体、建构筑物、生产工艺、设备参数、物料及 MSDS、岗位定员与接触时空、防护应急设施及监测数据集，与具体报告文种（`ohs_pre_eval`、`ohs_status_eval`、`ohs_control_eval`、`safety_pre_eval`）解耦。
2. **算写分离、零幻觉红线**（`src/ehs_eval/knowledge/`、`src/ehs_eval/plugins/`）  
   化学物质消歧、职业接触限值（OEL）比对、高毒与致癌判定、体检项目与周期匹配、定员/物料守恒及标准现行有效性校验全部由确定性 Python 代码与只读标准库 `data/knowledge/standards_kb.sqlite`（`27` 张表、`2,229` 条标准、`638` 条 OEL 限值、`3,001` 条 GHS 分类、`1,060` 条 IARC 记录）完成，严禁大模型自算数值或编造标准号。
3. **全链路坐标级溯源与诚实缺口**（`TracedValue`）  
   每个关键字段封装来源文档、页码及表格行列坐标，并显式标注状态（`VERIFIED` / `DERIVED` / `PENDING_SUPPLEMENT` / `NOT_APPLICABLE` / `UNDETERMINED_BY_STD`）。企业缺失资料自动归集为《待补充资料清单》。
4. **脱敏经验飞轮**（`src/ehs_eval/flywheel/`）  
   严格隔离只读权威法规库与脱敏行业工艺危害经验库，杜绝跨项目企业信息串味。

---

## 目录结构

| 目录 | 职责 |
| :--- | :--- |
| `src/ehs_eval/domain/` | `CanonicalProjectGraph` 与 `TracedValue` Pydantic v2 领域模型 |
| `src/ehs_eval/ingestion/` | PDF / 扫描件 OCR / DOCX / 表格多通道解析与逆向清洗 |
| `src/ehs_eval/knowledge/` | 只读 SQLite 法规标准与毒理限值查询层 |
| `src/ehs_eval/plugins/` | 确定性专业算子、标准有效性门禁与多文种插件协议 |
| `src/ehs_eval/authoring/` | 工程因果链撰写器与全数值溯源审计门禁 |
| `src/ehs_eval/export/` | 工艺流程图渲染器与 GBZ/T 196 规范 `.docx` 导出器 |
| `src/ehs_eval/web/` & `frontend/` | FastAPI 后端与 React/Vite 四阶段工作台（`51` 个 TSX/TS 文件） |
| `tests/` | `26` 套自动化单元测试与边界回归守卫 |
| `deploy/` | 生产环境 `Dockerfile`、`docker-compose.yml` 与 `Caddyfile` |

## 快速启动

```bash
uv sync --extra dev
cp .env.example .env
uv run uvicorn ehs_eval.web.app:app --host 127.0.0.1 --port 8000
```

> **说明**：本公开仓库为脱敏后的 V2 工程主线与匿名化参考知识库，不含真实企业收资包与内部运维脚本。
