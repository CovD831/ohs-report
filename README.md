<p align="right">
  <strong>English</strong> · <a href="./README_ZH.md">简体中文</a>
</p>

# ohs-report

**Zero-hallucination deterministic-first EHS / OHS evaluation & compliance report engine** — compiling heterogeneous industrial intake packs into a coordinate-traced SSOT graph (`CanonicalProjectGraph`), executing pure-Python regulatory math over a `27`-table standards knowledge base, enforcing `G-01..G-14` + `CG-01..CG-07` anti-hallucination gates, and gating delivery through an 8-step React 18 workbench with three server-locked sign-off gates (`HTTP 409`).

> Industrial Occupational Health (`GBZ/T 196—2025`) pre-evaluation reports are legally binding 80–200+ page government filings: a single repealed standard, fabricated OEL, omitted pyrolysis toxin, or table-prose contradiction triggers regulatory rejection. `ohs-report` turns a workflow that typically takes a senior engineer **1+ week** of manual cross-checking into deterministic computation + structured drafting + lightweight engineer sign-off (`50` Python modules · `51` React/TSX workbench files · `30` test suites / `187` automated tests).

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
  <sub><b>Stage 03 — Three-Column Editorial Workbench:</b> status-colored TOC, formal paper diff &amp; section lock, and right-rail deterministic verdict cards + active GB standard citations</sub>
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
      <sub><b>Stage 02 — Scope Contract (Gate 2):</b> unit boundaries, risk classification &amp; Hidden Hazard Source Radar</sub>
    </td>
  </tr>
</table>

---

## Generic RAG / LLM Writers vs. `ohs-report`

Standard LLM pipelines fail in regulated engineering because fluent prose hides subtle numerical, legal, and physical inconsistencies. `ohs-report` isolates every non-prose responsibility into deterministic machinery:

| Failure Mode | Generic RAG / LLM Report Generator | `ohs-report` Deterministic Guarantee |
| :--- | :--- | :--- |
| **Regulatory math & standard drift** | Guesses `GBZ 2.1/2.2` OELs from pretraining weights, cites repealed `GB` standards, drops unit conversions | Pure-Python calculators over audited `27`-table (`14,970`-row) read-only `standards_kb.sqlite` ([`repository.py`](src/ehs_eval/knowledge/repository.py), [`engineering_calculators.py`](src/ehs_eval/plugins/ohs_pre_eval/engineering_calculators.py), [`risk_models.py`](src/ehs_eval/plugins/ohs_pre_eval/risk_models.py)) |
| **Hidden occupational hazards** | Only echoes surface raw-material names, missing mixture sub-components, pyrolysis byproducts, utilities & maintenance trades | **Hidden Hazard Source Radar** ([`hazard_inference.py`](src/ehs_eval/plugins/ohs_pre_eval/hazard_inference.py)) + [`GraphSanitizer`](src/ehs_eval/plugins/ohs_pre_eval/graph_sanitizer.py) penetrating mixtures, thermal breakdown & confined-space carriers |
| **Missing inputs & file conflicts** | Silently invents placeholder numbers or smooths over conflicting parameters across feasibility study vs. MSDS | Coordinate-level `TracedValue` provenance (`VERIFIED \| DERIVED \| PENDING_SUPPLEMENT \| NOT_APPLICABLE \| UNDETERMINED_BY_STD`) ([`provenance.py`](src/ehs_eval/domain/provenance.py)) + Gate 1 conflict arbitration |
| **Prose hallucination & AI slop** | Broken `表X.Y-Z` references, cross-factory leaks, fabricated measurement readings, robotic AI clichés | 4-layer defense: Slot-First Authoring ([`segmented_writer.py`](src/ehs_eval/authoring/segmented_writer.py)) + 24-pattern Chief-Engineer Humanizer ([`humanizer.py`](src/ehs_eval/authoring/humanizer.py)) + **`G-01..G-14`** ([`audit_gate.py`](src/ehs_eval/authoring/audit_gate.py)) + **`CG-01..CG-07`** ([`quality_gates.py`](src/ehs_eval/authoring/quality_gates.py)) + cross-model Critics |
| **Bypassable legal accountability** | One-click unreviewed dump leaves engineers unable to sign off or trace claims to source pages | **8-step honest-state workbench** (`S1–S8`, zero fake percentages) with 3 server-enforced `HTTP 409` sign-off locks ([`workflow_engine.py`](src/ehs_eval/web/workflow_engine.py)) + programmatic flowcharts & 4-layer `.docx` audit archive ([`docx_renderer.py`](src/ehs_eval/export/docx_renderer.py)) |

---

## Five Core Engineering Pillars

### 1. One-Source-Multi-Report SSOT (`CanonicalProjectGraph`) & Coordinate Provenance
Raw feasibility reports, MSDS sheets, lab monitoring PDFs, health exams, and layout tables are ingested via multi-format sniffer + Vision-OCR pipelines ([`raw_pack_ingestor.py`](src/ehs_eval/ingestion/raw_pack_ingestor.py), [`vision_extractor.py`](src/ehs_eval/ingestion/vision_extractor.py), [`upload_sniffer.py`](src/ehs_eval/ingestion/upload_sniffer.py)) into a unified Pydantic v2 domain graph ([`project_graph.py`](src/ehs_eval/domain/project_graph.py)).
- **Decoupled report plugins**: One canonical graph feeds 5 regulatory report protocols — `ohs_pre_eval` (`GBZ/T 196—2025`), `ohs_control_eval` (`GBZ/T 197`), `ohs_status_eval`, `safety_pre_eval` (`AQ 8001/8002`), and `safety_status_eval` ([`protocol.py`](src/ehs_eval/plugins/protocol.py)).
- **Coordinate provenance (`TracedValue`)**: Key numbers carry exact source document ID, page index, and table row/column coordinates, plus honest gap triage that compiles missing client items into an actionable supplement checklist.

### 2. Deterministic Regulatory Core, `27`-Table KB & Hidden Hazard Source Radar
LLMs never compute quantitative engineering verdicts or look up regulations from memory:
- **Audited `27`-table Standards KB ([`kb_manifest.json`](data/knowledge/kb_manifest.json))**: `14,970` sanitized rows including `2,229` standards (`standard_db`), `638` OEL limits (`oel_limit`), `3,001` GHS classifications (`ghs_class`), `2,828` hazardous chemicals (`hazchem_item`), `2,800` industry risk codes (`industry_class`), `1,060` IARC records (`iarc_class`), and `197` GBZ 188 surveillance rules — excluding polluted single-project tables and fuzzy mismatches.
- **Quantitative calculators ([`engineering_calculators.py`](src/ehs_eval/plugins/ohs_pre_eval/engineering_calculators.py), [`risk_models.py`](src/ehs_eval/plugins/ohs_pre_eval/risk_models.py))**: Deterministic engines compute `GBZ/T 298—2017` occupational risk matrices with Brief-Scala `RF` shift exposure adjustments, `GBZ/T 223` toxic gas detector alarm setpoints & mounting radii, ventilation airflow schedules, hearing/respiratory PPE selection, hygiene-grade auxiliary room sizing, EHS investment breakdowns, and `GB 30871` 6-step confined-space protocols.
- **Hidden Hazard Source Radar ([`hazard_inference.py`](src/ehs_eval/plugins/ohs_pre_eval/hazard_inference.py)) + [`GraphSanitizer`](src/ehs_eval/plugins/ohs_pre_eval/graph_sanitizer.py)**: Automatically penetrates parenthetical mixture ingredients, thermal/pyrolysis decomposition products, abnormal public utilities (e.g., RTO/incinerators/boilers), and confined-space maintenance trades so hidden toxins are caught at Stage 02.

### 3. 4-Layer Anti-Hallucination & Chief-Engineer De-AI-Slop Pipeline
Formal engineering prose passes through four progressive layers of constraint and verification:
1. **Slot-First Segmented Authoring ([`segmented_writer.py`](src/ehs_eval/authoring/segmented_writer.py))**: Follows exact regulatory TOC topology and target character budgets (160–300 chars for compliance tables vs. 600–1,100 chars for core unit-op causality), locking facts to `EngineeringVerdictCard` objects.
2. **Chief-Engineer Humanizer ([`humanizer.py`](src/ehs_eval/authoring/humanizer.py))**: Rotates 5 senior-engineer opening modes (forbidding repetitive legal boilerplate openings), detects `24` Chinese AI-slop tell patterns, applies deterministic surgical cleanup, and runs `verify_fact_and_certainty_lock` for zero-drift rollback guarantees.
3. **Hard Mechanical Gates (`G-01..G-14` & `CG-01..CG-07`)**: [`ReportAuditGate`](src/ehs_eval/authoring/audit_gate.py) (with deterministic self-healing), `WholeBookConsistencyGate`, [`ClaimGroundingGate`](src/ehs_eval/authoring/quality_gates.py), and `RenderedArtifactGate` inspect both prose and re-read rendered `.docx` artifacts.
4. **Decoupled Cross-Model Critics**: Optional independent [`FactAuditCritic`](src/ehs_eval/authoring/fact_critic.py) and streaming [`ExternalAuditor`](src/ehs_eval/authoring/external_auditor.py) inject the local OEL/standard whitelist prior to audit and deterministically verify `quote` anchors afterward.

<details>
<summary><b>Expand all 21 deterministic rules: <code>ReportAuditGate (G-01..G-14)</code> &amp; <code>ClaimGroundingGate (CG-01..CG-07)</code></b></summary>

**Section & Full-Book Compliance Gate (`ReportAuditGate` in [`audit_gate.py`](src/ehs_eval/authoring/audit_gate.py))**
- `G-01_PLACEHOLDER_LEAK`: Blocks residual sanitization placeholders `{{...}}`.
- `G-02_MARKDOWN_SYNTAX`: Blocks leaked `#` headers, `**bold**`, and pipe-table syntax in formal Word prose.
- `G-03_VAGUE_OR_GAP_TOKEN`: Forbids hand-waving table refs and bare `"待补充"` tokens inside prose.
- `G-04_DANGLING_TABLE_REF`: Enforces 100% closure on every `表X.Y-Z` citation against mounted deterministic tables.
- `G-05_REPEALED_STANDARD / UNVERIFIED_STANDARD`: Rejects superseded `GB` editions and unlisted standard codes against `standards_kb.sqlite`.
- `G-06_OUTDATED_REGULATION / RAW_FILENAME_LEAK`: Blocks repealed decree numbers and leaked `.pdf`/`.docx` disk filenames.
- `G-07_LOCKED_VALUE_DRIFT`: Prevents prose numbers from drifting from `EngineeringVerdictCard.locked_numbers`.
- `G-08_MISSING_MOUNTED_TABLE_REF`: Ensures every table mounted on a section is explicitly introduced in prose.
- `G-09_REGULATORY_CONCEPT_REDLINE / RISK_CLASS_CONFLICT`: Blocks abolished legal concepts (e.g., abolished 2021 risk tier / `GBZ 188—2025` removed optional items), vertical quotes, software jargon, and chapter risk-tier contradictions.
- `G-10_AI_SLOP_TELL`: Blocks hard AI clichés, lecture-style previews, and misused summary transitions.
- `G-11_FOREIGN_ENTITY_OR_CONTRADICTION`: Prevents cross-project entity hallucinations, fake confined-space carriers, and table-vs-prose contradictions.
- `G-12_ZERO_RECORD_FABRICATION`: Forbids inventing concrete measurement numbers when only qualitative compliance summaries exist.
- `G-13_PREEVAL_SELF_MEASUREMENT`: Blocks pre-evaluation reports from claiming *"on-site measurements of this unbuilt plant"*.
- `G-14_UNGROUNDED_NUMERIC`: Whitelists measured concentration/noise numbers strictly against the project graph + standards constants.

**Evidence-Grounding Gate (`ClaimGroundingGate` in [`quality_gates.py`](src/ehs_eval/authoring/quality_gates.py))**
- `CG-01_UNGROUNDED_HIGH_CONC`: Blocks claiming *"elevated / exceeding"* when all monitoring points are `< LOD`.
- `CG-02_UNGROUNDED_NOISE_BAND`: Blocks claiming an `80–85 dB(A)` cluster when max observed noise `< 80 dB(A)`.
- `CG-03_UNGROUNDED_MISSING_FACTOR`: Blocks claiming WBGT or respirable dust passed measurements when absent from datasets.
- `CG-04_UNBUILT_MEASURED`: Blocks claiming physical field distances/sampling points for unbuilt facilities in pre-eval mode.
- `CG-05_UNGROUNDED_EXAM_CLAIM`: Blocks extrapolating pre-employment / exit health exams or noise coverage not in source exam records.
- `CG-06_ZERO_RECORD_FABRICATION`: Blocks fabricating point measurement numbers in analogy sections (`3.3` / `4.3`) when raw records are empty.
- `CG-07_PREEVAL_SELF_MEASUREMENT`: Enforces strict distinction between analogous plant measurements and pre-evaluation field surveys.

</details>

### 4. 8-Step Honest-State React 18 Workbench & 3 `HTTP 409` Sign-Off Gates
Instead of misleading progress percentages, [`workflow_engine.py`](src/ehs_eval/web/workflow_engine.py) computes honest state enums (`DONE | ACTION_REQUIRED | LOCKED | BLOCKED_COMPANY | AUDIT_GAP`) across 8 concrete steps guarded by 3 non-bypassable sign-off gates (`frontend/`):
- **Gate 1 (Steps `S1` Intake & Conflict Arbitration)** -> freezes parsed intake & conflict rulings (or transitions to `BLOCKED_COMPANY` to export a client request sheet).
- **Gate 2 (Steps `S2` Scope Contract, `S3` Engineering Ledger, `S4` Tri-Color Hazard Funnel, `S5` Analogy & Health Exams, `S6` Hygiene Grade & CCPs)** -> generation returns `HTTP 409` until Gate 1 & Gate 2 are signed.
- **Gate 3 (Steps `S7` Segmented Editorial & Audit, `S8` Final Lock & Export)** -> formal filing `.docx` export returns `HTTP 409` while any `ReportAuditGate` violation remains or Gate 3 is unsigned.

### 5. Programmatic Process Diagrams, `.docx` Delivery & Full-Chain Audit Archive
- **Diagram Renderer ([`diagram_renderer.py`](src/ehs_eval/export/diagram_renderer.py))**: Programmatically draws evaluation/QC procedures, wind roses, unit-op process-hazard flowcharts, and plant zonation maps from `CanonicalProjectGraph`.
- **DOCX + 4-Layer Provenance Archive ([`docx_renderer.py`](src/ehs_eval/export/docx_renderer.py))**: Produces `GBZ/T 196—2025` compliant `.docx` documents alongside a companion `*_全链路数据溯源审计档案.md` provenance dossier; reusable review rules feed into [`experience_store.py`](src/ehs_eval/flywheel/experience_store.py).

---

## Repository Structure

| Path | Role |
| :--- | :--- |
| [`src/ehs_eval/domain/`](src/ehs_eval/domain/project_graph.py) | `CanonicalProjectGraph` & `TracedValue` Pydantic v2 domain graph |
| [`src/ehs_eval/ingestion/`](src/ehs_eval/ingestion/raw_pack_ingestor.py) | PDF / scanned Vision-OCR / DOCX / spreadsheet intake & reverse cleaning |
| [`src/ehs_eval/knowledge/`](src/ehs_eval/knowledge/repository.py) | Read-only SQLite standards & toxicology query layer (`27` tables, `14,970` rows) |
| [`src/ehs_eval/plugins/`](src/ehs_eval/plugins/protocol.py) | `GBZ/T 298` / `223` calculators, Hidden Hazard Radar, `GraphSanitizer` & 5 report plugins |
| [`src/ehs_eval/authoring/`](src/ehs_eval/authoring/segmented_writer.py) | Slot-first writer, 24-pattern Humanizer, `G-01..G-14`, `CG-01..CG-07` & cross-model Critics |
| [`src/ehs_eval/export/`](src/ehs_eval/export/docx_renderer.py) | Programmatic diagrams & standard-compliant `.docx` + full-chain audit archive |
| [`src/ehs_eval/web/`](src/ehs_eval/web/workflow_engine.py) & `frontend/` | FastAPI 8-step `HTTP 409` gate backend + React 18 / Tailwind / shadcn/ui workbench (`51` files) |
| `tests/` & `deploy/` | `30` regression/gate/E2E suites (`187` tests) + `Dockerfile`, `docker-compose.yml` & `Caddyfile` |

## Quickstart & Verification

```bash
# 1. Install dependencies and prepare environment config
uv sync --extra dev
cp .env.example .env

# 2. Launch integrated FastAPI + React SPA workbench (default http://127.0.0.1:8000)
uv run python scripts/run_workbench.py

# 3. Frontend typecheck & static bundle build (optional)
cd frontend && npm install && npm run typecheck && npm run build

# 4. Run full automated regression & gate test suites (187 tests)
uv run python -m unittest discover -s tests
```

> **Sanitization Notice**: This public repository contains the anonymized V2 engineering engine, reference schemas, and curated public standards knowledge base (`standards_kb.sqlite`). Proprietary client intake packages, original scanned documents, and internal legacy archives are excluded.
