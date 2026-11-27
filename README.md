<p align="right">
  <strong>English</strong> · <a href="./README_ZH.md">简体中文</a>
</p>

# ohs-report — Deterministic-First EHS / OHS Evaluation & Report Engine

A full-stack engineering evaluation and formal `.docx` report generation platform (`50` Python modules, `51` React/TSX workbench files, `30` test suites / `187` regression tests). Raw feasibility studies, MSDS sheets, lab monitoring data, and equipment inventories are compiled into a single **SSOT domain graph (`CanonicalProjectGraph`)** with coordinate-level provenance (`TracedValue`), evaluated by deterministic regulatory engines against a read-only `27`-table standards knowledge base, and authored via slot-first constrained writers protected by `GraphSanitizer` and `AuditGate (G-01..G-08)`.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/architecture-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./assets/architecture-light.svg" />
    <img src="./assets/architecture-dark.svg" width="100%" alt="OHS-Report Deterministic-First Architecture" />
  </picture>
</p>

<p align="center">
  <img src="./assets/stage3-editorial.png" width="820" alt="OHS-Report 3-Column Editorial Review & Compliance Sidebar" />
  <br />
  <sub><b>Stage 03 — Three-Column Editorial Workbench:</b> status-colored TOC, formal paper diff &amp; lock, and right-rail deterministic ruling cards + active GB standard citations</sub>
</p>

<table>
  <tr>
    <td align="center" width="50%">
      <img src="./assets/stage1-inbox.png" alt="Stage 01 Material Intake & Cross-File Conflict Gate" />
      <br />
      <sub><b>Stage 01 — Material Intake (Gate 1):</b> multi-format sniffing, cross-document conflict arbitration &amp; OCR gap triage</sub>
    </td>
    <td align="center" width="50%">
      <img src="./assets/stage2-contract.png" alt="Stage 02 Scope Contract & Hidden Hazard Radar" />
      <br />
      <sub><b>Stage 02 — Scope Contract (Gate 2):</b> unit boundaries, risk classification &amp; hidden hazard radar</sub>
    </td>
  </tr>
</table>

---

## Core Engineering Principles

1. **Single Source of Truth (`src/ehs_eval/domain/`)**  
   `CanonicalProjectGraph` (Pydantic v2) decouples enterprise entities, buildings, manufacturing processes, equipment parameters, MSDS chemicals, shift exposure schedules, and monitoring measurements from individual report templates (`ohs_pre_eval`, `ohs_status_eval`, `ohs_control_eval`, `safety_pre_eval`).
2. **Deterministic Math, Zero-Hallucination Guardrail (`src/ehs_eval/knowledge/`, `src/ehs_eval/plugins/`)**  
   Chemical disambiguation, Occupational Exposure Limit (`OEL`) comparisons, high-toxicity rules, medical surveillance matching, material/staffing conservation checks, and standard currency verification run purely in deterministic Python over `data/knowledge/standards_kb.sqlite` (`27` tables, `2,229` standards, `638` OEL limits, `3,001` GHS classifications, `1,060` IARC records). LLMs never compute numbers or invent standard codes.
3. **Coordinate-Level Provenance & Honest Gaps (`TracedValue`)**  
   Every key field carries source file, page, and table row/column coordinates alongside an explicit state (`VERIFIED` / `DERIVED` / `PENDING_SUPPLEMENT` / `NOT_APPLICABLE` / `UNDETERMINED_BY_STD`). Missing inputs automatically aggregate into a structured supplementary checklist.
4. **Controlled 8-Step Workbench, `GraphSanitizer` & `AuditGate (G-01..G-08)`**  
   An 8-step human-in-the-loop React 18 workbench (`frontend/`) enforces three non-bypassable sign-off gates (Gate 1 / Gate 2 / Gate 3), generic `GraphSanitizer` normalization, and 8 deterministic final-delivery audits before `.docx` export.

---

## Repository Structure

| Path | Role |
| :--- | :--- |
| `src/ehs_eval/domain/` | `CanonicalProjectGraph` & `TracedValue` Pydantic v2 schema |
| `src/ehs_eval/ingestion/` | Multi-format intake (PDF, scanned OCR, DOCX, spreadsheets) & reverse corpus cleaning |
| `src/ehs_eval/knowledge/` | Read-only SQLite standards & toxicology query layer |
| `src/ehs_eval/plugins/` | Deterministic calculators, `GraphSanitizer`, standard gates & plugin contracts |
| `src/ehs_eval/authoring/` | Slot-first authoring, humanizer & deterministic quality/provenance gates |
| `src/ehs_eval/export/` | Process diagram renderer & standard-compliant `.docx` + 4-layer audit archive |
| `src/ehs_eval/web/` & `frontend/` | FastAPI backend + React 18 / Tailwind / shadcn/ui 4-stage workbench (`51` TSX/TS files) |
| `tests/` | `30` automated unit, sanitizer, gate & Web E2E suites (`187` tests) |
| `deploy/` | Production `Dockerfile`, `docker-compose.yml` & `Caddyfile` |

## Quickstart & Verification

```bash
# 1. Install Python dependencies (via uv) and configure environment
uv sync --extra dev
cp .env.example .env

# 2. Launch integrated FastAPI + React workbench (http://127.0.0.1:8000)
uv run python scripts/run_workbench.py

# 3. Frontend standalone dev & build (optional)
cd frontend && npm install && npm run typecheck && npm run build

# 4. Run full automated regression suite (187 tests)
uv run python -m unittest discover -s tests
```

> **Note**: This public repository contains the sanitized V2 engineering codebase and anonymized reference SQLite databases; private client project bundles, sensitive screenshots, and legacy internal deployment scripts are excluded.
