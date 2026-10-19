"""Trusted local owner/policy decisions, never a caller-uploaded approval."""
import json
from uuid import uuid4
from gortex_axi.contracts import Approval
from gortex_axi.tasks import TaskError
from gortex_axi.tasks.runtime import stamp,instant
from franco.coordination.repository import one,CoordinationRepository
from franco.coordination.admission import policy_fingerprint

async def policy_state(dispatch,db):
 row=await one(db,"SELECT value FROM settings WHERE key='autopilot'");override=row[0] if row else ''
 enabled=override=='on' or override!='off' and not dispatch.config.channels.email.require_approval
 revision=await one(db,"SELECT value FROM settings WHERE key='campaign_policy_revision'")
 return enabled,int(revision[0]) if revision else 1

async def evaluate(dispatch,db,item,doc,payload):
 enabled,revision=await policy_state(dispatch,db)
 if not enabled or item['kind'] not in {'sequence','reply'} or doc['domain']!='cold_outreach':raise TaskError('approval_required')
 repo=CoordinationRepository(db,dispatch.state.owner_id);evidence='policy_decision_'+doc['action_id']
 rules=policy_fingerprint(dispatch.config)
 value={'approval_id':'approval_'+uuid4().hex,'proposal_id':doc['proposal_id'],'proposal_revision':doc['revision'],'action_id':doc['action_id'],'action_digest':doc['action_digest'],'decision':'approve','approver_id':'local-owner','authority_class':'campaign_policy','created_at':stamp(dispatch.clock.now()),'expires_at':doc['expires_at'],'revoked_at':None,'decision_evidence_ref':evidence,'reservation_id':None,'policy_evidence':{'policy_id':'local-ordinary-campaign','policy_revision':revision,'action_class':'franco_campaign','rules_digest':rules,'limits_ref':evidence,'dependency_refs':[payload['outbox_id'],dispatch.account]}}
 Approval.model_validate(value)
 await repo.put('control.decisions',evidence,{'enabling_owner':dispatch.state.owner_id,'approver':'local-owner','policy_id':'local-ordinary-campaign','policy_revision':revision,'rules_digest':rules,'matched_rules':['ordinary sequence/reply only','no introductions/orders','exact mailbox/recipient/content/revision','final account/coverage/quota/gates required'],'max_daily_sends':dispatch.config.channels.email.max_daily_sends,'outbox_revision':item['revision'],'action_digest':doc['action_digest'],'expires_at':doc['expires_at']})
 await db.execute('INSERT INTO axi_approvals VALUES (?,?,?,?)',(value['approval_id'],doc['proposal_id'],doc['revision'],json.dumps(value)))
 doc=dict(doc,state='approved');await db.execute('UPDATE axi_proposals SET document=? WHERE proposal_id=? AND revision=?',(json.dumps(doc),doc['proposal_id'],doc['revision']))
 await db.execute("UPDATE outbox SET status='approved' WHERE id=? AND status='pending_review'",(item['id'],));return value

async def current(dispatch,db,a):
 if a['authority_class']=='operator':return
 enabled,revision=await policy_state(dispatch,db)
 p=a['policy_evidence']
 if not enabled or revision!=p['policy_revision'] or p['rules_digest']!=policy_fingerprint(dispatch.config):raise TaskError('campaign_policy_changed')

class ReviewProvider:
 def __init__(self,name):self.name=name
 def is_configured(self):return False

async def approve(state,item_id=None,*,config=None,expected_revision=None,expected_digest=None,campaign_policy=False):
 from franco.dispatch import Dispatch
 config=config or getattr(state,'_dispatch_config',None)
 if config is None:
  # Explicit local CLI/dashboard owner operation; never read provider credentials.
  from franco.config import load_config
  config=load_config()
 provider=getattr(state,'_dispatch_provider_name',None) or config.channels.email.provider
 d=Dispatch(state,config,ReviewProvider(provider));await d.initialize()
 items=[await state.get_outbox_item(item_id)] if item_id else await state.get_outbox(status='pending_review')
 count=0
 for row in items:
  if expected_revision is not None and (not row or row['revision']!=expected_revision):raise TaskError('revision_conflict')
  if not row or row['kind'] not in {'sequence','reply'} or row['status']!='pending_review':continue
  if campaign_policy:
   async with state.transaction() as db:
    fresh=await one(db,'SELECT * FROM outbox WHERE id=?',(row['id'],))
    if fresh['revision']!=row['revision'] or fresh['status']!='pending_review':raise TaskError('revision_conflict')
    doc=await d._prepare(db,fresh)
    if expected_digest and expected_digest!=doc['action_digest']:raise TaskError('revision_conflict')
    await evaluate(d,db,fresh,doc,await d.payload(db,fresh))
  else:await d.approve(row['id'],row['revision'],expected_digest=expected_digest)
  count+=1
 return count
