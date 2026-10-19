"""Monotonic executor observations; never a second attempt ledger."""
from gortex_axi.contracts import input_model, result_model
from gortex_axi.tasks.runtime import TaskError, stamp
from .permits import RECEIPT
from .repository import CoordinationRepository


async def record(permits, principal, value, purpose):
    v = input_model(RECEIPT).model_validate(value).wire()
    async with permits.state.transaction() as db:
        repo = CoordinationRepository(db, permits.state.owner_id)
        saved = await repo.load('franco.account_permits', v['action_id'])
        if not saved:
            raise TaskError('inaccessible_object', status=404)
        permit, binding = saved[1]['permit'], saved[1]['binding']
        permits.auth(principal, RECEIPT, purpose, permit['company_id'], permit['connector_account_id'])
        if (v['permit_id'] != permit['permit_id'] or v['attempt_id'] != binding['attempt_id']
            or purpose != binding['purpose']):
            raise TaskError('action_binding_conflict')
    # Trusted authoritative executor evidence; no network/foreign writer under lock.
    permits.source.receipt(v)
    async with permits.state.transaction() as db:
        repo = CoordinationRepository(db, permits.state.owner_id)
        permits.auth(principal, RECEIPT, purpose, permit['company_id'], permit['connector_account_id'])
        prior = await repo.load('franco.action_observations', v['action_id'])
        replay = prior and prior[1] == v
        if prior and not replay and (v['receipt_revision'] <= prior[1]['receipt_revision']
            or prior[1]['state'] in {'accepted','failed','cancelled'}):
            raise TaskError('receipt_conflict')
        row, doc = await permits.control._reservation(db, permit['reservation_id'])
        if not replay:
            await repo.put('franco.action_observations', v['action_id'], v, expected_revision=prior[0] if prior else 0)
            settled = v['state'] in {'accepted','failed','cancelled'}
            doc['state'] = 'recovery_required' if v['state'] == 'delivery_unknown' else 'pinned'
            await permits.control._save(db, row, doc, settled=int(settled), possible_effect=int(v['state'] not in {'failed','cancelled'}))
            await permits.control.events.append(db, row['company_id'], 'execution.observed',
                {'reservation_id':row['reservation_id'],'action_id':v['action_id'],'state':v['state']},
                event_id='receipt_'+v['attempt_id']+'_'+str(v['receipt_revision']))
        return result_model(RECEIPT).model_validate(dict(status='replayed' if replay else 'recorded',
            observed_at=stamp(permits.clock.now()), **{k:v[k] for k in ['action_id','attempt_id','receipt_revision']},reservation=doc)).wire()
