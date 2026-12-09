# Fediverse lookup fixtures

Each JSON file is one call of `GET /internal/lookup` of the Fedify sidecar (Claire calls the sidecar; `docs/implementation/FEDERATION.md` Section 30). The keys are `request` (`method`, `path`), `status`, and `response`.

The Python test (`tests/test_federation_lookup.py`) and the sidecar test (`sidecar/fedify/tests/lookup_test.ts`) read the same files. A change to one side without the other fails.

- `actor.json`: the handle `@dan@remote.example` gives the actor `dan` with the totals of its `followers`, `following`, and `outbox` collections.
- `object.json`: the address of a public note of `dan` gives the normal form of the timeline (`TimelineObject`).
- `none.json`: a handle that no server knows gives `none` with the reason `not_found`.
