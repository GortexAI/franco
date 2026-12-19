from datetime import datetime,timezone
from gortex_axi.auth import Policy,Grant,Principal,Scope
from gortex_axi.config import FrozenClock
from franco.state import StateManager
from franco.models.company import Company
from franco.models.prospect import Prospect
from franco.events import DomainEvents

BUDGET={'max_child_calls':10,'max_depth':3,'max_model_calls':0,'max_input_tokens':0,'max_output_tokens':0,'max_external_actions':10}
NAMES={'franco.'+name+'.'+version for name,version in [('list_targets','v1'),('account_context','v2'),('get_reservation','v1'),('list_events','v1'),('reserve_account','v1'),('renew_reservation','v1'),('release_reservation','v1')]}

async def setup(path):
    clock=FrozenClock(datetime(2026,10,18,tzinfo=timezone.utc));s=StateManager(str(path),owner_id='owner',clock=clock);await s.init_db()
    await s.add_company(Company(id='account-a',name='Synthetic A',domain='a.example.com'))
    await s.add_company(Company(id='account-b',name='Synthetic B',domain='b.example.com'))
    for key in ['a','b']:await s.add_prospect(Prospect(id='prospect-'+key,company_id='account-'+key,first_name='Synthetic',last_name=key.upper(),email='person@'+key+'.example.com',email_status='verified',title='Researcher'))
    grants=[Grant('g-'+name,'owner',name,NAMES,{'gtm.warm_path','research'},{'read','local_write','external_action'},Scope(accounts=accounts),datetime(2099,1,1,tzinfo=timezone.utc),BUDGET,caller_classes={role}) for name,accounts,role in [('peer-a',{'account-a'},'peer'),('peer-b',{'account-b'},'peer'),('operator',{'account-a','account-b'},'owner'),('executor',{'account-a','account-b'},'executor')]]
    principals=[Principal('owner',g.caller_id,g.grant_id,1,next(iter(g.caller_classes)),'control' if g.caller_id=='operator' else 'worker') for g in grants]
    policy=Policy(grants,clock);events=DomainEvents(s,policy,clock)
    return s,policy,clock,principals,events
