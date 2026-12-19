"""Public synthetic contract examples, never actual business or provider data."""
from .models import ResearchAuthorization,LeadPlan
from .contracts import CONTRACTS
from gortex_gateway.contracts import digest

BUDGET={'max_child_calls':10,'max_depth':3,'max_model_calls':0,'max_input_tokens':0,'max_output_tokens':0,'max_external_actions':0}
TIME='2026-10-18T00:00:00Z';EXPIRY='2099-01-01T00:00:00Z'
def icp():return {'icp_id':'synthetic-icp','revision':1,'criteria':[{'field':'industry','required':True,'operator':'one_of','values':['software'],'minimum':None,'maximum':None},{'field':'employee_count','required':True,'operator':'range','values':[],'minimum':10,'maximum':200}]}
def authorization():return {'authorization_id':'research-auth','revision':1,'owner_id':'owner','tenant_id':'synthetic-tenant','caller_id':'peer-a','grant_id':'g-peer-a','grant_revision':1,'purpose':'research','list_ids':['list-a'],'allowed_input_fields':['query'],'disclosure_fields':['query','identity','company'],'operations':['fixture.company_search'],'connections':[{'connection_id':'connection','account_id':'account-a','provider':'fixture','revision':1}],'max_calls':3,'gateway_budget_plan_ref':'gateway-budget-plan','gateway_authorization_ref':'gateway-auth','expires_at':EXPIRY,'revoked':False}
def plan_input():
    a=authorization();return {'list_id':'list-a','expected_revision':0,'authorization_id':a['authorization_id'],'icp':icp(),'inputs':{'query':'synthetic'},'disclosure_fields':a['disclosure_fields'],'operations':a['operations'],'connections':a['connections'],'max_calls':2}
def examples():
    a=ResearchAuthorization.model_validate(authorization());i=plan_input()
    from gortex_gateway.contracts.fixtures import descriptor
    p=LeadPlan(list_id=i['list_id'],revision=1,owner_id=a.owner_id,tenant_id=a.tenant_id,caller_id=a.caller_id,purpose=a.purpose,authorization_id=a.authorization_id,authorization_revision=1,authorization_digest=digest(a.wire()),icp=i['icp'],inputs=i['inputs'],disclosure_fields=i['disclosure_fields'],operations=i['operations'],connections=i['connections'],max_calls=i['max_calls'],gateway_budget_plan_ref=a.gateway_budget_plan_ref,gateway_authorization_ref=a.gateway_authorization_ref,expires_at=a.expires_at,operation_digests={'fixture.company_search':digest(descriptor().wire())}).wire()
    return {
     'franco.plan_lead_list.v1':(i,{'status':'planned','plan':p,'execution_available':False}),
     'franco.build_lead_list.v1':({'list_id':'list-a','plan_revision':1},{'status':'needs_review','list_id':'list-a','plan_revision':1,'stages':[],'admission':'research_only'}),
     'franco.get_lead_list.v1':({'list_id':'list-a','plan_revision':1},{'status':'retrieved','plan':p,'companies':[],'people':[],'stages':[],'promotions':[],'coverage':'unknown'}),
     'franco.promote_leads.v1':({'list_id':'list-a','plan_revision':1,'selected':[{'candidate_id':'person-candidate','revision':1}]},{'status':'promoted','list_id':'list-a','plan_revision':1,'promotions':[{'candidate_id':'person-candidate','candidate_revision':1,'prospect_id':'prospect-synthetic','admission':'research_only'}],'campaign_enrolled':False})}
def request(name,value):return {'version':'axi.task.v1','capability':name,'request_id':'synthetic-'+name,'idempotency_key':'synthetic-'+name,'input':value,'purpose':'research','deadline_at':EXPIRY,'budget':BUDGET}
