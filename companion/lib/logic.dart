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
