// The redesigned companion (D-089): the approval card keeps a typed reason with its own approval,
// a decision waiting on an incident is reachable from the incident itself, and no widget file
// hard-codes a colour (everything comes from theme.dart).
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:sentinel_companion/api.dart';
import 'package:sentinel_companion/main.dart';
import 'package:sentinel_companion/models.dart';
import 'package:sentinel_companion/screens/approvals_screen.dart';

import 'fixtures.dart';

http.Response _json(Object body, [int status = 200]) =>
    http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});

MockClient _brain() => MockClient((req) async => switch ((req.method, req.url.path)) {
      ('GET', '/api/auth/config') => _json({'auth_required': false}),
      ('GET', '/api/incidents') => _json({'items': [incidentSummaryJson], 'total': 1}),
      ('GET', '/api/incidents/INC-0031') => _json(incidentDetailJson),
      ('GET', '/api/approvals') => _json({'items': [approvalJson], 'total': 1}),
      ('GET', '/api/health') => _json(healthJson),
      _ => _json({'error': {'code': 'not_found', 'message': 'no route'}}, 404),
    });

Approval _approval(String id) => Approval.fromJson({...approvalJson, 'id': id});

void main() {
  testWidgets('a typed reason stays with its approval when the list above it changes', (tester) async {
    final api = SentinelApi(client: _brain(), baseUrl: Uri.parse('http://brain'));
    Widget list(List<Approval> items) => MaterialApp(
          theme: sentinelTheme(),
          home: Scaffold(
            body: SingleChildScrollView(
              child: Column(children: [
                for (final a in items)
                  ApprovalCardView(key: ValueKey(a.id), api: api, approval: a, onDecided: () async {}),
              ]),
            ),
          ),
        );
    await tester.pumpWidget(list([_approval('APR-0001'), _approval('APR-0002')]));
    final fields = find.byType(TextField);
    await tester.enterText(fields.first, 'reason meant for APR-0001');
    // APR-0001 is decided elsewhere and drops out of the next poll.
    await tester.pumpWidget(list([_approval('APR-0002')]));
    await tester.pump();
    expect(find.text('reason meant for APR-0001'), findsNothing);
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('the incident shows the waiting decision and opens it in place', (tester) async {
    final api = SentinelApi(client: _brain(), baseUrl: Uri.parse('http://brain'));
    await tester.pumpWidget(SentinelCompanion(api: api));
    await tester.pumpAndSettle();
    await tester.tap(find.text('INC-0031'));
    await tester.pumpAndSettle();

    expect(find.textContaining('DECISION NEEDED'), findsOneWidget);
    expect(find.bySemanticsLabel(RegExp(r'^Progress: 5 of 8 stages\. Planned: waiting for a decision')), findsOneWidget);
    await tester.tap(find.widgetWithText(FilledButton, 'Review'));
    await tester.pumpAndSettle();
    // The full card, with its evidence, blast radius and rollback, opens over the incident.
    expect(find.text('Isolate inventory'), findsWidgets);
    expect(find.text('BLAST RADIUS'), findsOneWidget);
    expect(find.text('ROLLBACK PLAN'), findsOneWidget);
    expect(find.widgetWithText(FilledButton, 'Approve'), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
  });

  test('widgets take every colour from the theme', () {
    final offenders = <String>[];
    for (final f in Directory('lib').listSync(recursive: true).whereType<File>()) {
      if (!f.path.endsWith('.dart') || f.path.endsWith('theme.dart')) continue;
      final src = f.readAsStringSync();
      if (RegExp(r'Color\(0x|Colors\.(?!transparent)').hasMatch(src)) offenders.add(f.path);
    }
    expect(offenders, isEmpty);
  });
}
