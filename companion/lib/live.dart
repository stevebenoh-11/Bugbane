// Live updates over the brain's existing WebSocket (`/ws?token=<JWT>`, docs/API.md "WebSocket").
// Server -> client only. Screens refetch their REST resource when a matching event arrives; while
// the socket is down they poll every 5 s instead, exactly like the dashboard (live.ts). The socket
// never carries decisions: approvals still go through the REST call in api.dart.
import 'dart:async';
import 'dart:convert';

import 'package:flutter/widgets.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import 'models.dart';

enum LiveStatus { off, connecting, open, closed }

class LiveMessage {
  const LiveMessage(this.type, this.data);

  final String type;
  final Map<String, dynamic> data;

  /// The incident an event concerns (`incident_id`, or `id` on incident summaries).
  String? get incidentId {
    final v = data['incident_id'] ?? (type.startsWith('incident.') ? data['id'] : null);
    return v is String ? v : null;
  }
}

/// `http://host:3001` -> `ws://host:3001/ws?token=...` (`https` -> `wss`).
Uri liveUrl(Uri base, String? token) => base.replace(
      scheme: base.scheme == 'https' ? 'wss' : 'ws',
      path: '/ws',
      queryParameters: token == null ? null : {'token': token},
    );

/// One shared socket for the whole app, with reconnect and backoff (1 s doubling to 15 s).
class LiveHub {
  LiveHub({required this.baseUrl, WebSocketChannel Function(Uri)? connect})
      : _connect = connect ?? WebSocketChannel.connect;

  /// A hub that never connects: screens just poll (tests, or a build without a socket).
  LiveHub.disabled()
      : baseUrl = null,
        _connect = null;

  final Uri? baseUrl;
  final WebSocketChannel Function(Uri)? _connect;

  final ValueNotifier<LiveStatus> status = ValueNotifier(LiveStatus.off);
  final _messages = StreamController<LiveMessage>.broadcast();
  Stream<LiveMessage> get messages => _messages.stream;

  WebSocketChannel? _channel;
  StreamSubscription<Object?>? _sub;
  Timer? _retry;
  Duration _backoff = const Duration(seconds: 1);
  String? _token;
  bool _wanted = false;

  bool get isOpen => status.value == LiveStatus.open;

  void start(String? token) {
    if (_connect == null || baseUrl == null) return;
    _token = token;
    _wanted = true;
    _open();
  }

  void stop() {
    _wanted = false;
    _retry?.cancel();
    _retry = null;
    _sub?.cancel();
    _sub = null;
    _channel?.sink.close();
    _channel = null;
    status.value = _connect == null ? LiveStatus.off : LiveStatus.closed;
  }

  void dispose() {
    stop();
    _messages.close();
    status.dispose();
  }

  Future<void> _open() async {
    _sub?.cancel();
    _channel?.sink.close();
    status.value = LiveStatus.connecting;
    final WebSocketChannel ch;
    try {
      ch = _connect!(liveUrl(baseUrl!, _token));
      _channel = ch;
      await ch.ready;
    } catch (_) {
      _scheduleRetry();
      return;
    }
    if (!_wanted || _channel != ch) return;
    _backoff = const Duration(seconds: 1);
    status.value = LiveStatus.open;
    _sub = ch.stream.listen(
      (raw) {
        try {
          final msg = asMap(jsonDecode(raw is String ? raw : utf8.decode(raw as List<int>)));
          final type = msg['type'];
          if (type is String) _messages.add(LiveMessage(type, asMap(msg['data'])));
        } catch (_) {
          // A malformed frame is ignored; the next poll or event brings the truth.
        }
      },
      onDone: _scheduleRetry,
      onError: (Object _) => _scheduleRetry(),
      cancelOnError: true,
    );
  }

  void _scheduleRetry() {
    if (!_wanted) return;
    status.value = LiveStatus.closed;
    _retry?.cancel();
    _retry = Timer(_backoff, _open);
    final next = _backoff * 2;
    _backoff = next > const Duration(seconds: 15) ? const Duration(seconds: 15) : next;
  }
}

/// Makes the app's hub reachable from any screen.
class LiveScope extends InheritedWidget {
  const LiveScope({super.key, required this.hub, required super.child});

  final LiveHub hub;

  static LiveHub? maybeOf(BuildContext context) => context.dependOnInheritedWidgetOfExactType<LiveScope>()?.hub;

  @override
  bool updateShouldNotify(LiveScope oldWidget) => hub != oldWidget.hub;
}
