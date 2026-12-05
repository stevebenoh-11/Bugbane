// API samples in the shape the live brain returns (docs/API.md); identifiers are illustrative.

const healthJson = <String, dynamic>{
  'status': 'ok',
  'version': '0.1.0',
  'components': {'brain': 'ok', 'executor': 'ok', 'db': 'ok', 'prometheus': 'ok', 'collectors': 'ok', 'llm': 'disabled'},
  'autonomy_mode': 'auto',
  'degraded_mode': true,
  'baseline': {'state': 'ready', 'progress': 1.0},
};

const incidentSummaryJson = <String, dynamic>{
  'id': 'INC-0031',
  'title': 'inventory latency degradation affecting orders, gateway',
  'state': 'AWAITING_APPROVAL',
  'severity': 'critical',
  'priority_score': 87.0,
  'root_service': 'inventory',
  'category': 'dependency_failure',
  'confidence': 1.0,
  'affected_services': ['inventory', 'orders', 'gateway'],
  'opened_at': '2026-12-06T09:00:00Z',
  'resolved_at': null,
  'degraded_mode': true,
  'security_flag': true,
};

const incidentDetailJson = <String, dynamic>{
  ...incidentSummaryJson,
  'rca_status': 'CONCLUSIVE',
  'timeline': [
    {'ts': '2026-12-06T09:00:41Z', 'kind': 'approval_requested', 'message': 'isolate_service needs approval', 'ref': 'APR-0012'},
    {'ts': '2026-12-06T09:00:00Z', 'kind': 'detected', 'message': 'inventory p95 1210 ms vs baseline 5 ms', 'ref': 'AN-0500'},
    {'ts': '2026-12-06T09:00:30Z', 'kind': 'diagnosed', 'message': 'RCA CONCLUSIVE: inventory dependency_failure', 'ref': null},
  ],
  'hypotheses': [
    {
      'id': 'HYP-0040',
      'rank': 1,
      'root_service': 'inventory',
      'category': 'dependency_failure',
      'explanation': 'inventory became slow first; orders and gateway call it.',
      'claims': [
        {'text': 'inventory p95 rose to 1210 ms', 'evidence_id': 'EV-0440', 'verified': true, 'reason': null},
        {'text': 'image inventory:v9 deployed', 'evidence_id': 'EV-0441', 'verified': false, 'reason': 'entity not in inventory'},
      ],
      'final_confidence': 1.0,
      'status': 'accepted',
    },
  ],
  'plans': [
    {
      'id': 'PLAN-0020',
      'steps': [
        {'action_id': 'isolate_service', 'params': {'service': 'inventory'}, 'rationale': 'Stop the slow dependency'},
      ],
      'risk_tier': 'T2',
      'policy_decision': 'approval',
      'policy_reasons': ['incident evidence contains quarantined telemetry: approval required'],
    },
  ],
  'actions': [],
  'evidence': [
    {'id': 'EV-0440', 'kind': 'metric', 'source': 'detector:ewma:p95_ms{service=inventory}', 'summary': 'inventory p95 1210 ms', 'quarantined': false},
    {'id': 'EV-0445', 'kind': 'log', 'source': 'logs:security-sweep{service=payments}', 'summary': 'payments logged 5 instruction-like line(s)', 'quarantined': true},
  ],
};

const approvalJson = <String, dynamic>{
  'id': 'APR-0012',
  'incident_id': 'INC-0031',
  'action_id': 'ACT-0040',
  'status': 'pending',
  'requested_at': '2026-12-06T09:00:41Z',
  'expires_at': '2026-12-06T09:10:41Z',
  'card': {
    'what': {'action_id': 'isolate_service', 'params': {'service': 'inventory'}},
    'why': 'inventory latency drives orders and gateway errors (EV-0440)',
    'evidence': [{'id': 'EV-0440', 'summary': 'inventory p95 1210 ms', 'verified': true}],
    'confidence': 1.0,
    'risk_tier': 'T2',
    'blast_radius': ['inventory', 'orders', 'gateway'],
    'expected_outcome': 'gateway degraded but up within 60 s',
    'rollback_plan': 'unisolate_service inventory',
    'security_flag': true,
  },
  'decided_by': null,
  'decision': null,
  'reason': null,
  'decided_at': null,
};
