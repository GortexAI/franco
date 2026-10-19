# Coordinated recovery and compatible rollback

Pause new admissions and sends first. Continue receipt ingestion and evidence
reconciliation with the compatible installed schema; preserve accepted/unknown
attempts, exact approvals, minimal recipient/message identities, account pins and
provider journal references. Do not turn a search miss, TTL, task cancellation or
source revocation into proof of no effect. Native operations inspection gives
current pin/attempt/evidence and the next action without exposing private bodies.

Back up each owner using SQLite's backup API from a current connection so WAL
content is included. Quiesce source writers when a coordinated recovery point is
needed; two owner DB backups are not an atomic distributed transaction. Record
migration versions/checksums and checksums of the resulting backups. Keep the
external dispatch fence and credential retirement authority OUTSIDE the owner DB
backup/restore set, durable and accessible to the designated executor only.

Restore into an isolated selected-account recovery deployment with admissions
paused. Open with compatible code, validate migration history and owner binding,
then inspect permits, attempts and retained fence entries. Reconcile from positive
provider evidence before reopening admission. A pre-effect restored snapshot may
have erased its local attempt: the external fence must still refuse a replacement
send. A new attempt identity may make reconciliation ambiguous; retain unknown
and escalate for owner review rather than removing the fence. Restore never
reactivates retired credentials. Loss of the external fence is a recovery blocker.

Code rollback means disable new feature admission while retaining a reconciler
that understands the installed additive schemas. Never hand an old Sender usable
credentials or reset schema/migration history to make it start. Unknown effects
must survive source/send-credential revocation; a separate currently authorized
read-only provider path can reconcile them. If that read access is unavailable,
show unknown/recovery-required and keep the account hold. Operator on duty owns
monitoring until every action has positive evidence or an explicit retained
manual recovery case; an empty queue does not prove settlement.

The E005 synthetic drill runs an actual pre-effect SQLite backup/restore, retaining
external fence/retired credentials and the independent fake-provider journal. It
asserts one effect, visible unknown state, positive reconciliation, pinned account
control, and no old-credential access. This is local fixture evidence. Production
process inventory, provider retirement, backups and restoration require their own
verification before any controlled live send.

The retained fence requires explicit first initialization and an external owner/sender identity marker. Missing or mismatched retained state blocks startup; resume never silently creates a fresh empty fence.
