"""Common non-executable intake for Scout, import and discovery/backfill."""
from gortex_gateway.contracts import digest
from franco.coordination.repository import CoordinationRepository
from franco.coordination.admission import WriterAdmission

async def stage_source(state,source):
    await WriterAdmission(state).initialize()
    key=digest({'source':source})
    async with state.transaction() as db:
        store=CoordinationRepository(db,state.owner_id)
        if not await store.load('franco.research_intake_sources',key):
            await store.put('franco.research_intake_sources',key,{'source':source,'state':'needs_review','reason':'Explicit owner research plan, current observed qualification and gateway connections required','admission':'research_only'})
    router=getattr(state,'research_source_router',None)
    if router is not None:await router(source)
    return 0

async def stage_prospect(state,prospect,source='import'):
    # The admission marker is in the INITIAL insert. A crash before the intake
    # projection cannot expose a sendable intermediate prospect.
    prospect.campaign_admission='research_only'
    prospect.research_origin=source+':'+digest({'company_id':prospect.company_id,'email':prospect.email})[7:]
    prospect_id=await state.add_prospect(prospect)
    async with state.transaction() as db:
        # A duplicate new legacy row cannot obtain research-created eligibility
        # through a re-import. Existing delivery/stop history is left intact.
        await db.execute("UPDATE prospects SET campaign_admission='research_only',research_origin=? WHERE id=? AND status='new'",(prospect.research_origin,prospect_id))
    await stage_source(state,source)
    return prospect_id
