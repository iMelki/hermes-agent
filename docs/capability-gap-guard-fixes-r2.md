# Guard fixes r2 and reporting-only next slice — NOT accepted/enabled

## Exact scope / evidence separation

This supersedes the earlier retention-remediation narrative, not its frozen
artifacts. Re-review `deleg_9dfec977` remained BLOCKED. The accepted eight
agent-settings files are unchanged. Installed runtime/source/config is untouched.
Authoring lane remains exact base `6cea8f027b338c2ca483294de667b30321cce1a7`,
branch `agent/capability-gap/native-on-6cea8f02`. Owner completed the old a559
attempt and authorized editing this lane; the unused new-worktree preparation
script was never executed. Old patch/manifest/harness/receipts are preserved.
Old tests are NOT new-candidate evidence.

Owner supplied actual old-candidate result: **72 passed, 8 errors, 19.62s** in
`test_kanban_capability_gap.py`; setup/teardown failed because oversized automatic
parameter IDs inflated Windows PYTEST_CURRENT_TEST beyond 32767 characters.
The 45s outer Job later stopped before a complete HTTP result. This is partial,
not overall PASS, not proven p95/query-plan/10000-row evidence. Evidence:
active-profile scratch `native-gap-real-r1-diagnosis.txt`,
`native-gap-real-r1-0ef8d5b904b1436aa544001e25b847d5.json`,
`native-gap-real-harness-r1.json`; native receipt
`.../task-owned-jobs/3b0f598a5a5326d0/remediation-real-r1-d1cfbe38d19c47e0a98ef88465a07dfe/receipt.json`.

## Concrete corrections (source, not owner-tested storage proof)

1. **Decoded non-UTF8 serializability:** inspect legacy decoded JSON against the
   exact ensure_ascii=False UTF-8 representation. Escaped lone high/low surrogate
   content is anomalous *before replacement*, with the exact original SQLite
   value/type quarantined under native write_txn. Valid escaped pairs pass.
   Incoming unencodable content is refused, not quarantined as old evidence.
2. **Container subclasses:** recursively validate exact JSON-native types before
   inspection, deepcopy, synthesis or serialization. Dict/list subclasses cannot
   slip through an initial namespace guard and normalize themselves into evidence.
3. **Bounded copy:** fixed admission defaults are **262144 bytes per snapshot,
   4194304 bytes total, 128 rows per board DB**. These are resource ceilings, not
   lifetime/deletion permission. Incremental SQLite BLOB handles measure existing
   TEXT/BLOB values without loading their payloads. A 129-row sentinel and total
   byte check precede equality comparison/copy. Exact duplicates do not grow the
   table; uncertainty is never lowered. Over-budget refuses the lifecycle write
   and retains the original, with no truncation, pruning, alternate store or retry.
   SQLITE_FULL propagates through native transaction rollback. These limits bound
   admitted payload/copy work, not OS disk availability or a measured lock p95.
4. **Windows test IDs:** the original oversized payload and assertions remain;
   raw-value parameters have short stable explicit IDs. New edge cases are in a
   separate `test_kanban_gap_guards.py`, keeping owner runs file-granular.

Authored native tests cover high/low/pair across result/end/archive/reclaim,
quota rollback across all lifecycle modes, both generic writers/synthesis and
nested subclass injection, duplicate/cumulative/per-value resource refusal and
real SQLITE_FULL via disposable SQLite page limit (not a mocked exception).
These cases require owner execution; no new disk-full/storage PASS is claimed.

## HIGH board purge: protection UNIMPLEMENTED, not a policy subsystem

Inspected actual native `remove_board`: delegated-child mutation fence, then
selection/cache mutation, archive rename+tombstone or shutil.rmtree. Native
`_cross_process_init_lock` only serializes initial setup and explicitly proceeds
without that lock on timeout. `_dispatch_tick_lock` covers dispatcher ticks only
and may degrade to a no-op. Neither excludes all DB writers/reopens across
filesystem deletion. No supported exclusive board-removal primitive was found
in these native boundaries. A SQLite read/write transaction is NOT that primitive.

Removed the misleading global preflight integration hook. **Ordinary native board
remove/archive behavior is unchanged**, not globally disabled by new policy.
The gap-scoped `assert_board_deletable` always refuses
`board-purge-protection-unimplemented`; it neither inspects nor authorizes rmtree
and is not installed as a global deletion policy. Old preflight code/tests stay
available in the frozen a559 patch. New tests exercise refusal, unchanged files,
and ordinary native delete compatibility separately.

Consequently no claim that reservation evidence survives every native filesystem
purge is made. The effectful workflow remains DISABLED/unimplemented; this missing
guarantee is not silently dropped or replaced by a policy approval. CTO request
hit a hop limit: **no lifetime, purge override or exception policy was delivered**.

## Narrow reporting-only plan, before more retention engineering

**Proposed next approved source slice (Lead/CTO scope decision, not activated here):**

1. Add bounded capability **REQUEST reporting** attached to the original task and
   an existing ended/blocked run, using the accepted versioned contract/native
   write boundary. Do not open a queue, auto-block/unblock, change claims, add a
   scheduler, or let actor/env strings impersonate an owner. Keep live storage
   behind native host-derived original task/run/profile/ownership admission.
2. Record **OWNER ACKNOWLEDGEMENT / responsibility acceptance** only from that
   verified native owner path, with request ID, record digest and expected version.
   Distinguish routing ACK, authenticated owner acceptance and human/policy
   consent in both record and UI. Generic events and unblock are not acceptance.
   This acceptance means responsibility for reporting/follow-up, NOT authorization.
3. Enforce reporting-only contract: execution state must remain not_started;
   no grant, resume, reservation, consent-consumption, original-operation callable,
   transport callback, privilege change or provider execution API. Host request
   handlers for execution/continuation explicitly refuse until separately approved.
4. Positive/negative owner tests: original task/run receipt binding, owner accept
   versus routing ACK, stale/replayed/wrong-owner requests, bounds and native
   delegation/path refusal. Independent reviewer accepts exact source evidence;
   runtime owner separately selects/installs a pilot. No installation is done here.

**What can safely defer for that pilot:** global `_end_run`/edit/synthesis merge
hooks, automatic quarantine schema/copying, task deletion guards, dashboard global
retention mapping, filesystem purge protection and GC lifetime policy are NOT
needed to make a non-executing request/owner-ack report on an ended blocked run.
They should be excluded from a separately selected reporting-only pilot patch,
not globally adopted merely because this storage candidate contains them.
Normal report deletion is not an external-effect replay. The accepted prototype
remains intact; this does not grant it native authority or enable its callbacks.

**What cannot defer before enabling effects:** authenticated host-only consent /
resource authority, current original-worker identity and continuation lineage,
pre-effect all-run reservations, every metadata/deletion writer preserving those
reservations, unknown-outcome reconciliation and exclusive resource-removal
semantics. Full authenticated flow remains unfinished. No renamed report-only
acceptance substitutes for those originally promised safety guarantees.

## Owner verification and next action

Scratch `native-gap-real-launch-r2.py`, `native-gap-real-stage-r2.ps1` and
`native-gap-real-stages-r2.py` derive from the existing REAL r1 path: **no
collection-only prerequisite**, same exact Python3.11.10, canonical runner,
precompile/environment gates, --basetemp=VALUE, no installs/live tests. R1 files
remain frozen. R2 selects one of native / guards / http per sequential Job.
Each owner file keeps the **45s total /20s file deadline**, rather than raising
one combined timeout. Pure remains 20s. The old native file actually took19.62s;
these are diagnostic ceilings, not a claim every revised file will fit. On a
timeout read partial durable output/terminal cleanup and route the observation;
no blind retry or increase. Python3.14 compatibility remains unproved.

Commands in already authorized nondelegated/nonfenced/nonactivated owner context:

```text
python -B <scratch>/native-gap-real-launch-r2.py --stage native --manifest-sha256 <NEW_SHA>
python -B <scratch>/native-gap-real-launch-r2.py --stage guards --manifest-sha256 <NEW_SHA>
python -B <scratch>/native-gap-real-launch-r2.py --stage http --manifest-sha256 <NEW_SHA>
```

Do not chain retries or clear markers. Bot Chat retains owner test resolution.
Per-test actual samples/query plan/VM work/contention/quota timings are deliberately
written to `capability-gap-metrics.json` in each disposable tmp_path, with raw
samples and observation time. The scratch runner reads bounded metric artifacts
back after the file; absence is missing evidence, not an inferred measurement.
All source/patch/manifest/canonical/accepted-file/harness hashes are checked before
and after. Native receipts must prove zero owned descendants and healthy captures.

Lead must route (a) exact NEW candidate and per-file owner evidence to independent
evaluator; (b) the narrow reporting-only scope above to CTO/runtime owner, rather
than another broad purge subsystem. Pending policy is specifically exclusive
board-removal/quiescence plus reservation/quarantine exception/lifetime authority
*before effects*, not a generic access request or approval for reporting itself.

No self-approval, hooks bypass, commit, public push or runtime adoption. Keep the
code card open. Rollback is to leave source unloaded and preserve all frozen
patches plus original/quarantined reservation evidence, never erase to replay.
