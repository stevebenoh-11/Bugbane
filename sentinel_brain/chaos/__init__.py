"""Chaos Lab (Phase 7): the brain's HTTP proxy to ShopLite's token-guarded `/chaos/*` endpoints and
the load generator's `/profile` control, behind `POST /api/chaos/{scenario}` and
`POST /api/chaos/reset` (docs/API.md "Deploy and chaos", scenarios S1-S9 of BUILD_PLAN Phase 10).

The brain has no Docker write access (G6): faults are injected over HTTP on `shopnet`, and the bad
deploys (S3, S8) go through the operator deploy path (`RemediationService.deploy`, a signed
executor ticket), exactly like `POST /api/deploy`.
"""
