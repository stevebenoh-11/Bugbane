// Sentinel companion (Flutter): incidents, approvals and health for the on-call engineer's phone.
// The React dashboard (dashboard/) stays the full console; this app reads and decides, it never
// runs chaos or changes settings (D-086). Look and feel: DESIGN.md via theme.dart (D-089).
import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/semantics.dart';

import 'api.dart';
import 'live.dart';
import 'models.dart';
import 'screens/approvals_screen.dart';
import 'screens/health_screen.dart';
import 'screens/incidents_screen.dart';
import 'screens/login_screen.dart';
import 'theme.dart';
import 'widgets.dart';

export 'theme.dart' show sentinelTheme;

void main() {
  // The binding must exist before SemanticsBinding.instance is touched.
  WidgetsFlutterBinding.ensureInitialized();
  // On the web, build the accessibility tree up front: screen readers and the Playwright check
  // see real labels and buttons instead of one canvas.
  if (kIsWeb) SemanticsBinding.instance.ensureSemantics();
  final api = SentinelApi();
  runApp(SentinelCompanion(api: api, live: LiveHub(baseUrl: api.baseUrl)));
}

class SentinelCompanion extends StatefulWidget {
  const SentinelCompanion({super.key, required this.api, this.live});

  final SentinelApi api;

  /// The live socket; without one (tests) every screen simply polls.
  final LiveHub? live;

  @override
  State<SentinelCompanion> createState() => _SentinelCompanionState();
}

class _SentinelCompanionState extends State<SentinelCompanion> {
  bool? _signedIn; // null while checking whether the brain needs a login
  late final LiveHub _live = widget.live ?? LiveHub.disabled();

  @override
  void initState() {
    super.initState();
    widget.api.onUnauthorized = _signOut;
    _probe();
  }

  @override
  void dispose() {
    _live.dispose();
    super.dispose();
  }

  Future<void> _probe() async {
    try {
      final required = await widget.api.authRequired();
      if (!mounted) return;
      setState(() => _signedIn = !required);
      if (!required) _live.start(null);
    } catch (_) {
      if (!mounted) return;
      setState(() => _signedIn = false); // the login screen shows the connection error
    }
  }

  void _signIn() {
    setState(() => _signedIn = true);
    _live.start(widget.api.token);
  }

  void _signOut() {
    _live.stop();
    widget.api.logout();
    if (mounted) setState(() => _signedIn = false);
  }

  @override
  Widget build(BuildContext context) {
    final Widget home;
    if (_signedIn == null) {
      home = const Scaffold(body: SkeletonList(count: 3));
    } else if (_signedIn!) {
      home = HomeShell(api: widget.api, onSignOut: _signOut);
    } else {
      home = LoginScreen(api: widget.api, onSignedIn: _signIn);
    }
    return LiveScope(
      hub: _live,
      child: MaterialApp(
        title: 'Sentinel',
        debugShowCheckedModeBanner: false,
        theme: sentinelTheme(),
        themeMode: ThemeMode.dark,
        home: home,
      ),
    );
  }
}

/// Phone: bottom navigation. Wide screens (>= 840 dp): a navigation rail. Tabs: Incidents ·
/// Approvals (with a count of decisions waiting) · Health.
class HomeShell extends StatefulWidget {
  const HomeShell({super.key, required this.api, required this.onSignOut});

  final SentinelApi api;
  final VoidCallback onSignOut;

  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell> {
  int _tab = 0;
  int _pending = 0;
  bool _degraded = false;
  Timer? _approvalsTimer;
  Timer? _healthTimer;
  StreamSubscription<LiveMessage>? _sub;
  LiveHub? _hub;

  @override
  void initState() {
    super.initState();
    _countApprovals();
    _checkHealth();
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final hub = LiveScope.maybeOf(context);
    if (hub == _hub) return;
    _sub?.cancel();
    _hub = hub;
    _sub = hub?.messages.listen((m) {
      if (m.type == 'approval.requested' || m.type == 'incident.updated') _countApprovals();
    });
  }

  @override
  void dispose() {
    _approvalsTimer?.cancel();
    _healthTimer?.cancel();
    _sub?.cancel();
    super.dispose();
  }

  Future<void> _countApprovals() async {
    _approvalsTimer?.cancel();
    try {
      final items = await widget.api.pendingApprovals();
      if (mounted) setState(() => _pending = items.length);
    } catch (_) {
      // The Approvals tab shows its own error; the badge keeps its last count.
    }
    if (mounted) {
      _approvalsTimer = Timer(Duration(seconds: (_hub?.isOpen ?? false) ? 30 : 5), _countApprovals);
    }
  }

  Future<void> _checkHealth() async {
    _healthTimer?.cancel();
    try {
      final Health h = await widget.api.health();
      if (mounted) setState(() => _degraded = h.degradedMode);
    } catch (_) {
      // Health tab reports it.
    }
    if (mounted) _healthTimer = Timer(const Duration(seconds: 15), _checkHealth);
  }

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    const titles = ['Incidents', 'Approvals', 'Health'];
    final pages = [
      IncidentsScreen(api: widget.api),
      ApprovalsScreen(api: widget.api),
      HealthScreen(api: widget.api),
    ];
    final approvalsIcon = Badge(
      isLabelVisible: _pending > 0,
      label: Text('$_pending'),
      child: const Icon(Icons.fact_check_outlined),
    );
    final destinations = [
      (icon: const Icon(Icons.warning_amber_outlined), selected: const Icon(Icons.warning_amber), label: 'Incidents'),
      (
        icon: approvalsIcon,
        selected: Badge(isLabelVisible: _pending > 0, label: Text('$_pending'), child: const Icon(Icons.fact_check)),
        label: 'Approvals'
      ),
      (icon: const Icon(Icons.monitor_heart_outlined), selected: const Icon(Icons.monitor_heart), label: 'Health'),
    ];
    final body = Column(children: [
      if (_degraded)
        Padding(
          padding: const EdgeInsets.fromLTRB(Space.page, Space.md, Space.page, 0),
          child: Notice(
            lead: 'DEGRADED MODE',
            message: 'The LLM is off. Root-cause analysis uses the deterministic fallback.',
            color: t.warn,
            icon: Icons.warning_amber,
          ),
        ),
      Expanded(child: IndexedStack(index: _tab, children: pages)),
    ]);
    return LayoutBuilder(builder: (context, box) {
      final wide = box.maxWidth >= 840;
      return Scaffold(
        appBar: AppBar(
          title: Text(titles[_tab]),
          actions: [
            const _LiveIndicator(),
            _AccountMenu(user: widget.api.user, canSignOut: widget.api.token != null, onSignOut: widget.onSignOut),
            const SizedBox(width: Space.xs),
          ],
        ),
        body: wide
            ? Row(children: [
                NavigationRail(
                  selectedIndex: _tab,
                  onDestinationSelected: (i) => setState(() => _tab = i),
                  destinations: [
                    for (final d in destinations)
                      NavigationRailDestination(icon: d.icon, selectedIcon: d.selected, label: Text(d.label)),
                  ],
                ),
                VerticalDivider(width: 1, color: t.hairline),
                Expanded(child: body),
              ])
            : body,
        bottomNavigationBar: wide
            ? null
            : DecoratedBox(
                decoration: BoxDecoration(border: Border(top: BorderSide(color: t.hairline))),
                child: NavigationBar(
                  selectedIndex: _tab,
                  onDestinationSelected: (i) => setState(() => _tab = i),
                  destinations: [
                    for (final d in destinations)
                      NavigationDestination(icon: d.icon, selectedIcon: d.selected, label: d.label),
                  ],
                ),
              ),
      );
    });
  }
}

/// "Live" while the WebSocket is up; "Polling" (every 5 s) while it reconnects.
class _LiveIndicator extends StatelessWidget {
  const _LiveIndicator();

  @override
  Widget build(BuildContext context) {
    final hub = LiveScope.maybeOf(context);
    if (hub == null) return const SizedBox.shrink();
    final t = context.tokens;
    return ValueListenableBuilder<LiveStatus>(
      valueListenable: hub.status,
      builder: (context, s, _) {
        if (s == LiveStatus.off) return const SizedBox.shrink();
        final open = s == LiveStatus.open;
        final text = open ? 'Live' : 'Polling';
        return Tooltip(
          message: open ? 'Updates arrive as they happen.' : 'Live connection lost; refreshing every 5 s.',
          child: Semantics(
            label: open ? 'Live updates on' : 'Live updates off, polling every 5 seconds',
            excludeSemantics: true,
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: Space.sm),
              child: Row(mainAxisSize: MainAxisSize.min, children: [
                Icon(open ? Icons.circle : Icons.circle_outlined, size: 8, color: open ? t.ok : t.warn),
                const SizedBox(width: 6),
                Text(text, style: t.small.copyWith(fontSize: 12, color: open ? t.text : t.warn)),
              ]),
            ),
          ),
        );
      },
    );
  }
}

class _AccountMenu extends StatelessWidget {
  const _AccountMenu({required this.user, required this.canSignOut, required this.onSignOut});

  final User? user;
  final bool canSignOut;
  final VoidCallback onSignOut;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    if (user == null && !canSignOut) return const SizedBox.shrink();
    return PopupMenuButton<String>(
      tooltip: 'Account',
      icon: const Icon(Icons.account_circle_outlined),
      onSelected: (v) {
        if (v == 'out') onSignOut();
      },
      itemBuilder: (_) => [
        if (user != null)
          PopupMenuItem<String>(
            enabled: false,
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(user!.username, style: t.title.copyWith(fontSize: 15)),
              Text('Role: ${user!.role}', style: t.small),
            ]),
          ),
        if (canSignOut) const PopupMenuItem<String>(value: 'out', child: Text('Log out')),
      ],
    );
  }
}
