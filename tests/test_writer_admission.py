import asyncio
from dataclasses import replace
import pytest
from gortex_axi.tasks import TaskError
from franco.agents.writer import Writer
from franco.config import FrancoConfig
from franco.coordination.admission import WriterAdmission,enroll
from franco.models.campaign import Campaign,EmailStep
from tests.test_account_reservations import configured,reserve_value
from tests.phase1_helpers import make_config as template_config,make_writer,RecordingProvider,make_sender
from tests.test_raad import make_config as raad_config

class PausedBrain:
    def __init__(self):self.started=asyncio.Event();self.resume=asyncio.Event();self.calls=0
    def load_skills_for_agent(self,*args):return ''
    def load_prompt(self,*args,**kwargs):return ''
    async def think_json(self,*args,**kwargs):
        self.calls+=1;self.started.set();await self.resume.wait()
        return [{'step':1,'subject':'synthetic subject','body':'Synthetic body','delay_days':0}]

@pytest.mark.asyncio
async def test_warm_reservation_fences_actual_writer_awaiting_fake_model(tmp_path):
    s,policy,clock,(a,b,op,ex),events,c=await configured(tmp_path/'owner.db')
    await s.update_prospect_status('prospect-b','ignored')
    config=template_config();config.outreach.mode='generated'
    brain=PausedBrain();writer=Writer(brain,s,config)
    task=asyncio.create_task(writer.run());await asyncio.wait_for(brain.started.wait(),2)
    result=await c.reserve(a,await reserve_value(c,a),'warm');assert result['disposition']=='reserved'
    brain.resume.set();await task
    assert await s.get_outbox()==[]
    assert await s.get_campaigns_by_status('draft')==[]
    assert (await s.get_prospect('prospect-a')).status=='new'

@pytest.mark.asyncio
async def test_two_claims_same_account_atomic_staging_and_event_failure(tmp_path):
    s,policy,clock,(a,b,op,ex),events,c=await configured(tmp_path/'owner.db');admission=WriterAdmission(s)
    claim=await admission.claim('prospect-a')
    with pytest.raises(TaskError):await admission.claim('prospect-a')
    async def crash(*args,**kwargs):raise RuntimeError('synthetic event insert failure')
    admission.events.append=crash
    with pytest.raises(RuntimeError):await admission.commit(claim,Campaign(id='',name='fixture'),[{'step':1,'subject':'synthetic','body':'synthetic','send_at':'2026-01-01'}])
    assert await s.get_outbox()==[] and await s.get_campaigns_by_status('draft')==[]
    assert (await s.get_prospect('prospect-a')).status=='new'

@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['generated','templates','raad'])
async def test_research_marker_excludes_all_writer_modes_and_sender(tmp_path,mode):
    s,policy,clock,(a,b,op,ex),events,c=await configured(tmp_path/'owner.db')
    async with s.transaction() as db:await db.execute("UPDATE prospects SET campaign_admission='research_only',research_origin='candidate',status='new',score=999")
    config=template_config() if mode in {'generated','templates'} else raad_config()
    if mode=='generated':config.outreach.mode='generated'
    brain=PausedBrain();writer=Writer(brain,s,config);await writer.run();assert brain.calls==0
    assert await s.get_prospects_by_status('new')==[] and await s.get_outbox()==[]
    provider=RecordingProvider();sender=make_sender(s,config,provider)
    campaign=Campaign(id='campaign',name='fixture',prospect_ids=['prospect-a'],sequence=[EmailStep(step=1,subject='synthetic',body='synthetic')]);await s.add_campaign(campaign)
    await sender._stage_campaign_native(campaign);assert await s.get_outbox()==[]
    with pytest.raises(PermissionError):await enroll(s,policy,a,'prospect-a',expected_origin='candidate')

@pytest.mark.asyncio
async def test_separate_enrollment_requires_its_own_control_grant(tmp_path):
    s,policy,clock,(a,b,op,ex),events,c=await configured(tmp_path/'owner.db')
    async with s.transaction() as db:await db.execute("UPDATE prospects SET campaign_admission='research_only',research_origin='candidate' WHERE id='prospect-a'")
    with pytest.raises(PermissionError):await enroll(s,policy,op,'prospect-a',expected_origin='candidate')
    g=policy.grants[op.grant_id];policy.grants[op.grant_id]=replace(g,capabilities=g.capabilities|{'franco.enroll_campaign.v1'},purposes=g.purposes|{'campaign.enrollment'})
    await enroll(s,policy,op,'prospect-a',expected_origin='candidate')
    assert (await s.get_prospect('prospect-a')).campaign_admission=='enrolled' and await s.get_outbox()==[]
