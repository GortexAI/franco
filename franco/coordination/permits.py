"""Exact own-reservation permits, over the shared owner repository."""
from uuid import uuid4
from gortex_axi.auth import Scope
from gortex_axi.contracts import input_model, result_model
from gortex_axi.tasks.runtime import TaskError, stamp, instant
from gortex_axi.contracts.canonical import action_digest
from .repository import CoordinationRepository, one

AUTHORIZE = 'franco.authorize_action.v1'
RECEIPT = 'franco.record_action_receipt.v1'


class Permits:
    def __init__(self, control, source):
        self.control, self.source = control, source
        self.state, self.policy, self.clock = control.state, control.policy, control.clock

    def auth(self, principal, capability, purpose, company, account):
        if principal.owner_id != self.state.owner_id or principal.caller_id != self.source.executor.caller_id:
            raise PermissionError('Registered executor required')
        return self.policy.authorize(principal, capability, purpose,
            scope=Scope(accounts={company, account}), effect='local_write', allowed_caller_classes={'executor'})

    async def authorize(self, principal, value, purpose):
        v = input_model(AUTHORIZE).model_validate(value).wire()
        self.auth(principal, AUTHORIZE, purpose, v['company_id'], v['connector_account_id'])
        if principal.caller_id != v['executor_id']:
            raise PermissionError('Executor substitution')
        proof = self.source.authorize(v, purpose)
        p = proof['payload']
        rb = p.get('reservation')
        if (not rb or p['company_id'] != v['company_id'] or p['prospect_id'] != v.get('prospect_id')
            or rb['reservation_id'] != v['reservation_id'] or p['sender']['account_id'] != v['connector_account_id']):
            raise TaskError('target_account_mismatch')
        async with self.state.transaction() as db:
            row, doc = await self.control._reservation(db, v['reservation_id'])
            repo = CoordinationRepository(db, self.state.owner_id)
            prior = await repo.load('franco.account_permits', v['action_id'])
            if (row['holder'] != proof['holder'] or row['mission_id'] != rb['mission_id']
                or row['purpose'] != purpose or row['company_id'] != v['company_id']
                or doc['prospect_id'] != v.get('prospect_id') or rb['epoch'] != row['epoch']):
                raise TaskError('reservation_fenced')
            snapshot = await self.control.context.snapshot(db, v['company_id'], v.get('prospect_id'))
            selected=await one(db,'SELECT campaign_admission FROM prospects WHERE id=? AND company_id=?',(v.get('prospect_id'),v['company_id']))
            if not selected or selected[0] not in {'legacy_allowed','enrolled'}:raise TaskError('campaign_enrollment_required')
            recipient=p['recipient']['email'].casefold()
            if await one(db,'SELECT 1 FROM suppressions WHERE value IN (?,?)',(recipient,recipient.rsplit('@',1)[-1])):
                raise TaskError('account_blocked')
            if snapshot['context_status'] in {'blocked', 'unknown'} or snapshot['coverage']['completeness'] != 'complete':
                raise TaskError('account_blocked')
            if not snapshot['selected_targets'] or action_digest(snapshot['selected_targets'][0]) != p['target_digest']:
                raise TaskError('identity_stale')
            if snapshot['context_version'] != p['account_context_version']:
                raise TaskError('context_changed')
            # Own active reservation is permitted, independent queue/admissions are not.
            if await one(db, "SELECT 1 FROM outbox o JOIN prospects p ON p.id=o.prospect_id WHERE p.company_id=? AND o.status IN ('pending_review','approved','dispatching','delivery_unknown')", (v['company_id'],)):
                raise TaskError('account_active')
            if await one(db, "SELECT 1 FROM outbox o JOIN prospects p ON p.id=o.prospect_id WHERE p.company_id=? AND o.status='paused' AND NOT EXISTS (SELECT 1 FROM account_paused_cold c WHERE c.reservation_id=? AND c.outbox_id=o.id AND c.revision=o.revision)", (v['company_id'],v['reservation_id'])):
                raise TaskError('account_active')
            if await one(db, "SELECT 1 FROM account_admissions WHERE company_id=? AND kind='dispatch' AND state='claimed'", (v['company_id'],)):
                raise TaskError('dispatch_in_progress')
            binding = {key: v[key] for key in ['action_id', 'proposal_id', 'proposal_revision', 'action_digest', 'approval_ref', 'connector_account_id', 'executor_id', 'reservation_id', 'company_id']}
            binding.update(prospect_id=v.get('prospect_id'), purpose=purpose, attempt_id=proof['attempt_id'])
            if prior:
                if prior[1]['binding'] != binding or doc['state'] not in {'pinned', 'recovery_required'}:
                    raise TaskError('action_binding_conflict')
                return self.result(prior[1]['permit'], doc)
            if proof['attempt_state']!='prepared':raise TaskError('invalid_attempt_transition')
            if (doc['state'] != 'held' or doc['epoch'] != v['expected_epoch']
                or snapshot['context_version'] != v['expected_context_version']
                or not doc['expires_at'] or instant(doc['expires_at']) <= self.clock.now()):
                raise TaskError('context_changed')
            permit = dict(permit_id='permit_'+uuid4().hex, **{key: v[key] for key in ['action_id', 'reservation_id', 'proposal_id', 'proposal_revision', 'action_digest', 'approval_ref', 'company_id', 'connector_account_id', 'executor_id']},
                          reservation_epoch=doc['epoch'], prospect_id=v.get('prospect_id'), issued_at=stamp(self.clock.now()))
            doc.update(state='pinned', blocking_action_ids=[v['action_id']], expires_at=None)
            # Pinning changes operational reservation state, not effect/identity terms.
            await self.control._save(db, row, doc, possible_effect=1, settled=0)
            await repo.put('franco.account_permits', v['action_id'], dict(permit=permit, binding=binding))
            await self.control.events.append(db, row['company_id'], 'reservation.pinned',
                {'reservation_id':row['reservation_id'], 'action_id':v['action_id'], 'state':'pinned'}, event_id='permit_'+v['action_id'])
            return self.result(permit, doc)

    def result(self, permit, doc):
        return result_model(AUTHORIZE).model_validate(dict(status='authorized', observed_at=stamp(self.clock.now()), permit=permit, reservation=doc, reasons=[])).wire()
