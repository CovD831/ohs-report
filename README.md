<p align="right">
  <strong>English</strong> · <a href="./README_ZH.md">简体中文</a>
</p>

# ohs-report — Deterministic-First EHS / OHS Evaluation & Report Engine

A full-stack engineering evaluation and formal `.docx` report generation platform (`49` Python modules, `51` React/TSX workbench files, `26` test suites). Raw feasibility studies, MSDS sheets, lab monitoring data, and equipment inventories are compiled into a single **SSOT domain graph (`CanonicalProjectGraph`)** with coordinate-level provenance (`TracedValue`), evaluated by deterministic regulatory engines against a read-only `27`-table standards knowledge base, and narrated through constrained LLM causal-chain writers.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/architecture-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./assets/architecture-light.svg" />
    <img src="./assets/architecture-dark.svg" width="100%" alt="OHS-Report Deterministic-First Architecture" />
  </picture>
</p>

<p align="center">
  <img src="./assets/workbench-preview.png" width="820" alt="OHS-Report React 4-Stage Workbench" />
  <br />
  <sub>4-stage React + Tailwind workbench (`src/ehs_eval/` + `frontend/`): document intake, structured contract review, editorial verification & Word export</sub>
</p>

---

## Core Engineering Principles

1. **Single Source of Truth (`src/ehs_eval/domain/`)**  
   `CanonicalProjectGraph` (Pydantic v2) decouples enterprise entities, buildings, manufacturing processes, equipment parameters, MSDS chemicals, shift exposure schedules, and monitoring measurements from individual report templates (`ohs_pre_eval`, `ohs_status_eval`, `ohs_control_eval`, `safety_pre_eval`).
2. **Deterministic Math, Zero-Hallucination Guardrail (`src/ehs_eval/knowledge/`, `src/ehs_eval/plugins/`)**  
   Chemical disambiguation, Occupational Exposure Limit (`OEL`) comparisons, high-toxicity rules, medical surveillance matching, material/staffing conservation checks, and standard currency verification run purely in deterministic Python over `data/knowledge/standards_kb.sqlite` (`27` tables, `2,229` standards, `638` OEL limits, `3,001` GHS classifications, `1,060` IARC records). LLMs never compute numbers or invent standard codes.
3. **Coordinate-Level Provenance & Honest Gaps (`TracedValue`)**  
   Every key field carries source file, page, and table row/column coordinates alongside an explicit state (`VERIFIED` / `DERIVED` / `PENDING_SUPPLEMENT` / `NOT_APPLICABLE` / `UNDETERMINED_BY_STD`). Missing inputs automatically aggregate into a structured supplementary checklist.
4. **Sanitized Industry Flywheel (`src/ehs_eval/flywheel/`)**  
   Separates read-only regulatory knowledge bases from anonymized process-hazard patterns so enterprise identifiers never leak across projects.

---

## Repository Structure

| Path | Role |
| :--- | :--- |
| `src/ehs_eval/domain/` | `CanonicalProjectGraph` & `TracedValue` Pydantic v2 schema |
| `src/ehs_eval/ingestion/` | Multi-format intake (PDF, scanned OCR, DOCX, spreadsheets) & reverse corpus cleaning |
| `src/ehs_eval/knowledge/` | Read-only SQLite standards & toxicology query layer |
| `src/ehs_eval/plugins/` | Deterministic calculators, standard gates & report-type plugin contracts |
| `src/ehs_eval/authoring/` | Causal-chain LLM prose writer & numeric provenance gate |
| `src/ehs_eval/export/` | Process diagram renderer & standard-compliant `.docx` builder |
| `src/ehs_eval/web/` & `frontend/` | FastAPI backend + React/Vite 4-stage workbench (`51` TSX/TS files) |
| `tests/` | `26` automated unit & boundary-regression suites |
| `deploy/` | Production `Dockerfile`, `docker-compose.yml` & `Caddyfile` |

## Quickstart

```bash
uv sync --extra dev
cp .env.example .env
uv run uvicorn ehs_eval.web.app:app --host 127.0.0.1 --port 8000
```

> **Note**: This public repository contains the sanitized V2 engineering codebase and anonymized reference SQLite databases; private client project bundles and internal deployment scripts are excluded.
