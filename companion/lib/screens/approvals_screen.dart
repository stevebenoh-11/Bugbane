import 'package:flutter/material.dart';

import '../api.dart';
import '../logic.dart';
import '../models.dart';
import '../widgets.dart';

/// Pending approvals: the approval card (what, why, evidence confidence, risk, blast radius,
/// expected outcome, rollback) and approve / reject with a required reason (operator or admin).
class ApprovalsScreen extends StatelessWidget {
  const ApprovalsScreen({super.key, required this.api});

  final SentinelApi api;

  @override
  Widget build(BuildContext context) => Refreshing<List<Approval>>(
        load: api.pendingApprovals,
        every: const Duration(seconds: 5),
        builder: (context, items, reload) => items.isEmpty
            ? const EmptyView('Nothing waits for a decision.')
            : ListView(children: [
                for (final a in items) ApprovalCardView(api: api, approval: a, onDecided: reload),
              ]),
      );
}

class ApprovalCardView extends StatefulWidget {
  const ApprovalCardView({super.key, required this.api, required this.approval, required this.onDecided});

  final SentinelApi api;
  final Approval approval;
  final Future<void> Function() onDecided;

  @override
  State<ApprovalCardView> createState() => _ApprovalCardViewState();
}

class _ApprovalCardViewState extends State<ApprovalCardView> {
  final _reason = TextEditingController();
  bool _busy = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    _reason.addListener(() => setState(() {}));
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
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('${widget.approval.id} ${decision == 'approve' ? 'approved' : 'rejected'}')),
      );
      await widget.onDecided();
    } on ApiError catch (e) {
      setState(() => _error = switch (e.code) {
            'already_decided' => 'Someone already decided this approval.',
            'approval_expired' => 'This approval expired; the incident was escalated.',
            'forbidden' => 'Your role cannot decide approvals (operator or admin needed).',
            _ => e.message,
          });
    } catch (e) {
      setState(() => _error = 'Cannot reach the brain: $e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final a = widget.approval;
    final c = a.card;
    final canDecide = widget.api.user?.can('operator') ?? true; // auth off: everyone is admin
    final reasonOk = reasonError(_reason.text) == null;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(children: [
              Text(a.id, style: const TextStyle(color: accentColor, fontFamily: 'monospace')),
              const SizedBox(width: 6),
              Text('for ${a.incidentId}', style: const TextStyle(color: mutedColor)),
              const Spacer(),
              Text('expires ${relativeTime(a.expiresAt)}', style: const TextStyle(color: warnColor, fontSize: 12)),
            ]),
            const SizedBox(height: 6),
            Text('${c.actionId}(${formatParams(c.params)})', style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 6),
            Wrap(spacing: 6, runSpacing: 6, children: [
              if (c.riskTier != null) Tag(c.riskTier!, color: warnColor),
              Tag('confidence ${percent(c.confidence)}', color: accentColor),
              if (c.securityFlag) const Tag('security flag', color: badColor, filled: true),
            ]),
            const SizedBox(height: 8),
            Text(c.why),
            if (c.blastRadius.isNotEmpty) _Line('Blast radius', c.blastRadius.join(', ')),
            if (c.expectedOutcome != null) _Line('Expected', c.expectedOutcome!),
            if (c.rollbackPlan != null) _Line('Rollback', c.rollbackPlan!),
            const SizedBox(height: 10),
            if (!canDecide)
              const Text('Viewer role: you can read approvals but not decide them.',
                  style: TextStyle(color: mutedColor))
            else ...[
              TextField(
                controller: _reason,
                enabled: !_busy,
                maxLength: reasonMax,
                decoration: const InputDecoration(
                  labelText: 'Reason (required, 5–500 characters)',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
              ),
              if (_error != null) Text(_error!, style: const TextStyle(color: badColor)),
              const SizedBox(height: 6),
              Row(children: [
                FilledButton(
                  onPressed: _busy || !reasonOk ? null : () => _decide('approve'),
                  child: const Text('Approve'),
                ),
                const SizedBox(width: 8),
                OutlinedButton(
                  onPressed: _busy || !reasonOk ? null : () => _decide('reject'),
                  child: const Text('Reject'),
                ),
              ]),
            ],
          ],
        ),
      ),
    );
  }
}

class _Line extends StatelessWidget {
  const _Line(this.label, this.value);

  final String label;
  final String value;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(top: 4),
        child: Text.rich(TextSpan(children: [
          TextSpan(text: '$label: ', style: const TextStyle(color: mutedColor)),
          TextSpan(text: value),
        ])),
      );
}
