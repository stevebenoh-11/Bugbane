import 'package:flutter/material.dart';

import '../api.dart';
import '../models.dart';
import '../widgets.dart';

/// System health (`GET /api/health`): overall status, components, autonomy mode, baseline.
/// Read-only: the autonomy and LLM switches stay in the dashboard (admin console).
class HealthScreen extends StatelessWidget {
  const HealthScreen({super.key, required this.api});

  final SentinelApi api;

  @override
  Widget build(BuildContext context) => Refreshing<Health>(
        load: api.health,
        every: const Duration(seconds: 15),
        builder: (context, h, _) => ListView(children: [
          if (h.degradedMode)
            const Card(
              color: Color(0xFF3A2E12),
              child: ListTile(
                leading: Icon(Icons.warning_amber, color: warnColor),
                title: Text('DEGRADED MODE'),
                subtitle: Text('LLM unavailable: root-cause analysis runs on the deterministic fallback.'),
              ),
            ),
          Card(
            child: ListTile(
              leading: Icon(Icons.circle, color: statusColor(h.status)),
              title: Text('Overall: ${h.status}'),
              subtitle: Text('brain ${h.version}'),
            ),
          ),
          Card(
            child: Column(children: [
              for (final e in h.components.entries)
                ListTile(
                  dense: true,
                  leading: Icon(Icons.circle, size: 12, color: statusColor(e.value)),
                  title: Text(e.key),
                  trailing: Text(e.value),
                ),
            ]),
          ),
          Card(
            child: Column(children: [
              ListTile(
                title: const Text('Autonomy mode'),
                trailing: Text((h.autonomyMode ?? 'unknown').toUpperCase()),
                subtitle: const Text('off = recommend only · suggest = approve to run · auto = policy tiers'),
              ),
              ListTile(
                title: const Text('Baseline'),
                trailing: Text(h.baselineState ?? 'unknown'),
                subtitle: h.baselineProgress == null
                    ? null
                    : LinearProgressIndicator(value: h.baselineProgress!.clamp(0, 1).toDouble()),
              ),
            ]),
          ),
        ]),
      );
}
