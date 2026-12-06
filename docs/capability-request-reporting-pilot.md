# Reporting-only capability REQUEST / OWNER ACK — incomplete corrected source

## Read-only review correction; no execution in this follow-up

Review: `deleg_42d1af46/task-0.log`. Original checkpoint patch
`da78b94ad6fbfb92345fe44ad71bc706183a7408756839a633a12fef19cebdc6`
and manifest `70cd2fd9a5cbc23b7d2b372f22f57b3656ecbd3dc3ababc3c694302016069209`
are preserved unchanged in profile scratch. A new correction artifact supersedes
neither the frozen r2 candidate nor the separate private a428 prototype reviews.
No tests, runner, generator, gateway, live config or publication are run here.

### Default OFF is a host admission rule, not an installation claim

The existing effective host configuration primitive is
`gateway.run._load_gateway_config(config_path)` (raw managed config; `{}` on
load error). The adapter uses the authoritative profile's explicit absolute
`config.yaml` path, not a caller-selected path or ambient launch profile.
The **new selector key** `kanban.capability_gap_reporting` is absent/OFF by
default; only the literal boolean `true` selects the source service. False,
missing/malformed sections, strings and numbers refuse. This reuses an existing
supported loader, not a previously existing reporting flag or new authority.
No config file, default configuration or installed definition is changed.
The handler table omits the three methods while OFF (unknown-method refusal).
Direct RPC and worker entry also reject OFF before accessing either store or
starting a tracked write. Opt-in never substitutes for the native host checks.
Authoring the feature-selected disposable fixture is not runtime activation.

### Actual existing CC#260 interface and unresolved integration

Read-only source discovery found the existing repository
`S:/source/CCAI/Assistants/tools/command-center`, remote
`git@github.com:iMelki/command-center.git`, and issue
`https://github.com/iMelki/command-center/issues/260`. Its source preflight
`docs/preflight/records/2026-11-25-agent-settings-panel.md` identifies the
`/agent-settings` consumer. Actual chain:

- `src/app/agent-settings/page.tsx` calls `readAgentSettingsObservation` in
  `src/lib/agent-settings-observed-file.ts`.
- That bounded, read-only adapter reads the existing fixed account-private feed
  `%LOCALAPPDATA%/command-center/state/agent-settings-dashboard.snapshot.json`.
  No feed was opened or written in this work.
- `src/lib/agent-settings-dashboard.ts::readAgentSettingsSnapshot` accepts
  `agent-settings-dashboard/v1`: producerSha, capturedAt, assets, routes and
  guards. IDs use `[a-z0-9][a-z0-9._-]{0,79}`. Its guard verdict domain is
  passed/failed/unknown; observed producer guard claims are projected to unknown.
- Last source commit affecting these consumer files is
  `2b10e6433f9d05ef678768e020c60e5c17e548be` by iMelki. This is source provenance,
  **not** a newly accepted maintainer/runtime ownership receipt. No CODEOWNERS
  file or current named incumbent acknowledgment was established in this read.

This source has NO capability-request/owner-ACK decision/reason/next-action or
native profile/task/owner contract. Its generic guard verdict is NOT a capability
decision or consent domain. The existing feed's responsible producer/interface
owner must be resolved through the existing iMelki/command-center#260 chain by
the lead/CC maintainer, with the native runtime owner supplying authenticated
projections. Required next artifact: that existing producer's exact source and
reviewed contract extension/mapping, not another queue, bridge, publisher or
writer. This child did not create one and **does not claim CC integration**.
Exact feed filename/schema searches in the available agent-settings source
returned no producer implementation. That bounded source-read result is not
proof that no producer exists elsewhere or in the queued private integration.

Local RPC records now explicitly allow only decision `unknown`, with separate
plain-English reason and next_action. ACK never changes that value. This is a
closed non-authorizing local domain, not an invented complete CC decision domain.
Full CC#260 compatibility remains BLOCKED on the existing owner's interface.
The public projection hashes native host profile/principal/board/admission IDs;
the safe native task ID remains, with an opaque hash fallback for unsafe IDs.
It never emits the raw profile home as an identifier. Original native identity
and full binding stay private and are still validated before projection; the
opaque public digest is not recomputed against the sanitized binding. This is
identifier minimization, not a promise to redact arbitrary caller-authored text.
The local reply is explicitly `capability-request-projection/v1`, not the private
stored `capability-request/v1` record and not an acceptable input to its validator.

Observation is sampled immediately after the actual task/run row read and saved
separately from created_at. Trust is `host_storage_readback` with explicit
coverage: one original task, one ended run; capability decision and external
effects NOT observed. ACK/retry/read never refresh or widen that saved coverage.
Pure synthetic contract cases use null/unobserved/zero-row coverage by default;
schema fields alone never authenticate observations or confer authority.

### Execution and generated clients remain pending

The canonical Python declarations still add three methods, but base generated
`apps/shared/src/gateway-contract.generated.ts` and `gateway-contract.openrpc.json`
remain unchanged and stale relative to them. Do NOT hand-generate output.
After fresh RAM below90% AND at least8GiB free, and separate permission to execute,
the owner must use managed `scripts/gen_gateway_contracts.py`, then its `--check`
mode, and freeze/read back both exact outputs with the source before testing.
This follow-up executes neither command and is **not source complete**.

Authored corrections distinguish unexpired source deletion from expiry, close
the actual SessionDB writer/read pool and reopen a new object for cold recovery,
and use a bounded post-commit barrier plus native connection.close for same-key
lost-reply recovery. That barrier is test instrumentation, not an identity
callback or live socket proof. Further authored checks cover exact-key races,
ACK retries, unexpired receipt retirement, foreign profile/identity, stale epoch
and retired authority, explicit/missing OFF, and unknown sanitized observations.
Existing native delegated/path checks remain intact. **None were executed.**
The old scratch harness's -k selections predate the added/renamed tests and are
not evidence of complete membership; do not reuse them as a full-suite claim.
The owner must review/update selection or run the entire canonical per-file suite
under the existing resource/windowless/native fences in a later authorized phase.

## Scope and current gate

Repository `iMelki/hermes-agent`; isolated sibling worktree
`S:/source/CCAI/Assistants/hermes-capability-gap-reporting-pilot`, branch
`agent/capability-gap/reporting-pilot-6cea8f02`, exact base
`6cea8f027b338c2ca483294de667b30321cce1a7`.
The frozen retention r2 worktree/patch/manifest and accepted eight agent-settings
files remain separate and unchanged. No global Kanban schema, quarantine,
metadata lifecycle, deletion, dashboard retention or renderer change is included.
No runtime/config activation, install, schedule, LLM/provider execution or public
write is authorized or performed. No new approval authority or approval.respond
behavior is introduced. This is not the private a428f534... plain-English prototype.

**Implemented source does not mean accepted or installed behavior.** Native owner
storage/socket proof and independent Evals/CTO review remain required. Exact
artifacts and stage receipts are recorded in the scratch handoff/manifest.

## Real consumer / actual identity boundary

The existing canonical native owner WebSocket is the local transport entrypoint,
not a CC producer/consumer integration or a test callback:

1. `gateway/run_api.py` redeems an existing one-use `interactive` native ticket,
   verifies the loopback/no-Origin gates, selects the served authority, and maps
   the redeemed grant into `AuthorityConnection(..., operator=True)`.
2. When the host selector is explicitly ON, `AuthorityConnection.handlers()` registers the new **report-only** canonical
   method names `kanban.gap.request`, `.ack`, `.read` on that same socket. They
   are declared in the existing canonical wire catalog, not as model tools,
   provider routes, HTTP endpoints or approval controls.
3. The adapter requires the exact native connection type, native bootstrap,
   operator flag, current registered transport, session read/control capabilities,
   actual host OS owner subject, matching owning profile and non-retired authority.
   Wire params cannot set any of those. Actor strings, environment variables,
   delivery ACKs and generic Kanban events confer no identity.
4. Original lineage comes from the owner's **private creation receipt and native
   session_admissions ledger**, verified in the owner transaction with its current
   epoch. The receipt's deterministic session identity, native Kanban request ID,
   frozen policy/request board/task/run and settled admission must agree.
5. The original board path comes only from that host-frozen policy; its digest
   joins the report binding. The actual task must still be blocked, its original
   run ended/blocked, and task/run profile and the ended run's *historical* claim
   stamp must match the admitted policy. There is NO requirement to resurrect a
   current claim, to sort UUIDs, or to treat an expired historical stamp as a lease.

Legacy/unadmitted runs, another profile, missing private receipts/ledger or
unsupported lineage explicitly refuse. No invented active claim or replacement
identity callback is provided to make those cases pass. Same-OS-user arbitrary
Python/SQLite mutation is not claimed confined: repository SECURITY.md defines
OS isolation as the load-bearing boundary. These RPC checks do not create one.

## Native persistence, retry and lifecycle

Reports are bounded entries inside `capability_requests_v1` on the original
existing `gateway.local_policy.v1:<session>` private receipt in state_meta, not
in task_runs.metadata, a generic task event label, another table or a queue.
Owner `db._execute_write` / epoch fencing commits principal, original binding,
request, digest, version and ACK atomically. The native Kanban write_txn guard
stabilizes source row checks while the owner store commits; no board row changes.
This is NOT a cross-DB external-effect transaction or filesystem exclusivity.
Subsequent missing source refuses even if a report remains in the owner store.

REQUEST has a stable caller request key, host-derived report id/digest and
version1. Identical retries return the saved record; changed content conflicts.
ACK requires the exact version1/request digest and authenticated owner binding;
it produces version2 OWNER_ACKNOWLEDGED. A repeated exact ACK returns that same
record, not another approval. Owner responsibility acceptance is **NOT consent,
permission, task completion, unblock or resume**. Saved record readback occurs
before returning; uncertain save must recover through the same key, not a new id.

Execution is always `not_started`, authorization always false. There is no
operation registration, callable, grant, reservation, consent-consumption or
continuation entrypoint. Unknown effect/actor/scope fields are rejected, and
unregistered action names have no handler.

Ordinary run metadata replacement cannot erase this private receipt. Inspected
native policy/lineage writers (`_commit_policy`, `_commit_local_target`) read the
latest receipt and preserve its other fields under their own revision fences.
Ordinary session receipt retirement/deletion removes the reports with it; task/
run deletion or expiry makes report reads/ACK refuse. Nothing extends data life,
blocks ordinary deletion or turns missing/expired reporting into authorization.
Expired entries are not silently resurrected/reused or automatically purged.

Bounds:16 reports/receipt,4096 UTF-8 bytes/report,262144 bytes whole receipt,
128-byte capability name,2048-byte summary, caller IDs max128 ASCII characters,
TTL1..86400 seconds, existing receipt lineage max64 segments. JSON type identity
is strict and nonfinite/unsupported types and unencodable text refuse. Exceeding
these reporting resource limits changes no unrelated metadata or policy.

## APIs and authored checks

Request params: origin_session_id, request_id, capability, summary, ttl_seconds.
Read params: origin_session_id, request_id. ACK additionally expected_version
(original1) and request_digest. All return only `{report: ...}`, never private
creation policy/config or credentials. Caller board/profile/task/run/actor fields
are not accepted; those derive from the admitted original session.

`tests/gateway/test_kanban_gap_reporting.py` uses disposable native schema, real
native task claim/block and build_kanban_policy, create_local_session, native
admit/claim/settle ledger APIs and a redeemed TicketStore grant mapped exactly
as run_api maps it. It does not patch an authority callback to True or execute
an agent/model. These are owner-context native contract tests, not observed OS
peer/live-socket adoption. Positive REQUEST->ACK->readback/retries/concurrency,
wrong principal/session/request/version/digest, changed real run mapping, forged
events/env, native delegated/path refusals, bounded payload/count, restart,
metadata/policy replacement and expiry/ordinary receipt retirement are authored.

The pure probe exercises data transitions/type/expiry/mismatch controls and fake
object refusal without opening a DB; it cannot prove a native authenticated ACK.
The source generator and canonical test runner stay unchanged; wire artifacts
must be generated and verified by the actual generator, not invented by hand.

## Verification execution and exact resume condition

The scratch `gap-report-launch.py` admits only fresh RAM<90% and at least8GiB
free, then the existing bounded task-owned Job chain closes stdin, captures both
streams, enforces cleanup and proves no owned descendants. Pure/generation20s;
canonical45s total /20s per file, no collection-only prerequisite or blind retry.
The real canonical runner keeps precompile and all environment/native fences.
Owner test groups storage / negative / identities plus generated-wire regression
are selected from the same actual file with disjoint -k groups.

At initial verification, generation was refused before launch at RAM87% with
8584777728 bytes free (below the inherited8GiB floor). Later pure admission was
refused at RAM91%,6007201792 bytes free. A fresh read-only sample then showed
RAM89%,7030685696 bytes free, still below that floor. After a single bounded
foreground wait, the next sample showed RAM92%,4802494464 bytes free. No payload
was retried under either refusal. These are **admission
refusals, not failed or passed payload execution**. Do not weaken the gate.
The latest scratch handoff states any subsequent real executions separately.

Bot Chat/native test owner resumes only from an already authorized nondelegated,
nonfenced, nonactivated context after the same resource admission succeeds.
Lead routes current shared RAM pressure to existing Machine Health/Host Pressure
owner, not a duplicate task, new subscription, paid fallback or process-name kill.
Generate before freezing a complete wire candidate, then run source pure and
separate canonical groups. Read actual exact receipt/captures and independently
review the candidate. Missing proof keeps this staged delivery open.

## Explicitly separate UI/prototype dependency and frozen debt

The Lead addendum was read fully. No incumbent renderer/private production lane
was evidenced by bounded discovery; Chief confirmed the public approval.tsx has
no matching CODEOWNERS and the private ops repo has no renderer. Parent has
already routed this to the Desktop/runtime owner; no duplicate search/task or
competing renderer is assigned here. The existing ApprovalRequest fixture seam
has command/description/IDs but no authoritative typed five-fact single-effect
explanation. That remains internal, never an actionable generic-command card.
Allow once, existing secret-display boundary, exact pending-effect identity and
approval.respond remain untouched. The saved t_63ac710d comment391 is not rewritten.

The distinct private prototype packet is assigned to canonical Improvement Bot
Chat; this child neither redelivers nor accepts that assignment for it, and makes
no changes/tests to its a428f534... base /97246f80... manifest snapshot.

Frozen r2 LOW documentation debt for a FUTURE retention revision only:
kanban_gap_metadata's claim that whole-board purge checks snapshots is stale;
board-purge protection is unimplemented. No frozen r2 source was edited to fix it.

No self-approval, commit or push. Required hooks, authorized destination/public
write permission and independent review remain gates. Rollback is to leave this
source lane unloaded; reports in an adopted future pilot remain ordinary
non-authorizing private session data under existing deletion semantics.
