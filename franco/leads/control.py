"""Independent scoped owner review and server-generated research exports."""
import csv,io,json
from datetime import timedelta
from uuid import uuid4
from typing import Annotated,Literal
from pydantic import Field
from fastapi import Request
from fastapi.responses import HTMLResponse,Response
from gortex_axi.auth import Principal,Scope
from gortex_axi.http.app import application,principal as authenticate
from gortex_axi.tasks.runtime import TaskError,stamp,instant
from gortex_gateway.contracts import DTO,Digest,Id,digest
from franco.coordination.repository import CoordinationRepository,one,rows
from .gateway_client import COMMANDS,PROJECTIONS

class Decision(DTO):
    expected_digest: Digest
    decision: Literal['approve','reject']
class Export(DTO):
    format: Literal['csv','json']
    fields: Annotated[list[Literal['candidate_id','company_id','first_name','last_name','email','title','admission','verification']],Field(min_length=1,max_length=8)]

class Review:
    def __init__(self,service):self.service=service;self.repo=service.leads
    async def reader(self,operator,list_id,revision):
        self.repo.control(operator)
        self.service.policy.authorize(operator,'franco.get_lead_list.v1','research',scope=Scope(resources={list_id}),effect='read')
        async with self.service.state.read_snapshot() as db:
            row=await one(db,'SELECT document FROM research_plans WHERE list_id=? AND revision=?',(list_id,revision))
            if row is None:raise TaskError('inaccessible_object',status=404)
            plan=json.loads(row[0]);a=await one(db,'SELECT document FROM research_authorizations WHERE authorization_id=?',(plan['authorization_id'],))
            if a is None:raise PermissionError('Research authority unavailable')
            auth=json.loads(a[0]);grant=self.service.policy.grants.get(auth['grant_id'])
            if grant is None:raise PermissionError('Original caller authority unavailable')
            caller=Principal(plan['owner_id'],plan['caller_id'],auth['grant_id'],auth['grant_revision'],next(iter(grant.caller_classes)))
        return caller
    async def snapshot(self,operator,list_id,revision):
        caller=await self.reader(operator,list_id,revision)
        result=await self.repo.get(caller,{'list_id':list_id,'plan_revision':revision},'research')
        scope=Scope(resources={list_id},accounts={c['company_id'] for c in result['companies']+result['people']}|{c['account_id'] for c in result['plan']['connections']},sources={d['source_id'] for kind in ['evidence','news_document'] for d in result[kind]})
        self.service.policy.authorize(operator,'franco.get_lead_list.v1','research',scope=scope,effect='read')
        costs=result['gateway_cost_projections'];jobs=[]
        async with self.service.state.read_snapshot() as db:
            for row in await rows(db,'SELECT task_id,request,snapshot FROM axi_tasks'):
                req=json.loads(row['request'])
                if req['capability']=='franco.build_lead_list.v1' and req['input']=={'list_id':list_id,'plan_revision':revision}:jobs.append({'task_id':row['task_id'],'state':json.loads(row['snapshot'])['state'],'waiting_reason':json.loads(row['snapshot']).get('waiting_reason')})
            decision=await CoordinationRepository(db,self.service.state.owner_id).load('franco.research_owner_decisions',list_id+':'+str(revision))
        return {'research':result,'plan_digest':digest(result['plan']),'owner_decision':decision[1] if decision else {'branch':'bounded server-owned research policy'},'gateway_cost_projections':costs,'model_budget':{'status':'unavailable','amount':None,'reason':'Gateway model money execution disabled; data ceilings are separate'},'jobs':jobs,'adam_handoff':{'status':'configured' if self.service.warm_workflows else 'unavailable','requires':['selected enrolled account','current source and sender grants','exact owner action review'],'operation':'franco.start_warm_intro.v1' if self.service.warm_workflows else None},'full_operations_dashboard':{'status':'configured' if self.service.operations else 'unavailable','path_template':'/operations/accounts/{company_id}' if self.service.operations else None,'boundary':'separate exact-origin owner session'}}
    async def decide(self,operator,list_id,revision,value):
        value=Decision.model_validate(value);snapshot=await self.snapshot(operator,list_id,revision)
        if snapshot['plan_digest']!=value.expected_digest:raise TaskError('stale_plan',recovery='refresh_context')
        document={'plan_digest':value.expected_digest,'decision':value.decision,'operator_id':operator.caller_id,'grant_id':operator.grant_id,'grant_revision':operator.grant_revision}
        async with self.service.state.transaction() as db:
            store=CoordinationRepository(db,self.service.state.owner_id);key=list_id+':'+str(revision)
            old=await store.load('franco.research_owner_decisions',key)
            if old:
                if old[1]!=document:raise TaskError('decision_conflict')
            else:await store.put('franco.research_owner_decisions',key,document)
        return document
    async def export(self,operator,list_id,revision,value):
        value=Export.model_validate(value);snapshot=await self.snapshot(operator,list_id,revision)
        if len(set(value.fields))!=len(value.fields):raise ValueError('Unique export fields required')
        verified={v['candidate_id']:v['disposition'] for v in snapshot['research']['verification']}
        records=[{field:(verified.get(p['candidate_id'],'unknown') if field=='verification' else p[field]) for field in value.fields} for p in snapshot['research']['people']]
        ref='research_export_'+uuid4().hex
        stored={'operator':operator.caller_id,'grant_id':operator.grant_id,'grant_revision':operator.grant_revision,'list_id':list_id,'revision':revision,'plan_digest':snapshot['plan_digest'],'snapshot_digest':digest(snapshot['research']),'expires_at':stamp(self.service.clock.now()+timedelta(minutes=5)),'format':value.format,'fields':value.fields,'records':records}
        async with self.service.state.transaction() as db:await CoordinationRepository(db,self.service.state.owner_id).put('franco.research_exports',ref,stored)
        return {'resource_ref':ref,'format':value.format,'row_count':len(records)}
    async def resource(self,operator,ref):
        self.repo.control(operator)
        async with self.service.state.read_snapshot() as db:row=await CoordinationRepository(db,self.service.state.owner_id).load('franco.research_exports',ref)
        if row is None:raise TaskError('inaccessible_object',status=404)
        value=row[1]
        if (value['operator'],value['grant_id'],value['grant_revision'])!=(operator.caller_id,operator.grant_id,operator.grant_revision) or instant(value['expires_at'])<=self.service.clock.now():raise PermissionError('Export authority/retention expired')
        current=await self.snapshot(operator,value['list_id'],value['revision'])
        if current['plan_digest']!=value['plan_digest']:raise TaskError('stale_plan')
        if digest(current['research'])!=value['snapshot_digest']:raise TaskError('context_changed')
        if value['format']=='json':return json.dumps(value['records']), 'application/json'
        out=io.StringIO();writer=csv.DictWriter(out,fieldnames=value['fields']);writer.writeheader()
        def safe(text):
            text=str(text)
            return "'"+text if text.lstrip().startswith(('=','+','-','@')) else text
        writer.writerows({k:safe(v) for k,v in record.items()} for record in value['records'])
        return out.getvalue(),'text/csv'

def create_research_control_app(service,auth):
    app=application();review=Review(service)
    def owner(request):
        p=authenticate(request,auth);review.repo.control(p);return p
    @app.get('/control/research/v1/lists/{list_id}/{revision}')
    async def view(list_id:str,revision:int,request:Request):return await review.snapshot(owner(request),list_id,revision)
    @app.post('/control/research/v1/lists/{list_id}/{revision}/decision')
    async def decide(list_id:str,revision:int,request:Request):return await review.decide(owner(request),list_id,revision,Decision.model_validate_json(await request.body()))
    @app.post('/control/research/v1/lists/{list_id}/{revision}/exports')
    async def export(list_id:str,revision:int,request:Request):return await review.export(owner(request),list_id,revision,Export.model_validate_json(await request.body()))
    @app.get('/control/research/v1/resources/{resource_ref}')
    async def resource(resource_ref:str,request:Request,envelope:bool=False):
        content,kind=await review.resource(owner(request),resource_ref)
        if envelope:return {'media_type':kind,'content':content}
        return Response(content,media_type=kind,headers={'Cache-Control':'no-store'})
    @app.get('/research',response_class=HTMLResponse)
    def page():
        return '''<!doctype html><meta charset="utf-8"><title>Research review</title><h1>Lead research review</h1>
        <p>Promotion retains research-only admission. Enrollment and sending require separate authority.</p>
        <label>Operator token <input id="token" type="password" autocomplete="off"></label>
        <label>List <input id="list" value="list-a"></label><label>Revision <input id="revision" type="number" value="1"></label>
        <button id="load">Review</button><pre id="result"></pre><script>document.getElementById('load').onclick=async()=>{
        const r=await fetch('/control/research/v1/lists/'+encodeURIComponent(document.getElementById('list').value)+'/'+document.getElementById('revision').value,
        {headers:{Authorization:'Bearer '+document.getElementById('token').value}});
        document.getElementById('result').textContent=JSON.stringify(await r.json(),null,2);};</script>'''
    return app
