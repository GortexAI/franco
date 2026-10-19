# Lead research interfaces

The four native AXI1.0 capabilities are `franco.plan_lead_list.v1`,
`franco.build_lead_list.v1`, `franco.get_lead_list.v1`, and
`franco.promote_leads.v1`. Discover and describe them through the native service;
strict inputs, results and examples ship in `contracts/` and `schemas/`.
`franco.leads.client.ResearchClient` validates these additive contracts.

A configured research lane uses exact server-owned owner/tenant/caller/revision,
ICP, provider connection, disclosure, expiry and gateway authorization bindings.
An unconfigured lane remains unavailable. Plan/get have no provider effects.
Build stores native delegated intent before RPC and resumes the same identities.
Provider money is authoritative only in the gateway. Result
`gateway_cost_projections` expose its FinancialPosition, quantity and price;
missing receipts remain unknown. Model money is unavailable, separately from data.

`franco research --endpoint URL plan|build|get|promote` accepts explicit
`--key`, `--deadline`, `--max-actions` (default zero), and bounded JSON
`--request` files for plan/promote. `task` and `cancel` inspect native tasks.
Set only the explicitly configured `FRANCO_RESEARCH_TOKEN`; this CLI does not
load ambient credentials. `get --offset N --limit N` paginates each collection
with current scope checks before slicing; follow `next_offset` until null.
The loopback fake service factory is `python -m franco.leads.synthetic`.

The independent owner listener serves `/research` and
`/control/research/v1/lists/{list}/{revision}`. It shows authoritative research,
exact plan digest, current decisions, exclusions, freshness, native waiting
states and safe recovery actions. It requires a control-role owner principal.
`review|decide|export|resource` use `FRANCO_RESEARCH_OPERATOR_TOKEN` and that
listener. Decisions bind the exact digest and cannot broaden authority. Reject
blocks future unstarted acquisitions; existing uncertainty still reconciles.
If decisions exist for a list, a new revision requires its own decision.

CSV/JSON exports allow only candidate/contact/admission/verification columns,
use server-generated opaque references, expire after five minutes and recheck
current source/account/caller/grant scope and the original snapshot on access.
CSV formula cells are escaped. Callers cannot select a filesystem path.

Promotion always retains `research_only`; legacy new status and high scores do
not admit Writer/Sender. Separate current owner campaign enrollment is required.
Research drafting creates no messaging outbox or campaign. Adam handoff is
unavailable pending A-006/A-009/F-012; the full F-013 operations dashboard is
conditional and does not block these independent interfaces. Purchasing contact
records creates no graph edges, consent or introduction permission.
