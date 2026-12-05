// Small shared widgets: status chips, error and empty states, a periodic-refresh loader.
import 'dart:async';

import 'package:flutter/material.dart';

const okColor = Color(0xFF2FBF71);
const warnColor = Color(0xFFE8A93A);
const badColor = Color(0xFFEF5350);
const mutedColor = Color(0xFF8A94A6);
const accentColor = Color(0xFF4C9EFF);

Color severityColor(String severity) => switch (severity) {
      'critical' => badColor,
      'warning' || 'high' => warnColor,
      _ => accentColor,
    };

Color stateColor(String state) => switch (state) {
      'RESOLVED' => okColor,
      'ESCALATED' || 'FAILED' => badColor,
      'AWAITING_APPROVAL' => warnColor,
      _ => accentColor,
    };

Color statusColor(String status) => switch (status) {
      'ok' => okColor,
      'degraded' || 'learning' => warnColor,
      'down' => badColor,
      _ => mutedColor,
    };

Color pdsaColor(String stage) => switch (stage) {
      'Plan' => accentColor,
      'Do' => warnColor,
      'Study' => const Color(0xFFB392F0),
      _ => okColor,
    };

/// An outlined label, e.g. CRITICAL or RESOLVED.
class Tag extends StatelessWidget {
  const Tag(this.text, {super.key, this.color = mutedColor, this.filled = false});

  final String text;
  final Color color;
  final bool filled;

  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
        decoration: BoxDecoration(
          color: filled ? color.withValues(alpha: 0.15) : null,
          border: filled ? null : Border.all(color: color),
          borderRadius: BorderRadius.circular(4),
        ),
        child: Text(
          text.toUpperCase(),
          style: TextStyle(color: color, fontSize: 11, fontWeight: FontWeight.w600, letterSpacing: 0.4),
        ),
      );
}

class ErrorView extends StatelessWidget {
  const ErrorView(this.error, {super.key, this.onRetry});

  final Object error;
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) => Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const Icon(Icons.cloud_off, color: badColor, size: 36),
              const SizedBox(height: 8),
              Text('Cannot reach the brain: $error', textAlign: TextAlign.center),
              if (onRetry != null) ...[
                const SizedBox(height: 12),
                OutlinedButton(onPressed: onRetry, child: const Text('Retry')),
              ],
            ],
          ),
        ),
      );
}

class EmptyView extends StatelessWidget {
  const EmptyView(this.message, {super.key});

  final String message;

  @override
  Widget build(BuildContext context) => ListView(
        // a ListView so pull-to-refresh still works on an empty list
        children: [
          Padding(
            padding: const EdgeInsets.all(32),
            child: Text(message, textAlign: TextAlign.center, style: const TextStyle(color: mutedColor)),
          ),
        ],
      );
}

/// Loads `load()` now and every `every`; pull to refresh; shows errors with a retry.
class Refreshing<T> extends StatefulWidget {
  const Refreshing({super.key, required this.load, required this.builder, this.every = const Duration(seconds: 10)});

  final Future<T> Function() load;
  final Widget Function(BuildContext context, T data, Future<void> Function() reload) builder;
  final Duration every;

  @override
  State<Refreshing<T>> createState() => _RefreshingState<T>();
}

class _RefreshingState<T> extends State<Refreshing<T>> {
  T? _data;
  Object? _error;
  Timer? _timer;

  @override
  void initState() {
    super.initState();
    _reload();
    _timer = Timer.periodic(widget.every, (_) => _reload());
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  Future<void> _reload() async {
    try {
      final data = await widget.load();
      if (!mounted) return;
      setState(() {
        _data = data;
        _error = null;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() => _error = e);
    }
  }

  @override
  Widget build(BuildContext context) {
    final data = _data;
    if (data == null) {
      if (_error != null) return ErrorView(_error!, onRetry: _reload);
      return const Center(child: CircularProgressIndicator());
    }
    return RefreshIndicator(
      onRefresh: _reload,
      child: Column(
        children: [
          if (_error != null)
            MaterialBanner(
              content: Text('Showing the last data: $_error'),
              actions: [TextButton(onPressed: _reload, child: const Text('Retry'))],
            ),
          Expanded(child: widget.builder(context, data, _reload)),
        ],
      ),
    );
  }
}
