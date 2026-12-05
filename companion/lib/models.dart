// API objects (docs/API.md), parsed tolerantly: fields a phase adds later may be missing, so
// every field has a default and nothing throws on an unexpected shape.

Map<String, dynamic> asMap(Object? v) => v is Map<String, dynamic> ? v : const <String, dynamic>{};

List<Object?> asList(Object? v) => v is List ? v.cast<Object?>() : const <Object?>[];

String _str(Object? v, [String fallback = '']) => v is String ? v : fallback;

String? _strOrNull(Object? v) => v is String ? v : null;

double? _num(Object? v) => v is num ? v.toDouble() : null;

DateTime? _time(Object? v) => v is String ? DateTime.tryParse(v) : null;

List<String> _strings(Object? v) => asList(v).whereType<String>().toList();

class User {
  const User(this.username, this.role);

  factory User.fromJson(Map<String, dynamic> j) => User(_str(j['username']), _str(j['role'], 'viewer'));

  final String username;
  final String role;

  static const _rank = {'viewer': 0, 'operator': 1, 'admin': 2};

  /// True when this user's role is at least `minimum` (viewer < operator < admin).
  bool can(String minimum) => (_rank[role] ?? 0) >= (_rank[minimum] ?? 99);
}

class Health {
  const Health({
    required this.status,
    required this.components,
    required this.autonomyMode,
    required this.degradedMode,
    required this.baselineState,
    required this.baselineProgress,
    required this.version,
  });

  factory Health.fromJson(Map<String, dynamic> j) {
    final baseline = asMap(j['baseline']);
    return Health(
      status: _str(j['status'], 'unknown'),
      components: asMap(j['components']).map((k, v) => MapEntry(k, _str(v, 'unknown'))),
      autonomyMode: _strOrNull(j['autonomy_mode']),
      degradedMode: j['degraded_mode'] == true,
      baselineState: _strOrNull(baseline['state']),
      baselineProgress: _num(baseline['progress']),
      version: _str(j['version']),
    );
  }

  final String status;
  final Map<String, String> components;
  final String? autonomyMode;
  final bool degradedMode;
  final String? baselineState;
  final double? baselineProgress;
  final String version;
}

class IncidentSummary {
  const IncidentSummary({
    required this.id,
    required this.title,
    required this.state,
    required this.severity,
    required this.priorityScore,
    required this.rootService,
    required this.category,
    required this.confidence,
    required this.affectedServices,
    required this.openedAt,
    required this.degradedMode,
    required this.securityFlag,
  });

  factory IncidentSummary.fromJson(Map<String, dynamic> j) => IncidentSummary(
        id: _str(j['id']),
        title: _str(j['title'], '(untitled incident)'),
        state: _str(j['state'], 'OPEN'),
        severity: _str(j['severity'], 'warning'),
        priorityScore: _num(j['priority_score']),
        rootService: _strOrNull(j['root_service']),
        category: _strOrNull(j['category']),
        confidence: _num(j['confidence']),
        affectedServices: _strings(j['affected_services']),
        openedAt: _time(j['opened_at']),
        degradedMode: j['degraded_mode'] == true,
        securityFlag: j['security_flag'] == true,
      );

  final String id;
  final String title;
  final String state;
  final String severity;
  final double? priorityScore;
  final String? rootService;
  final String? category;
  final double? confidence;
  final List<String> affectedServices;
  final DateTime? openedAt;
  final bool degradedMode;
  final bool securityFlag;

  bool get isOpen => !const {'RESOLVED', 'ESCALATED', 'FAILED', 'CLOSED'}.contains(state);
}

class TimelineEntry {
  const TimelineEntry(this.ts, this.kind, this.message, this.ref);

  factory TimelineEntry.fromJson(Map<String, dynamic> j) =>
      TimelineEntry(_time(j['ts']), _str(j['kind']), _str(j['message']), _strOrNull(j['ref']));

  final DateTime? ts;
  final String kind;
  final String message;
  final String? ref;
}

class Claim {
  const Claim(this.text, this.evidenceId, this.verified, this.reason);

  factory Claim.fromJson(Map<String, dynamic> j) => Claim(
      _str(j['text']), _strOrNull(j['evidence_id']), j['verified'] == true, _strOrNull(j['reason']));

  final String text;
  final String? evidenceId;
  final bool verified;
  final String? reason;
}

class Hypothesis {
  const Hypothesis({
    required this.id,
    required this.rank,
    required this.rootService,
    required this.category,
    required this.explanation,
    required this.claims,
    required this.finalConfidence,
    required this.status,
  });

  factory Hypothesis.fromJson(Map<String, dynamic> j) => Hypothesis(
        id: _str(j['id']),
        rank: (j['rank'] as num?)?.toInt() ?? 0,
        rootService: _str(j['root_service']),
        category: _str(j['category']),
        explanation: _str(j['explanation']),
        claims: asList(j['claims']).map((c) => Claim.fromJson(asMap(c))).toList(),
        finalConfidence: _num(j['final_confidence']),
        status: _str(j['status']),
      );

  final String id;
  final int rank;
  final String rootService;
  final String category;
  final String explanation;
  final List<Claim> claims;
  final double? finalConfidence;
  final String status;
}

class PlanStep {
  const PlanStep(this.actionId, this.params, this.rationale);

  factory PlanStep.fromJson(Map<String, dynamic> j) =>
      PlanStep(_str(j['action_id']), asMap(j['params']), _strOrNull(j['rationale']));

  final String actionId;
  final Map<String, dynamic> params;
  final String? rationale;
}

class Plan {
  const Plan(this.id, this.steps, this.riskTier, this.policyDecision, this.policyReasons);

  factory Plan.fromJson(Map<String, dynamic> j) => Plan(
        _str(j['id']),
        asList(j['steps']).map((s) => PlanStep.fromJson(asMap(s))).toList(),
        _strOrNull(j['risk_tier']),
        _strOrNull(j['policy_decision']),
        _strings(j['policy_reasons']),
      );

  final String id;
  final List<PlanStep> steps;
  final String? riskTier;
  final String? policyDecision;
  final List<String> policyReasons;
}

class ActionRecord {
  const ActionRecord(this.id, this.actionId, this.params, this.state, this.riskTier, this.origin);

  factory ActionRecord.fromJson(Map<String, dynamic> j) => ActionRecord(
        _str(j['id']),
        _str(j['action_id']),
        asMap(j['params']),
        _str(j['state']),
        _strOrNull(j['risk_tier']),
        _strOrNull(j['origin']),
      );

  final String id;
  final String actionId;
  final Map<String, dynamic> params;
  final String state;
  final String? riskTier;
  final String? origin;
}

class Evidence {
  const Evidence(this.id, this.kind, this.source, this.summary, this.quarantined);

  factory Evidence.fromJson(Map<String, dynamic> j) => Evidence(
        _str(j['id']),
        _str(j['kind']),
        _str(j['source']),
        _str(j['summary']),
        j['quarantined'] == true,
      );

  final String id;
  final String kind;
  final String source;
  final String summary;
  final bool quarantined;
}

class IncidentDetail {
  const IncidentDetail({
    required this.summary,
    required this.timeline,
    required this.hypotheses,
    required this.plans,
    required this.actions,
    required this.evidence,
    required this.rcaStatus,
  });

  factory IncidentDetail.fromJson(Map<String, dynamic> j) => IncidentDetail(
        summary: IncidentSummary.fromJson(j),
        timeline: asList(j['timeline']).map((e) => TimelineEntry.fromJson(asMap(e))).toList()
          ..sort((a, b) => (a.ts ?? DateTime(0)).compareTo(b.ts ?? DateTime(0))),
        hypotheses: asList(j['hypotheses']).map((e) => Hypothesis.fromJson(asMap(e))).toList()
          ..sort((a, b) => a.rank.compareTo(b.rank)),
        plans: asList(j['plans']).map((e) => Plan.fromJson(asMap(e))).toList(),
        actions: asList(j['actions']).map((e) => ActionRecord.fromJson(asMap(e))).toList(),
        evidence: asList(j['evidence']).map((e) => Evidence.fromJson(asMap(e))).toList(),
        rcaStatus: _strOrNull(j['rca_status']),
      );

  final IncidentSummary summary;
  final List<TimelineEntry> timeline;
  final List<Hypothesis> hypotheses;
  final List<Plan> plans;
  final List<ActionRecord> actions;
  final List<Evidence> evidence;
  final String? rcaStatus;
}

class ApprovalCard {
  const ApprovalCard({
    required this.actionId,
    required this.params,
    required this.why,
    required this.confidence,
    required this.riskTier,
    required this.blastRadius,
    required this.expectedOutcome,
    required this.rollbackPlan,
    required this.securityFlag,
    this.evidence = const [],
  });

  factory ApprovalCard.fromJson(Map<String, dynamic> j) {
    final what = asMap(j['what']);
    return ApprovalCard(
      actionId: _str(what['action_id']),
      params: asMap(what['params']),
      why: _str(j['why']),
      confidence: _num(j['confidence']),
      riskTier: _strOrNull(j['risk_tier']),
      blastRadius: _strings(j['blast_radius']),
      expectedOutcome: _strOrNull(j['expected_outcome']),
      rollbackPlan: _strOrNull(j['rollback_plan']),
      securityFlag: j['security_flag'] == true,
      evidence: asList(j['evidence']).map((e) => CardEvidence.fromJson(asMap(e))).toList(),
    );
  }

  final String actionId;
  final Map<String, dynamic> params;
  final String why;
  final double? confidence;
  final String? riskTier;
  final List<String> blastRadius;
  final String? expectedOutcome;
  final String? rollbackPlan;
  final bool securityFlag;
  final List<CardEvidence> evidence;
}

/// One evidence line on an approval card (`card.evidence[]`).
class CardEvidence {
  const CardEvidence(this.id, this.summary, this.verified);

  factory CardEvidence.fromJson(Map<String, dynamic> j) =>
      CardEvidence(_str(j['id']), _str(j['summary']), j['verified'] == true);

  final String id;
  final String summary;
  final bool verified;
}

class Approval {
  const Approval({
    required this.id,
    required this.incidentId,
    required this.status,
    required this.expiresAt,
    required this.card,
  });

  factory Approval.fromJson(Map<String, dynamic> j) => Approval(
        id: _str(j['id']),
        incidentId: _str(j['incident_id']),
        status: _str(j['status']),
        expiresAt: _time(j['expires_at']),
        card: ApprovalCard.fromJson(asMap(j['card'])),
      );

  final String id;
  final String incidentId;
  final String status;
  final DateTime? expiresAt;
  final ApprovalCard card;
}
