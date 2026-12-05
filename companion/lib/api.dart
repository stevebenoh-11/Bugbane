// REST client for the Sentinel brain (docs/API.md). Same origin on the web (the companion's nginx
// proxies /api to the brain); on a device, pass --dart-define=SENTINEL_API=https://<host>.
import 'dart:convert';

import 'package:http/http.dart' as http;

import 'models.dart';

/// A non-2xx answer, decoded from the API's `{"error": {"code", "message"}}` body.
class ApiError implements Exception {
  ApiError(this.status, this.code, this.message);

  final int status;
  final String code;
  final String message;

  @override
  String toString() => message;
}

/// Base URL: the build-time define, else the page's own origin (web), else the local brain.
Uri defaultBaseUrl() {
  const configured = String.fromEnvironment('SENTINEL_API');
  if (configured.isNotEmpty) return Uri.parse(configured);
  final base = Uri.base;
  if (base.scheme == 'http' || base.scheme == 'https') {
    return Uri(scheme: base.scheme, host: base.host, port: base.port);
  }
  return Uri.parse('http://127.0.0.1:8000');
}

class SentinelApi {
  SentinelApi({http.Client? client, Uri? baseUrl})
      : _client = client ?? http.Client(),
        _base = baseUrl ?? defaultBaseUrl();

  final http.Client _client;
  final Uri _base;

  /// The brain's origin (the live WebSocket is derived from it).
  Uri get baseUrl => _base;

  /// The JWT; held in memory only (never written to storage).
  String? token;
  User? user;

  /// Called when the brain answers 401 to a signed-in request (expired token).
  void Function()? onUnauthorized;

  Uri _url(String path, [Map<String, String>? query]) =>
      _base.replace(path: path, queryParameters: query);

  Map<String, String> _headers({bool json = false}) => {
        'Accept': 'application/json',
        if (json) 'Content-Type': 'application/json',
        if (token != null) 'Authorization': 'Bearer $token',
      };

  Future<Object?> _send(Future<http.Response> request) async {
    final res = await request;
    if (res.statusCode == 401 && token != null) onUnauthorized?.call();
    final body = res.body.isEmpty ? null : jsonDecode(utf8.decode(res.bodyBytes));
    if (res.statusCode < 200 || res.statusCode >= 300) {
      final err = body is Map<String, dynamic> ? body['error'] : null;
      final map = err is Map<String, dynamic> ? err : const <String, dynamic>{};
      throw ApiError(
        res.statusCode,
        (map['code'] as String?) ?? 'http_${res.statusCode}',
        (map['message'] as String?) ?? 'HTTP ${res.statusCode}',
      );
    }
    return body;
  }

  Future<Object?> get(String path, [Map<String, String>? query]) =>
      _send(_client.get(_url(path, query), headers: _headers()));

  Future<Object?> post(String path, Map<String, Object?> body) => _send(
        _client.post(_url(path), headers: _headers(json: true), body: jsonEncode(body)),
      );

  // ---- auth ----

  /// True when the brain needs a login (`GET /api/auth/config`, public).
  Future<bool> authRequired() async {
    final body = await get('/api/auth/config');
    return asMap(body)['auth_required'] != false;
  }

  Future<void> login(String username, String password) async {
    final body = asMap(await post('/api/auth/login', {'username': username, 'password': password}));
    token = body['access_token'] as String?;
    user = User.fromJson(asMap(body['user']));
  }

  void logout() {
    token = null;
    user = null;
  }

  // ---- reads ----

  Future<Health> health() async => Health.fromJson(asMap(await get('/api/health')));

  Future<List<IncidentSummary>> incidents({int limit = 50}) async {
    final body = asMap(await get('/api/incidents', {'limit': '$limit'}));
    return asList(body['items']).map((e) => IncidentSummary.fromJson(asMap(e))).toList();
  }

  Future<IncidentDetail> incident(String id) async =>
      IncidentDetail.fromJson(asMap(await get('/api/incidents/${Uri.encodeComponent(id)}')));

  Future<List<Approval>> pendingApprovals() async {
    final body = asMap(await get('/api/approvals', {'pending': 'true'}));
    return asList(body['items']).map((e) => Approval.fromJson(asMap(e))).toList();
  }

  // ---- writes ----

  /// Approve or reject (`decision`: approve | reject) with a 5–500 character reason.
  Future<Approval> decide(String approvalId, String decision, String reason) async {
    final body = await post(
      '/api/approvals/${Uri.encodeComponent(approvalId)}',
      {'decision': decision, 'reason': reason.trim()},
    );
    return Approval.fromJson(asMap(body));
  }
}
