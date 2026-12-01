# Private knowledge gateway: review candidate

Owner: 3CAN Core. Contract/storage schema: `3can.private-record/v1`.
This is an opt-in private HTTP entrypoint, **not a tenant retrofit of `app:app`**.
The existing public RC, shared local service, license and business Runtime are
unchanged. Deployment and customer acceptance require a separate review.

## Authority and design history

| Item | Established capability or status | This change |
| --- | --- | --- |
| Exact graph IDs, atomic node JSON writes, exclusive graph lease | Existing implementation | Reused, including native `run_consistent` locking |
| Ordinary DOC updates | Optional `expected_updated_at`; previously mutated memory before save | Private operations require revision CAS; native update now publishes memory after save |
| Ordinary HTTP node creation | Semantic similarity guard can reject distinct IDs; repeated same ID conflicts | Private records use exact composite identity, never semantic deduplication |
| Namespace/project assertions | Coordination, not authenticated tenants | A server-held credential digest binds namespace, tenant and role |
| Earlier Core/WO-1–24, PG transaction and business-record proposals | Design proposals; not evidence that RC implements them | No new business transaction system, database, queue or projection consumer |
| Execution, accounting, merchant originals and login | Business gateway/Runtime ownership | Remain there; only sanitized summaries, method content and evidence references enter this API |
| Prior private TLS acceptance | Transport and client-certificate checks | Does not establish tenant authorization or production acceptance of this candidate |

The earlier general-purpose graph API has no complete authenticated tenant
boundary. Adding a caller-supplied `tenant_id` or filtering only `/api/nodes`
would leave graph, activity, exports and other routes open. The private entry
therefore exposes only the operations below. It does not mount the old app,
watch project directories, start token import, or create a second graph owner.

FastAPI's [HTTPBearer](https://fastapi.tiangolo.com/reference/security/#fastapi.security.HTTPBearer)
extracts the credential; this application verifies its digest and server-side
scope. TLS and client certificates remain the operator's Uvicorn configuration.
No OAuth server, JWT issuer or new dependency is introduced.

## Configuration and minimum gateway agreement

Use a dedicated private graph and **one** Uvicorn worker. Replace the private
deployment's generic HTTP entry with `private_api:create_app --factory`; never
expose both entries. The existing graph lease rejects simultaneous owners.
The local development `app:app` is not authorized for customer access.

Both environment keys are required:

- `THREECAN_GRAPH_DIR`: the explicitly selected private graph directory.
- `THREECAN_PRIVATE_CREDENTIALS_FILE`: a private JSON array of credential grants.

Each grant has `token_sha256` (64 lowercase hex digits), `namespace`, `role`
(`tenant` or `publisher`) and `tenant_id` (required for tenant, null for publisher).
Provision distinct, high-entropy service tokens outside the repository. Only
digests enter the server file. Unknown, duplicate or invalid grants fail startup.
The config is a startup snapshot: removing a credential requires a coordinated
restart of this private instance. Method ACL changes and withdrawals take effect
on the next read without restart. This is bounded service delegation, not user
enrollment, billing authorization, secret management or a production IAM system.

The business gateway must authenticate its customer, select the matching
server-provisioned tenant credential, redact the summary, keep stable external
record/request IDs, and re-read current state before retrying a version conflict.
It must not give a publisher credential or this private endpoint to customers,
derive tenant identity from untrusted request text, or share a tenant token
between unrelated tenants. Headers such as `X-Tenant-Id` cannot change scope.
Tenant/namespace fields in request bodies are rejected. mTLS/private network
access is still required in the remote deployment; a Bearer token does not
replace that transport boundary.

Example entry command, using the existing minimal Python requirements:

```sh
export THREECAN_EMBEDDING_BACKEND=hashing
export THREECAN_RERANKER_MODE=off
export THREECAN_RERANKER_WARMUP=off
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
python -m uvicorn private_api:create_app --factory --app-dir neural-memory/backend \
  --host 127.0.0.1 --port 9712 --workers 1 --no-proxy-headers \
  --ssl-certfile "$SERVER_CERT" --ssl-keyfile "$SERVER_KEY" \
  --ssl-ca-certs "$CLIENT_CA" --ssl-cert-reqs 2
```

The port is an example, not a reservation or deployment action. The operator
must select an unused private listener and set the two required paths first.
Use normal Uvicorn SIGTERM shutdown and verify the original owner stopped
before restoring or starting another instance. No installer/autostart change
is included here.

## Wire contract

Every data operation requires exactly one `Authorization: Bearer ...` header.
Identifiers are opaque, case-sensitive ASCII `[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`.
No implicit `latest` version, semantic merge, identity inference or fallback.

| Operation | Scope and payload |
| --- | --- |
| `GET /api/health/live` | Public liveness only; returns `{"status":"live"}`, no readiness or graph data |
| `PUT /v1/events/{id}` | Tenant's own namespace/tenant; `request_id`, `expected_revision`, `summary`, `evidence_refs` |
| `GET /v1/events/{id}` | Exact authenticated tenant's record; missing/other tenant returns 404 |
| `PUT /v1/methods/{id}/versions/{version}` | Publisher in its namespace; `request_id`, `expected_revision`, `content`, `sha256`, `visible_to` tenant IDs |
| `GET /v1/methods/{id}/versions/{version}` | Publisher or currently granted tenant in the same namespace; tenants do not receive the grant list |
| `POST /v1/methods/{id}/versions/{version}/withdraw` | Publisher; `request_id`, `expected_revision` |

`expected_revision=0` creates; updates require the last returned revision. A
successful mutation returns `record_id`, `version` (null for events), `revision`,
`sha256`, `withdrawn`. GET adds `data`. A retry with the **same request ID and
identical parsed request** returns the original receipt, even after later
updates or process restart; it does not revert current data. A different payload
with that request ID returns 409. Request IDs are scoped to a record. A stale
new request returns 409 and never rewrites state. Do not change a request ID
just to evade a conflict. The gateway separately preserves business receipts.

Method `sha256` is computed over exact UTF-8 content bytes. Content of an
existing method version is immutable; publish a new explicit version to change
it. Its grant list can be CAS updated, including removing a tenant. Withdrawal
is permanent for that version; historical replay cannot revive it. A withdrawn
or inaccessible method returns 404 to tenants; its publisher can still read
the retained version and withdrawal status. Reads recompute the content digest.
Responses use `Cache-Control: no-store`. A downstream agent must check current
authorization when acquiring a method; withdrawal cannot erase copies already
downloaded or undo business actions performed elsewhere.

Event hashes use UTF-8 JSON with sorted keys, no whitespace separators,
`ensure_ascii=False`, and fields `summary` and `evidence_refs` (including the
default empty list). Method hashes are **not** JSON hashes. A digest is an
integrity check, not a signature or independent authentication evidence.

Errors: 401 credential missing/invalid/ambiguous; 403 wrong role; 404 missing or
inaccessible record; 409 idempotency/revision/immutable-version/withdrawal
conflict; 413 aggregate capacity; 422 invalid schema/digest; 503 storage or
integrity failure. Validation responses never echo submitted bodies.
An ambiguous failure after file commit is resolved by retrying the original
request, not creating a new ID. All unlisted routes, docs, WebSockets, graph,
activity, handoff, errors, stats, exports and backup/log HTTP access are absent.

## Persistence, bounds and rollback

Each composite key (namespace, tenant or method namespace, kind, ID, version)
maps to a deterministic DOC node. Current data and the replay digest/receipt
table are committed in the **same existing node JSON**. Native in-process
locking serializes compare-and-swap; native exclusive graph ownership prevents
another cooperating process from writing the graph concurrently. A failed
authoritative file save preserves the previous in-memory node and CAS state.
Derived embedding caches are rebuildable, not the source of a write receipt.

Summaries are at most 2,000 characters, with at most 20 bounded references.
Method content is at most 32,768 characters; a grant list has at most 256 tenant
IDs. One stored aggregate, including replay receipts, is limited to 256 KiB.
Exceeding it rejects the write without pruning history. There is no hidden
retention TTL, overflow backend or automatic archive. Larger retention and
business transaction requirements need a separately reviewed contract.

Schema v1 uses only new private DOC nodes. There is no migration of legacy or
local project data. Cold backup: stop this exact owner cleanly, copy the whole
private graph, verify the copy's hashes, restore into an empty private directory,
then start one owner with the same authorized grant configuration. Credentials
are backed up separately through the operator's secret-management process.
Do not re-expose the generic old API as a rollback. Rollback disables the new
private ingress and restores the previous code and its pre-change graph backup
while retaining the candidate graph and receipts for reconciliation. No claim
of multi-record transactions, power-loss SLA or zero-downtime cutover is made.

## Reproducible acceptance

```sh
python -m pytest neural-memory/tests/test_private_api.py -q
python -m pytest neural-memory/tests -q
```

The focused tests use real GraphEngine and FastAPI requests with random
synthetic credentials and temporary graph directories: two tenants, similar
distinct IDs, same ID in different tenants/namespaces, replay after update and
fresh-process reopen, conflicting concurrent updates, same-request concurrency,
pre-save and post-commit failures, method integrity/version/grants/withdrawal,
cold restore, invalid credentials and closed HTTP/WebSocket exits.
These tests do not deploy, access shared services, import customer data or
certify the existing business gateway's authentication. The HTTP delivery test
below opens OS-assigned loopback ports in isolated native child processes;
the other focused cases use in-process requests.

Before adoption the business owner still needs to implement the above client
agreement, run its own ordinary-customer isolation tests, recheck private TLS
and backups on its deployment, and settle commercial distribution rights.

## Executable receiver-delivery milestone

```sh
python -m pytest neural-memory/tests/test_private_api.py -q
```

`test_http_delivery_lost_responses_and_restart_confirmation` starts three
successive native Uvicorn processes on OS-assigned loopback ports, with one
temporary graph and random synthetic credentials. It uses the production
factory and persistence unchanged. A test-only ASGI wrapper discards **all HTTP
response bytes after a successful commit**, so the caller times out. No drop
header or fault-injection branch is added to the production application.

The scenario creates two similar records in one tenant, performs two successive
updates on the first record, loses and replays the first update response, then
reopens the graph in another process. It verifies the original event/request
IDs and receipts, the current third revision, stale-write and changed-replay
rejection, and another tenant's independent record with the same external ID.
It also loses the withdrawal response and confirms its original receipt after
another restart; replaying the old publication never restores tenant access.
Each process must exit normally and close its native graph owner.

This proves bounded receiver behavior, not a deployed business sender. The
sender must reuse its committed event IDs, map a stable business record ID to
`/v1/events/{id}`, preserve the exact request before sending, and durably
acknowledge only a verified receipt. Serialize source updates per tenant/record;
source event sequence and target revision are different values. A new CAS value
does not authorize sending an obsolete source event. On ambiguous failure replay
the original request unchanged; a historical replay receipt is not current state.
Keep delivery progress in the business owner's existing execution/storage
mechanism, not a new 3CAN queue. This test uses plain isolated loopback HTTP;
remote mTLS, service-credential rotation, resident-volume recovery and actual
customer access remain separate acceptance surfaces.
