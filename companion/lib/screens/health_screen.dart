import 'package:flutter/material.dart';

import '../api.dart';
import '../logic.dart';
import '../models.dart';
import '../theme.dart';
import '../widgets.dart';

/// System health (`GET /api/health`): overall status, components, autonomy mode, baseline.
/// Read-only: the autonomy and LLM switches stay in the dashboard (admin console).
class HealthScreen extends StatelessWidget {
  const HealthScreen({super.key, required this.api});

  final SentinelApi api;

  static const _modes = {
    'off': 'Sentinel recommends fixes; nothing runs on its own.',
    'suggest': 'Every fix waits for an approval before it runs.',
    'auto': 'Low-risk fixes (T1) run on their own when confidence is at least 70%; T2 waits for a person.',
  };

  @override
  Widget build(BuildContext context) => Refreshing<Health>(
        load: api.health,
        every: const Duration(seconds: 15),
        liveEvery: const Duration(seconds: 15),
        skeleton: const SkeletonList(count: 3, itemHeight: 96),
        builder: (context, h, _) {
          final t = context.tokens;
          final overall = h.degradedMode && h.status == 'ok' ? t.warn : t.health(h.status);
          final mode = h.autonomyMode ?? 'unknown';
          return Align(
            alignment: Alignment.topCenter,
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 720),
              child: ListView(
                physics: const AlwaysScrollableScrollPhysics(),
                padding: const EdgeInsets.fromLTRB(Space.page, Space.lg, Space.page, Space.xxl),
                children: [
                  Panel(
                    child: Row(children: [
                      Icon(_icon(h.status), color: overall, size: 28),
                      const SizedBox(width: Space.md),
                      Expanded(
                        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                          Text('Overall: ${h.status}', style: t.headline),
                          Text(
                            h.degradedMode
                                ? 'Running in degraded mode · Sentinel ${h.version}'
                                : 'All systems reporting · Sentinel ${h.version}',
                            style: t.small,
                          ),
                        ]),
                      ),
                    ]),
                  ),
                  const SizedBox(height: Space.md),
                  Section(title: 'Components', children: [
                    for (final e in h.components.entries)
                      Padding(
                        padding: const EdgeInsets.symmetric(vertical: 6),
                        child: Row(children: [
                          Icon(_icon(e.value), size: 18, color: t.health(e.value)),
                          const SizedBox(width: Space.md),
                          Expanded(child: Text(e.key, style: t.mono)),
                          StatusBadge(e.value, color: t.health(e.value)),
                        ]),
                      ),
                  ]),
                  const SizedBox(height: Space.md),
                  Section(title: 'Autonomy', children: [
                    Row(children: [
                      StatusBadge(mode, color: mode == 'auto' ? t.accent : t.muted),
                      const SizedBox(width: Space.sm),
                      Expanded(child: Text('Set from the dashboard', style: t.small)),
                    ]),
                    const SizedBox(height: Space.sm),
                    Text(_modes[mode] ?? 'Mode not reported.', style: t.body.copyWith(fontSize: 14)),
                  ]),
                  const SizedBox(height: Space.md),
                  Section(title: 'Baseline', children: [
                    Row(children: [
                      Expanded(
                        child: Text(
                          switch (h.baselineState) {
                            'ready' => 'Learned. Anomalies are measured against it.',
                            'learning' => 'Still learning normal traffic. Detection is less sensitive until it is ready.',
                            _ => humanize(h.baselineState ?? 'unknown'),
                          },
                          style: t.body.copyWith(fontSize: 14),
                        ),
                      ),
                      const SizedBox(width: Space.md),
                      Text(percent(h.baselineProgress), style: t.metric.copyWith(fontSize: 16)),
                    ]),
                    if (h.baselineProgress != null) ...[
                      const SizedBox(height: Space.sm),
                      LinearProgressIndicator(
                        value: h.baselineProgress!.clamp(0, 1).toDouble(),
                        color: h.baselineState == 'ready' ? t.ok : t.accent,
                        semanticsLabel: 'Baseline learned',
                      ),
                    ],
                  ]),
                ],
              ),
            ),
          );
        },
      );

  static IconData _icon(String status) => switch (status) {
        'ok' || 'healthy' || 'ready' => Icons.check_circle_outline,
        'degraded' || 'learning' => Icons.warning_amber,
        'down' || 'error' => Icons.cancel_outlined,
        _ => Icons.radio_button_unchecked,
      };
}
