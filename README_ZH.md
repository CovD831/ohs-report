<p align="right">
  <a href="./README.md">English</a> · <strong>简体中文</strong>
</p>

# ohs-report — 确定性优先的 EHS / 职业卫生评价与自动化报告引擎

面向工业职业卫生与安全生产评价场景的全栈工程系统（`50` 个 Python 核心模块、`51` 个 React/TSX 前端工作台文件、`30` 套测试共 `187` 项自动化回归用例）。将企业可研报告、MSDS、检测与体检扫描件等异构材料编译为统一工程数字底座 **`CanonicalProjectGraph`**，所有字段携带页码/表格坐标级溯源（`TracedValue`），由确定性法规引擎对照 `27` 张表只读标准知识库完成核算与判定，经槽位优先受控成文、`GraphSanitizer` 通用清洗与 `AuditGate (G-01..G-08)` 门禁导出正式备案级 `.docx` 报告。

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

## 核心设计原则

1. **一源多报（统一工程数据底座 SSOT）**（`src/ehs_eval/domain/`）  
   底层 `CanonicalProjectGraph`（Pydantic v2）严格刻画企业主体、建构筑物、生产工艺、设备参数、物料及 MSDS、岗位定员与接触时空、防护应急设施及监测数据集，与具体报告文种（`ohs_pre_eval`、`ohs_status_eval`、`ohs_control_eval`、`safety_pre_eval`）解耦。
2. **算写分离、零幻觉红线**（`src/ehs_eval/knowledge/`、`src/ehs_eval/plugins/`）  
   化学物质消歧、职业接触限值（OEL）比对、高毒与致癌判定、体检项目与周期匹配、定员/物料守恒及标准现行有效性校验全部由确定性 Python 代码与只读标准库 `data/knowledge/standards_kb.sqlite`（`27` 张表、`2,229` 条标准、`638` 条 OEL 限值、`3,001` 条 GHS 分类、`1,060` 条 IARC 记录）完成，严禁大模型自算数值或编造标准号。
3. **全链路坐标级溯源与诚实缺口**（`TracedValue`）  
   每个关键字段封装来源文档、页码及表格行列坐标，并显式标注状态（`VERIFIED` / `DERIVED` / `PENDING_SUPPLEMENT` / `NOT_APPLICABLE` / `UNDETERMINED_BY_STD`）。企业缺失资料自动归集为《待补充资料清单》。
4. **8 步人机协同工作台与硬门禁收口**（`frontend/`、`src/ehs_eval/authoring/`）  
   基于 React 18 + TypeScript + Tailwind + shadcn/ui 构建 4 工作区 / 3 道签批闸口（Gate 1 / Gate 2 / Gate 3），叠加 `GraphSanitizer` 通用清洗与 `AuditGate (G-01..G-08)` 终审门禁保障合规交付。

---

## 目录结构

| 目录 | 职责 |
| :--- | :--- |
| `src/ehs_eval/domain/` | `CanonicalProjectGraph` 与 `TracedValue` Pydantic v2 领域模型 |
| `src/ehs_eval/ingestion/` | PDF / 扫描件 OCR / DOCX / 表格多通道解析与逆向清洗 |
| `src/ehs_eval/knowledge/` | 只读 SQLite 法规标准与毒理限值查询层 |
| `src/ehs_eval/plugins/` | 确定性专业算子、`GraphSanitizer`、标准门禁与多文种插件协议 |
| `src/ehs_eval/authoring/` | 槽位优先成文器、去 AI 润色与全数值溯源质量门禁 |
| `src/ehs_eval/export/` | 工艺流程图渲染器与 GBZ/T 196 规范 `.docx` + 四层溯源档案导出 |
| `src/ehs_eval/web/` & `frontend/` | FastAPI 后端与 React 18 / Tailwind 四阶段工作台（`51` 个 TSX/TS 文件） |
| `tests/` | `30` 套单元测试、边界回归守卫与 Web E2E 测试（共 `187` 项用例） |
| `deploy/` | 生产环境 `Dockerfile`、`docker-compose.yml` 与 `Caddyfile` |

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

> **说明**：本公开仓库为脱敏后的 V2 工程主线与匿名化参考知识库，不含真实企业收资包、敏感原件截图与内部旧版归档。
