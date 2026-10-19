"""Explicit fake-only owner fixtures for local native service demonstrations."""
from datetime import datetime,timezone
from gortex_axi.auth import Grant,Policy,Principal,Scope,TokenAuthenticator
from gortex_axi.config import Clock
from franco.state import StateManager
from franco.models.company import Company
from franco.models.prospect import Prospect
from franco.agent_service import FrancoService

BUDGET={'max_child_calls':3,'max_depth':2,'max_model_calls':0,'max_input_tokens':0,'max_output_tokens':0,'max_external_actions':0}
TOKEN='public-franco-synthetic-peer-token'

async def build(path):
    clock=Clock();state=StateManager(str(path),owner_id='synthetic-owner',clock=clock);await state.init_db()
    if not await state.get_company('synthetic-company'):
        await state.add_company(Company(id='synthetic-company',name='Synthetic Company',domain='example.com'))
        await state.add_prospect(Prospect(id='synthetic-person',company_id='synthetic-company',first_name='Synthetic',last_name='Person',email='person@example.com',email_status='verified',title='Researcher'))
    names={'franco.list_targets.v1','franco.account_context.v2','franco.get_reservation.v1','franco.list_events.v1'}
    grants=[Grant('grant-'+c,'synthetic-owner',c,names,{'gtm.warm_path'},{'read','local_write'},Scope(accounts={'synthetic-company'}),datetime(2099,1,1,tzinfo=timezone.utc),BUDGET,caller_classes={role}) for c,role in [('peer','peer'),('operator','owner')]]
    peer,operator=[Principal('synthetic-owner',g.caller_id,g.grant_id,1,next(iter(g.caller_classes)),'control' if g.caller_id=='operator' else 'worker') for g in grants]
    service=FrancoService(state,Policy(grants,clock),clock);await service.context.configure_fixture_coverage(operator,'synthetic-company')
    return service,service.application(TokenAuthenticator({TOKEN:peer})),peer,operator

def serve(args):
    import asyncio,uvicorn
    _,app,*_=asyncio.run(build(args.db))
    uvicorn.run(app,host='127.0.0.1',port=args.port,log_level='warning',access_log=False)
