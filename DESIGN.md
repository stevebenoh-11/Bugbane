---
name: Sentinel
description: Dark ops console for an autonomous operations system — detect, understand, heal, verify, learn.
colors:
  midnight-floor: "#0b0f17"
  console-slate: "#121826"
  raised-slate: "#182033"
  hairline: "#243049"
  readout-white: "#dbe3f0"
  dim-label: "#8592a8"
  signal-blue: "#4c9eff"
  all-clear-green: "#2fbf71"
  standby-amber: "#e8a93a"
  alarm-red: "#ef4f5f"
  sev-critical: "#ef4f5f"
  sev-high: "#f0803c"
  sev-medium: "#e8c23a"
  sev-low: "#5aa9e6"
  study-violet: "#b392f0"
  ink-on-blue: "#06101f"
  ink-on-green: "#04140b"
  ink-on-amber: "#1a1204"
typography:
  headline:
    fontFamily: "Inter, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"
    fontSize: "20px"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "0.01em"
  metric:
    fontFamily: "Inter, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"
    fontSize: "24px"
    fontWeight: 650
    fontFeature: "'tnum'"
  title:
    fontFamily: "Inter, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"
    fontSize: "14px"
    fontWeight: 600
    letterSpacing: "0.01em"
  body:
    fontFamily: "Inter, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.45
  label:
    fontFamily: "Inter, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"
    fontSize: "11px"
    fontWeight: 600
    letterSpacing: "0.07em"
  mono:
    fontFamily: "ui-monospace, 'SFMono-Regular', 'JetBrains Mono', Menlo, Consolas, monospace"
    fontSize: "12px"
    fontWeight: 400
rounded:
  tag: "4px"
  control: "6px"
  panel: "8px"
  dialog: "12px"
  pill: "999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  card: "14px"
  lg: "16px"
  page: "20px"
components:
  button:
    backgroundColor: "{colors.raised-slate}"
    textColor: "{colors.readout-white}"
    rounded: "{rounded.control}"
    padding: "0 14px"
    height: "32px"
  button-primary:
    backgroundColor: "{colors.signal-blue}"
    textColor: "{colors.ink-on-blue}"
    rounded: "{rounded.control}"
    padding: "0 14px"
    height: "32px"
  button-ok:
    backgroundColor: "{colors.all-clear-green}"
    textColor: "{colors.ink-on-green}"
    rounded: "{rounded.control}"
    padding: "0 14px"
    height: "32px"
  button-danger:
    textColor: "{colors.alarm-red}"
    rounded: "{rounded.control}"
    padding: "0 14px"
    height: "32px"
  button-sm:
    rounded: "{rounded.control}"
    padding: "0 10px"
    height: "26px"
  input:
    backgroundColor: "{colors.midnight-floor}"
    textColor: "{colors.readout-white}"
    rounded: "{rounded.control}"
    padding: "6px 10px"
  card:
    backgroundColor: "{colors.console-slate}"
    textColor: "{colors.readout-white}"
    rounded: "{rounded.panel}"
    padding: "14px"
  kpi-tile:
    backgroundColor: "{colors.console-slate}"
    rounded: "{rounded.panel}"
    padding: "12px 14px"
  badge:
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    padding: "1px 8px"
  chip:
    backgroundColor: "{colors.raised-slate}"
    textColor: "{colors.readout-white}"
    typography: "{typography.mono}"
    rounded: "{rounded.tag}"
    padding: "1px 7px"
  filter-pill:
    textColor: "{colors.dim-label}"
    rounded: "{rounded.pill}"
    padding: "0 12px"
    height: "28px"
  nav-item:
    textColor: "{colors.dim-label}"
    rounded: "{rounded.control}"
    padding: "8px 12px"
  nav-item-active:
    backgroundColor: "{colors.raised-slate}"
    textColor: "{colors.readout-white}"
    rounded: "{rounded.control}"
    padding: "8px 12px"
---

# Design System: Sentinel

## Overview

**Creative North Star: "The Night-Shift Console"**

Sentinel looks like a control room at 3 a.m.: dark, still and orderly. Nothing competes for
attention until something needs it. The resting state is a near-black floor with slate panels,
hairline borders and small, dim uppercase labels. Colour is held back on purpose. When red or
amber appears, it means something, and a room of judges or a tired operator sees it at once.
The mood is calm, precise and quietly alarming.

Density is that of an engineer's instrument: 14px body text, tabular numerals, compact 8–16px
gaps, and a fixed shell (sidebar plus top bar) that never moves when data arrives. Hierarchy comes
from position, weight and tone rather than size. Only page headlines (20px) and metric readouts
(24px) rise above body text. The one theme is dark, declared with `color-scheme: dark`.

The console stays out of fashion's way. No neon terminals, no marketing gradients, no rainbow
chart walls. Every hue on screen does one of two jobs: it reports a state or marks the next action.

**Key Characteristics:**
- Near-black floor, two slate panel tones, hairline borders: depth by tone, not shadow.
- Colour is semantic only: blue = act/current, green = all clear, amber = standby/needs a human,
  red = alarm.
- Small uppercase tracked labels over large tabular readouts.
- A fixed shell with no layout shift. Live data updates in place.
- Monospace for identifiers (incident IDs, evidence IDs, scenario codes, diffs).

## Colors

A muted navy-black base with one action blue and a four-step status scale. Every value lives in a
CSS variable in `dashboard/src/index.css`. The Flutter companion mirrors the same values in
`companion/lib/main.dart` and `widgets.dart`.

### Primary
- **Signal Blue**: the one action and "current" colour. It fills the primary button, the active
  segmented option, the focus outline, links, the current timeline stage, the active nav marker
  (a 3px inset bar), confidence bars below their tone thresholds, and scenario codes. On a solid
  blue fill, the text is **Ink on Blue**.

### Secondary (status scale)
- **All-Clear Green**: healthy nodes, resolved and approved states, verified claims (✓), completed
  timeline stages, the T1 tier, and confidence ≥ 70%.
- **Standby Amber**: degraded nodes, items awaiting approval or a human, the T2 tier, the
  predicted-exhaustion banner, the nav count pill (with **Ink on Amber** text), and confidence
  ≥ 50%.
- **Alarm Red**: down nodes, the blast radius, escalated or failed states, ungrounded claims
  (struck through), quarantined evidence (dashed border), the T3 tier, error banners, and the
  danger button outline.

### Tertiary
- **Severity scale**: critical (= Alarm Red), high (orange `sev-high`), medium (yellow
  `sev-medium`), low (sky `sev-low`). These are used only on severity badges. Anomaly severities
  map onto the same scale (warning → medium, info → low).
- **Study Violet**: used only on the PDSA "Study" tag (Plan = blue, Do = amber, Study = violet,
  Act = green). It is hard-coded in `incident.css` rather than held in a variable.

### Neutral
- **Midnight Floor**: the page background, input fields, and the Service Health Map canvas.
- **Console Slate**: the base surface for cards, KPI tiles, sidebar and table headers.
- **Raised Slate**: one step up. Hover rows, the active nav item, buttons, chips, and nested
  items (evidence, hypotheses, plans, scenarios).
- **Hairline**: every border and divider, plus the confidence-bar track.
- **Readout White**: primary text (about 13.7:1 on Console Slate).
- **Dim Label**: labels, metadata, timestamps and inactive nav (about 5.6:1 on Console Slate).

### Named Rules
**The Status-Only Colour Rule.** Hue on screen means state or the next action. If a colour cannot
answer "what state is this?", it does not belong. Decorative colour is never allowed.

**The Never-Colour-Alone Rule.** Every coloured state also carries text, a glyph or a shape:
severity badges print the word, claims carry ✓/✗ and strike-through, quarantined evidence uses a
dashed border, and down nodes get a ring. Medium severity (`sev-medium`) and Standby Amber are
nearly the same hue, so the label must always be present.

**The Tint-Not-Fill Rule.** Status badges, banners and flags use the status colour as text and
border over a 10–14% tint of the same colour. Solid fills are reserved for decisive buttons
(Primary, OK), the active segmented option and the nav count pill.

## Typography

**Display Font:** none (the console has no display tier)
**Body Font:** Inter, declared with a system-ui fallback chain (system-ui, -apple-system, Segoe UI,
Roboto, sans-serif)
**Label/Mono Font:** ui-monospace stack (SFMono-Regular, JetBrains Mono, Menlo, Consolas)

**Character:** a neutral grotesk for readouts and a system monospace for anything you might copy
or compare (IDs, diffs, payloads). The pairing says *instrument*, not *brand*.

Inter is declared but not bundled or loaded in the dashboard (`index.html` links no font), so the
dashboard renders in each machine's system UI face. The Flutter companion bundles Inter and
JetBrains Mono (D-089) and takes every token from `companion/lib/theme.dart`; on a phone its body
role steps up to 15px and its card titles to 16px.

### Hierarchy
- **Headline** (600, 20px, 1.3): page titles and the incident title. The only large text besides
  metrics.
- **Metric** (650, 24px, tabular numerals): KPI tile values. The cost card uses 22px, and the
  prediction headline is 15px at 650.
- **Title** (600, 14px): section titles (`h2`) and service node names (13px at 650).
- **Card heading** (600, 13px, uppercase, 0.06em tracking, Dim Label): card headers. Quiet by
  design: the content is the headline, not the frame.
- **Body** (400, 14px, 1.45): default text. Dense panels drop to 13px (timeline, hypotheses,
  evidence summaries), and metadata drops to 12px.
- **Label** (600, 11px, uppercase, 0.06–0.07em tracking, Dim Label): KPI labels, table headers,
  definition-list terms and badges. The PDSA tags go down to 10px.
- **Mono** (12px): IDs, evidence references, diff before/after, code and payload `pre` (11px).

### Named Rules
**The Tabular Numbers Rule.** Every number that updates live (KPIs, counts, countdowns, fact
values, bar labels, priority scores) uses `font-variant-numeric: tabular-nums`, so digits never
jitter as they change.

**The Quiet Frame Rule.** Frame text (card headings, labels, column headers) is small, uppercase
and dim. Data text is larger and bright. Never invert this.

## Layout

There is a fixed application shell: a 216px sidebar (`--sidebar-w`) on the left and a 56px top bar
(`--topbar-h`) that is translucent (92% Midnight Floor with a 6px backdrop blur). The main content
scrolls beneath the top bar with 16px top and 20px side padding. Pages stack as a vertical flex
column with a 16px gap.

Grids are plain CSS grid with a 16px gap: two-column, three-column, and a 2:1 "main + side" split.
KPIs sit in a six-across row (four-across variant) with a 12px gap and a minimum tile height of
92px. The incident page uses its own grid: a flexible main column plus a 300–380px sticky side
column, with 12px gaps. That side column falls back to one column below 1100px.

Spacing steps observed: 4, 6, 8, 10, 12, 14, 16, 20px. The working rhythm is 8 (inside
components), 12 (between related blocks) and 16 (between sections). Card bodies pad 14px, and card
headers have a 44px minimum height.

Responsive behaviour: desktop-first with `body { min-width: 960px }`. Below 960px the sidebar
becomes a horizontally scrolling nav strip, the top bar wraps, and all grids stack to one column.
KPIs go two-across, and wide cards scroll inside themselves instead of the page.

**The No-Shift Rule.** Live updates never move layout. The shell is fixed, skeletons reserve
height, KPI tiles hold a minimum height, and form error lines keep a 16px minimum height even when
empty.

## Elevation & Depth

The system is flat. Depth comes from three tonal steps: Midnight Floor → Console Slate → Raised
Slate. Borders are hairlines. Nothing is lifted at rest.

### Shadow Vocabulary
- **Trouble ring** (`box-shadow: 0 0 0 4px rgba(239, 79, 95, 0.2)`): a down service node. The
  blast-radius variant is 0.35 alpha.
- **Healthy halo** (`box-shadow: 0 0 0 3px rgba(47, 191, 113, 0.18)`): the green status dot only.
- **Active marker** (`box-shadow: inset 3px 0 0 #4c9eff`): the active nav item. This is a marker,
  not elevation.
- **Overlay drop** (`box-shadow: 0 8px 24px rgb(0 0 0 / 45%)`): the priority-score explanation
  tooltip. It is the only floating layer.

### Named Rules
**The Glow-Means-Trouble Rule.** Surfaces are flat. A ring or glow appears only to flag state (a
down node, the blast radius, a healthy pulse), never for decoration or hover. The tooltip's drop
shadow is the single exception, and only because it floats.

## Shapes

Gently rounded, never soft. A clear radius ladder ties corner size to role:
- **Tag** (4px): chips, PDSA tags, flags, and skeleton lines.
- **Control** (6px): buttons, inputs, nav items, segmented groups, and nested items (evidence,
  hypotheses, plans).
- **Panel** (8px, `--radius`): cards, KPI tiles, banners, service nodes and scenario tiles.
- **Dialog** (12px): the login card only.
- **Pill** (999px): status badges and filter pills.

Borders are 1px hairlines everywhere. The exceptions carry meaning: 2px service-node borders take
the health colour, quarantined evidence gets a dashed red border, and a pending approval gets an
amber border or outline. Status dots are 9px circles, and timeline stage dots are 14px circles
joined by a 2px rail.

## Components

Quiet instruments: flat, bordered and low-contrast at rest. Solid fill is reserved for the one
decisive action on screen.

### Buttons
- **Shape:** control radius (6px), 32px tall, 14px side padding, weight 550.
- **Default:** Raised Slate fill, hairline border, Readout White text.
- **Primary:** solid Signal Blue with Ink on Blue text, for the single decisive action (sign in,
  trigger, submit).
- **OK:** solid All-Clear Green with Ink on Green text (approve).
- **Danger:** transparent with an Alarm Red border and text (reject, destructive). It is never a
  solid red fill.
- **Hover / Focus:** hover changes only the border to Signal Blue. Focus shows a 2px Signal Blue
  outline at 1px offset. Disabled buttons drop to 45% opacity with a not-allowed cursor.
- **Small:** 26px tall, 10px padding, 12px text.
- **Segmented control:** buttons joined in a bordered 6px group, 28px tall, 12px uppercase 600.
  The "on" segment is solid Signal Blue. It is used for the autonomy mode toggle.

### Chips
- **Badge (status pill):** pill radius, 11px uppercase 600 text with 0.03em tracking, a 1px
  `currentColor` border over a 10–12% tint (The Tint-Not-Fill Rule). Variants are the severity
  scale, ok/warn/bad/accent tones and muted. Severity, state and tier badges are separate
  components that share this look.
- **Chip (identifier):** 4px radius, Raised Slate fill, hairline border, 11px mono text. The bad
  variant has a red border and text.
- **Filter pill:** pill radius, 28px tall, transparent with a hairline border and dim text. When
  on, it has a Signal Blue border, bright text and a 12% blue tint.

### Cards / Containers
- **Corner Style:** panel radius (8px).
- **Background:** Console Slate. Nested items inside use Raised Slate.
- **Shadow Strategy:** none (see Elevation & Depth).
- **Border:** 1px Hairline. The header is separated by a hairline bottom border.
- **Internal Padding:** 14px. The header is at least 44px tall with 8px × 14px padding. The
  "flush" variant drops body padding for tables and the health map.
- **KPI tile:** a card without a header. An 11px uppercase label, a 24px tabular value and an 11px
  dim sub-line, at least 92px tall.

### Inputs / Fields
- **Style:** Midnight Floor fill (darker than its panel, so it reads as a well), 1px Hairline
  border, 6px radius, 6px × 10px padding, inherited font.
- **Focus:** a 2px Signal Blue outline at 1px offset.
- **Error:** the border turns Alarm Red (`aria-invalid`). A 12px red message sits in a line
  reserved at 16px minimum height.
- **Field label:** a 12px dim label stacked 4px above the control.

### Navigation
- **Sidebar:** Console Slate, hairline right border. The brand row at the top matches the top
  bar's height: 700 weight, 0.08em tracking, with a 22px brand mark.
- **Items:** 8px × 12px padding, 6px radius, weight 500, Dim Label colour. Hover moves to a Raised
  Slate fill with bright text. The active item has a Raised Slate fill, bright text and a 3px
  Signal Blue inset bar on its left edge.
- **Count pill:** solid Standby Amber with dark text, 11px at 700 (the pending-approvals count).
- **Mobile:** below 960px the sidebar becomes a horizontally scrolling strip and the footer hides.

### Banners
A full-width, 8px-radius strip with 10px × 14px padding and a status-tinted border plus 10–12%
fill (bad, warn and info variants), with a tracked `strong` lead word. It carries DEGRADED MODE,
predicted exhaustion and errors. The error banner leads with the error code in red mono.

### Service Health Map (signature)
A React Flow graph on Midnight Floor. Each service is a 172px Console Slate node with a 2px border
in its health colour (green healthy, amber degraded, red down plus the trouble ring). A blast
radius gets a stronger red ring. Each node shows its name (13px at 650) and a mono metadata line.
Edge labels are 10px dim. A small legend sits in the card header.

### Incident Timeline (signature)
A horizontal stage rail: 14px dots joined by a 2px line. Done stages are green, the current stage
is Signal Blue with a 1.4s pulse (switched off under `prefers-reduced-motion`), and a failed stage
is red. Below the rail sits an event list on a five-column grid: icon, PDSA tag, kind, message,
timestamp. PDSA tags are 10px uppercase on a 14% tint of their stage colour.

### Confidence Bar
A 6px track (Raised Slate with a hairline border) holding a fill that is green at ≥ 70%, amber at
≥ 50% and red below. A right-aligned 12px tabular percentage sits beside it, and it is exposed as
`role="meter"`. The fill animates its width over 0.3s.

## Do's and Don'ts

### Do:
- **Do** take every colour from the CSS variables in `dashboard/src/index.css`. Add a variable
  before adding a hue.
- **Do** pair every status colour with a word, glyph or shape (The Never-Colour-Alone Rule).
- **Do** use the 10–14% tint plus a `currentColor` border for status indicators, and keep solid
  fills for the one decisive action.
- **Do** set `tabular-nums` on any number that updates live.
- **Do** reserve height for anything that loads or updates (skeletons, KPI minimum height, error
  lines). Live data must not move layout.
- **Do** put identifiers (incident, evidence, action and scenario IDs) in the mono stack.
- **Do** wrap every looping animation in `prefers-reduced-motion: reduce`. The current-stage
  pulse does this, but the status-dot pulse, spinner and skeleton shimmer do not yet.
- **Do** change a colour in both places at once: `dashboard/src/index.css` and the companion's
  `SentinelTokens` in `companion/lib/theme.dart` (the only file there allowed to hold a colour).

### Don't:
- **Don't** use neon cyberpunk or hacker-movie styling: no green-on-black terminals, scanlines or
  glitch effects.
- **Don't** use generic SaaS gradients or glassmorphism cards in the console. The existing
  exceptions (the blue-to-green brand-mark gradient, the radial glow behind the login card, and
  the top bar's backdrop blur) are not precedents.
- **Don't** build Grafana-style rainbow panels. Charts use Dim Label for "before" and Signal Blue
  for "after", and status colours only where they carry status.
- **Don't** add drop shadows to cards or buttons. A glow or ring means trouble (The
  Glow-Means-Trouble Rule).
- **Don't** use a solid red fill. Alarm Red appears as text, a border, a ring or a tint.
- **Don't** add a second button style. `incident.css` already duplicates `.btn` as `.inc-btn`
  with hard-coded radii and `ui-monospace`. Converge on the shared `.btn` and `var(--mono)`
  instead of extending it.
- **Don't** rely on Hairline (about 1.4:1 against the floor) as the only boundary of an
  interactive control. A field or button must also be identifiable by its fill, label or focus
  ring, to stay within WCAG 2.2 AA non-text contrast.
