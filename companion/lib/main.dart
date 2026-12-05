// Sentinel companion (Flutter): incidents, approvals and health for the on-call engineer's phone.
// The React dashboard (dashboard/) stays the full console; this app reads and decides, it never
// runs chaos or changes settings (D-086).
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/semantics.dart';

import 'api.dart';
import 'screens/approvals_screen.dart';
import 'screens/health_screen.dart';
import 'screens/incidents_screen.dart';
import 'screens/login_screen.dart';

void main() {
  // The binding must exist before SemanticsBinding.instance is touched.
  WidgetsFlutterBinding.ensureInitialized();
  // On the web, build the accessibility tree up front: screen readers and the Playwright check
  // see real labels and buttons instead of one canvas.
  if (kIsWeb) SemanticsBinding.instance.ensureSemantics();
  runApp(SentinelCompanion(api: SentinelApi()));
}

ThemeData sentinelTheme() {
  const bg = Color(0xFF0B0F17);
  const panel = Color(0xFF121826);
  final scheme = ColorScheme.fromSeed(
    seedColor: const Color(0xFF4C9EFF),
    brightness: Brightness.dark,
    surface: panel,
  );
  return ThemeData(
    fontFamily: 'Roboto', // bundled (pubspec.yaml), never fetched from a CDN
    colorScheme: scheme,
    scaffoldBackgroundColor: bg,
    cardTheme: const CardThemeData(color: panel, margin: EdgeInsets.symmetric(horizontal: 12, vertical: 6)),
    appBarTheme: const AppBarTheme(backgroundColor: panel, centerTitle: false),
    useMaterial3: true,
  );
}

class SentinelCompanion extends StatefulWidget {
  const SentinelCompanion({super.key, required this.api});

  final SentinelApi api;

  @override
  State<SentinelCompanion> createState() => _SentinelCompanionState();
}

class _SentinelCompanionState extends State<SentinelCompanion> {
  bool? _signedIn; // null while checking whether the brain needs a login

  @override
  void initState() {
    super.initState();
    widget.api.onUnauthorized = _signOut;
    _probe();
  }

  Future<void> _probe() async {
    try {
      final required = await widget.api.authRequired();
      if (!mounted) return;
      setState(() => _signedIn = !required);
    } catch (_) {
      if (!mounted) return;
      setState(() => _signedIn = false); // the login screen shows the connection error
    }
  }

  void _signOut() {
    widget.api.logout();
    if (mounted) setState(() => _signedIn = false);
  }

  @override
  Widget build(BuildContext context) {
    final Widget home;
    if (_signedIn == null) {
      home = const Scaffold(body: Center(child: CircularProgressIndicator()));
    } else if (_signedIn!) {
      home = HomeShell(api: widget.api, onSignOut: _signOut);
    } else {
      home = LoginScreen(api: widget.api, onSignedIn: () => setState(() => _signedIn = true));
    }
    return MaterialApp(
      title: 'Sentinel',
      debugShowCheckedModeBanner: false,
      theme: sentinelTheme(),
      home: home,
    );
  }
}

/// Bottom navigation: Incidents · Approvals · Health.
class HomeShell extends StatefulWidget {
  const HomeShell({super.key, required this.api, required this.onSignOut});

  final SentinelApi api;
  final VoidCallback onSignOut;

  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell> {
  int _tab = 0;

  @override
  Widget build(BuildContext context) {
    final pages = [
      IncidentsScreen(api: widget.api),
      ApprovalsScreen(api: widget.api),
      HealthScreen(api: widget.api),
    ];
    const titles = ['Incidents', 'Approvals', 'Health'];
    final user = widget.api.user;
    return Scaffold(
      appBar: AppBar(
        title: Text('Sentinel · ${titles[_tab]}'),
        actions: [
          if (user != null)
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 8),
              child: Center(child: Text('${user.username} · ${user.role}')),
            ),
          if (widget.api.token != null)
            IconButton(
              tooltip: 'Log out',
              icon: const Icon(Icons.logout),
              onPressed: widget.onSignOut,
            ),
        ],
      ),
      body: IndexedStack(index: _tab, children: pages),
      bottomNavigationBar: NavigationBar(
        selectedIndex: _tab,
        onDestinationSelected: (i) => setState(() => _tab = i),
        destinations: const [
          NavigationDestination(icon: Icon(Icons.warning_amber_outlined), label: 'Incidents'),
          NavigationDestination(icon: Icon(Icons.how_to_vote_outlined), label: 'Approvals'),
          NavigationDestination(icon: Icon(Icons.monitor_heart_outlined), label: 'Health'),
        ],
      ),
    );
  }
}
