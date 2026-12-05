// The app against a fake brain (package:http MockClient): login, incident list -> detail with
// PDSA tags and withheld quarantined text, approve with a reason.
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:sentinel_companion/api.dart';
import 'package:sentinel_companion/main.dart';

import 'fixtures.dart';

http.Response _json(Object body, [int status = 200]) =>
    http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});

class FakeBrain {
  final requests = <http.Request>[];
  bool approved = false;

  MockClient client() => MockClient((req) async {
        requests.add(req);
        final authed = req.headers['Authorization'] == 'Bearer test-token';
        switch ((req.method, req.url.path)) {
          case ('GET', '/api/auth/config'):
            return _json({'auth_required': true});
          case ('POST', '/api/auth/login'):
            final body = jsonDecode(req.body) as Map<String, dynamic>;
            if (body['password'] != 'right-password') {
              return _json({'error': {'code': 'unauthenticated', 'message': 'bad credentials'}}, 401);
            }
            return _json({
              'access_token': 'test-token',
              'token_type': 'bearer',
              'expires_in': 3600,
              'user': {'username': 'admin', 'role': 'admin'},
            });
        }
        if (!authed) return _json({'error': {'code': 'unauthenticated', 'message': 'missing token'}}, 401);
        switch ((req.method, req.url.path)) {
          case ('GET', '/api/incidents'):
            return _json({'items': [incidentSummaryJson], 'total': 1});
          case ('GET', '/api/incidents/INC-0031'):
            return _json(incidentDetailJson);
          case ('GET', '/api/approvals'):
            return _json({'items': approved ? [] : [approvalJson], 'total': approved ? 0 : 1});
          case ('POST', '/api/approvals/APR-0012'):
            approved = true;
            return _json({...approvalJson, 'status': 'approved'});
          case ('GET', '/api/health'):
            return _json(healthJson);
        }
        return _json({'error': {'code': 'not_found', 'message': 'no route'}}, 404);
      });
}

Future<void> _signIn(WidgetTester tester, String password) async {
  await tester.enterText(find.widgetWithText(TextField, 'Username'), 'admin');
  await tester.enterText(find.widgetWithText(TextField, 'Password'), password);
  await tester.tap(find.widgetWithText(FilledButton, 'Sign in'));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('wrong password is refused; right one opens the incident list', (tester) async {
    final brain = FakeBrain();
    final api = SentinelApi(client: brain.client(), baseUrl: Uri.parse('http://brain'));
    await tester.pumpWidget(SentinelCompanion(api: api));
    await tester.pumpAndSettle();

    await _signIn(tester, 'wrong');
    expect(find.text('Wrong username or password.'), findsOneWidget);

    await _signIn(tester, 'right-password');
    expect(find.text('INC-0031'), findsOneWidget);
    expect(find.textContaining('inventory latency degradation'), findsOneWidget);
    expect(api.token, 'test-token');

    await tester.pumpWidget(const SizedBox()); // stop the refresh timers
  });

  testWidgets('incident detail shows PDSA tags, claims and withholds quarantined text', (tester) async {
    final semantics = tester.ensureSemantics();
    final brain = FakeBrain();
    final api = SentinelApi(client: brain.client(), baseUrl: Uri.parse('http://brain'));
    await tester.pumpWidget(SentinelCompanion(api: api));
    await tester.pumpAndSettle();
    await _signIn(tester, 'right-password');

    await tester.tap(find.text('INC-0031'));
    await tester.pumpAndSettle();
    expect(find.text('PLAN'), findsWidgets); // detected, diagnosed, approval_requested
    // A screen reader hears each step on its own, led by its stage, and each section has a heading.
    expect(find.bySemanticsLabel(RegExp(r'^Plan: detected\. ')), findsOneWidget);
    expect(tester.getSemantics(find.text('TIMELINE')), matchesSemantics(label: 'TIMELINE', isHeader: true));
    expect(find.textContaining('entity not in inventory'), findsOneWidget);
    await tester.scrollUntilVisible(find.text('EV-0445'), 300);
    expect(find.textContaining('Content withheld'), findsOneWidget);
    expect(find.textContaining('5 instruction-like'), findsNothing);

    await tester.pumpWidget(const SizedBox());
    semantics.dispose();
  });

  testWidgets('approve needs a reason, then posts the decision', (tester) async {
    final brain = FakeBrain();
    final api = SentinelApi(client: brain.client(), baseUrl: Uri.parse('http://brain'));
    await tester.pumpWidget(SentinelCompanion(api: api));
    await tester.pumpAndSettle();
    await _signIn(tester, 'right-password');

    await tester.tap(find.text('Approvals').last);
    await tester.pumpAndSettle();
    expect(find.text('isolate_service(service=inventory)'), findsOneWidget);
    final approve = find.widgetWithText(FilledButton, 'Approve');
    expect(tester.widget<FilledButton>(approve).onPressed, isNull); // no reason yet

    await tester.enterText(find.widgetWithText(TextField, 'Reason (required, 5–500 characters)'), 'inventory is the root cause');
    await tester.pump();
    await tester.ensureVisible(approve); // the decision sits below the evidence, as on a phone
    await tester.pumpAndSettle();
    await tester.tap(approve);
    await tester.pumpAndSettle();

    final post = brain.requests.lastWhere((r) => r.method == 'POST' && r.url.path == '/api/approvals/APR-0012');
    expect(jsonDecode(post.body), {'decision': 'approve', 'reason': 'inventory is the root cause'});
    expect(find.text('Nothing waits for a decision.'), findsOneWidget);

    await tester.pumpWidget(const SizedBox());
  });
}
