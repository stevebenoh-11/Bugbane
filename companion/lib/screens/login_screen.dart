import 'package:flutter/material.dart';

import '../api.dart';
import '../logic.dart';
import '../theme.dart';

class LoginScreen extends StatefulWidget {
  const LoginScreen({super.key, required this.api, required this.onSignedIn});

  final SentinelApi api;
  final VoidCallback onSignedIn;

  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> {
  final _user = TextEditingController();
  final _password = TextEditingController();
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    _user.dispose();
    _password.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    if (_user.text.trim().isEmpty || _password.text.isEmpty) {
      setState(() => _error = 'Enter a username and a password.');
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await widget.api.login(_user.text.trim(), _password.text);
      _password.clear();
      widget.onSignedIn();
    } on ApiError catch (e) {
      setState(() => _error = e.status == 401 ? 'Wrong username or password.' : loadErrorText(e, status: e.status));
    } catch (e) {
      setState(() => _error = loadErrorText(e));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(Space.xxl),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 360),
              child: AutofillGroup(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Row(children: [
                      Icon(Icons.shield_outlined, size: 28, color: t.accent),
                      const SizedBox(width: Space.sm),
                      Text('Sentinel', style: t.headline.copyWith(fontSize: 24, letterSpacing: -0.4)),
                    ]),
                    const SizedBox(height: Space.xs),
                    Text('On-call companion: incidents, decisions and health.', style: t.small),
                    const SizedBox(height: Space.xxl + Space.sm),
                    TextField(
                      controller: _user,
                      decoration: const InputDecoration(labelText: 'Username'),
                      autofillHints: const [AutofillHints.username],
                      textInputAction: TextInputAction.next,
                    ),
                    const SizedBox(height: Space.md),
                    TextField(
                      controller: _password,
                      decoration: const InputDecoration(labelText: 'Password'),
                      obscureText: true,
                      autofillHints: const [AutofillHints.password],
                      onSubmitted: (_) => _submit(),
                    ),
                    // The error line keeps its height whether or not there is an error, so the
                    // form never jumps.
                    ConstrainedBox(
                      constraints: const BoxConstraints(minHeight: 40),
                      child: Padding(
                        padding: const EdgeInsets.symmetric(vertical: Space.sm),
                        child: Semantics(
                          liveRegion: true,
                          child: Text(_error ?? '', style: t.small.copyWith(color: t.bad)),
                        ),
                      ),
                    ),
                    FilledButton(
                      onPressed: _busy ? null : _submit,
                      child: _busy
                          ? SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2, color: t.inkOnBlue))
                          : const Text('Sign in'),
                    ),
                    const SizedBox(height: Space.lg),
                    Text('Same account as the Sentinel dashboard.', style: t.small, textAlign: TextAlign.center),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
