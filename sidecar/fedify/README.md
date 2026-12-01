# Fedify Sidecar

The sidecar is the ActivityPub protocol adapter of Claire Bible. Claire is canonical: the sidecar reads all account data through the internal federation API and stores only a remote-document cache and a message queue. Design: [`ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md`](../../docs/design/ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md).

## Layout

| Path | Content |
| :--- | :--- |
| `src/internal_api.ts` | Signed client for the internal federation API of Claire, with sealed response shapes |
| `src/sidecar.ts` | WebFinger, NodeInfo, actor documents, the server actor, and the public self-check |
| `src/knowledge.ts`, `src/claire_context_v1.json` | Federation of shared knowledge: the local copy of the Claire context document, the collections `/ap/kb` and `/ap/themes`, and the reads of known servers ([`KNOWLEDGE_FEDERATION.md`](../../docs/implementation/KNOWLEDGE_FEDERATION.md) Section 10.6) |
| `src/main.ts` | Entry point: log, database, Unix socket client, heartbeat, HTTP listener |
| `src/log.ts` | Log lines (`logInfo`, `logWarn`, `logError`), the daily log file of `CLAIRE_FEDIFY_LOG_FILE`, and the LogTape sink. The source uses no `console` |
| `tests/` | Tests against the contract fixtures in `tests/fixtures/federation_contract/` of the repository |

## Commands

Run the commands from this directory. Runtime: Deno 2.9 with the frozen lock file `deno.lock`.

```bash
deno task test
```

```bash
deno task check
```

The Python test `tests/test_fedify_sidecar.py` runs the same tests and starts the sidecar with a real Claire process.

## Public Paths

`GET`: `/.well-known/webfinger`, `/.well-known/nodeinfo`, `/nodeinfo/2.1`, `/ap/actors/{public_id}`, `/ap/actors/server`, `/ap/actors/{public_id}/followers` (total only), `/ap/actors/{public_id}/outbox`, `/ap/objects/{object_public_id}`, and, for a request that a server actor signed, `/ap/kb` and `/ap/themes`. `POST`: `/ap/actors/{public_id}/inbox`, `/ap/inbox`, and `/ap/kb/{number}/inbox` (knowledge activities only). A wrong method returns 405. All paths return 404 when federation is `off` or the server mode is `single`.

Fedify verifies each inbox activity. Claire makes the decision for each verified activity through `POST /inbox-events` of the internal API. The reference is `docs/implementation/FEDERATION.md` Section 4.3.

The sidecar reads the outbox tasks of Claire each 5 seconds, gives each task to Fedify as a `Create`, an `Update`, or a `Delete` of an `Article` for the followers of the actor, and then acknowledges the task. The reference is Section 4.4 of the same document.

## Dependencies

A dependency must have the MIT, Apache-2.0, BSD, or ISC license. Other licenses need owner approval. Do not set the Fedify option that permits private network addresses: a test fails if the source contains it.
