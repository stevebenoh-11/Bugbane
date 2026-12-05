# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

Both frontends are web-first. The React dashboard is the full console. The Flutter companion is
served as Flutter web (behind Caddy at `/companion/` in the cloud) and on phones. It does not take
on native iOS or Android design language (decision D-086, confirmed during init).

## Users

**Primary: the TRIVORA 2026 judges.** They watch a rehearsed 7-minute live demo
(`docs/DEMO_SCRIPT.md`, BUILD_PLAN §11), often on a projector or shared screen. They have a few
seconds per screen to see that Sentinel detected the problem, understood it, acted safely and proved
the fix. Design decisions favour what reads at a glance from across a room and what lets the
presenter tell the story S1 → S5 → S8 → S7 → resilience → evaluation without a terminal.

**Narrative persona: the on-call SRE/operator.** Sentinel is pitched as their tool. It watches a
microservice system, raises one incident instead of a pile of alerts, explains the root cause with
evidence and asks them to approve risky actions. The dashboard must stay credible as a real
operator's console. The companion app is this persona's phone view: incidents, the PDSA timeline,
approvals and health.

Roles in the product: `viewer`, `operator` (can approve) and `admin` (can change the autonomy mode).
Per D-002 there is in practice one seeded admin user.

## Product Purpose

Sentinel is an AI-powered autonomous operations system. It closes the loop that monitoring
tools leave open: **detect → investigate → act → verify → learn**. It watches metrics, logs and
container events. It detects anomalies with explainable statistics and groups related alerts into
one incident. It finds the root cause with an LLM whose every claim is checked against stored
evidence. It fixes the problem only through catalog actions, verifies the fix against SLOs and
remembers what worked.

Success means two things. A full scenario run (S1 at minimum) can be followed from the UI alone,
and a judge leaves believing the tagline: "Monitoring tells you something broke. Sentinel fixes
it — safely — and proves it."

## Positioning

The gap table in BUILD_PLAN §3 (G1–G15) states it. These mechanisms are ones a neighbouring
product could not truthfully claim:

- **Closed loop, not diagnose-only:** it acts, verifies against an SLO window, undoes or tries
  the next plan when a fix fails, and escalates.
- **Grounded claims:** every RCA claim cites evidence IDs. The Grounding Verifier strips or
  penalises ungrounded claims, and the UI shows verified/unverified marks. Hypotheses carry
  calibrated confidence, and INCONCLUSIVE is an allowed answer.
- **Structural safety:** the LLM can only name `action_id`s from a fixed catalog. The Policy Engine
  decides, and a separate least-privilege Executor acts on HMAC-signed tickets. Risk tiers:
  T1 runs automatically when confidence ≥ 0.7 and no telemetry is quarantined. T2 always needs a
  human approval with a reason. T3 is forbidden.
- **Telemetry is untrusted:** injected log text is sanitised and quarantined, and S7 shows the
  attack being blocked live.
- **Degrades instead of failing:** with no LLM, Sentinel runs a deterministic RCA and shows a
  DEGRADED MODE banner.
- **Proof:** a built-in eval harness measures AI against a rules-only baseline. A tamper-evident,
  hash-chained audit log records every step.

## Operating Context

- **The demo:** the rehearsed 7-minute script. Run `make reset` beforehand, keep the cloud and
  local stacks both ready, and have a backup video. Scenarios S1–S9 are triggered from the Chaos
  Lab page. Each scenario is reproducible with one command.
- **The monitored system:** "ShopLite", a demo shop of FastAPI microservices on Docker Compose,
  with a load generator.
- **Dashboard pages:** Overview (KPI tiles, live Service Health Map, autonomy toggle, DEGRADED
  banner), Incidents, Incident detail (the main demo screen: timeline, agent trace, evidence,
  hypotheses, plan, approve/reject, verification chart, KB match, cost, report), Chaos Lab,
  Approvals, Security, Knowledge base, Evaluation, Audit log, Login.
- **Methodology framing:** AdoptionLab.AI (D-085, `docs/ADOPTION.md`). Each incident is one
  Plan-Do-Study-Act cycle, and timeline steps carry PDSA tags.
- **Updates:** live through WebSocket, with 5 s polling as the fallback.

## Capabilities and Constraints

- **Stack (existing):** React 19 + Vite + TypeScript strict + Tailwind, @xyflow/react for the
  dependency graph and Recharts for charts. The Flutter companion is a separate app. Both talk to
  one FastAPI API, and `docs/API.md` is frozen.
- **Demo reliability beats feature count** (golden rule 1). No UI change may make a demo moment less
  reliable.
- **No layout shift**, and everything is live.
- The Vitest and Playwright suites are part of the phase acceptance checks and must keep passing.
- **Terminology to keep:** incident, alert, evidence, hypothesis, grounded/verified claim,
  confidence, action plan, risk tier (T1/T2/T3), approval, verification, knowledge base
  (fingerprint), quarantine, DEGRADED MODE, autonomy mode, blast radius, PDSA.
- **Scope cuts in order** (D-002): Gemini/OpenAI providers → PDF report → Kubernetes adapter →
  Ask Sentinel chat → cost card → Playwright test → three roles → IsolationForest. Predictive OOM is
  never cut.

## Brand Commitments

- **Name:** Sentinel (Project Sentinel). The monitored demo app is "ShopLite".
- **Tagline and close:** "Monitoring tells you something broke. Sentinel fixes it — safely — and
  proves it." / "Detect. Understand. Heal. Verify. Learn."
- **Binding visual constraint from the build plan:** a dark ops-console theme with consistent
  severity colours.
- Built with the AdoptionLab.AI methodology. It is a methodology, not software, so do not imply
  an integration.

## Evidence on Hand

- Measured results come only from `make eval` → `eval/results/latest.json` → `docs/EVAL_REPORT.md`
  (generated, never hand-written). **No evaluation run has been recorded yet:** `eval/results/` is
  empty. Do not invent accuracy, MTTD/MTTR, hallucination-rate or cost figures anywhere in the UI or
  the docs.
- Scenario definitions and ground truth: `eval/scenarios.yaml`.
- UI audit history: `reports/playwright-test-report.log`.
- There are no customers, testimonials or production users. This is a hackathon prototype, so do not
  fabricate them.

## Product Principles

1. **The story must read in seconds.** Each demo moment (prediction, correlation, approval,
   self-correction, blocked attack, recovery, proof) has one obvious place on screen.
2. **Show the evidence, not just the answer.** Confidence, citations, verified/unverified marks
   and the audit trail are the product's argument. Never hide them behind the AI's conclusion.
3. **The human stays in control and can see that they are.** Approvals show evidence, blast radius,
   expected outcome and the rollback plan, so they are never a rubber stamp.
4. **Honest states over polished ones.** DEGRADED MODE, INCONCLUSIVE, failed verification and
   quarantined input are shown plainly. They are features, not embarrassments.
5. **Reliable on stage beats impressive in theory.**

## Accessibility & Inclusion

- WCAG 2.2 AA (confirmed during init).
- Severity, health and verification state must never rely on colour alone. Pair each with text,
  an icon or a shape, and make severity colours safe for colour-blind viewers.
- Text and UI contrast must stay legible on a projector, which lowers effective contrast.
- Respect `prefers-reduced-motion`. That covers the animated blast-radius path and live updates.
- The Flutter companion's web build turns on the semantics tree at start-up (DECISIONS, companion
  entry).
