# Sentinel companion (Flutter)

The on-call engineer's view of Sentinel on a phone or in a browser (D-086). The React dashboard in
[`dashboard/`](../dashboard/) stays the full console; this app reads and decides, and never runs
chaos or changes settings.

| Screen | What it shows |
|---|---|
| Login | Shown only when the brain requires a login (`GET /api/auth/config`) |
| Incidents | Open incidents first, then by priority score; severity, state, security flag, root service |
| Incident detail | Header (root service, category, confidence, priority, affected services), the timeline with Plan / Do / Study / Act tags ([ADOPTION.md](../docs/ADOPTION.md)), root-cause hypotheses with verified and unverified claims, the action plan, actions, evidence (quarantined content is withheld, as in the dashboard) |
| Approvals | Pending approvals with what, why, risk, confidence, blast radius, expected effect and rollback; approve or reject with a 5–500 character reason (`operator` role) |
| Health | Degraded-mode banner, overall status, components, autonomy mode, baseline progress |

It uses the brain's REST API unchanged ([docs/API.md](../docs/API.md)), keeps the login token in
memory only, and refreshes every 5–15 s.

## Run

`make up` starts it with the rest of the stack: open **http://127.0.0.1:3001** (it redirects to
`/companion/`) and sign in as on the dashboard. The container serves the web build under
`/companion/` and proxies `/api` to the brain on the same origin ([nginx.conf](nginx.conf)).

In the cloud deployment it is at `https://<domain>/companion/`: Caddy routes that path to
this container and everything else, `/api` included, to the dashboard (D-088,
[deploy/Caddyfile](../deploy/Caddyfile)). The first cloud build pulls the Flutter build image
(about 7 GB unpacked).

No Flutter SDK is needed: every Flutter command runs in the pinned `ghcr.io/cirruslabs/flutter`
image through [`scripts/flutter.sh`](../scripts/flutter.sh).

```bash
make companion-test                      # flutter analyze + unit and widget tests
scripts/flutter.sh pub get               # after editing pubspec.yaml (updates pubspec.lock)
docker compose up -d --build companion   # rebuild the web app
python scripts/run_e2e.py e2e/companion.spec.ts   # browser check: phone viewport, CSP, no external requests
```

## Native build (Android / iOS)

The same code builds for a device with a local Flutter SDK; point it at the dashboard's origin,
whose nginx (or Caddy in the cloud) proxies `/api`:

```bash
flutter build apk --dart-define=SENTINEL_API=https://<your-sentinel-host>
```

Use HTTPS: the token travels in the `Authorization` header. Native builds were not produced or
tested for the hackathon; only the web build is.

## Layout

- `lib/api.dart`: REST client (`ApiError`, token handling, sign-out on 401).
- `lib/models.dart`: tolerant JSON parsing of the API shapes.
- `lib/logic.dart`: pure helpers (PDSA stages, reason rule, sorting, formatting), unit-tested.
- `lib/screens/`: the five screens; `lib/widgets.dart`: tags, colours, the auto-refreshing loader.
- `test/`: unit tests plus widget tests against a fake brain (`MockClient`).
- `assets/fonts/`: Roboto (Apache-2.0), bundled so the web build never calls Google Fonts.
