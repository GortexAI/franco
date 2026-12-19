# Research foundations (domain 1.0)

Enable the native service with an explicit owner, tenant, policy and reviewed
gateway catalog. The research modules do not open a database on import. Franco
migration 18 appends owner-controlled research authorizations, immutable list
plans, typed versioned artifacts and promotion references; AXI remains at 8.

`plan_lead_list.v1` is a local write and `get_lead_list.v1` is a read. Both use
only stored facts/catalog entries and make zero model or provider requests.
Plans bind current owner, configured tenant, authenticated caller/grant/revision,
purpose, scoped list, allowed inputs/disclosures, exact catalog descriptors and
connection revisions, expiry, call bound, and gateway authorization/budget-plan
references. Those references are not monetary authority or a Franco balance.
Changed authorization or plan revisions require replanning. Research authority
cannot be substituted for campaign policy or message/introduction/order grants.

`build_lead_list.v1` has the external_action effect and a normative schema; its
handler is visibly planned/unavailable. F-016/F-019 own durable gateway execution
and full source/stage orchestration. No hidden lookup is used to make a plan.

`promote_leads.v1` is a local write for explicitly selected candidate revisions.
The foundation requires current source evidence, matching existing company and
email domain, current resource/account/source grants, freshness, no suppression
or account stop/reservation, and no ambiguous duplicate sales identity. It creates
legacy `new` records with score 0 and **research_only** admission. Even changing
that score to 999 cannot select them for Writer/Sender. Promotion does not verify
email, establish consent or create an Adam relationship. Broader source identity
linking and complete staging remain F-019. Separately granted owner enrollment
is the only supported transition into executable campaign admission.

Company fit, role fit, verification, news relevance, opener quality and draft
artifacts have separate schemas, evidence digests, revisions and freshness.
Unknown coverage/cost/certainty stays unknown. Gateway action/attempt/receipt
references are projections only; the gateway owns the sole provider monetary
journal. Schema/example exports live in `schemas/` and `contracts/`; run the
workspace `implementation/scripts/export_franco_contracts.py` to regenerate.
All examples and verification use synthetic companies and fake providers.

Checkpoint07 F-016 adds GatewayRunner: the same async owner transaction reserves
a bounded AXI child and persists its integration intent/event before gateway RPC.
The shared AsyncRepository bridge runs Delegator on that exact SQLite connection,
without a second transaction. Stable native plan/execute requests survive response
loss. AsyncInbox deduplicates gateway events while versioned receipts/pages form
rebuildable projections. Franco has no spendable provider balance. Cancellation
stops unsubmitted work; started/unknown calls retain their native holds and reconcile
through the same action/attempt. Gateway model execution remains unavailable.
Build orchestration is still gated on F-019; plan/get remain provider-free.

## Qualification before enrichment

`QualificationGate` records company-fit artifacts from a versioned ICP with
explicit mandatory facts. Only current provider-observed or operator-confirmed
facts enter deterministic decisions; caller claims, search/config defaults,
stale/future facts and missing evidence cannot manufacture a match. Conflicting
current sources produce needs_review. Each criterion records reasons and input
digests, with rubric/schema/judge/prompt revisions. Evidence or ICP changes
supersede the artifact or require a new plan. Reproducible labeled fixtures report
false rejection counts, not conversion probabilities.

The gate exposes role/email/verifier/news ports only after company fit and
rechecks source/plan freshness before each port. These ports are counting fakes
in this checkpoint. Wiring every historical Scout/import entry point into the
resumable research workflow is F-019; direct gateway execution is F-016. Legacy
Scout/import behavior is not relabeled as having this gate already.

Optional judgment defaults to disabled. The only installed judge accepts the
shared X-011 ModelService with its durable call/token accounting and an exact
FakeModel adapter. Zero budget denies the call; malformed/unavailable output
becomes needs_review, retaining deterministic reasons and unresolved native call
exposure. Stable call keys forbid free retries. Only authorized observed facts
and immutable identifiers enter the tool-free context. It cannot override a
known rejection or missing mandatory facts. Real Brain/publik/Codex/Jev adapters
are unavailable here; live judgment requires F-016's separately authoritative
budget path and actual account access. No live model/provider work was run.

F-017 adds ResearchProviders and explicitly installed GatewayDiscoveryProvider
compatibility instances. Research paths use connection references and immutable
per-acquisition records/receipts. Legacy fetch remains callable; fetch_result
returns an immutable observation and last_cost compatibility is task-local.
Missing costs are counted separately from known subtotals. Gateway email helpers
select one configured verifier. Common source orchestration remains F-019.
Strict structured filters return insufficient_coverage before any request.

F-020 retains source-scoped NewsDocument artifacts and resolves company domain/name,
publication/observation dates, content hashes and exact claim spans separately.
Search snippets, namesakes, stale/future/undated articles and ad-spend inference
cannot establish current events. Research drafts are pure artifacts with grounded
quality reasons, never campaign/outbox writes. Writer shares the extracted pure
first-touch prompt/parser; golden HEAD03562ef1 behavior is compared byte-for-byte.
Optional fake opener work is X-011 bounded; zero allowance denies it, unresolved
calls retain exposure and cannot authorize a rewrite. Live model money/access
remain unavailable, and data budgets do not imply a total model ceiling.

F-019 installs a dedicated AXI research lane only when an owner supplies a native
gateway client, catalog, operator and exact connection map. Unconfigured services
keep build planned/unavailable. The resumable list workflow stores stage artifacts
and stable list/revision/step gateway identities, qualifies current enrolled
observed facts before each downstream port, and keeps role/verifier/news/opener
assessments distinct. Search defaults cannot populate mandatory facts. Known,
scoped companies require explicit observed-fact enrollment; unsupported new
identities remain reviewable rather than receiving invented grants.

All six Scout sources stage through the common intake boundary. An owner can
bind staged sources to one selected native plan with bind_legacy_sources; no
HTML/social/DNS fallback is run. Builtin discovery entry points also require an
explicit gateway wrapper. Both importer modes create research_only records and
defer verification callbacks until qualification; company-only imports stage
backfill intent. Research completion/promotion never enrolls a campaign. Existing
approved-copy test fixtures now perform a separate synthetic owner enrollment.

Promotion returns per-record promoted/already_present/blocked/needs_review results,
checks source freshness, business owner/domain identity, suppression and account
coordination in the owner transaction, and keeps new rows non-executable. New
native review snapshots use consistent read-only WAL snapshots to avoid taking
writer locks while validating retained artifacts. Writer generation now commits
the complete grounded sequence atomically, fixing the preexisting empty-draft
campaign path; existing preview, footer and approval gates remain enforced.
