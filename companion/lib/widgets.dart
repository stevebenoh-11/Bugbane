// Shared building blocks. Every colour and text style comes from the theme (theme.dart).
import 'dart:async';

import 'package:flutter/material.dart';

import 'api.dart';
import 'live.dart';
import 'logic.dart';
import 'theme.dart';

/// A status label: the word in its status colour over a faint tint of it, with a 1 px border of
/// the same colour (DESIGN.md "Tint-Not-Fill"). Text is always present, so colour is never alone.
class StatusBadge extends StatelessWidget {
  const StatusBadge(this.text, {super.key, this.color, this.icon});

  final String text;
  final Color? color;
  final IconData? icon;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    final c = color ?? t.muted;
    return Container(
      constraints: const BoxConstraints(minHeight: 22),
      padding: EdgeInsets.fromLTRB(icon == null ? 8 : 6, 2, 8, 2),
      decoration: BoxDecoration(
        color: c.withValues(alpha: 0.12),
        border: Border.all(color: c.withValues(alpha: 0.7)),
        borderRadius: BorderRadius.circular(999),
      ),
      child: Row(mainAxisSize: MainAxisSize.min, children: [
        if (icon != null) ...[Icon(icon, size: 12, color: c), const SizedBox(width: 4)],
        Flexible(
          child: Text(
            text.toUpperCase(),
            overflow: TextOverflow.ellipsis,
            style: t.label.copyWith(color: c, letterSpacing: 0.5, height: 1.2),
          ),
        ),
      ]),
    );
  }
}

/// A neutral identifier chip (service name, evidence kind): mono, 4 px corners.
class IdChip extends StatelessWidget {
  const IdChip(this.text, {super.key});

  final String text;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
      decoration: BoxDecoration(
        color: t.raised,
        border: Border.all(color: t.hairline),
        borderRadius: const BorderRadius.all(Corners.tag),
      ),
      child: Text(text, style: t.mono.copyWith(fontSize: 12)),
    );
  }
}

/// A flat Console Slate panel with a hairline border (no shadow: depth is tonal).
class Panel extends StatelessWidget {
  const Panel({super.key, required this.child, this.padding = const EdgeInsets.all(Space.lg), this.borderColor});

  final Widget child;
  final EdgeInsets padding;
  final Color? borderColor;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return DecoratedBox(
      decoration: BoxDecoration(
        color: t.slate,
        border: Border.all(color: borderColor ?? t.hairline),
        borderRadius: const BorderRadius.all(Corners.panel),
      ),
      child: Padding(padding: padding, child: child),
    );
  }
}

/// A section: a quiet uppercase heading (a real heading for screen readers) over its content.
class Section extends StatelessWidget {
  const Section({super.key, required this.title, required this.children, this.empty, this.trailing});

  final String title;
  final List<Widget> children;
  final String? empty;
  final Widget? trailing;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return Semantics(
      // One accessibility container per section, with a real heading, so a screen reader can
      // jump between sections instead of hearing the whole page as one block.
      container: true,
      child: Panel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(children: [
              Expanded(
                child: Semantics(
                  // Its own node: a header flag on the section itself makes Flutter web render the
                  // whole section as one <header> landmark instead of a heading.
                  container: true,
                  header: true,
                  child: Text(title.toUpperCase(), style: t.label),
                ),
              ),
              if (trailing != null) trailing!,
            ]),
            const SizedBox(height: Space.md),
            if (children.isEmpty && empty != null) Text(empty!, style: t.small),
            ...children,
          ],
        ),
      ),
    );
  }
}

/// Label over value (incident facts, approval facts).
class Fact extends StatelessWidget {
  const Fact(this.label, this.value, {super.key, this.valueStyle});

  final String label;
  final String value;
  final TextStyle? valueStyle;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: [
        Text(label.toUpperCase(), style: t.label),
        const SizedBox(height: 2),
        Text(value, style: valueStyle ?? t.body.copyWith(fontFeatures: t.metric.fontFeatures)),
      ],
    );
  }
}

/// A full-width notice strip (DEGRADED MODE, stale data): status tint and border, bold lead word.
class Notice extends StatelessWidget {
  const Notice({super.key, required this.lead, required this.message, required this.color, this.icon, this.action});

  final String lead;
  final String message;
  final Color color;
  final IconData? icon;
  final Widget? action;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return Semantics(
      container: true,
      liveRegion: true,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: Space.md, vertical: 10),
        decoration: BoxDecoration(
          color: color.withValues(alpha: 0.1),
          border: Border.all(color: color.withValues(alpha: 0.55)),
          borderRadius: const BorderRadius.all(Corners.panel),
        ),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(icon ?? Icons.info_outline, size: 18, color: color),
          const SizedBox(width: Space.sm),
          Expanded(
            child: Text.rich(TextSpan(children: [
              TextSpan(text: '$lead  ', style: t.label.copyWith(color: color, fontSize: 12)),
              TextSpan(text: message, style: t.small.copyWith(color: t.text)),
            ])),
          ),
          if (action != null) action!,
        ]),
      ),
    );
  }
}

/// Load failure with nothing to show yet: what failed, and a retry.
class ErrorView extends StatelessWidget {
  const ErrorView(this.error, {super.key, this.onRetry});

  final Object error;
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    final status = error is ApiError ? (error as ApiError).status : null;
    return ListView(
      padding: const EdgeInsets.all(Space.xxl),
      children: [
        const SizedBox(height: 48),
        Icon(Icons.cloud_off_outlined, color: t.muted, size: 32),
        const SizedBox(height: Space.md),
        Text('Couldn’t load this', textAlign: TextAlign.center, style: t.title),
        const SizedBox(height: Space.xs),
        Text(loadErrorText(error, status: status), textAlign: TextAlign.center, style: t.small),
        if (onRetry != null) ...[
          const SizedBox(height: Space.lg),
          Center(child: OutlinedButton(onPressed: onRetry, child: const Text('Try again'))),
        ],
      ],
    );
  }
}

/// An empty list that explains itself (and still pulls to refresh).
class EmptyView extends StatelessWidget {
  const EmptyView(this.title, {super.key, this.message, this.icon = Icons.check_circle_outline});

  final String title;
  final String? message;
  final IconData icon;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(Space.xxl),
      children: [
        const SizedBox(height: 48),
        Icon(icon, color: t.muted, size: 32),
        const SizedBox(height: Space.md),
        Text(title, textAlign: TextAlign.center, style: t.title),
        if (message != null) ...[
          const SizedBox(height: Space.xs),
          Text(message!, textAlign: TextAlign.center, style: t.small),
        ],
      ],
    );
  }
}

/// Placeholder blocks shaped like the content that is loading (reserves its height: no jump).
class SkeletonList extends StatefulWidget {
  const SkeletonList({super.key, this.count = 4, this.itemHeight = 112});

  final int count;
  final double itemHeight;

  @override
  State<SkeletonList> createState() => _SkeletonListState();
}

class _SkeletonListState extends State<SkeletonList> with SingleTickerProviderStateMixin {
  late final _pulse = AnimationController(vsync: this, duration: const Duration(milliseconds: 1400));

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (context.reduceMotion) {
      _pulse.stop();
      _pulse.value = 1;
    } else if (!_pulse.isAnimating) {
      _pulse.repeat(reverse: true);
    }
  }

  @override
  void dispose() {
    _pulse.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    Widget bar(double w, double h) => Container(
          width: w,
          height: h,
          decoration: BoxDecoration(color: t.raised, borderRadius: const BorderRadius.all(Corners.tag)),
        );
    return Semantics(
      label: 'Loading',
      child: FadeTransition(
        opacity: Tween<double>(begin: 0.55, end: 1).animate(CurvedAnimation(parent: _pulse, curve: Curves.easeInOut)),
        child: ListView.separated(
          physics: const NeverScrollableScrollPhysics(),
          padding: const EdgeInsets.all(Space.page),
          itemCount: widget.count,
          separatorBuilder: (_, __) => const SizedBox(height: Space.md),
          itemBuilder: (_, __) => SizedBox(
            height: widget.itemHeight,
            child: Panel(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                bar(72, 12),
                const SizedBox(height: Space.md),
                bar(double.infinity, 16),
                const SizedBox(height: Space.sm),
                bar(180, 12),
              ]),
            ),
          ),
        ),
      ),
    );
  }
}

/// Rebuilds every `every` (countdowns, "3m ago").
class Ticking extends StatefulWidget {
  const Ticking({super.key, required this.builder, this.every = const Duration(seconds: 1)});

  final WidgetBuilder builder;
  final Duration every;

  @override
  State<Ticking> createState() => _TickingState();
}

class _TickingState extends State<Ticking> {
  Timer? _timer;

  @override
  void initState() {
    super.initState();
    _timer = Timer.periodic(widget.every, (_) {
      if (mounted) setState(() {});
    });
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => widget.builder(context);
}

/// Loads `load()` now, again whenever a matching live event arrives, and on a timer: every
/// `every` while the live socket is down (or no events apply), every `liveEvery` while it is up.
/// Pull to refresh; keeps the last data on screen with a "stale" note when a refresh fails.
class Refreshing<T> extends StatefulWidget {
  const Refreshing({
    super.key,
    required this.load,
    required this.builder,
    this.every = const Duration(seconds: 5),
    this.liveEvery = const Duration(seconds: 30),
    this.refreshOn = const {},
    this.accept,
    this.skeleton,
  });

  final Future<T> Function() load;
  final Widget Function(BuildContext context, T data, Future<void> Function() reload) builder;
  final Duration every;
  final Duration liveEvery;

  /// Live event types that make this view refetch (docs/API.md "WebSocket").
  final Set<String> refreshOn;

  /// Optional filter, e.g. only events about this incident.
  final bool Function(LiveMessage message)? accept;
  final Widget? skeleton;

  @override
  State<Refreshing<T>> createState() => _RefreshingState<T>();
}

class _RefreshingState<T> extends State<Refreshing<T>> {
  T? _data;
  Object? _error;
  DateTime? _loadedAt;
  Timer? _timer;
  Timer? _debounce;
  LiveHub? _hub;
  StreamSubscription<LiveMessage>? _sub;
  bool _loading = false;

  @override
  void initState() {
    super.initState();
    _reload();
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final hub = LiveScope.maybeOf(context);
    if (hub == _hub) return;
    _sub?.cancel();
    _hub?.status.removeListener(_onLiveStatus);
    _hub = hub;
    if (hub != null && widget.refreshOn.isNotEmpty) {
      _sub = hub.messages.listen(_onMessage);
      hub.status.addListener(_onLiveStatus);
    }
  }

  @override
  void dispose() {
    _timer?.cancel();
    _debounce?.cancel();
    _sub?.cancel();
    _hub?.status.removeListener(_onLiveStatus);
    super.dispose();
  }

  bool get _live => widget.refreshOn.isNotEmpty && (_hub?.isOpen ?? false);

  void _onMessage(LiveMessage m) {
    if (!widget.refreshOn.contains(m.type)) return;
    if (widget.accept != null && !widget.accept!(m)) return;
    // Bursts of events (agent traces) become one refetch.
    _debounce?.cancel();
    _debounce = Timer(const Duration(milliseconds: 300), _reload);
  }

  void _onLiveStatus() {
    // Socket came back: catch up now. Socket dropped: fall back to the short poll.
    if (_live) _reload();
    _schedule();
  }

  void _schedule() {
    _timer?.cancel();
    if (!mounted) return;
    _timer = Timer(_live ? widget.liveEvery : widget.every, _reload);
  }

  Future<void> _reload() async {
    if (_loading) return;
    _loading = true;
    try {
      final data = await widget.load();
      if (!mounted) return;
      setState(() {
        _data = data;
        _error = null;
        _loadedAt = DateTime.now();
      });
    } catch (e) {
      if (!mounted) return;
      setState(() => _error = e);
    } finally {
      _loading = false;
      _schedule();
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    final data = _data;
    if (data == null) {
      if (_error != null) return RefreshIndicator(onRefresh: _reload, child: ErrorView(_error!, onRetry: _reload));
      return widget.skeleton ?? const SkeletonList();
    }
    return RefreshIndicator(
      onRefresh: _reload,
      color: t.accent,
      backgroundColor: t.raised,
      child: Column(
        children: [
          if (_error != null)
            Padding(
              padding: const EdgeInsets.fromLTRB(Space.page, Space.md, Space.page, 0),
              child: Ticking(
                every: const Duration(seconds: 5),
                builder: (_) => Notice(
                  lead: 'STALE',
                  message: 'Showing data from ${ago(_loadedAt?.toUtc())}. '
                      '${loadErrorText(_error!, status: _error is ApiError ? (_error as ApiError).status : null)}',
                  color: t.warn,
                  icon: Icons.sync_problem,
                  action: TextButton(onPressed: _reload, child: const Text('Retry')),
                ),
              ),
            ),
          Expanded(child: widget.builder(context, data, _reload)),
        ],
      ),
    );
  }
}
