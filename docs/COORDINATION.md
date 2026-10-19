# Local coordination foundation

Base: main 03562ef1d2d27f4832a60132511b8a65c21f8d4f plus preserved user changes
(including publik). Released migration scripts1–13 are unchanged. New migration14
adds explicit owner-instance binding and outbox revision/provenance references.
The runner serializes version inspection and every statement/checksum/version in
one BEGIN IMMEDIATE transaction; no executescript implicit commit is used.

StateManager.transaction passes the same existing async owner connection into
AXI AsyncRepository. Domain state and durable events can commit together. Native
coordination is opt-in: install local workspace packages from the coordination
extra and explicitly enable an owner via StateManager(...,owner_id=...). Ordinary
archive/startup imports do not create a shared runtime or access provider accounts.
Writer and Sender staging now require the local coordination extra: their first
admission lazily binds an unbound local installation to local-self-hosted (an
existing explicit owner always wins). They fail closed without gortex-axi; install
the unpublished local AXI/gateway wheels before enabling these paths. No provider
credentials or paid services are needed for coordination.
No real database is migrated by imports. Newer schemas/checksum changes fail.

Back up via SQLite backup, then rehearse upgrade on a new copy. Roll back by
pausing admission and retaining authoritative holds/attempts and compatible
reconciliation, never by launching an older credential-bearing Sender.

Migration15 indexes minimal scoped domain events in AXI's durable owner outbox.
DomainEvents.read binds opaque cursors to current caller/grant revision and query.
Empty account selections stay empty. Consumers use the shared AsyncInbox on the
same async owner transaction as their projection; acknowledgment happens only
after handling commits. Retention gaps require a current scoped snapshot.
Message bodies, full prospect rows and unreviewed payload fields are excluded.

The native Franco read service exposes four implemented capabilities through
/axi/v1/tasks: list_targets, account_context.v2, get_reservation and list_events.
Owner/caller/grants come from configured transport authentication. Scoped target
and event result reads reauthorize the actual returned accounts, including a
current scope reduction. Unknown/stale provider coverage cannot produce clear;
changed selected identities return identity_stale. Context versions bind account,
identity, stops, queue and supported coverage; reads never grant a send.

`franco axi-synthetic --db NEW_TEMP_PATH --port 8764` explicitly creates fake-only
records with a public development peer token. The ordinary service factory
requires injected scoped policy/authentication. No real mail/model/provider is
configured. Adam's existing v1 read-only snapshot adapter remains compatible and
continues to report snapshot_only/hold_applied:false/send_authorized:false.

AccountControl implements holder-bound acquisition/replay, renewal, release,
pre-permit expiry and recovery. One account row/epoch serializes warm reservation
and cold dispatch claims. Acquiring a warm hold fences draft admissions. Explicit
pause_queued_cold privilege is required to pause unsent rows and retain their
IDs/revisions; dispatching or unknown delivery cannot be paused or erased.
Harmless renewal does not alter the material context version. Independent reply
stops survive reservation release. Native get/reserve/renew/release share current
account scopes; the old Adam read-only v1 snapshot now sees native holds/stops.

Exact outbound proposal/approval-to-permit integration remains F-007. Pinning is
default-deny without its pure verifier; tests inject a fake verifier and receipts.
The helpers add no live send capability. Coordinated dispatch cutover requires
stopping older credential-bearing Sender processes; schema markers cannot teach
old binaries these rules.

Migration16 adds account reservations/admissions and epochs; migration17 adds
research_only/enrolled admission independent of status/score. All Writer modes
claim before model work, revalidate facts/identity/policy/account epoch and commit
campaign, full sequence, prospect transition and minimal event in one owner
transaction. Reservations fence paused model work. Duplicate claims/staging are
blocked; failed event insertion rolls the unit back. Outbox edits increment a
revision so paused-row compare-and-set does not restore modified work.

Migration18 and the optional research service are described in RESEARCH.md.
Separate owner control plus franco.enroll_campaign.v1 and campaign.enrollment
purpose are required to enroll a promoted prospect. Promotion and drafting alone
cannot authorize sending. Sender dispatch permits/receipts remain F-005/F-007.

F007 replaces the public default-deny permit seam when a server-configured SharedActionSource is supplied to FrancoService. Native authorize_action/record_action_receipt install only then. The trusted source resolves current shared operator decisions and the designated executor's already durable operation/attempt; request documents cannot assert approval or provider acceptance. Permit binds mission/holder, purpose, target, exact sender/proposal/digest and attempt. Current context, identity, coverage, suppression and competing cold work are rechecked under the existing owner transaction. Same-action lost-response recovery resolves the stored permit before pre-pin CAS. Pinning changes reservation state without changing effect terms or its epoch. Unchanged coverage observations do not change material context.

Receipt projections use shared owner records, with verified source evidence, monotonic revisions and unique events. Accepted submissions stay pinned until an explicit holder/owner release satisfies business policy. Uncertainty/partitions do not expire a pin. A prepared cancellation must have a terminal executor acknowledgment. Separate owner DB reads and handoffs are not an atomic cross-service transaction. Native coordinated introduction execution remains conditional on C006/A010; only synthetic fixtures were run.
