# Scoped operations

Native AXI1.0 and released migrations remain unchanged. With
`service.configure_operations(reconciler=existing_executor.reconcile)`, discovery
adds `franco.inspect_operations.v1` (read) and `franco.reconcile_dispatch.v1`
(local_write, owner/executor only). No configuration means neither is advertised.
The configured reconciler reads evidence for an existing attempt; it must never
send a replacement. A search miss remains unknown. Peer discovery excludes the
recovery control. Current account grants apply to every read; private graph,
message content and credentials are absent from this projection.

Published actual descriptors/examples are under `contracts/operations/`; schemas
under `schemas/`. An unfamiliar caller starts at `/axi/v1/manifest`, reads the
catalog with `purpose=gtm.warm_path`, then describes its selected capability.
Inspection returns current account context, hold owner/reasons, attempts,
last verified evidence, pending decision, workflow phase and next action.
Unknown pins remain inspectable after proposal expiry/source revocation.
That inspection is not permission to reuse the expired/revoked proposal.

CLI (all support `--json`, explicit endpoint and `FRANCO_AXI_TOKEN`):

```
franco agent describe franco.inspect_operations.v1 --json
franco account context COMPANY --json
franco account reservations COMPANY --json
franco tasks inspect TASK --json
franco dispatch inspect COMPANY --json
franco dispatch reconcile ACTION --json
franco agent serve --factory trusted_local_module:configured_service --port 8764
```

The trusted local factory returns `(service, TokenAuthenticator)`; service startup
never discovers ambient credentials. The server binds loopback. Exit3 means
authentication/scope denial; exit4 means a bounded request/state error. Output is
JSON in both modes, indented for humans unless `--json` is selected. Replay keys
may be supplied explicitly. Pending work returns its task ID for inspection.

`franco.operations.browser.review_application` explicitly combines the configured
Franco operations projection with Adam's existing owner review. It requires both
owner principals and an exact loopback origin plus explicit login secret. The
owner page `/operations/accounts/COMPANY` distinguishes draft/review, provider
submission and business outcome. Its exact-payload review uses the SAME domain
approval service and `/control/v1/proposals/ID/decision` as the owner CLI. Revision
and digest CAS, current-source/context checks, short HttpOnly SameSiteStrict
sessions and CSRF remain enforced. Ordinary peer bearer tokens cannot log in or
approve. This optional integration imports Adam only when configured.

The original dashboard/Brain stays available. F021 exposes configured handoff and
operations links only when those services are explicitly installed; research-only
records still need separate enrollment. Agent tokens add no settings/autopilot or
suppression-removal authority. Accepted submission never proves delivery or a
meeting; unknown evidence calls for reconciliation, never a new send.
