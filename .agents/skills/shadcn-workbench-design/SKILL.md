---
name: shadcn-workbench-design
description: >-
  Desktop-grade UI/UX architecture, shadcn/ui + Radix UI primitive composition,
  Anthropic frontend-design editorial aesthetics, and Vercel Web Interface Guidelines (WIG)
  audit rules for complex regulatory, document-authoring, and data-dense B2B workbenches.
  Activate whenever building, refactoring, or auditing frontend components, layouts, tables,
  forms, modals, command palettes, or typography.
---

# Desktop Workbench Design & Engineering Skill (`shadcn/ui` + Editorial Studio + Vercel WIG)

## 1. Aesthetic Direction & Anti-Slop Mandate (`frontend-design`)
- **Zero Generic AI Slop**: Never use purple-blue SaaS gradients, oversized rounded-3xl marketing cards, decorative emojis as icons, or loud rainbow badge soup.
- **Quiet Regulatory Editorial Studio**:
  - **95% Crisp Neutral / 5% High-Signal**: Monochrome zinc/slate structural surfaces (`#FAFAFA` canvas, `#FFFFFF` elevated paper/sheets, `1px` crisp `#E4E4E7` borders) paired with strictly semantic 6px status dots and hairline accents (Royal Ink `#2563EB` for verified standards/sources, Amber `#D97706` for design advisories, Emerald `#059669` for passed gates, Rose `#DC2626` for hard audit violations).
  - **Dual-Register Typography**: Crisp geometric sans (`PingFang SC` / `Noto Sans SC` / `-apple-system`) for chrome, controls, and dense tables; authoritative print serif (`Songti SC` / `Noto Serif SC`) for A4 regulatory document sheets (`max-width: 800px`, `line-height: 1.85`, `2em` paragraph indent); monospace + `font-variant-numeric: tabular-nums` for every number, code, CAS, standard clause, count, and metric column.
  - **Motion with Purpose**: Use Radix `data-[state=open]` / `data-[state=closed]` `tailwindcss-animate` micro-transitions (`120ms–180ms` ease-out) on dialogs, sheets, popovers, and dropdowns; respect `prefers-reduced-motion: reduce`.

## 2. Mature Component System Discipline (`shadcn/ui` + Radix UI)
- **Never Hand-Roll Raw Primitives**:
  - Selectors -> `@radix-ui/react-select` or `@radix-ui/react-dropdown-menu` (never raw `<select>`).
  - Modals & Drawers -> `@radix-ui/react-dialog` (`Dialog` and `Sheet` with focus trap, Escape dismissal, backdrop fade).
  - Segmented Controls & View Switchers -> `@radix-ui/react-tabs`.
  - Hover Details & Evidence Cards -> `@radix-ui/react-hover-card` / `@radix-ui/react-popover` / `@radix-ui/react-tooltip` (never rely solely on browser `title=""`).
  - Global Navigation & Search -> `cmdk` (`CommandDialog` bound to `⌘K` / `Ctrl+K`).
  - Split Workspaces -> `react-resizable-panels` (`ResizablePanelGroup` with `autoSaveId` and visible hover resize handle).
  - Notifications -> `sonner` (`Toaster` with crisp semantic icons).
  - Icons -> `lucide-react` (`14px`–`16px`, `strokeWidth={1.75}`).
- **Token & Sizing Uniformity**:
  - Control heights must strictly align on a 4px grid: `h-7` (`28px`, compact toolbar/pill), `h-8` (`32px`, default workbench control), `h-9` (`36px`, primary dialog input/CTA).
  - Border radius hierarchy: outer panels/dialogs `rounded-lg` (`8px`), buttons/inputs/selects `rounded-md` (`6px`), compact tags/tokens `rounded` (`4px`–`5px`).

## 3. Vercel Web Interface Guidelines (WIG) Mandatory Checklist
1. **URL Reflects UI State**: Active project, active stage, and active document section MUST synchronize bidirectionally with URL query parameters (`history.replaceState` + `popstate`) so `F5` refresh and shared links preserve exact context.
2. **Keyboard & Focus Excellence**:
   - Every interactive control uses `focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1` (never `:focus` rings on mouse click, never `outline: none` without replacement).
   - Provide `⌘K` / `Ctrl+K` Command Palette and non-intrusive single-key navigation (`[` / `]` for prev/next section when focus is outside inputs).
   - Sticky headers/footers (`48px`) must never obscure focused elements (`scroll-margin-top` / `scroll-margin-bottom`).
3. **Dense Data Tables & Split Panes**:
   - All numeric/code cells apply `tabular-nums`.
   - Wide tables live inside horizontal scroll containers with sticky headers (`sticky top-0 z-10`) and subtle horizontal overflow handling so columns never clip invisibly.
4. **Destructive & AI-Mutating Actions**:
   - AI text rewrites must provide **Inline Track-Changes Diff (`del` vs `ins`)** with explicit **Accept / Revert** actions so reviewers never lose sight of deterministic numbers or prior wording.
   - Async buttons show inline spinner + disabled state to prevent double-submit (`submitting` guard).
