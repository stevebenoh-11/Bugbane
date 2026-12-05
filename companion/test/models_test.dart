import 'package:flutter_test/flutter_test.dart';
import 'package:sentinel_companion/models.dart';

import 'fixtures.dart';

void main() {
  test('incident detail parses the live API shape (docs/API.md)', () {
    final d = IncidentDetail.fromJson(incidentDetailJson);
    expect(d.summary.id, 'INC-0031');
    expect(d.summary.state, 'AWAITING_APPROVAL');
    expect(d.summary.isOpen, isTrue);
    expect(d.summary.priorityScore, 87.0);
    expect(d.timeline.map((t) => t.kind), ['detected', 'diagnosed', 'approval_requested']); // sorted by ts
    expect(d.hypotheses.first.claims.map((c) => c.verified), [true, false]);
    expect(d.hypotheses.first.claims.last.reason, 'entity not in inventory');
    expect(d.plans.single.steps.single.actionId, 'isolate_service');
    expect(d.evidence.where((e) => e.quarantined).single.id, 'EV-0445');
  });

  test('missing and odd fields fall back instead of throwing', () {
    final d = IncidentDetail.fromJson({'id': 'INC-0001', 'confidence': 'high', 'timeline': 'nope'});
    expect(d.summary.title, '(untitled incident)');
    expect(d.summary.confidence, isNull);
    expect(d.timeline, isEmpty);
    expect(d.hypotheses, isEmpty);
  });

  test('approval card and roles', () {
    final a = Approval.fromJson(approvalJson);
    expect(a.card.actionId, 'isolate_service');
    expect(a.card.params, {'service': 'inventory'});
    expect(a.card.blastRadius, ['inventory', 'orders', 'gateway']);
    expect(a.card.securityFlag, isTrue);
    expect(const User('ops', 'operator').can('operator'), isTrue);
    expect(const User('ro', 'viewer').can('operator'), isFalse);
    expect(const User('root', 'admin').can('operator'), isTrue);
  });

  test('health', () {
    final h = Health.fromJson(healthJson);
    expect(h.status, 'ok');
    expect(h.components['llm'], 'disabled');
    expect(h.degradedMode, isTrue);
    expect(h.baselineProgress, 1.0);
  });
}
