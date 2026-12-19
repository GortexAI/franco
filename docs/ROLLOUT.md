# Controlled coordinated rollout

`service.configure_rollout(stage, cutover=...)` is explicit trusted server
configuration. Default services preserve their installed behavior until this
optional staged configuration is supplied. Peers have no stage/configuration API.
Native wire and all released migration statements remain unchanged.

| Stage | Supported admission |
|---|---|
| off | Receipt ingestion, release and reconciliation maintenance only |
| context | Scoped context/target/hold/event reads |
| shadow | Reads plus `franco.shadow_account_decision.v1`; no new hold/send |
| arbitration | Enforced account reservation/renewal and cold fencing |
| reviewed | Selected workflow and independent exact proposal review |
| selected_execution | Exact pinned action through the designated executor |

Shadow capability records a current prediction and the actual current account
activity/context version in shared owner records. Compare successive records to
observed activity; a prediction is never a reservation or dispatch authority.
Discovery reports non-enabled operations configured/unavailable for execution.
Native admissions and current service transition checks enforce the stage.

Install both sides before selected execution: attach `rollout.guard_send` to
`IntroductionExecutor.dispatch_guard`, an external owner/sender-bound `RetainedDispatchFence` to its
`dispatch_fence`, and the same configured fence to ordinary owner's
`state.dispatch_fence`. `state.coordination_rollout` fences ordinary local Sender
access when selected execution names a different executor. The guard is checked
again at connector dispatch. Reconciliation bypasses send-stage admission while
retaining current read/owner/executor grants and exact durable action binding.

Selected execution requires concrete CutoverEvidence: selected sender, designated
executor, stopped old process inventory, retired credential references and proof
references. This object is operator attestation unless separately verified.
For a real installation, inventory all supervised/cron/interactive Sender copies,
stop them, remove their credential access at the credential store/provider, and
prove old credentials fail before starting the sole designated send path. Do not
rely on a new DB marker to constrain binaries that never read that marker.

The executable synthetic cutover uses a fake-provider credential authority kept
outside owner DB snapshots. An independent old-Sender process ignores the owner
DB and still loses its send credential; the new exact executor credential remains
valid. This proves the fixture's boundary, not real provider credential retirement.
The external monotone action fence uses atomic create+fsync from the existing
shared gateway implementation; it stores no money. A retained fence produces an
unknown attempt instead of a duplicate send and permits evidence reconciliation.
Keep the fence and credential authority outside the owner DB restore set.

The cross-agent HTTP demo exercises selected execution with this fence and retired
fake credential, a dropped provider ACK, full service restart, receipt propagation,
actual Chromium inspection and qualifying reply release. The independent journal
records one effect without deduplication constraints. Provider support remains
fake ports/explicit Gmail MockTransport; real Gmail OAuth/read/send/history,
SMTP reconciliation access and externally managed/manual sends are unverified.
External sequencers and manual mail can bypass our account DB; conformance does
not claim to fence those uncontrolled paths. No live send is authorized here.

The retained fence requires explicit first initialization and an external owner/sender identity marker. Missing or mismatched retained state blocks startup; resume never silently creates a fresh empty fence.
