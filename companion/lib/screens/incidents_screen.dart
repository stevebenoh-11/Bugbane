import 'package:flutter/material.dart';

import '../api.dart';
import '../logic.dart';
import '../models.dart';
import '../widgets.dart';
import 'incident_screen.dart';

class IncidentsScreen extends StatelessWidget {
  const IncidentsScreen({super.key, required this.api});

  final SentinelApi api;

  @override
  Widget build(BuildContext context) => Refreshing<List<IncidentSummary>>(
        load: () async {
          final items = await api.incidents();
          items.sort((a, b) => compareIncidents(
                (open: a.isOpen, priority: a.priorityScore, opened: a.openedAt),
                (open: b.isOpen, priority: b.priorityScore, opened: b.openedAt),
              ));
          return items;
        },
        builder: (context, items, _) => items.isEmpty
            ? const EmptyView('No incidents. Run a scenario from the dashboard\'s Chaos Lab.')
            : ListView.builder(
                itemCount: items.length,
                itemBuilder: (context, i) => IncidentTile(
                  incident: items[i],
                  onTap: () => Navigator.of(context).push(
                    MaterialPageRoute<void>(builder: (_) => IncidentScreen(api: api, id: items[i].id)),
                  ),
                ),
              ),
      );
}

class IncidentTile extends StatelessWidget {
  const IncidentTile({super.key, required this.incident, required this.onTap});

  final IncidentSummary incident;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final i = incident;
    // One clear announcement per card for screen readers ("INC-0015, critical, escalated, …"),
    // instead of the merged texts in paint order.
    final label = [
      i.id,
      i.severity,
      i.state.replaceAll('_', ' ').toLowerCase(),
      if (i.securityFlag) 'security flag',
      if (i.priorityScore != null) 'priority ${i.priorityScore!.round()}',
      i.title,
      if (i.rootService != null) 'root ${i.rootService}',
      'opened ${relativeTime(i.openedAt)}',
    ].join(', ');
    return Card(
      child: Semantics(
        label: label,
        button: true,
        excludeSemantics: true,
        child: InkWell(
          onTap: onTap,
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Text(i.id, style: const TextStyle(color: accentColor, fontFamily: 'monospace')),
                    const SizedBox(width: 8),
                    Tag(i.severity, color: severityColor(i.severity)),
                    const SizedBox(width: 6),
                    Tag(i.state.replaceAll('_', ' '), color: stateColor(i.state)),
                    if (i.securityFlag) ...[
                      const SizedBox(width: 6),
                      const Tag('security', color: badColor, filled: true),
                    ],
                    const Spacer(),
                    if (i.priorityScore != null)
                      Text(i.priorityScore!.round().toString(),
                          style: TextStyle(color: severityColor(i.severity), fontWeight: FontWeight.bold)),
                  ],
                ),
                const SizedBox(height: 6),
                Text(i.title, style: Theme.of(context).textTheme.titleMedium),
                const SizedBox(height: 4),
                Text(
                  [
                    if (i.rootService != null) 'root ${i.rootService}',
                    if (i.category != null) i.category!.replaceAll('_', ' '),
                    'opened ${relativeTime(i.openedAt)}',
                  ].join(' · '),
                  style: const TextStyle(color: mutedColor, fontSize: 12),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
