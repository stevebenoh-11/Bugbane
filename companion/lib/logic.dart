// Pure helpers shared by the screens (unit-tested in test/logic_test.dart). They mirror the
// React dashboard's rules (dashboard/src/pages/incident/logic.ts) so both UIs say the same thing.

/// PDSA stage of a timeline step (AdoptionLab.AI methodology, docs/ADOPTION.md, D-085): Plan =
/// understand and choose an action, Do = execute, Study = verify, Act = resolve/learn or adjust.
const Map<String, String> pdsaStages = {
  'detected': 'Plan',
  'correlated': 'Plan',
  'investigating': 'Plan',
  'security_flag': 'Plan',
  'diagnosed': 'Plan',
  'planned': 'Plan',
  'approval_requested': 'Plan',
  'approved': 'Plan',
  'rejected': 'Plan',
  'approval_expired': 'Plan',
  'executed': 'Do',
  'verifying': 'Study',
  'verified': 'Study',
  'verification_failed': 'Study',
  'undone': 'Act',
  'resolved': 'Act',
  'escalated': 'Act',
};

String? pdsaStage(String kind) => pdsaStages[kind];

const int reasonMin = 5;
const int reasonMax = 500;

/// Approval reasons are required, 5–500 characters (docs/API.md). Null when valid.
String? reasonError(String reason) {
  final r = reason.trim();
  if (r.isEmpty) return 'A reason is required.';
  if (r.length < reasonMin) return 'Reason must be at least $reasonMin characters.';
  if (r.length > reasonMax) return 'Reason must be at most $reasonMax characters.';
  return null;
}

/// "3m ago", "2h ago", "5d ago" (or "in 4m" for a future time, e.g. an approval's expiry).
String relativeTime(DateTime? ts, {DateTime? now}) {
  if (ts == null) return '—';
  final diff = (now ?? DateTime.now().toUtc()).difference(ts.toUtc());
  final future = diff.isNegative;
  final s = diff.inSeconds.abs();
  final String text;
  if (s < 60) {
    text = '${s}s';
  } else if (s < 3600) {
    text = '${s ~/ 60}m';
  } else if (s < 86400) {
    text = '${s ~/ 3600}h';
  } else {
    text = '${s ~/ 86400}d';
  }
  return future ? 'in $text' : '$text ago';
}

/// "0.87" -> "87%"; null -> "—".
String percent(double? v) => v == null ? '—' : '${(v * 100).round()}%';

/// `{service: orders, replicas: 2}` -> "service=orders, replicas=2".
String formatParams(Map<String, dynamic> params) =>
    params.entries.map((e) => '${e.key}=${e.value}').join(', ');

/// Open incidents first, then by priority (highest first), then newest first.
int compareIncidents(
  ({bool open, double? priority, DateTime? opened}) a,
  ({bool open, double? priority, DateTime? opened}) b,
) {
  if (a.open != b.open) return a.open ? -1 : 1;
  final p = (b.priority ?? -1).compareTo(a.priority ?? -1);
  if (p != 0) return p;
  return (b.opened ?? DateTime(0)).compareTo(a.opened ?? DateTime(0));
}

// ---------------------------------------------------------------- pipeline stages

/// One step of the incident pipeline, in the same order and with the same timeline kinds as the
/// dashboard's stage rail (dashboard/src/pages/incident/logic.ts `STAGES`).
typedef Stage = ({String key, String label, List<String> kinds});

const List<Stage> stages = [
  (key: 'detected', label: 'Detected', kinds: ['detected']),
  (key: 'correlated', label: 'Correlated', kinds: ['correlated']),
  (key: 'investigating', label: 'Investigating', kinds: ['investigating']),
  (key: 'diagnosed', label: 'Diagnosed', kinds: ['diagnosed']),
  (key: 'planned', label: 'Planned', kinds: ['planned', 'approval_requested', 'approved', 'rejected', 'approval_expired']),
  (key: 'executed', label: 'Executed', kinds: ['executed', 'undone']),
  (key: 'verifying', label: 'Verifying', kinds: ['verifying', 'verification_failed']),
  (key: 'resolved', label: 'Resolved', kinds: ['verified', 'resolved']),
];

enum StageStatus { done, current, todo, failed }

/// Status of each stage from the timeline kinds seen so far (same rule as the dashboard): every
/// stage before the latest one reached is done; the latest is current, done when resolved, failed
/// when the incident escalated or failed.
List<StageStatus> stageStatuses(Iterable<String> kinds, String state) {
  final seen = kinds.toSet();
  var last = -1;
  for (var i = 0; i < stages.length; i++) {
    if (stages[i].kinds.any(seen.contains)) last = i;
  }
  final terminalBad = state == 'ESCALATED' || state == 'FAILED';
  return [
    for (var i = 0; i < stages.length; i++)
      if (i < last)
        StageStatus.done
      else if (i == last)
        terminalBad
            ? StageStatus.failed
            : (stages[i].key == 'resolved' || state == 'RESOLVED' ? StageStatus.done : StageStatus.current)
      else
        StageStatus.todo,
  ];
}

// ---------------------------------------------------------------- operator language

/// `dependency_failure` -> "dependency failure"; `AWAITING_APPROVAL` -> "awaiting approval".
String humanize(String raw) => raw.replaceAll('_', ' ').toLowerCase();

/// A catalog action as a sentence: isolate_service(service=inventory) -> "Isolate inventory".
/// The exact call stays visible beside it in mono; this is only the readable headline.
String actionTitle(String actionId, Map<String, dynamic> params) {
  final verb = actionId.split('_').first;
  final target = params['service'] ?? params['target'] ?? params['container'];
  final head = verb.isEmpty ? actionId : '${verb[0].toUpperCase()}${verb.substring(1)}';
  if (target == null) return humanize(actionId).replaceFirst(verb, head);
  final rest = actionId.split('_').skip(1).where((w) => w != 'service').join(' ');
  return rest.isEmpty ? '$head $target' : '$head $rest · $target';
}

/// "3m ago" for past times; a time slightly in the future (clock skew) reads "just now".
String ago(DateTime? ts, {DateTime? now}) {
  if (ts == null) return '—';
  final n = now ?? DateTime.now().toUtc();
  if (ts.toUtc().isAfter(n)) return 'just now';
  return relativeTime(ts, now: n);
}

/// Time left until `until` as "4:59" (or "1:02:03"); null once it has passed.
String? countdown(DateTime? until, {DateTime? now}) {
  if (until == null) return null;
  final left = until.toUtc().difference(now ?? DateTime.now().toUtc());
  if (left.isNegative) return null;
  final h = left.inHours, m = left.inMinutes % 60, s = left.inSeconds % 60;
  String two(int v) => v.toString().padLeft(2, '0');
  return h > 0 ? '$h:${two(m)}:${two(s)}' : '$m:${two(s)}';
}

/// How many characters a reason still needs, for the live hint under the field (null when enough).
String? reasonHint(String reason) {
  final n = reason.trim().length;
  if (n >= reasonMin) return null;
  final need = reasonMin - n;
  return n == 0 ? 'A reason is required to approve or reject.' : '$need more character${need == 1 ? '' : 's'}';
}

/// An operator-readable message for a failed load: what failed and what happens next. Never the
/// raw exception text.
String loadErrorText(Object error, {int? status}) {
  final code = status;
  if (code == 401) return 'Your session ended. Sign in again.';
  if (code == 403) return 'Your role cannot see this.';
  if (code == 404) return 'Not found. It may have been removed.';
  if (code != null && code >= 500) return 'Sentinel reported an error. Retrying.';
  return 'Can’t reach Sentinel. Check the connection; retrying.';
}
