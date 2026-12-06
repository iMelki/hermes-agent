# Native capability-gap candidate on 6cea8f02 — partial, not accepted

> Latest source scope: [guard fixes r2 / reporting-only plan](capability-gap-guard-fixes-r2.md).
> Full execution/continuation and safe board-purge integration remain DISABLED / unimplemented.

> Historical candidate: independently BLOCKED on patch `e9eb79e9172fe0eafc598abc61deda6515740f79be34740b203fdc80671b4f94`.
> Current correction scope, policy limits and NEW evidence are in
> [capability-gap-native-remediation.md](capability-gap-native-remediation.md).
> Old owner attempts are not proof of the edited candidate.

## Outcome and scope

The incompatible-fork base dependency is resolved. This lane is an independent
worktree of **exact committed upstream source**, not an upgrade or fork reconciliation.
The requested end-to-end integration is **unfinished**. This candidate implements
native metadata retention and bounded storage primitives, not authenticated host
consent, permission restoration or original-worker execution. There is no new
execution API, tool, RPC, dispatcher hook, schedule or runtime activation.

- Worktree: `S:/source/CCAI/Assistants/hermes-capability-gap-native-6cea8f02`.
- Branch: `agent/capability-gap/native-on-6cea8f02`.
- Base: `6cea8f027b338c2ca483294de667b30321cce1a7`.
- Candidate: uncommitted patch; no source-delivery commit or remote candidate SHA.
- Intended future publication: separately approved topic in `iMelki/hermes-agent`.
  **Never PR this history into the unrelated fork dev/main.** Review the delta
  against the exact base above, not against fork dev.
- Existing isolated clone and its untracked `docs/capability-gap-native-blocked.md`
  were preserved. That earlier report's base-selection block is now historical.

## Exact committed dependency verification

Locally fetched only the exact commit with `--depth=1 --no-tags`; reachable history
count for `installed-src/exact-6cea8f02` is one. No installed working files, configs,
.env, auth or runtime state were copied. Full blob IDs were independently read
from the commit and matched by `hash-object --no-filters` on installed disk:

| Source | Blob |
| --- | --- |
| `hermes_cli/kanban_db_connect.py` | `19be46e40daac85cb1cca1cf0a2ad7d242729e90` |
| `hermes_cli/kanban_owner_recovery.py` | `5c12945d7c17c41222c2fae6e6b9f567437fefd3` |
| `hermes_cli/approval_transport.py` | `3d6b87573622a624c5435a02f1e702faf9b3f661` |
| `agent/delegation_context.py` | `6e94f8d3a931863cfaaba7c9a2e422630ef6345a` |
| `hermes_cli/kanban_db.py` | `4e61aeece34b2c17a6e5f3aa729ddd4516cf05c5` |
| `tools/kanban_tools.py` | `c6ff19411c2f971982b975edb89da7309e416463` |

Installed HEAD and unrelated `web_server_boundary.py` edit remain untouched.
The eight accepted agent-settings files remain in place; their acceptance and
provenance are not transferred to this new candidate by copying a contract.

## Changed behavior

- `kanban_gap_contract.py` ports the accepted `capability-gap/v1` contract and
  strict recursive typed JSON identity. An actor string or verifier callback is
  **not authentication**; the contract has no external effect path.
- `kanban_gap_metadata.py` owns the protected namespace and bounded history scan.
  The native `_end_run` facade delegates its actual run-end write to this sibling,
  retaining process identity and merging protected metadata before any update.
- Native `edit_task(result=..., metadata=...)` retains omitted gap metadata;
  explicit mismatches roll back the complete result edit. Unrelated metadata
  keeps existing replacement semantics, not a new deep-merge policy.
- Native synthesized-run metadata cannot inject a new namespace. A generic
  writer cannot create or replace a gap namespace, including an empty one.
- Both native deletion paths share `_delete_task_relations`; evidence-bearing
  tasks refuse deletion. Large legacy histories with no namespace retain the
  existing delete path. Unreadable JSON does not prove absence of evidence.
- The execution-history primitive requires an existing transaction and bounds
  discovery before loading JSON: 128 runs, 64 KiB per metadata value, 1 MiB per
  task, 32 gap records per run. Exceeding any cap fails closed, never tail-scans.
  Task/run, record-key and reservation correlation mismatches also refuse.
- The identical-operation fence examines all gaps/all runs and includes already
  verified outcomes. Run/gap classification is not a new logical operation.
  There is no reset, replay, caller generation or reservation-erasure API.

All production writes still enter the unchanged native `write_txn` through their
existing call sites. No raw-transaction fallback, delegated exemption or nested
composition change was introduced. `task_runs.id` is native INTEGER AUTOINCREMENT;
no UUID/lexical ordering logic was added.

## Actual verification

Private receipt root:
`C:/Users/Milky/AppData/Local/AgentSettings/private/task-owned-jobs/3b0f598a5a5326d0/`.

- Preparation: `prepare-6cea-7760b32df029410f9939c1f4e465783b/receipt.json`:
  exit 0, zero active owned Job members proved. Fresh RAM 78%,
  14,812,319,744 available bytes.
- Final code verification: `verify-6cea-b34c0f4c86d044cc9f060c3d334d72a1/receipt.json`:
  aggregate exit **2 (blocked)**, zero active owned Job members proved.
  Fresh RAM 77%, 15,131,140,096 available bytes.
- AST syntax checks passed on all five Python candidate files.
- `scripts/probe_kanban_gap.py` actually returned exit 0 and scoped PASS. It
  exercised typed nested substitutions, namespace retention/replacement/injection,
  duplicate keys, stored key binding, task-wide reservation correlation and scan
  cap refusals, unverified decision refusal, expiry/replay and RAM admission.
  It uses read-only row doubles and **opens no database**. Its output explicitly
  marks host authorization, native storage and continuation proof false.
- Native admission read back `delegated_process=true` and
  `mandated_scratch_fenced=true`. Storage was refused **before opening a fixture**.
  No marker was removed, no identity/pin was changed and no fixture was relocated.

The new pytest file and existing native regressions have **not run here**.
There is no measured SQLite/lock p95 to report. The authored history timing case
uses 128 native-schema run rows with approximately 7 KiB prior-attempt metadata,
40 actual timed native transactions, nearest-rank p95 and a two-second p95 guard;
these are pending tests, not fabricated output. Cross-process races, authenticated
consent and worker lineage are not tested by the pure probe.

## Owner-context runner and remaining work

The active-profile scratch contains `native-gap-supervisor.py`,
`native-gap-verify.ps1` and `native-gap-verify.py`. From an **already authorized,
nondelegated, nonfenced and nonactivated owner context**, execute:

`python native-gap-supervisor.py native-gap-verify.ps1`

It rechecks RAM, starts exact Python in the existing bounded windowless task-owned
Job Object, runs syntax/pure probes, then gates storage on the real native predicates.
It selects only an existing pytest-capable interpreter, refuses provisioning, and
runs the canonical `scripts/run_tests.sh` with one test worker, fresh mandated-scratch
fixtures and these files:

- `tests/hermes_cli/test_kanban_capability_gap.py`
- `tests/hermes_cli/test_kanban_db.py`
- `tests/hermes_cli/test_kanban_gc_retention.py`
- `tests/hermes_cli/test_kanban_terminal_worker_reaper.py`

The canonical runner precompiles tracked Python; its cost remains inside the Job
budget/deadline. Resource, timeout or dependency failures are blockers, not passes.
Do not strip activation/delegation markers to force the runner through.

**Accountable owner: CTO / Hermes runtime engineering, routed by AgentOps Lead.**
No further source-base approval is needed. Remaining implementation work is real
engineering, not a claimed access blocker:

1. Bind manager and original worker from actual host session policy/admission and
   active task/run/claim receipts. `gateway/session_kanban.py` and private worker
   adoption are the inspected consumers; environment or generic event strings do
   not authenticate either actor.
2. Integrate host-only decision persistence with selected `approval_transport`,
   immutable request/record digest and legitimate policy/resource authority.
   `invoke_approval_transport` itself authenticates request correlation, **not**
   reviewer identity or new resource permission. Unblock is not consent. No such
   persistence or permission-grant mechanism is implemented in this candidate.
3. Separate manager reserve/reconcile from verified original-worker continuation;
   register the actual fixed original-operation boundary, native proof/readback,
   and all-run reservation transaction. Do not expose the contract verifier
   callback as an authority or allow arbitrary effect callbacks after approval.
4. Implement decision retention/loss handling, restart/race, uncertainty reconciliation,
   authenticated positive accept→restore→resume→proof, and all detailed negative
   acceptance cases. `gc_events` remains unchanged; no code here trusts its events
   as consent or enables execution when evidence is missing.
5. Route disposable storage/regression runs to the authorized owner context.
   Then `agentops-evals` independently evaluates the exact combined candidate and
   receipts. Required lint/hooks, source-only commit, review and exact publication
   approval remain open; no self-approval or publication occurred.

## Rollback and durable lesson

Nothing is loaded or enabled. Before adoption, leave this worktree unloaded and
preserve its patch. If later piloted, disabling selection must retain all gap,
reservation and proof data; never erase evidence to allow a retry. The task stays
open until the complete integration, native outcome proof and delivery gates pass.

Protect metadata at **every native replacement/deletion writer**, including active
run-end and synthetic runs, not merely inside an opt-in adapter. Storage retention
and strict schema checks are necessary but cannot manufacture host authority.
