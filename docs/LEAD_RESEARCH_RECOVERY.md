# Research recovery (synthetic conformance release)

Run `python -m franco.leads.demo` with the coordination extra installed. It starts
separate authenticated loopback Franco/gateway processes, isolated owner DBs,
a separate independent fake-provider request journal and retained dispatch fence.
It discovers/describes all four native capabilities, plans/builds/gets/promotes,
loses an execute-admission acknowledgement, restarts both services and recovers
the same task/action. Only MockTransport can construct provider requests.
Public fixture tokens are synthetic; no ambient credential discovery occurs.
The demo deletes its temporary DBs on exit and prints correlated task/action IDs.

Use native task get/events and typed get-lead-list stages/cost projections to
inspect waiting states. Resume by replaying the exact request/idempotency key,
then reconcile the SAME gateway action. Never allocate a replacement because an
acknowledgement, lease, deadline or provider lookup was lost. DNS failure after
possible acceptance, malformed responses and throttling retain exposure when
chargeability is unknown. A zero native external-action allowance denies new
work even when the gateway has funds. Provider budget limits are independently
admitted by the gateway; Franco has no spendable balance.

Cancellation fences future local work and asks the gateway to cancel known tasks;
it does not imply an unaccepted action or release possibly consumed money. An
unknown admission is recovered using the saved exact execute request before
reconciling/cancelling its original action. Owner rejection fences new dispatch
at the durable start marker. Scope changes, current connection revocation and
expiry are checked again at their actual owner boundaries. Stop/disable a
provider by revoking its owner connection or exact operation grant; inspect and
reconcile outstanding actions instead of substituting another provider.

Franco migrations 14–18 append to unchanged released migrations1–13. Shared AXI
migrations remain1–8 and gateway1–4. Test on an isolated backed-up copy first;
use explicit forward migrations and preserve owner/source grants, suppression,
account reservations, immutable plans/artifacts, native request/child/hold IDs,
inbox/outbox history, promotion origin and campaign admission. No real application
DB was migrated in this release. Do not restore older code that selects research
records by legacy new/high-score fields without checking campaign admission.

Back up SQLite databases with a consistent backup API or stop writers and retain
needed WAL state. There is no distributed transaction across the two owner DBs.
Retain the gateway nonmonetary DispatchFence OUTSIDE its restore set. Restoring a
DB cannot authorize reissuing a fenced provider effect. Keep all original attempts
and gateway receipts. Restored or uncertain exposure requires owner reconciliation
on the same identity; negative lookup alone cannot prove no external effect.

Franco receipt projections are rebuildable: with research workers stopped and
current caller authority, reconcile each retained command via
`GatewayRunner.reconcile(key, original_principal)`. It reads the gateway's action,
original pages and receipts, applies shared inbox deduplication and records
monotone receipt projections; it does not make provider calls or create money.
A deterministic test deletes only those projections in an isolated synthetic DB
and rebuilds identical costs with an unchanged independent provider journal.
Never delete original commands, receipts, identity evidence, suppression or
promotion/admission history during recovery.

Evidence is finite synthetic conformance, not universal exactly-once execution.
Older credential-bearing message senders await F-005/F-007 cutover; no research
draft or promotion grants dispatch. Adam and full F-013 dashboard stay deferred.
