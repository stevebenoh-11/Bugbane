import 'package:flutter/material.dart';

import '../api.dart';
import '../logic.dart';
import '../models.dart';
import '../theme.dart';
import '../widgets.dart';
import 'incident_screen.dart';

/// Wide enough for list and detail side by side (tablet landscape, desktop browser).
const double twoPaneWidth = 880;

/// Incidents, open ones first (then by priority), live over the WebSocket. On a wide screen the
/// selected incident opens beside the list instead of on top of it.
class IncidentsScreen extends StatefulWidget {
  const IncidentsScreen({super.key, required this.api});

  final SentinelApi api;

  @override
  State<IncidentsScreen> createState() => _IncidentsScreenState();
}

class _IncidentsScreenState extends State<IncidentsScreen> {
  String? _selected;

  Future<List<IncidentSummary>> _load() async {
    final items = await widget.api.incidents();
    items.sort((a, b) => compareIncidents(
          (open: a.isOpen, priority: a.priorityScore, opened: a.openedAt),
          (open: b.isOpen, priority: b.priorityScore, opened: b.openedAt),
        ));
    return items;
  }

  @override
  Widget build(BuildContext context) => LayoutBuilder(builder: (context, box) {
        final wide = box.maxWidth >= twoPaneWidth;
        final list = Refreshing<List<IncidentSummary>>(
          load: _load,
          refreshOn: const {'incident.created', 'incident.updated'},
          builder: (context, items, _) => _IncidentList(
            items: items,
            selected: wide ? _selected : null,
            onOpen: (id) {
              if (wide) {
                setState(() => _selected = id);
              } else {
                Navigator.of(context).push(
                  MaterialPageRoute<void>(builder: (_) => IncidentScreen(api: widget.api, id: id)),
                );
              }
            },
          ),
        );
        // Single pane: one readable column, like Approvals and Health (tablet portrait, browser).
        if (!wide) {
          return Align(
            alignment: Alignment.topCenter,
            child: ConstrainedBox(constraints: const BoxConstraints(maxWidth: 720), child: list),
          );
        }
        final t = context.tokens;
        return Row(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          SizedBox(width: 380, child: list),
          VerticalDivider(width: 1, color: t.hairline),
          Expanded(
            child: _selected == null
                ? const EmptyView('Select an incident',
                    message: 'Its timeline, diagnosis and any decision waiting for you open here.',
                    icon: Icons.touch_app_outlined)
                : IncidentDetailView(key: ValueKey(_selected), api: widget.api, id: _selected!),
          ),
        ]);
      });
}

class _IncidentList extends StatelessWidget {
  const _IncidentList({required this.items, required this.onOpen, this.selected});

  final List<IncidentSummary> items;
  final void Function(String id) onOpen;
  final String? selected;

  @override
  Widget build(BuildContext context) {
    if (items.isEmpty) {
      return const EmptyView(
        'No incidents',
        message: 'Sentinel is watching. New incidents appear here the moment they are detected.',
        icon: Icons.verified_outlined,
      );
    }
    final t = context.tokens;
    final open = items.where((i) => i.isOpen).toList();
    final closed = items.where((i) => !i.isOpen).toList();
    Widget heading(String text) => Padding(
          padding: const EdgeInsets.fromLTRB(Space.xs, Space.lg, Space.xs, Space.sm),
          child: Semantics(header: true, child: Text(text, style: t.label)),
        );
    Widget tile(IncidentSummary i) => Padding(
          padding: const EdgeInsets.only(bottom: Space.md),
          child: IncidentTile(
            key: ValueKey(i.id),
            incident: i,
            selected: i.id == selected,
            onTap: () => onOpen(i.id),
          ),
        );
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.fromLTRB(Space.page, 0, Space.page, Space.xxl),
      children: [
        heading(open.isEmpty ? 'NOTHING OPEN' : 'OPEN · ${open.length}'),
        ...open.map(tile),
        if (closed.isNotEmpty) ...[heading('CLOSED · ${closed.length}'), ...closed.map(tile)],
      ],
    );
  }
}

/// One incident. When its state changes (live), the border flashes the new state's colour and
/// settles back to the hairline, so a change is noticed without anything moving.
class IncidentTile extends StatefulWidget {
  const IncidentTile({super.key, required this.incident, required this.onTap, this.selected = false});

  final IncidentSummary incident;
  final VoidCallback onTap;
  final bool selected;

  @override
  State<IncidentTile> createState() => _IncidentTileState();
}

class _IncidentTileState extends State<IncidentTile> with SingleTickerProviderStateMixin {
  late final _flash = AnimationController(vsync: this, duration: const Duration(milliseconds: 1600), value: 1);

  @override
  void didUpdateWidget(IncidentTile old) {
    super.didUpdateWidget(old);
    if (old.incident.state != widget.incident.state && !context.reduceMotion) {
      _flash.forward(from: 0);
    }
  }

  @override
  void dispose() {
    _flash.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    final i = widget.incident;
    final stateColor = t.state(i.state);
    // One clear announcement per card for screen readers ("INC-0015, critical, escalated, …"),
    // instead of the merged texts in paint order.
    final label = [
      i.id,
      i.severity,
      humanize(i.state),
      if (i.securityFlag) 'security flag',
      if (i.priorityScore != null) 'priority ${i.priorityScore!.round()}',
      i.title,
      if (i.rootService != null) 'root ${i.rootService}',
      'opened ${ago(i.openedAt)}',
    ].join(', ');
    final resting = widget.selected ? t.accent : t.hairline;
    return AnimatedBuilder(
      animation: _flash,
      builder: (context, child) {
        final k = Curves.easeOutCubic.transform(_flash.value);
        return DecoratedBox(
          decoration: BoxDecoration(
            color: Color.lerp(stateColor.withValues(alpha: 0.14), widget.selected ? t.raised : t.slate, k),
            border: Border.all(color: Color.lerp(stateColor, resting, k)!),
            borderRadius: const BorderRadius.all(Corners.panel),
          ),
          child: child,
        );
      },
      child: Semantics(
        label: label,
        button: true,
        selected: widget.selected,
        excludeSemantics: true,
        child: Material(
          type: MaterialType.transparency,
          child: InkWell(
            onTap: widget.onTap,
            borderRadius: const BorderRadius.all(Corners.panel),
            child: Padding(
              padding: const EdgeInsets.all(Space.lg),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(crossAxisAlignment: CrossAxisAlignment.baseline, textBaseline: TextBaseline.alphabetic, children: [
                    Expanded(child: Text(i.id, style: t.mono.copyWith(color: t.muted, fontSize: 12))),
                    if (i.priorityScore != null) ...[
                      Text('PRIORITY', style: t.label),
                      const SizedBox(width: 6),
                      Text(i.priorityScore!.round().toString(),
                          style: t.metric.copyWith(fontSize: 18, color: t.severity(i.severity))),
                    ],
                  ]),
                  const SizedBox(height: Space.xs),
                  Text(i.title, style: t.title, maxLines: 2, overflow: TextOverflow.ellipsis),
                  const SizedBox(height: Space.sm),
                  Wrap(spacing: 6, runSpacing: 6, children: [
                    StatusBadge(i.severity, color: t.severity(i.severity)),
                    StatusBadge(humanize(i.state), color: stateColor),
                    if (i.securityFlag) StatusBadge('security', color: t.bad, icon: Icons.shield_outlined),
                  ]),
                  const SizedBox(height: Space.sm),
                  Text(
                    [
                      if (i.rootService != null) 'root ${i.rootService}',
                      if (i.category != null) humanize(i.category!),
                      ago(i.openedAt),
                    ].join(' · '),
                    style: t.small,
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
