---
name: ohs-engineering-humanizer
description: >-
  Chinese Engineering & Regulatory Report De-AI Humanizer Skill ("去AI味" 总工级技术公文润色与反模板化规范).
  Synthesizes blader/humanizer (Wikipedia Signs of AI Writing), op7418/Humanizer-zh (24 Chinese AI Writing
  Anti-Patterns), GB/T 9704 & GB/T 15834 Chinese official document rules, Claude Opus 5.5 external blind-audit
  anti-accounting/anti-spam guardrails, and empirical corpus linguistics from 3,091 real Senior Occupational
  Health Engineer paragraphs across 12 archival reports. Activate whenever authoring, refining, auditing, or
  building prompts/gates for Chinese engineering, EHS, EIA, safety, or regulatory evaluation reports.
---

# Chinese Engineering & Regulatory Report Humanizer Skill (`ohs-engineering-humanizer`)

## 1. Purpose & Empirical Grounding
Large Language Models exhibit unmistakable statistical habits ("AI味" / machine-generated slop) when drafting multi-chapter Chinese engineering reports: uniform 280-character paragraphs, repetitive section openings (`依据GBZ/T 196—2025……`), hollow significance inflation (`极大地提升了本质安全水平`), forced three-part parallelisms, lecture-style signposting (`首先、其次、值得注意的是、总而言之`), programmatic/accounting clichés (`账目守恒、双向锁定、核定为0套`), and mechanical verdict-tag spamming (`评价：符合。` repeated 70+ times).

Empirical analysis of **3,091 real human prose paragraphs across 12 archival occupational health reports** (reinforced by independent external expert blind audits) reveals sharp structural contrasts:
- **Paragraph Length Cadence**: Real engineers write with a median length of **90–145 Chinese characters**, alternating dense data-bearing analysis paragraphs (`140–230` chars) with natural declarative engineering conclusions—reserving explicit `评价：……` labels strictly for pure compliance-checklist section summaries (`≤ 5` occurrences across an entire report, never after every paragraph!).
- **Zero Slop & Zero Accounting Jargon**: Across 3,091 human paragraphs, occurrences of `值得注意的是` (`0`), `总而言之` (`0`), `赋能` (`0`), `全方位` (`0`), `至关重要` (`0`), `抓手` (`0`), `痛点` (`0`), `账目守恒` (`0`), `双向锁定` (`0`), `人均兼岗` (`0`), `未出现制度空转` (`0`), and `其次` (`0`) are literally **zero**; `不仅……而且/更` appears in `<0.3%` of paragraphs; `综上所述` appears in `<0.9%` (strictly reserved for final chapter conclusions).

---

## 2. Chinese Engineering AI-Writing Anti-Patterns (`Humanizer-zh` × `blader/humanizer` × Opus Blind-Audit Guardrails)

### Category A — Overgeneralized & Hollow Inflation (空洞拔高与假大空)
1. **Significance Inflation (意义拔高腔)**: Never write `具有深远意义`, `标志着本质安全迈上新台阶`, `为企业高质量发展保驾护航`, `筑牢职业健康防线`. State the physical or regulatory fact directly.
2. **Tail-Clause Results Fluff (`从而实现了……` 尾巴病)**: Strip trailing empty participial/result clauses such as `……，从而有效保障了劳动者的身心健康，实现了经济效益与社会效益的统一`. Stop immediately after the verifiable engineering outcome (`……，可将呼吸带苯乙烯浓度控制在 PC-TWA 20 mg/m³ 以下。`).
3. **Vague Attribution (模糊归因)**: Never write `相关研究表明`, `行业经验指出`, `专家普遍认为`. Cite the exact standard code + clause (`GBZ 1—2010 §6.1.3`), source document (`《可行性研究报告》第 4.2 节`), or monitoring table (`见表4.3-1`).
4. **Empty Laudatory Adjectives (无源夸赞词)**: Ban `卓越的`, `无与伦比的`, `极为先进的`, `高度完善的`, `全方位的`. Replace with concrete engineering descriptors (`全密闭管道泵送 + DCS 远传联锁`, `负压集尘罩控制风速 0.6 m/s`).
5. **Boilerplate Preamble Padding (空洞背景铺垫)**: Never open an engineering section with textbook definitions (`众所周知，噪声是工业生产中常见的物理有害因素……`). Open directly with the project's concrete workshops, equipment, or materials.
6. **Slogan Endings (口号式收尾)**: Never end sections with `持续推进长效机制建设` or `共同营造安全和谐的作业环境`. End with concrete compliance verdicts or actionable design parameters.

### Category B — AI Slop Vocabulary, Mechanical Connectors & Accounting Jargon (AI 标志词、机械路标与会计腔)
7. **High-Frequency AI Marker Words**: Ban `值得注意的是`, `需要指出的是`, `显而易见`, `毋庸置疑`, `不言而喻`, `至关重要`, `不可或缺`.
8. **Corporate / Internet Buzzwords**: Ban `赋能`, `抓手`, `闭环管理`(unless quoting an official system name), `痛点` (replace `产害痛点` / `风险痛点` with `关键产害环节` / `暴露薄弱点`), `深耕`, `多措并举`, `齐抓共管`, `织密扎牢`.
9. **Redundant Summary Fillers**: Ban `总而言之`, `归根结底`, `概括来说`, `一言以蔽之`. Restrict `综上所述` strictly to Chapter 12 overall conclusions (never at the end of every 3.x / 5.x / 6.x subsection!).
10. **Mechanical Enumerators**: Ban `首先……其次……再次……最后……` and `一方面……另一方面……` inside analytical prose. Let logical sequence (upstream -> reaction -> separation -> packaging, or source -> pathway -> receptor) carry the flow naturally.
11. **Synonym Cycling / Tautology**: Avoid padded doublets like `进行了全面细致的分析与详尽深入的核查` -> write `经核查`.
12. **Software / Pipeline & Accounting Jargon Leaks (反会计腔与程序拼接腔 — Opus 5.5 实战铁律！)**:
    - Never expose internal pipeline phrases (`本节已挂载`, `判定卡`, `系统推导`, `模型预测`, `字段缺失`, `隐蔽产害雷达`, `Brief-Scala`, `SSOT 定员产能守恒`, `主机设备处理本工序在用物料过程释放`, `原表纵向合并单元格`).
    - Strictly ban programmatic/accounting clichés: `账目守恒`, `严格守恒`, `核算账目`, `双向锁定`, `均已锁定`, `行业归类锁定`, `核定为0套`, `核定为0类`, `人均兼岗`, `未出现制度空转`.
    - Strictly control high-frequency repetition density: never repeat the 31-character boilerplate `"建设单位须在下阶段职业病防护设施设计专篇及施工图设计中予以明确并核算"` verbatim across a report (replace with concise context-specific phrasing at most once per section when needed), and prevent mechanical overuse of `"核定"` and `"预期符合"`.

### Category C — Robotic Structural Artifacts & Verdict Tag Spam (结构同质化与严禁刷屏“评价：”)
13. **Cross-Section Opener Homogenization (跨节首句千篇一律 — 头号整书 AI 痕迹！)**:
    - NEVER start consecutive sections or `>2` sections in the same chapter with `依据《……》规定……` or `根据 GBZ/T 196—2025……`.
    - Explicitly assign and rotate **5 distinct Senior Engineer Entry Modes** by section role:
      - **Mode 1 (工程实体直入)**: Start with concrete plant/building/equipment facts (`新建甲类合成车间设置 4 台 15 m³ 不锈钢反应釜……`).
      - **Mode 2 (工艺反应/操作直入)**: Start with process mechanics, temperature/pressure, or material transfer (`投料工序采用真空抽吸进料与螺旋密闭加料相结合的方式……`).
      - **Mode 3 (实测/类比数据直入)**: Start with monitoring or survey numbers (`类比现场共布设化学毒物检测点 18 个、噪声测量点 12 个（见表4.3-1）……`).
      - **Mode 4 (标准定量算账直入)**: Start with specific technical clause thresholds only in pure compliance-verdict sections (`对照 GBZ 1—2010 表 10，2 级卫生特征车间淋浴器按 6 人/个配置……`).
      - **Mode 5 (关键产害环节/异常场景直入)**: Start with the hazard mechanism or non-routine risk (`反应釜年度清釜、更换袋式除尘器滤袋及机泵拆检期间，设备内残存气相毒物易瞬间逸散……`).
14. **Negative Parallelisms (二分对立壳)**: Ban `不仅……更……`, `不是……而是……`, `与其说……不如说……`.
15. **Forced Rule of Three (强行三排比)**: Break robotic 4-character or 3-clause triads (`源头严防、过程严管、后果严惩`, `科学性、客观性、公正性`).
16. **Meta-Roadmap Announcements (讲义式预告)**: Ban `下面将从三个维度展开分析`, `本节重点探讨以下内容`, `接下来进一步阐述`.
17. **Paragraph Cadence WITHOUT Mechanical `"评价："` Spam (段落错落节奏与严禁机械刷屏“评价：”铁律！)**:
    - Vary paragraph length naturally (`90–220` chars), pairing technical analysis with concise declarative conclusions.
    - **NEVER append `"评价：……"` at the end of every paragraph or every section!** In particular, NEVER append `"评价：符合。"` to Chapter 11 supplementary recommendations (`补充建议`), hazard identification, process descriptions, or investment sections.
    - Across an entire multi-chapter report, explicit `"评价："` prefixes MUST be capped at **`≤ 5` occurrences total**, reserved strictly for pure compliance-checklist section summaries (`符合性评价`). If an LLM emits multiple `"评价："` tags in a section or places `"评价："` in non-checklist sections, strip the `"评价："` prefix back to a natural declarative sentence.
18. **Copula & Passive Evasion**: Prefer active, concrete engineering verbs (`设置`, `投加`, `泵送`, `捕集`, `联锁开启`, `折算`, `实测`, `校核`) over weak wrapper verbs (`进行……的处理`, `实现……的控制`, `予以落实`).

### Category D — Formatting & Typography Artifacts (公文排版与符号伪影)
19. **Em-Dash Abuse**: Do not chain `——` inside sentences for parenthetical remarks; use Chinese parentheses `（……）` or direct clauses.
20. **Inline Bold Subheaders in Prose**: Never emit Markdown `**1. 核心结论：**` bullets when continuous official report paragraphs (`仿宋_GB2312` 2-char indent) are required.
21. **Vertical Corner Quotes**: Never use `『』` or `「」` in horizontal Mainland Chinese engineering documents (`GB/T 15834—2011`); use curly double quotes `“”` and guillemets `《》`.
22. **Unformatted ASCII Scientific Units**: Always render proper superscripts/subscripts (`m³`, `m²`, `m³/h`, `mg/m³`, `Nm³/h`, `MPa`, `℃`) and clean standard footnote letters (`其他粉尘`, never `其他粉尘a`).
23. **Asymmetric Brackets**: Never mix half-width and full-width parentheses `(xxx）` or `（xxx)`.
24. **Chatbot Leftovers**: Zero conversational prefixes/suffixes (`好的，以下是改写后的内容：`).

---

## 3. Hard Guardrails: Universal Generality, Entity Whitelist & Fact Preservation
1. **100% Universal Industry Generality (零过拟合铁律)**:
   - Every rule, prompt, regex, and critic pass MUST work across **any industrial sector** (lithium batteries, semiconductors, PV silver paste, machinery/welding, metallurgy, fine chemicals, resins, fluorochemicals, pharmaceuticals, plastics, adhesives, textiles, power/utilities).
   - Never hardcode company names, local park names, or single-industry equipment assumptions into general templates. Derive all specifics strictly from the project's `CanonicalProjectGraph` and `EngineeringVerdictCard`.
2. **Flywheel Deep Masking & Project Entity Whitelist (`G-11` 防串味铁律)**:
   - Before injecting historical flywheel style exemplars into authoring prompts, mask all foreign administrative names (`[项目所在地]`), foreign heavy process/purification machines (`[主体设备]` / `[净化装置]`), and concrete numbers (`[N]`), paired with an explicit project entity boundary whitelist (locking plant address, civil construction mode, work shifts, process lines, top equipment, purification route, and valid confined-space carriers).
   - Block cross-industry foreign entity hallucinations (`涂布机`, `切粒机`, `破碎机`, `RRTO`, `储罐区`, `新建生产车间`, `相城区`, etc. when absent from `ReportEvaluationBundle`), pseudo-confined-space hallucinations (`恒温恒湿试验箱`, `手套箱`, `真空烘箱`, `鼓风干燥箱`, `马弗炉`, `配电柜` called `受限空间`), and table-prose compliance contradictions (claiming `全部符合` / `均落在限值区间` when mounted tables contain `不符合` or `偏低`).
3. **Strict Numerical & Table-Citation Lock (保事实铁律)**:
   - Never alter, round, or invent numbers, capacities, headcounts, CAS numbers, OEL values (`PC-TWA` / `PC-STEL` / `MAC`), `dB(A)` / `℃` readings, standard codes, or mounted table references (`见表X.Y-Z`).
4. **Epistemic Certainty Preservation (保确定度铁律)**:
   - When the source design document has not yet finalized a parameter (`待初步设计核定` / `拟设置`), preserve the conditional/advisory register concisely (`相关参数待下阶段职业病防护设施设计专篇细化明确`); never fabricate a verified measurement.

---

## 4. Two-Pass Execution Protocol (Author -> Anti-AI Chief-Engineer Audit)
When generating or polishing report prose:
1. **Pass 1 — Entity-Bounded & Section-Role Calibrated Authoring**:
   - Assign the section one of the **5 Entry Modes** based on its `section_code` so adjacent sections never share the same opening syntax.
   - Enforce the project's entity boundary whitelist and mask all foreign entities/numbers in flywheel style exemplars.
2. **Pass 2 — Deterministic + LLM Anti-AI & Entity-Boundary Gate (`G-10` + `G-11`)**:
   - Purge AI-slop phrases, accounting clichés, repetitive follow-up boilerplate, and excess `"评价："` tags (`≤ 5` whole-report cap), while intercepting any foreign entity hallucination or table-prose contradiction with `0` drift on locked numbers and `见表X.Y-Z` citations.
