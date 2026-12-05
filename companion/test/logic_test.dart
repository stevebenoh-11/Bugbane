import 'package:flutter_test/flutter_test.dart';
import 'package:sentinel_companion/logic.dart';

void main() {
  test('every timeline kind maps to the same PDSA stage as the dashboard (D-085)', () {
    expect(['detected', 'correlated', 'investigating', 'diagnosed', 'planned', 'approved'].map(pdsaStage),
        everyElement('Plan'));
    expect(pdsaStage('executed'), 'Do');
    expect(['verifying', 'verified', 'verification_failed'].map(pdsaStage), everyElement('Study'));
    expect(['resolved', 'undone', 'escalated'].map(pdsaStage), everyElement('Act'));
    expect(pdsaStage('something_new'), isNull);
  });

  test('approval reasons need 5 to 500 characters after trimming', () {
    expect(reasonError(''), 'A reason is required.');
    expect(reasonError('   ok  '), contains('at least 5'));
    expect(reasonError('evidence matches'), isNull);
    expect(reasonError('x' * 501), contains('at most 500'));
  });

  test('relative times', () {
    final now = DateTime.utc(2026, 12, 6, 12);
    expect(relativeTime(null, now: now), '—');
    expect(relativeTime(now.subtract(const Duration(seconds: 42)), now: now), '42s ago');
    expect(relativeTime(now.subtract(const Duration(minutes: 3)), now: now), '3m ago');
    expect(relativeTime(now.subtract(const Duration(hours: 5)), now: now), '5h ago');
    expect(relativeTime(now.add(const Duration(minutes: 9)), now: now), 'in 9m');
  });

  test('open incidents first, then priority, then newest', () {
    final t0 = DateTime.utc(2026, 12, 6);
    final items = [
      (open: false, priority: 99.0, opened: t0),
      (open: true, priority: 50.0, opened: t0),
      (open: true, priority: 80.0, opened: t0),
      (open: true, priority: 80.0, opened: t0.add(const Duration(minutes: 1))),
    ]..sort(compareIncidents);
    expect(items.map((i) => (i.open, i.priority, i.opened.minute)).toList(), [
      (true, 80.0, 1),
      (true, 80.0, 0),
      (true, 50.0, 0),
      (false, 99.0, 0),
    ]);
  });

  test('percent and params formatting', () {
    expect(percent(0.866), '87%');
    expect(percent(null), '—');
    expect(formatParams({'service': 'orders', 'replicas': 2}), 'service=orders, replicas=2');
  });

  test('stage rail follows the dashboard rule', () {
    // Approval requested: everything before "planned" is done, "planned" is current.
    final waiting = stageStatuses(['detected', 'diagnosed', 'approval_requested'], 'AWAITING_APPROVAL');
    expect(waiting.sublist(0, 4), everyElement(StageStatus.done));
    expect(waiting[4], StageStatus.current);
    expect(waiting.sublist(5), everyElement(StageStatus.todo));
    // Resolved: every stage up to and including "resolved" is done.
    expect(stageStatuses(['detected', 'executed', 'verified'], 'RESOLVED'), everyElement(StageStatus.done));
    // Escalated: the latest stage reached is marked failed.
    final escalated = stageStatuses(['detected', 'executed', 'verification_failed'], 'ESCALATED');
    expect(escalated[6], StageStatus.failed);
    expect(stageStatuses(const [], 'OPEN'), everyElement(StageStatus.todo));
  });

  test('operator language', () {
    expect(humanize('dependency_failure'), 'dependency failure');
    expect(humanize('AWAITING_APPROVAL'), 'awaiting approval');
    expect(actionTitle('isolate_service', {'service': 'inventory'}), 'Isolate inventory');
    expect(actionTitle('restart_service', {'service': 'orders'}), 'Restart orders');
    expect(actionTitle('flush_cache', {'service': 'catalog'}), 'Flush cache · catalog');
    expect(actionTitle('notify_oncall', const {}), 'Notify oncall');
  });

  test('ago clamps clock skew; countdown counts down and stops', () {
    final now = DateTime.utc(2026, 12, 6, 12);
    expect(ago(now.add(const Duration(hours: 13)), now: now), 'just now');
    expect(ago(now.subtract(const Duration(minutes: 3)), now: now), '3m ago');
    expect(countdown(now.add(const Duration(minutes: 4, seconds: 59)), now: now), '4:59');
    expect(countdown(now.add(const Duration(hours: 1, minutes: 2, seconds: 3)), now: now), '1:02:03');
    expect(countdown(now.subtract(const Duration(seconds: 1)), now: now), isNull);
  });

  test('reason hint counts what is missing; load errors never show raw exceptions', () {
    expect(reasonHint(''), contains('required'));
    expect(reasonHint('abc'), '2 more characters');
    expect(reasonHint('abcd'), '1 more character');
    expect(reasonHint('root cause'), isNull);
    expect(loadErrorText(Exception('SocketException: x')), isNot(contains('SocketException')));
    expect(loadErrorText(Exception(), status: 403), contains('role'));
    expect(loadErrorText(Exception(), status: 503), contains('error'));
  });
}
