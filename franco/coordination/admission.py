"""Common local Writer boundary for model, templates, raad and Sender staging."""
from datetime import timedelta
import hashlib,json
from uuid import uuid4
from gortex_axi.auth import Policy
from gortex_axi.config import Clock
from gortex_axi.tasks.runtime import TaskError,stamp,instant
from franco.events import DomainEvents
from .context import STOP
from .repository import one,rows,CoordinationRepository


def digest(value):return 'sha256:'+hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),default=str).encode()).hexdigest()


def policy_fingerprint(config):
    def plain(value,depth=0):
        if depth>8:return type(value).__name__
        if value is None or type(value) in {str,int,float,bool}:return value
        if hasattr(value,'model_dump'):return value.model_dump(mode='json')
        if isinstance(value,dict):return {str(k):plain(v,depth+1) for k,v in value.items()}
        if isinstance(value,(list,tuple)):return [plain(v,depth+1) for v in value]
        fields={}
        for cls in reversed(type(value).__mro__):
            fields.update({k:v for k,v in vars(cls).items() if not k.startswith('_') and not callable(v) and not isinstance(v,property)})
        fields.update(getattr(value,'__dict__',{}))
        return {k:plain(v,depth+1) for k,v in fields.items() if not k.startswith('_') and not callable(v)}
    return digest(plain(config))


class WriterAdmission:
    def __init__(self,state):
        self.state=state;self.clock=state.clock or Clock();self.events=DomainEvents(state,Policy([],self.clock),self.clock)
    async def initialize(self):
        if self.state.owner_id is None:
            async with self.state._connect() as db:binding=await one(db,'SELECT owner_id FROM franco_instance WHERE singleton=1')
            await self.state.enable_coordination(binding[0] if binding else 'local-self-hosted')
    async def material(self,db,prospect_id):
        p=await one(db,'SELECT * FROM prospects WHERE id=?',(prospect_id,))
        if not p:raise TaskError('target_account_mismatch')
        if p['campaign_admission'] not in {'legacy_allowed','enrolled'}:raise TaskError('campaign_enrollment_required')
        company=await one(db,'SELECT * FROM companies WHERE id=?',(p['company_id'],)) if p['company_id'] else None
        # Unresolved legacy contacts share a conservative domain lock bucket.
        # This is NOT a company/relationship identity claim or warm eligibility.
        scope=company['id'] if company else 'unresolved:'+digest((p['email'] or p['company'] or p['id']).rsplit('@',1)[-1].lower())[7:]
        if company:
            await db.execute('INSERT OR IGNORE INTO account_controls(company_id) VALUES (?)',(scope,))
            control=await one(db,'SELECT * FROM account_controls WHERE company_id=?',(scope,))
            if control['reservation_id'] or control['stop_reason']:raise TaskError('account_blocked')
            epoch=control['epoch']
            if await one(db,"SELECT 1 FROM prospects WHERE company_id=? AND status IN ('replied','opted_out','lost','meeting','closed','paused','suppressed')",(scope,)):raise TaskError('account_blocked')
            evidence=[dict(x) for x in await rows(db,'SELECT * FROM observations WHERE company_id=? ORDER BY id',(scope,))]
        else:epoch=1;evidence=[]
        if p['status'] in STOP:raise TaskError('account_blocked')
        domain=(p['email'] or '').rsplit('@',1)[-1].lower()
        if await one(db,'SELECT 1 FROM suppressions WHERE value IN (?,?,?)',(p['email'],domain,company['domain'] if company else '')):raise TaskError('account_blocked')
        if company and await one(db,"SELECT 1 FROM prospects WHERE company_id=? AND id<>? AND status IN ('queued','contacted')",(scope,prospect_id)):raise TaskError('account_active')
        paused=await one(db,"SELECT value FROM settings WHERE key='sending_paused'")
        if paused and paused[0]:raise TaskError('account_blocked')
        # Include content, policy, identity and evidence. A direct legacy update
        # cannot evade validation merely by forgetting to bump a new revision.
        own_queue=[dict(x) for x in await rows(db,'SELECT * FROM outbox WHERE prospect_id=? ORDER BY id',(prospect_id,))]
        relevant={k:p[k] for k in ['id','company_id','first_name','last_name','email','email_status','title','status','campaign_admission','research_origin']}
        return p,scope,epoch,digest({'prospect':relevant,'company':dict(company) if company else None,'evidence':evidence,'queue':own_queue,'epoch':epoch})
    async def claim(self,prospect_id,*,policy_digest='legacy',campaign_id=None):
        await self.initialize()
        async with self.state.transaction() as db:
            p,scope,epoch,material=await self.material(db,prospect_id)
            await db.execute("UPDATE account_admissions SET state='expired' WHERE company_id=? AND kind='draft' AND state='claimed' AND expires_at<=?",(scope,stamp(self.clock.now())))
            if await one(db,"SELECT 1 FROM account_admissions WHERE company_id=? AND state='claimed'",(scope,)):raise TaskError('account_active')
            if await one(db,"SELECT 1 FROM account_admissions WHERE company_id=? AND prospect_id<>? AND state='staged'",(scope,prospect_id)):raise TaskError('account_active')
            if p['status'] not in ({'new','queued'} if campaign_id else {'new'}):raise TaskError('account_active')
            if not campaign_id and await one(db,"SELECT 1 FROM outbox WHERE prospect_id=? AND kind='sequence' AND status IN ('pending_review','approved','dispatching','delivery_unknown')",(prospect_id,)):raise TaskError('account_active')
            if campaign_id:
                campaign=await one(db,'SELECT prospect_ids_json FROM campaigns WHERE id=?',(campaign_id,))
                if not campaign or prospect_id not in json.loads(campaign[0]):raise TaskError('target_account_mismatch')
            admission={'admission_id':'admission_'+uuid4().hex,'company_id':scope,'prospect_id':prospect_id,'epoch':epoch,'material':material,'policy_digest':policy_digest,'campaign_id':campaign_id}
            await db.execute('INSERT INTO account_admissions VALUES (?,?,?,?,?,?,?,?)',(admission['admission_id'],scope,prospect_id,epoch,'draft','claimed',stamp(self.clock.now()+timedelta(seconds=120)),json.dumps(admission,sort_keys=True)))
            await self.events.append(db,scope,'admission.claimed',{'admission_id':admission['admission_id'],'prospect_id':prospect_id,'state':'claimed'})
            return admission
    async def cancel(self,admission):
        async with self.state.transaction() as db:await db.execute("UPDATE account_admissions SET state='abandoned' WHERE admission_id=? AND state='claimed'",(admission['admission_id'],))
    async def validate(self,db,a,policy_digest):
        row=await one(db,"SELECT * FROM account_admissions WHERE admission_id=? AND state='claimed'",(a['admission_id'],))
        if not row or row['document']!=json.dumps(a,sort_keys=True) or instant(row['expires_at'])<=self.clock.now():raise TaskError('admission_fenced')
        p,scope,epoch,material=await self.material(db,a['prospect_id'])
        if scope!=a['company_id'] or epoch!=a['epoch'] or material!=a['material'] or policy_digest!=a['policy_digest']:raise TaskError('context_changed')
        return p
    async def commit(self,admission,campaign,drafts,*,policy_digest='legacy',campaign_id=None,provider='',status='pending_review',company_campaign_key=None):
        """Campaign + all sequence rows + prospect + event, one owner commit."""
        async with self.state.transaction() as db:
            p=await self.validate(db,admission,policy_digest)
            if not drafts:raise TaskError('invalid_request','A staged sequence must contain at least one draft')
            cid=campaign_id or campaign.id or uuid4().hex[:12]
            exists=await one(db,'SELECT id FROM campaigns WHERE id=?',(cid,))
            if not exists:
                await db.execute('INSERT INTO campaigns(id,name,channel,instantly_campaign_id,sequence_json,prospect_ids_json,status,created_at,campaign_key) VALUES (?,?,?,?,?,?,?,?,?)',(cid,campaign.name,campaign.channel,campaign.instantly_campaign_id,campaign.sequence_json(),json.dumps([p['id']]),campaign.status,campaign.created_at.isoformat(),campaign.campaign_key))
            else:
                old=await one(db,'SELECT prospect_ids_json FROM campaigns WHERE id=?',(cid,));ids=json.loads(old[0])
                if p['id'] not in ids:ids.append(p['id']);await db.execute('UPDATE campaigns SET prospect_ids_json=? WHERE id=?',(json.dumps(ids),cid))
            count=0
            for d in drafts:
                item_id=uuid4().hex[:12]
                cursor=await db.execute('INSERT OR IGNORE INTO outbox(id,campaign_id,prospect_id,step,kind,to_email,subject,body,status,send_at,provider,seq_day,operation_ref,provenance) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(item_id,cid,p['id'],d['step'],'sequence',p['email'],d['subject'],d['body'],status,d['send_at'],provider,d.get('seq_day',0),admission['admission_id'],'account_admitted'))
                count+=cursor.rowcount
            if drafts and count==0:
                if not exists:await db.execute('DELETE FROM campaigns WHERE id=?',(cid,))
                await db.execute("UPDATE account_admissions SET state='duplicate' WHERE admission_id=?",(admission['admission_id'],));return cid,0
            await db.execute("UPDATE prospects SET status='queued',updated_at=? WHERE id=?",(stamp(self.clock.now()),p['id']))
            if company_campaign_key and p['company_id']:await db.execute('UPDATE companies SET campaign_key=? WHERE id=?',(company_campaign_key,p['company_id']))
            await db.execute("UPDATE account_admissions SET state='staged' WHERE admission_id=?",(admission['admission_id'],))
            await self.events.append(db,admission['company_id'],'sequence.staged',{'admission_id':admission['admission_id'],'prospect_id':p['id'],'state':'staged'})
            return cid,count


async def enroll(state,policy,principal,prospect_id,*,expected_origin,purpose='campaign.enrollment'):
    """Separate owner-controlled enrollment; research grants cannot invoke it."""
    from gortex_axi.auth import Scope
    policy.authorize_control(principal)
    if principal.owner_id!=state.owner_id:raise PermissionError('Owner mismatch')
    async with state.transaction() as db:
        p=await one(db,'SELECT * FROM prospects WHERE id=?',(prospect_id,))
        if not p or p['research_origin']!=expected_origin:raise TaskError('context_changed')
        policy.authorize(principal,'franco.enroll_campaign.v1',purpose,scope=Scope(accounts={p['company_id']}),effect='local_write')
        if p['campaign_admission']!='research_only':raise TaskError('invalid_transition')
        control=await one(db,'SELECT * FROM account_controls WHERE company_id=?',(p['company_id'],))
        if control and (control['reservation_id'] or control['stop_reason']):raise TaskError('account_blocked')
        await db.execute("UPDATE prospects SET campaign_admission='enrolled' WHERE id=? AND campaign_admission='research_only'",(prospect_id,))
        await DomainEvents(state,policy,state.clock or Clock()).append(db,p['company_id'],'campaign.enrolled',{'prospect_id':prospect_id,'state':'enrolled'})
