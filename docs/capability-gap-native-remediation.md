# Native gap retention — review remediation, still not accepted

> Historical a559 candidate, BLOCKED again. Current guard fixes and narrowed
> reporting-only plan: [capability-gap-guard-fixes-r2.md](capability-gap-guard-fixes-r2.md).
> In particular the global board-purge preflight and collection prerequisite
> below are withdrawn; no exclusivity or retention policy approval exists.

## Status and exact lane

Source-only remediation of independent review **BLOCKED (2 HIGH, 3 MEDIUM)** of
patch `e9eb79e9172fe0eafc598abc61deda6515740f79be34740b203fdc80671b4f94`.
The old patch, manifest and owner receipts remain frozen. Old owner outputs do
not validate these edits. Nothing was published, loaded, enabled or restarted.
The full authenticated host workflow remains unfinished and disabled by absence
of an execution API; none of these storage helpers manufactures authority.

Worktree: `S:/source/CCAI/Assistants/hermes-capability-gap-native-6cea8f02`.
Branch: `agent/capability-gap/native-on-6cea8f02`.
Base: `6cea8f027b338c2ca483294de667b30321cce1a7` only, not unrelated fork dev/main.
The installed checkout and the eight accepted agent-settings files are preserved.
Candidate patch/file hashes belong to the separately generated remediation manifest.

## Corrections and deliberate limits

### HIGH — exact serialized storage bytes

`kanban_gap_metadata.storage_json` is now the serializer actually consumed by
both native `_end_run` and completed-result edits: default JSON spaces,
`ensure_ascii=False`, UTF-8. Canonical escaped/compact JSON is identity, not a
storage-size estimate. End-run's legacy falsy-to-NULL behavior remains explicit.
The same saved representation is bounded and decoded before the writer commits.

Actual pure reproduction: canonical **46,784 bytes**, native **69,844 bytes**:
now refused against 65,536. The reverse Unicode case saves **36,849 bytes** and
is accepted despite canonical expansion exceeding the cap. Exact 65,536-byte
boundary passes; one byte above refuses. Native readback/end-run/atomic rollback
cases are authored but **not executed here**.

### HIGH — whole-board filesystem purge path

`kanban_db_boards.remove_board(archive=False)` now calls a read-only guarded
inspection **before** clearing selection, changing cache state or calling rmtree.
Known reserved/verified effects, uncertain quarantined snapshots, ambiguous
namespace data, corrupt SQLite and inspection deadline failure produce a
structured refusal; no data is removed on that refusal. Archive does not invoke
this destructive-purge gate and retains the board DB/snapshots.

Ordinary boards and valid unreserved/detected/null/empty namespace cases retain
normal delete behavior. A namespace name alone is not permanent retention policy.
The preflight uses its own connection, a short SQLite busy timeout, a wall-time
budget and SQLite VM progress cancellation. Its error is HTTP 409 with an owner
and reason, not a generic 500 or a new agent-authorized purge override.

**Not solved or claimed:** this preflight is not an exclusive board-owner lock.
Concurrent writers / mixed runtime versions during filesystem purge remain an
adoption blocker. The CTO must decide the owner/quiescence contract and the
reservation/quarantine exception lifecycle before destructive purge with effect
evidence can be enabled. No such policy approval was delivered; a failed bot
routing loop is not approval. No reset, evidence-erasure or bypass knob was added.

### MEDIUM — opaque legacy lifecycle

Parsing is bounded before JSON decode. Malformed, duplicate-key, scalar, invalid
UTF-8/BLOB and oversized metadata no longer crashes an otherwise legitimate
result/end/archive/reclaim path. Before replacement, `INSERT SELECT` copies its
**exact original SQLite value and type**, not a truncated Python prefix, into
`task_run_metadata_quarantine_v1` in the same native board DB and transaction.
The native schema includes this evidence table/index; it is not another queue.

Unresolved uncertainty refuses future gap execution on that original task id,
including after explicit task deletion/recreation. A legacy task may be explicitly
deleted while opaque snapshots remain linked by task/run in the same DB; whole-board
purge inspects those snapshots separately. Known null/empty collisions are marked
non-uncertain, not silently promoted to consent or permanent deletion blockers.
Ambiguous nonempty namespace collisions request inspection. No automatic lifetime,
destruction exception or approval authority for these snapshots is invented.

### MEDIUM — query work and bounded inspection

The execution scan now orders by `started_at,id`, matching native
`idx_runs_task(task_id,started_at)` plus rowid, rather than sorting every matching
row by id before LIMIT. It retains the 129-row over-cap sentinel, per-row byte
bound, task byte bound and strict task/run/record/reservation bindings. SQL reads
at most a 65,537-byte prefix into Python; no unrestricted json.loads runs first.

The new owner test uses **10,000 runs**, actual EXPLAIN QUERY PLAN, VM-step
observations, a native contention failure and the existing 40-sample p95 case.
**No actual query plan, lock timing or SQLite p95 was observed in this child.**
Source/index reasoning and a pure row double do not substitute for that evidence.

### MEDIUM — deletion scope and caller errors

Only reserved/verified effects trigger the unresolved reservation purge policy.
Absent/null/empty/valid unreserved records are not blanket task/board deletion
bans. Dashboard result edits and task/board deletion map typed domain conflicts
to structured 409. SQLite failures map to payload-free 503 without exposing raw
evidence or paths. New native deletion/archive and actual-router HTTP contract
tests cover ordinary, collision, unreserved, reserved, verified and storage-error
cases. Those pytest cases still require owner-context execution.

## Actual new verification

Fresh admission for the final source-code pure run: RAM **85%**, **9,936,453,632 free bytes**.
Existing interpreter: `C:/Users/Milky/AppData/Local/Hermes/envs/native-cli/Scripts/python.exe`,
actual **Python 3.11.10**. No installs were needed or attempted; broad Python 3.14
compatibility is not proved.

Native receipt below
`C:/Users/Milky/AppData/Local/AgentSettings/private/task-owned-jobs/3b0f598a5a5326d0/`:
`remediation-pure-14977d2e979e44cb9e2c20801937d08a/receipt.json`.
Exit **0**, native duration **788 ms**, zero active owned processes proved.

- AST syntax passed on all eleven Python candidate files.
- Baseline pure probe exit 0; remediation pure probe exit 0.
- Storage-byte regressions, lossless quarantine **row-double contracts**, pre-parse
  bounds, namespace/deletion classification and structured conflict data passed.
- Scratch observer-shell syntax exit 0.
- Source file hashes matched before/after the stage. Capture errors were empty.
- These are pure probes: **no database opened, no native readback, purge, HTTP
  request, lock contention, host authorization or continuation was exercised**.

Durable incremental stage logs:
`<active-profile-scratch>/native-gap-stage-diagnostics/pure-a127381522664e85ad5657e86718e505/`.
They contain UTC stage start/end events and separate captured stdout/stderr.

## Old timeout diagnosis and corrected scratch runner

Owner Bot Chat resolved an existing pinned pytest-capable interpreter. The old
candidate's corrected owner attempt then timed out at its original 120-second
Job deadline, native exit 125, zero descendants. It produced no usable stage
output; **do not attribute that timeout to precompile or pytest without evidence**.
See `native-gap-dependency-resolution-20261202.txt` and
`native-gap-existing-fixed-validation-20261202.json` in active-profile scratch.

Read-only canonical inspection found precompile runs before routing, is quiet,
uses `-j 0`, and consumes the tracked Python list. At diagnosis, Git enumerated
11,919 Python paths / 510,963 argument bytes before quoting. This is a possible
work hotspot, not observed stall attribution. The canonical passthrough router
recognizes `--basetemp=VALUE`, not its space-separated long-option value form.

Only **scratch diagnostics** changed; canonical scripts/gates remain untouched:

- `native-gap-remediation-launch.py`: fresh RAM, exact windowless PowerShell.
- `native-gap-remediation-stage.ps1`: distinct task-owned stage Jobs and receipts.
- `native-gap-remediation-stages.py`: exact existing interpreter, `-u`, incremental
  drained/persisted output, UTC stage start/end, candidate hashes and manifest binding.
- `native-gap-canonical-observe.sh`: scratch DEBUG phase beacons, then sources the
  unchanged canonical runner. It never logs arguments/env or skips precompile.
  A precompile-return beacon cannot prove its hidden exit status (canonical code
  ignores that status); it is not labelled a precompile PASS.

Owner commands, from an **already authorized nonfenced, nondelegated, nonactivated
context**, with the new manifest at its default scratch path:

```text
python -B <scratch>/native-gap-remediation-launch.py -Stage collection
python -B <scratch>/native-gap-remediation-launch.py -Stage tests -CollectionEvidence <successful-exact-candidate-stage-summary.json>
```

Pure has a 20-second ceiling (observed under one second). Collection has a
**30-second diagnostic ceiling**, not an increased 120-second retry. Its canonical
precompile/router beacons locate where progress stopped. A separate 45-second
scoped test diagnostic is allowed only after successful same-manifest collection
receipt readback; individual file ceiling is 20 seconds. These conservative
budgets are diagnostic, not claims that all tests fit. If a stage times out,
inspect its durable partial output/native cleanup receipt; do not blindly repeat
or increase its deadline. Collection and tests both keep canonical precompile.
No canonical PASS, full regression PASS or p95 is claimed by this runner design.

## Gates, ownership and rollback

- **CTO / Hermes runtime owner, via Lead:** deliver the explicit retention,
  quarantine lifecycle/exception and exclusive board-removal policy. Until then,
  unsafe/indeterminate purge is a structured temporary refusal, archive available.
- **Owner Bot Chat:** retains environment/test resolution. Run bounded collection
  diagnostics, inspect the newly visible phase, and route exact-candidate storage,
  HTTP, large-history/query-plan/contention/p95 and existing regression checks.
  This delegated child must not clear markers, relocate fixtures or run fenced storage.
- **Independent evaluator:** re-review the NEW patch and owner outputs. Author
  pure probes are not acceptance. Host identity, host-only consent persistence,
  fixed original-worker continuation and full race/restart workflow remain unfinished.
- Required hooks/commit/push are not completed. No exact public-write approval,
  runtime adoption or live delivery is claimed. Keep the original card open.

Rollback before adoption: leave this source lane unloaded. Preserve frozen old and
new candidates and raw/quarantined reservation evidence. Do not erase snapshots
or reservations to manufacture a retry or a consent result.

Durable lessons: size-check the exact bytes each native writer stores; bound
inspection before parsing; preserve opaque legacy evidence without freezing
ordinary lifecycle; distinguish a namespace collision from a durable effect;
inspect whole-resource deletion paths, and retain stage output before timeouts.
