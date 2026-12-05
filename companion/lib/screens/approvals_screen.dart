import 'package:flutter/material.dart';

import '../api.dart';
import '../logic.dart';
import '../models.dart';
import '../theme.dart';
import '../widgets.dart';
import 'incident_screen.dart';

/// Pending approvals: everything needed to decide (what, why, evidence, risk, blast radius,
/// expected outcome, rollback) and approve / reject with a required reason (operator or admin).
class ApprovalsScreen extends StatelessWidget {
  const ApprovalsScreen({super.key, required this.api});

  final SentinelApi api;

  @override
  Widget build(BuildContext context) => Refreshing<List<Approval>>(
        load: api.pendingApprovals,
        refreshOn: const {'approval.requested', 'incident.updated', 'action.executed'},
        builder: (context, items, reload) => items.isEmpty
            ? const EmptyView(
                'Nothing waits for a decision.',
                message: 'When a fix needs a person (risk tier T2, low confidence or quarantined '
                    'telemetry), it appears here with its evidence.',
              )
            : Align(
                alignment: Alignment.topCenter,
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 720),
                  child: SingleChildScrollView(
                    physics: const AlwaysScrollableScrollPhysics(),
                    padding: const EdgeInsets.fromLTRB(Space.page, Space.lg, Space.page, Space.xxl),
                    child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                      for (final a in items)
                        Padding(
                          padding: const EdgeInsets.only(bottom: Space.lg),
                          child: Panel(
                            borderColor: context.tokens.warn.withValues(alpha: 0.6),
                            child: ApprovalCardView(
                              // Keyed by id: a list that shifts under a 5 s poll must never hand
                              // one approval's typed reason to another.
                              key: ValueKey(a.id),
                              api: api,
                              approval: a,
                              onDecided: reload,
                              onOpenIncident: () => Navigator.of(context).push(MaterialPageRoute<void>(
                                builder: (_) => IncidentScreen(api: api, id: a.incidentId),
                              )),
                            ),
                          ),
                        ),
                    ]),
                  ),
                ),
              ),
      );
}

class ApprovalCardView extends StatefulWidget {
  const ApprovalCardView({
    super.key,
    required this.api,
    required this.approval,
    required this.onDecided,
    this.onOpenIncident,
  });

  final SentinelApi api;
  final Approval approval;
  final Future<void> Function() onDecided;

  /// Shown as a link to the incident (omitted when the card is already inside it).
  final VoidCallback? onOpenIncident;

  @override
  State<ApprovalCardView> createState() => _ApprovalCardViewState();
}

class _ApprovalCardViewState extends State<ApprovalCardView> {
  final _reason = TextEditingController();
  bool _busy = false;
  bool _touched = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    _reason.addListener(() => setState(() => _touched = true));
  }

  @override
  void didUpdateWidget(ApprovalCardView old) {
    super.didUpdateWidget(old);
    if (old.approval.id != widget.approval.id) {
      _reason.clear();
      _error = null;
      _touched = false;
    }
  }

  @override
  void dispose() {
    _reason.dispose();
    super.dispose();
  }

  Future<void> _decide(String decision) async {
    final problem = reasonError(_reason.text);
    if (problem != null) {
      setState(() => _error = problem);
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await widget.api.decide(widget.approval.id, decision, _reason.text);
      if (!mounted) return;
      final c = widget.approval.card;
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(
        content: Text(decision == 'approve'
            ? '${widget.approval.id} approved. ${actionTitle(c.actionId, c.params)} runs now; '
                'the incident timeline shows the result.'
            : '${widget.approval.id} rejected. Nothing runs; the incident stays open.'),
      ));
      await widget.onDecided();
    } on ApiError catch (e) {
      setState(() => _error = switch (e.code) {
            'already_decided' => 'Someone already decided this approval.',
            'approval_expired' => 'This approval expired; the incident was escalated.',
            'forbidden' => 'Your role cannot decide approvals (operator or admin needed).',
            _ => e.message,
          });
    } catch (e) {
      setState(() => _error = 'Can’t reach Sentinel, so nothing was recorded. Check the connection and try again.');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    final a = widget.approval;
    final c = a.card;
    final canDecide = widget.api.user?.can('operator') ?? true; // auth off: everyone is admin
    final reasonOk = reasonError(_reason.text) == null;
    final hint = _touched ? reasonHint(_reason.text) : null;
    Widget block(String label, Widget child) => Padding(
          padding: const EdgeInsets.only(top: Space.md),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(label.toUpperCase(), style: t.label),
            const SizedBox(height: Space.xs),
            child,
          ]),
        );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        // Who / when: id, incident link, time left.
        Row(crossAxisAlignment: CrossAxisAlignment.center, children: [
          Expanded(
            child: Wrap(crossAxisAlignment: WrapCrossAlignment.center, spacing: 6, runSpacing: 4, children: [
              Text(a.id, style: t.mono.copyWith(color: t.muted, fontSize: 12)),
              if (widget.onOpenIncident != null)
                InkWell(
                  onTap: widget.onOpenIncident,
                  borderRadius: const BorderRadius.all(Corners.tag),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(vertical: 6),
                    child: Text('for ${a.incidentId} ›', style: t.mono.copyWith(color: t.accent, fontSize: 12)),
                  ),
                )
              else
                Text('for ${a.incidentId}', style: t.mono.copyWith(color: t.muted, fontSize: 12)),
            ]),
          ),
          Ticking(builder: (_) {
            final left = countdown(a.expiresAt);
            final urgent = a.expiresAt != null &&
                a.expiresAt!.toUtc().difference(DateTime.now().toUtc()) < const Duration(minutes: 1);
            return Semantics(
              label: left == null ? 'expired' : 'expires in $left',
              child: Text(left == null ? 'expired' : '$left left',
                  style: t.metric.copyWith(fontSize: 15, color: urgent || left == null ? t.bad : t.warn)),
            );
          }),
        ]),
        const SizedBox(height: Space.md),
        // What will run.
        Text(actionTitle(c.actionId, c.params), style: t.headline),
        const SizedBox(height: 2),
        Text('${c.actionId}(${formatParams(c.params)})', style: t.mono.copyWith(color: t.muted)),
        const SizedBox(height: Space.sm),
        Wrap(spacing: 6, runSpacing: 6, children: [
          if (c.riskTier != null) StatusBadge('${c.riskTier} · needs approval', color: t.tier(c.riskTier!)),
          StatusBadge('confidence ${percent(c.confidence)}', color: t.accent),
          if (c.securityFlag) StatusBadge('quarantined telemetry', color: t.bad, icon: Icons.shield_outlined),
        ]),
        // Why, with the evidence behind it.
        block('Why', Text(c.why, style: t.body)),
        if (c.evidence.isNotEmpty)
          block(
            'Evidence',
            Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              for (final e in c.evidence)
                Padding(
                  padding: const EdgeInsets.only(bottom: 4),
                  child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Padding(
                      padding: const EdgeInsets.only(top: 2),
                      child: Icon(e.verified ? Icons.check_circle : Icons.help_outline,
                          size: 16, color: e.verified ? t.ok : t.warn,
                          semanticLabel: e.verified ? 'verified' : 'not verified'),
                    ),
                    const SizedBox(width: 6),
                    Expanded(
                      child: Text.rich(TextSpan(children: [
                        TextSpan(text: '${e.id}  ', style: t.mono.copyWith(fontSize: 12, color: t.muted)),
                        TextSpan(text: e.summary, style: t.body.copyWith(fontSize: 14)),
                      ])),
                    ),
                  ]),
                ),
            ]),
          ),
        if (c.blastRadius.isNotEmpty)
          block('Blast radius', Wrap(spacing: 6, runSpacing: 6, children: [for (final s in c.blastRadius) IdChip(s)])),
        if (c.expectedOutcome != null) block('Expected outcome', Text(c.expectedOutcome!, style: t.body)),
        if (c.rollbackPlan != null)
          block('Rollback plan', Text(c.rollbackPlan!, style: t.mono.copyWith(fontSize: 14))),
        const SizedBox(height: Space.lg),
        Divider(color: t.hairline),
        const SizedBox(height: Space.lg),
        if (!canDecide)
          Text('Viewer role: you can read approvals but not decide them.', style: t.small)
        else ...[
          TextField(
            controller: _reason,
            enabled: !_busy,
            maxLength: reasonMax,
            minLines: 1,
            maxLines: 4,
            textInputAction: TextInputAction.done,
            decoration: InputDecoration(
              labelText: 'Reason (required, 5–500 characters)',
              helperText: hint ?? 'Saved to the audit log.',
              helperStyle: hint == null ? null : t.small.copyWith(color: t.warn),
              errorText: _error,
            ),
          ),
          const SizedBox(height: Space.sm),
          Text(
            'Approve runs ${c.actionId} on ${c.params['service'] ?? 'its target'} now. '
            '${c.rollbackPlan == null ? '' : 'Rollback: ${c.rollbackPlan}.'}',
            style: t.small,
          ),
          const SizedBox(height: Space.md),
          Row(children: [
            OutlinedButton(
              onPressed: _busy || !reasonOk ? null : () => _decide('reject'),
              style: OutlinedButton.styleFrom(
                foregroundColor: t.bad,
                side: BorderSide(color: reasonOk && !_busy ? t.bad : t.hairline),
                backgroundColor: Colors.transparent,
              ),
              child: const Text('Reject'),
            ),
            const SizedBox(width: Space.lg),
            Expanded(
              child: FilledButton(
                onPressed: _busy || !reasonOk ? null : () => _decide('approve'),
                style: FilledButton.styleFrom(backgroundColor: t.ok, foregroundColor: t.inkOnGreen),
                child: _busy
                    ? SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2, color: t.inkOnGreen))
                    : const Text('Approve'),
              ),
            ),
          ]),
        ],
      ],
    );
  }
}
