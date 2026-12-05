import 'package:flutter/material.dart';

import '../api.dart';
import '../live.dart';
import '../logic.dart';
import '../models.dart';
import '../theme.dart';
import '../widgets.dart';
import 'approvals_screen.dart';

/// One incident as its own screen (phone). On a wide screen the same view sits beside the list.
class IncidentScreen extends StatelessWidget {
  const IncidentScreen({super.key, required this.api, required this.id});

  final SentinelApi api;
  final String id;

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(id, style: context.tokens.mono.copyWith(fontSize: 17))),
        body: IncidentDetailView(api: api, id: id),
      );
}

typedef _Loaded = ({IncidentDetail detail, Approval? approval});

/// Header, progress rail, PDSA-tagged timeline, diagnosis with grounded claims, plan, actions,
/// evidence. When a decision waits on this incident, a bar at the bottom opens it in place.
class IncidentDetailView extends StatelessWidget {
  const IncidentDetailView({super.key, required this.api, required this.id});

  final SentinelApi api;
  final String id;

  Future<_Loaded> _load() async {
    final results = await Future.wait<Object>([api.incident(id), api.pendingApprovals()]);
    final approvals = (results[1] as List<Approval>).where((a) => a.incidentId == id);
    return (detail: results[0] as IncidentDetail, approval: approvals.isEmpty ? null : approvals.first);
  }

  @override
  Widget build(BuildContext context) => Refreshing<_Loaded>(
        load: _load,
        refreshOn: const {
          'incident.updated',
          'agent.trace',
          'approval.requested',
          'action.executed',
          'verification.update',
        },
        accept: (LiveMessage m) => m.incidentId == null || m.incidentId == id,
        skeleton: const SkeletonList(count: 3, itemHeight: 140),
        builder: (context, data, reload) {
          final d = data.detail;
          final approval = data.approval;
          return Column(children: [
            Expanded(
              child: Align(
                alignment: Alignment.topCenter,
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 760),
                  // A bounded page: built whole (not lazily), so every section exists for search,
                  // screen readers and tests, and scrolling never re-lays out sections.
                  child: SingleChildScrollView(
                    physics: const AlwaysScrollableScrollPhysics(),
                    padding: const EdgeInsets.fromLTRB(Space.page, Space.lg, Space.page, Space.xxl),
                    child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                      _Header(d),
                      const SizedBox(height: Space.md),
                      Section(title: 'Timeline', children: [
                        StageRail(d.timeline.map((e) => e.kind), d.summary.state),
                        const SizedBox(height: Space.lg),
                        TimelineList(d.timeline),
                      ]),
                      const SizedBox(height: Space.md),
                      _Diagnosis(d.hypotheses),
                      const SizedBox(height: Space.md),
                      Section(
                        title: 'Plan and actions',
                        empty: 'No plan yet.',
                        children: [
                          for (final p in d.plans) _PlanView(p),
                          if (d.actions.isNotEmpty) ...[
                            const SizedBox(height: Space.sm),
                            for (final a in d.actions) _ActionRow(a),
                          ],
                        ],
                      ),
                      const SizedBox(height: Space.md),
                      Section(
                        title: 'Evidence · ${d.evidence.length}',
                        empty: 'No evidence yet.',
                        children: [for (final e in d.evidence) _EvidenceRow(e)],
                      ),
                    ]),
                  ),
                ),
              ),
            ),
            if (approval != null) _DecisionBar(api: api, approval: approval, onDecided: reload),
          ]);
        },
      );
}

class _Header extends StatelessWidget {
  const _Header(this.d);

  final IncidentDetail d;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    final s = d.summary;
    final claims = d.hypotheses.isEmpty ? const <Claim>[] : d.hypotheses.first.claims;
    final verified = claims.where((c) => c.verified).length;
    return Semantics(
      container: true, // the header is its own group, not merged with the sections below
      child: Panel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Wrap(spacing: 6, runSpacing: 6, children: [
              StatusBadge(s.severity, color: t.severity(s.severity)),
              StatusBadge(humanize(s.state), color: t.state(s.state)),
              if (s.degradedMode) StatusBadge('degraded mode', color: t.warn, icon: Icons.warning_amber),
              if (s.securityFlag) StatusBadge('security flag', color: t.bad, icon: Icons.shield_outlined),
            ]),
            const SizedBox(height: Space.md),
            Text(s.title, style: t.headline),
            const SizedBox(height: Space.xs),
            Text(
              [
                if (s.rootService != null) 'root ${s.rootService}',
                if (s.category != null) humanize(s.category!),
                ago(s.openedAt),
              ].join(' · '),
              style: t.small,
            ),
            const SizedBox(height: Space.lg),
            Wrap(spacing: Space.xxl, runSpacing: Space.md, children: [
              Fact('Confidence', percent(s.confidence), valueStyle: t.metric),
              if (claims.isNotEmpty)
                Fact('Claims verified', '$verified of ${claims.length}',
                    valueStyle: t.metric.copyWith(color: verified == claims.length ? t.text : t.warn)),
              Fact('Priority', s.priorityScore?.round().toString() ?? '—', valueStyle: t.metric),
            ]),
            if (s.affectedServices.isNotEmpty) ...[
              const SizedBox(height: Space.md),
              Text('AFFECTED', style: t.label),
              const SizedBox(height: Space.xs),
              Wrap(spacing: 6, runSpacing: 6, children: [for (final a in s.affectedServices) IdChip(a)]),
            ],
          ],
        ),
      ),
    );
  }
}

/// Detected -> resolved as eight dots on a rail. The rail fills as stages complete; each dot says
/// its state with a shape (check, ring, cross), not colour alone.
class StageRail extends StatelessWidget {
  StageRail(Iterable<String> kinds, this.state, {super.key}) : statuses = stageStatuses(kinds, state);

  final String state;
  final List<StageStatus> statuses;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    final reached = statuses.lastIndexWhere((s) => s != StageStatus.todo);
    final progress = reached < 0 ? 0.0 : reached / (stages.length - 1);
    final current = reached < 0 ? null : stages[reached];
    final failed = reached >= 0 && statuses[reached] == StageStatus.failed;
    final duration = context.reduceMotion ? Duration.zero : const Duration(milliseconds: 600);
    final caption = current == null
        ? 'Waiting for the first signal'
        : failed
            ? '${current.label}: did not recover, escalated'
            : statuses[reached] == StageStatus.done && current.key == 'resolved'
                ? 'Resolved and verified'
                : state == 'AWAITING_APPROVAL'
                    ? '${current.label}: waiting for a decision'
                    : current.label;
    return Semantics(
      container: true,
      label: 'Progress: ${reached + 1} of ${stages.length} stages. $caption.',
      excludeSemantics: true,
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        LayoutBuilder(builder: (context, box) {
          const dot = 16.0;
          final span = box.maxWidth - dot;
          final showLabels = box.maxWidth / stages.length >= 76;
          return SizedBox(
            height: showLabels ? 44 : dot,
            child: Stack(children: [
              Positioned(
                left: dot / 2,
                right: dot / 2,
                top: dot / 2 - 1,
                child: Container(height: 2, color: t.hairline),
              ),
              Positioned(
                left: dot / 2,
                top: dot / 2 - 1,
                child: TweenAnimationBuilder<double>(
                  tween: Tween(begin: progress, end: progress),
                  duration: duration,
                  curve: Curves.easeOutCubic,
                  builder: (_, v, __) => Container(width: span * v, height: 2, color: failed ? t.bad : t.ok),
                ),
              ),
              for (var i = 0; i < stages.length; i++)
                Positioned(
                  left: span * i / (stages.length - 1),
                  top: 0,
                  child: Column(children: [
                    _StageDot(statuses[i], size: dot, duration: duration),
                    if (showLabels) ...[
                      const SizedBox(height: 6),
                      SizedBox(
                        width: 72,
                        child: Transform.translate(
                          offset: const Offset(-28, 0),
                          child: Text(stages[i].label,
                              textAlign: TextAlign.center,
                              style: t.small.copyWith(
                                  fontSize: 11, color: statuses[i] == StageStatus.todo ? t.muted : t.text)),
                        ),
                      ),
                    ],
                  ]),
                ),
            ]),
          );
        }),
        const SizedBox(height: Space.sm),
        Text.rich(TextSpan(children: [
          TextSpan(text: 'STAGE ${reached + 1}/${stages.length}  ', style: t.label),
          TextSpan(text: caption, style: t.small.copyWith(color: failed ? t.bad : t.text)),
        ])),
      ]),
    );
  }
}

class _StageDot extends StatelessWidget {
  const _StageDot(this.status, {required this.size, required this.duration});

  final StageStatus status;
  final double size;
  final Duration duration;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    final (fill, border, icon) = switch (status) {
      StageStatus.done => (t.ok, t.ok, Icons.check),
      StageStatus.current => (t.slate, t.accent, null),
      StageStatus.failed => (t.bad, t.bad, Icons.close),
      StageStatus.todo => (t.slate, t.hairline, null),
    };
    return AnimatedContainer(
      duration: duration,
      curve: Curves.easeOutCubic,
      width: size,
      height: size,
      decoration: BoxDecoration(color: fill, shape: BoxShape.circle, border: Border.all(color: border, width: 2)),
      child: icon != null
          ? Icon(icon, size: size - 6, color: t.floor)
          : status == StageStatus.current
              ? Center(child: Container(width: 6, height: 6, decoration: BoxDecoration(color: t.accent, shape: BoxShape.circle)))
              : null,
    );
  }
}

/// The timeline in the order it happened. Steps that arrive while the screen is open fade in.
class TimelineList extends StatefulWidget {
  const TimelineList(this.entries, {super.key});

  final List<TimelineEntry> entries;

  @override
  State<TimelineList> createState() => _TimelineListState();
}

class _TimelineListState extends State<TimelineList> {
  final _seen = <String>{};
  bool _first = true;

  String _key(TimelineEntry e) => '${e.ts?.toIso8601String()}|${e.kind}|${e.ref}';

  @override
  Widget build(BuildContext context) {
    final sorted = [...widget.entries]
      ..sort((a, b) => (a.ts ?? DateTime(0)).compareTo(b.ts ?? DateTime(0)));
    final rows = <Widget>[];
    for (final e in sorted) {
      final k = _key(e);
      final fresh = !_first && !_seen.contains(k);
      _seen.add(k);
      rows.add(fresh && !context.reduceMotion ? _Arrive(key: ValueKey(k), child: TimelineRow(e)) : TimelineRow(e, key: ValueKey(k)));
    }
    _first = false;
    if (rows.isEmpty) return Text('No steps yet.', style: context.tokens.small);
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: rows);
  }
}

class _Arrive extends StatelessWidget {
  const _Arrive({super.key, required this.child});

  final Widget child;

  @override
  Widget build(BuildContext context) => TweenAnimationBuilder<double>(
        tween: Tween(begin: 0, end: 1),
        duration: const Duration(milliseconds: 320),
        curve: Curves.easeOutCubic,
        builder: (_, v, c) => Opacity(opacity: v, child: Transform.translate(offset: Offset(0, 8 * (1 - v)), child: c)),
        child: child,
      );
}

/// One timeline step with its PDSA tag (Plan / Do / Study / Act).
class TimelineRow extends StatelessWidget {
  const TimelineRow(this.entry, {super.key});

  final TimelineEntry entry;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    final stage = pdsaStage(entry.kind);
    final what = entry.ref == null ? entry.message : '${entry.message} · ${entry.ref}';
    // One announcement per step, led by its PDSA stage ("Plan: detected. …"), so each step is a
    // separate stop for a screen reader rather than part of one long merged block.
    return Semantics(
      container: true,
      excludeSemantics: true,
      label: '${stage == null ? '' : '$stage: '}${humanize(entry.kind)}. $what. ${ago(entry.ts)}',
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 6),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            ConstrainedBox(
              constraints: const BoxConstraints(minWidth: 56),
              child: Align(
                alignment: Alignment.topLeft,
                child: stage == null ? const SizedBox.shrink() : _PdsaTag(stage),
              ),
            ),
            const SizedBox(width: Space.sm),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(crossAxisAlignment: CrossAxisAlignment.baseline, textBaseline: TextBaseline.alphabetic, children: [
                    Expanded(child: Text(humanize(entry.kind), style: t.small.copyWith(color: t.text, fontWeight: FontWeight.w600))),
                    Text(ago(entry.ts), style: t.small.copyWith(fontSize: 12)),
                  ]),
                  const SizedBox(height: 2),
                  Text(what, style: t.body.copyWith(fontSize: 14)),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _PdsaTag extends StatelessWidget {
  const _PdsaTag(this.stage);

  final String stage;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    final c = t.pdsa(stage);
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
      decoration: BoxDecoration(color: c.withValues(alpha: 0.14), borderRadius: const BorderRadius.all(Corners.tag)),
      child: Text(stage.toUpperCase(), style: t.label.copyWith(color: c, fontSize: 10, letterSpacing: 0.6)),
    );
  }
}

/// The leading hypothesis in full; the rest one tap away.
class _Diagnosis extends StatefulWidget {
  const _Diagnosis(this.hypotheses);

  final List<Hypothesis> hypotheses;

  @override
  State<_Diagnosis> createState() => _DiagnosisState();
}

class _DiagnosisState extends State<_Diagnosis> {
  bool _all = false;

  @override
  Widget build(BuildContext context) {
    final hs = widget.hypotheses;
    final shown = _all ? hs : hs.take(1).toList();
    final more = hs.length - shown.length;
    return Section(
      title: 'Root cause',
      empty: 'No diagnosis yet.',
      children: [
        for (var i = 0; i < shown.length; i++) ...[
          if (i > 0) Divider(height: Space.xxl, color: context.tokens.hairline),
          _HypothesisView(shown[i]),
        ],
        if (more > 0 || (_all && hs.length > 1))
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              onPressed: () => setState(() => _all = !_all),
              child: Text(_all ? 'Show the leading hypothesis only' : '+$more more hypothes${more == 1 ? 'is' : 'es'}'),
            ),
          ),
      ],
    );
  }
}

class _HypothesisView extends StatelessWidget {
  const _HypothesisView(this.h);

  final Hypothesis h;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(crossAxisAlignment: CrossAxisAlignment.baseline, textBaseline: TextBaseline.alphabetic, children: [
          Expanded(
            child: Text.rich(TextSpan(children: [
              TextSpan(text: '#${h.rank}  ', style: t.mono.copyWith(color: t.muted)),
              TextSpan(text: h.rootService, style: t.title),
              TextSpan(text: '  ${humanize(h.category)}', style: t.small),
            ])),
          ),
          Text(percent(h.finalConfidence), style: t.metric.copyWith(fontSize: 16)),
        ]),
        const SizedBox(height: Space.xs),
        Text(h.explanation, style: t.body.copyWith(fontSize: 14)),
        const SizedBox(height: Space.sm),
        for (final c in h.claims)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Padding(
                  padding: const EdgeInsets.only(top: 2),
                  child: Icon(c.verified ? Icons.check_circle : Icons.cancel_outlined,
                      size: 16, color: c.verified ? t.ok : t.bad, semanticLabel: c.verified ? 'verified' : 'not verified'),
                ),
                const SizedBox(width: 6),
                Expanded(
                  child: Text.rich(TextSpan(children: [
                    TextSpan(
                      text: c.text,
                      style: t.body.copyWith(
                        fontSize: 14,
                        color: c.verified ? t.text : t.muted,
                        decoration: c.verified ? null : TextDecoration.lineThrough,
                        decorationColor: t.bad,
                      ),
                    ),
                    if (c.evidenceId != null) TextSpan(text: '  ${c.evidenceId}', style: t.mono.copyWith(fontSize: 12, color: t.muted)),
                    if (!c.verified && c.reason != null)
                      TextSpan(text: '\nNot verified: ${c.reason}', style: t.small.copyWith(color: t.bad)),
                  ])),
                ),
              ],
            ),
          ),
      ],
    );
  }
}

class _PlanView extends StatelessWidget {
  const _PlanView(this.p);

  final Plan p;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return Padding(
      padding: const EdgeInsets.only(bottom: Space.md),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(spacing: 6, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
            Text(p.id, style: t.mono.copyWith(color: t.muted, fontSize: 12)),
            if (p.riskTier != null) StatusBadge(p.riskTier!, color: t.tier(p.riskTier!)),
            if (p.policyDecision != null)
              StatusBadge(
                switch (p.policyDecision) {
                  'auto' => 'runs automatically',
                  'approval' => 'needs approval',
                  'deny' => 'blocked by policy',
                  _ => humanize(p.policyDecision!),
                },
                color: switch (p.policyDecision) { 'auto' => t.ok, 'deny' => t.bad, _ => t.warn },
              ),
          ]),
          for (final s in p.steps)
            Padding(
              padding: const EdgeInsets.only(top: Space.sm),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(actionTitle(s.actionId, s.params), style: t.title.copyWith(fontSize: 15)),
                Text('${s.actionId}(${formatParams(s.params)})', style: t.mono.copyWith(fontSize: 12, color: t.muted)),
                if (s.rationale != null) Text(s.rationale!, style: t.small),
              ]),
            ),
          for (final r in p.policyReasons)
            Padding(padding: const EdgeInsets.only(top: Space.xs), child: Text(r, style: t.small)),
        ],
      ),
    );
  }
}

class _ActionRow extends StatelessWidget {
  const _ActionRow(this.a);

  final ActionRecord a;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: Space.xs),
      child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(actionTitle(a.actionId, a.params), style: t.body.copyWith(fontSize: 14)),
            Text('${a.id} · ${a.actionId}(${formatParams(a.params)})', style: t.mono.copyWith(fontSize: 12, color: t.muted)),
          ]),
        ),
        const SizedBox(width: Space.sm),
        StatusBadge(a.state, color: t.action(a.state)),
      ]),
    );
  }
}

class _EvidenceRow extends StatelessWidget {
  const _EvidenceRow(this.e);

  final Evidence e;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(spacing: 6, runSpacing: 4, crossAxisAlignment: WrapCrossAlignment.center, children: [
            Text(e.id, style: t.mono.copyWith(fontSize: 12, color: t.muted)),
            StatusBadge(e.kind),
            if (e.quarantined) StatusBadge('quarantined', color: t.bad, icon: Icons.shield_outlined),
          ]),
          const SizedBox(height: 2),
          // Quarantined telemetry is never shown, only that it was withheld (as in the dashboard).
          Text(
            e.quarantined ? 'Content withheld: instruction-like text was quarantined.' : e.summary,
            style: e.quarantined
                ? t.small.copyWith(fontStyle: FontStyle.italic)
                : t.body.copyWith(fontSize: 14),
          ),
        ],
      ),
    );
  }
}

/// Pinned under the incident while a decision waits on it: what, how long is left, and the way
/// to the full approval card (opened here, beside its evidence, not on another tab).
class _DecisionBar extends StatelessWidget {
  const _DecisionBar({required this.api, required this.approval, required this.onDecided});

  final SentinelApi api;
  final Approval approval;
  final Future<void> Function() onDecided;

  Future<void> _open(BuildContext context) => showModalBottomSheet<void>(
        context: context,
        isScrollControlled: true,
        useSafeArea: true,
        constraints: const BoxConstraints(maxWidth: 720),
        builder: (sheet) => DraggableScrollableSheet(
          expand: false,
          initialChildSize: 0.9,
          maxChildSize: 0.95,
          builder: (_, controller) => SingleChildScrollView(
            controller: controller,
            padding: EdgeInsets.fromLTRB(
                Space.xl, 0, Space.xl, Space.xxl + MediaQuery.viewInsetsOf(sheet).bottom),
            child: ApprovalCardView(
              key: ValueKey(approval.id),
              api: api,
              approval: approval,
              onDecided: () async {
                Navigator.of(sheet).pop();
                await onDecided();
              },
            ),
          ),
        ),
      );

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    final c = approval.card;
    return Material(
      color: t.slate,
      child: DecoratedBox(
        decoration: BoxDecoration(border: Border(top: BorderSide(color: t.warn.withValues(alpha: 0.6)))),
        child: SafeArea(
          top: false,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(Space.page, Space.md, Space.page, Space.md),
            child: Row(children: [
              Icon(Icons.pending_actions, color: t.warn, size: 22),
              const SizedBox(width: Space.md),
              Expanded(
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
                  // The time left rides on the label line, so a narrow screen truncates the
                  // action name, never the deadline.
                  Ticking(builder: (_) {
                    final left = countdown(approval.expiresAt);
                    return Text(
                      'DECISION NEEDED · ${left == null ? 'EXPIRED' : '$left LEFT'}',
                      style: t.label.copyWith(color: left == null ? t.bad : t.warn, fontFeatures: t.metric.fontFeatures),
                    );
                  }),
                  Text(
                    actionTitle(c.actionId, c.params),
                    style: t.body.copyWith(fontSize: 14),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                  ),
                ]),
              ),
              const SizedBox(width: Space.md),
              FilledButton(onPressed: () => _open(context), child: const Text('Review')),
            ]),
          ),
        ),
      ),
    );
  }
}
