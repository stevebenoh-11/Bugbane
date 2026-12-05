import 'package:flutter/material.dart';

import '../api.dart';
import '../logic.dart';
import '../models.dart';
import '../widgets.dart';

/// One incident: header, PDSA-tagged timeline, hypotheses with grounded claims, plan, actions,
/// evidence. Read-only; approvals are decided on the Approvals tab.
class IncidentScreen extends StatelessWidget {
  const IncidentScreen({super.key, required this.api, required this.id});

  final SentinelApi api;
  final String id;

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(id)),
        body: Refreshing<IncidentDetail>(
          load: () => api.incident(id),
          every: const Duration(seconds: 5),
          builder: (context, d, _) => ListView(
            padding: const EdgeInsets.only(bottom: 24),
            children: [
              _Header(d),
              _Section('Timeline', [for (final e in d.timeline) TimelineRow(e)]),
              _Section('Root-cause hypotheses', [for (final h in d.hypotheses.take(3)) _HypothesisView(h)],
                  empty: 'No diagnosis yet.'),
              _Section('Action plan', [for (final p in d.plans) _PlanView(p)], empty: 'No plan yet.'),
              _Section('Actions', [for (final a in d.actions) _ActionRow(a)], empty: 'No actions yet.'),
              _Section('Evidence (${d.evidence.length})', [for (final e in d.evidence) _EvidenceRow(e)],
                  empty: 'No evidence yet.'),
            ],
          ),
        ),
      );
}

class _Header extends StatelessWidget {
  const _Header(this.d);

  final IncidentDetail d;

  @override
  Widget build(BuildContext context) {
    final s = d.summary;
    return Semantics(
      container: true, // the header is its own group, not merged with the sections below
      child: Card(
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(s.title, style: Theme.of(context).textTheme.titleLarge),
              const SizedBox(height: 8),
              Wrap(spacing: 6, runSpacing: 6, children: [
                Tag(s.severity, color: severityColor(s.severity)),
                Tag(s.state.replaceAll('_', ' '), color: stateColor(s.state)),
                if (s.degradedMode) const Tag('degraded mode', color: warnColor),
                if (s.securityFlag) const Tag('security flag', color: badColor, filled: true),
              ]),
              const SizedBox(height: 10),
              Wrap(spacing: 18, runSpacing: 8, children: [
                _Fact('Root service', s.rootService ?? '—'),
                _Fact('Category', (s.category ?? '—').replaceAll('_', ' ')),
                _Fact('Confidence', percent(s.confidence)),
                _Fact('Priority', s.priorityScore?.round().toString() ?? '—'),
                _Fact('Opened', relativeTime(s.openedAt)),
                _Fact('Affected', s.affectedServices.isEmpty ? '—' : s.affectedServices.join(', ')),
              ]),
            ],
          ),
        ),
      ),
    );
  }
}

class _Fact extends StatelessWidget {
  const _Fact(this.label, this.value);

  final String label;
  final String value;

  @override
  Widget build(BuildContext context) => Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          Text(label.toUpperCase(), style: const TextStyle(color: mutedColor, fontSize: 10, letterSpacing: 0.5)),
          Text(value),
        ],
      );
}

class _Section extends StatelessWidget {
  const _Section(this.title, this.children, {this.empty});

  final String title;
  final List<Widget> children;
  final String? empty;

  @override
  Widget build(BuildContext context) => Semantics(
        // One accessibility container per section, with a real heading, so a screen reader can
        // jump between sections instead of hearing the whole page as one block.
        container: true,
        child: Card(
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Semantics(
                  // Its own node: a header flag on the section itself makes Flutter web render the
                  // whole section as one <header> landmark instead of a heading.
                  container: true,
                  header: true,
                  child: Text(title.toUpperCase(),
                      style: const TextStyle(color: mutedColor, fontSize: 12, letterSpacing: 0.8)),
                ),
                const SizedBox(height: 8),
                if (children.isEmpty && empty != null) Text(empty!, style: const TextStyle(color: mutedColor)),
                ...children,
              ],
            ),
          ),
        ),
      );
}

/// One timeline step with its PDSA tag (Plan / Do / Study / Act).
class TimelineRow extends StatelessWidget {
  const TimelineRow(this.entry, {super.key});

  final TimelineEntry entry;

  @override
  Widget build(BuildContext context) {
    final stage = pdsaStage(entry.kind);
    final what = entry.ref == null ? entry.message : '${entry.message} · ${entry.ref}';
    // One announcement per step, led by its PDSA stage ("Plan: detected. …"), so each step is a
    // separate stop for a screen reader rather than part of one long merged block.
    return Semantics(
      container: true,
      excludeSemantics: true,
      label: '${stage == null ? '' : '$stage: '}${entry.kind.replaceAll('_', ' ')}. $what. '
          '${relativeTime(entry.ts)}',
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SizedBox(
              width: 52,
              child: stage == null ? const SizedBox.shrink() : Tag(stage, color: pdsaColor(stage), filled: true),
            ),
            const SizedBox(width: 6),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(entry.kind.replaceAll('_', ' '), style: const TextStyle(color: mutedColor, fontSize: 12)),
                  Text(what),
                ],
              ),
            ),
            Text(relativeTime(entry.ts), style: const TextStyle(color: mutedColor, fontSize: 11)),
          ],
        ),
      ),
    );
  }
}

class _HypothesisView extends StatelessWidget {
  const _HypothesisView(this.h);

  final Hypothesis h;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(bottom: 12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(children: [
              Text('#${h.rank} ${h.rootService}', style: const TextStyle(fontWeight: FontWeight.bold)),
              const SizedBox(width: 8),
              Tag(h.category.replaceAll('_', ' ')),
              const Spacer(),
              Text(percent(h.finalConfidence)),
            ]),
            const SizedBox(height: 4),
            Text(h.explanation),
            const SizedBox(height: 4),
            for (final c in h.claims)
              Padding(
                padding: const EdgeInsets.only(top: 2),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Icon(c.verified ? Icons.check : Icons.close,
                        size: 16, color: c.verified ? okColor : badColor,
                        semanticLabel: c.verified ? 'verified' : 'not verified'),
                    const SizedBox(width: 4),
                    Expanded(
                      child: Text([
                        c.text,
                        if (c.evidenceId != null) c.evidenceId!,
                        if (!c.verified && c.reason != null) '(${c.reason})',
                      ].join(' · ')),
                    ),
                  ],
                ),
              ),
          ],
        ),
      );
}

class _PlanView extends StatelessWidget {
  const _PlanView(this.p);

  final Plan p;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(bottom: 10),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(children: [
              Text(p.id, style: const TextStyle(fontWeight: FontWeight.bold)),
              const SizedBox(width: 8),
              if (p.riskTier != null) Tag(p.riskTier!),
              const SizedBox(width: 6),
              if (p.policyDecision != null) Tag('policy: ${p.policyDecision}', color: accentColor),
            ]),
            for (final s in p.steps)
              Padding(
                padding: const EdgeInsets.only(top: 4),
                child: Text('• ${s.actionId}(${formatParams(s.params)})${s.rationale == null ? '' : ': ${s.rationale}'}'),
              ),
            for (final r in p.policyReasons)
              Text(r, style: const TextStyle(color: mutedColor, fontSize: 12)),
          ],
        ),
      );
}

class _ActionRow extends StatelessWidget {
  const _ActionRow(this.a);

  final ActionRecord a;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 3),
        child: Row(children: [
          Expanded(child: Text('${a.id} ${a.actionId}(${formatParams(a.params)})')),
          Tag(a.state, color: a.state == 'succeeded' ? okColor : (a.state == 'failed' ? badColor : mutedColor)),
        ]),
      );
}

class _EvidenceRow extends StatelessWidget {
  const _EvidenceRow(this.e);

  final Evidence e;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(children: [
              Text(e.id, style: const TextStyle(color: accentColor, fontFamily: 'monospace')),
              const SizedBox(width: 6),
              Tag(e.kind),
              if (e.quarantined) ...[const SizedBox(width: 6), const Tag('quarantined', color: badColor, filled: true)],
            ]),
            // Quarantined telemetry is never shown, only that it was withheld (as in the dashboard).
            Text(e.quarantined ? 'Content withheld: instruction-like text was quarantined.' : e.summary,
                style: e.quarantined ? const TextStyle(color: mutedColor, fontStyle: FontStyle.italic) : null),
          ],
        ),
      );
}
