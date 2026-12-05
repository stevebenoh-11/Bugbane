# Requirements matrix

Every requirement in the problem statement mapped to a feature and a demo moment. The **Status** and
**Code** columns are filled in as phases complete (links must resolve before submission).

| PDF § | Requirement | Sentinel feature | Proven in demo by | Status | Code |
|---|---|---|---|---|---|
| 3.1 | Monitor health, logs, metrics, events; availability, latency, resources; status display; unusual changes | Collectors (Prometheus + Docker stats/logs/events), Service Health Map | Live dashboard + dependency graph | collection + API done (Phase 2); dashboard Phase 7 | [collectors/](../sentinel_brain/collectors/), [correlation/graph.py](../sentinel_brain/correlation/graph.py), `make verify-telemetry` |
| 3.2 | AI/statistical anomaly detection; traffic, spikes, latency, failures; meaningful alerts; normal vs critical | EWMA z-score + IsolationForest + SLO burn rate + persistence filter; Drain3 log anomaly | S9 noise scenario → no incident; S1–S6 → incidents | detection done (Phase 3; IsolationForest deferred, D-037) | [detection/](../sentinel_brain/detection/), `make verify-incidents` |
| 3.3 | RCA from logs/metrics/events; dependencies; alert correlation; evidence-backed explanations | Correlator (time + graph), Investigator agent (bounded tool loop), Grounding Verifier | S5: 3 alerts → 1 incident, root = inventory | correlation + root candidates (Phase 3); evidence pre-collection, Investigator, LLM RCA, Grounding Verifier, fallback done (Phase 4) | [correlation/](../sentinel_brain/correlation/), [investigation/](../sentinel_brain/investigation/), [agents/investigation.py](../sentinel_brain/agents/investigation.py), `make verify-rca` |
| 3.4 | Recommend actions; remediation workflows; controlled execution; records; human approval | Action Catalog + Policy Engine (risk tiers) + Executor + Approval UI + audit log | S3 rollback needs approval | planned | |
| 3.5 | Verify recovery; post-fix monitoring; detect failure; alternative strategy; history | Verifier (SLO stability window) + auto-undo + next-best plan + incident history | S8: restart fails → rollback succeeds | planned | |
| 3.6 | Dashboard: incidents, alerts, health, RCA, actions, timelines, reports | React dashboard, incident timeline, agent trace, Markdown/PDF report | Whole demo | planned | |
| 4 | Predictive, log analysis, multi-agent, dependency map, self-healing, prioritization, cost, knowledge base | All implemented (Phase 9 + Phase 6) | S1 predictive OOM, KB reuse on 2nd run | planned | |
| 4.1 | Self-healing challenge: detect → investigate → cause → recommend → execute → verify → record | Full closed loop | S1 (exact PDF example scenario) | planned | |
| 5.1 | Meaningful GenAI, explain models, evaluation of AI outputs, responsible handling, no unsafe destructive actions | LLM in RCA/planning/reports; Eval Harness; injection defense; tiers | `make eval` report + S7 attack blocked | LLM layer, grounding, untrusted-telemetry wrapping, fallback, cost meter done (Phase 4); eval Phase 10 | [llm/](../sentinel_brain/llm/), [AI_IMPLEMENTATION.md](AI_IMPLEMENTATION.md) |
| 5.2 | Cloud deploy, architecture, reliability/scalability, cost, handling failures | Cloud VM deploy, Sentinel self-healing (kill brain mid-incident → resumes) | Live cloud URL + resilience demo | planned | |
| 6 | Prototype, cloud, architecture doc, AI doc, reproducible demo, source + setup | `docs/` set + `make demo` | Submission | planned | |
| 7 | Disclose components, safeguards | `docs/DISCLOSURE.md`, policy tiers | Submission | started | [DISCLOSURE.md](DISCLOSURE.md) |
