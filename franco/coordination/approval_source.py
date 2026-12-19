"""Configured same-host shared approval/attempt authority; never request evidence.

Reads a separate owner's executor database. The caller must not hold that DB's
write transaction while invoking Franco. This is a rechecked handoff, not an
atomic transaction across the two databases.
"""
import json
from gortex_axi.auth import Scope
from gortex_axi.contracts.canonical import action_digest
from gortex_axi.tasks.runtime import TaskError, instant


class SharedActionSource:
    def __init__(self, runtime, proposals, executor, *, holder):
        if executor.caller_class != 'executor' or not holder:
            raise ValueError('Configured executor and reservation holder required')
        self.runtime, self.proposals, self.executor, self.holder = runtime, proposals, executor, holder

    def authorize(self, value, purpose):
        r = self.runtime
        with r.transaction() as con:
            row = self.proposals._current(con, value['proposal_id'])
            doc, payload = json.loads(row['document']), json.loads(row['payload'])
            r._original(r._row(con, row['task_id']), con)
            if (doc['state'] != 'approved' or doc['revision'] != value['proposal_revision']
                or doc['action_id'] != value['action_id'] or doc['action_digest'] != value['action_digest']
                or action_digest(payload) != doc['action_digest'] or instant(doc['expires_at']) <= r.clock.now()
                or not self.proposals.dependencies_current(payload)):
                raise TaskError('approval_invalidated')
            r.policy.authorize(self.executor, row['action_capability'], purpose,
                scope=Scope.from_wire(json.loads(row['scope'])), effect='external_action',
                operation='dispatch', allowed_caller_classes={'executor'})
            approval = con.execute('SELECT document FROM axi_approvals WHERE approval_id=? AND proposal_id=? AND proposal_revision=?',
                (value['approval_ref'], doc['proposal_id'], doc['revision'])).fetchone()
            if not approval:
                raise TaskError('approval_required')
            approval = json.loads(approval[0])
            if (approval['authority_class'] != 'operator' or approval['decision'] != 'approve'
                or approval['action_digest'] != doc['action_digest'] or instant(approval['expires_at']) <= r.clock.now()
                or con.execute('SELECT 1 FROM axi_approval_revocations WHERE approval_id=?', (approval['approval_id'],)).fetchone()):
                raise TaskError('approval_invalidated')
            operation = con.execute('SELECT * FROM axi_actions WHERE action_id=?', (doc['action_id'],)).fetchone()
            attempt = con.execute('SELECT * FROM axi_attempts WHERE action_id=? ORDER BY rowid DESC LIMIT 1', (doc['action_id'],)).fetchone()
            if (not operation or not attempt or operation['executor_id'] != self.executor.caller_id
                or operation['proposal_id'] != doc['proposal_id'] or operation['proposal_revision'] != doc['revision']
                or json.loads(operation['connection'])['account_id'] != value['connector_account_id']):
                raise TaskError('action_binding_conflict')
            if payload['purpose'] != purpose or value['executor_id'] != self.executor.caller_id:
                raise PermissionError('Configured executor/purpose mismatch')
            return dict(payload=payload, proposal=doc, approval=approval,
                        attempt_id=attempt['attempt_id'], attempt_state=attempt['state'], holder=self.holder)

    def receipt(self, value):
        with self.runtime.transaction() as con:
            self.runtime.policy.active_grant(self.executor)
            row = con.execute('SELECT a.executor_id,t.* FROM axi_attempts t JOIN axi_actions a USING(action_id) WHERE t.attempt_id=? AND t.action_id=?',
                              (value['attempt_id'], value['action_id'])).fetchone()
            if not row or row['executor_id'] != self.executor.caller_id or not row['receipt']:
                raise TaskError('receipt_unverified')
            receipt = json.loads(row['receipt'])
            if (row['state'] != value['state'] or receipt['receipt_revision'] != value['receipt_revision']
                or receipt['state'] != value['state'] or receipt['provider_evidence_ref'] != value['provider_evidence_ref']
                or receipt['observed_at'] != value['observed_at']):
                raise TaskError('receipt_conflict')
            if value['state'] in {'accepted', 'failed', 'cancelled'} and not value['provider_evidence_ref']:
                raise TaskError('receipt_unverified')
            return receipt

    def correlate_reply(self, message):
        """Retained accepted-message identity, not a relationship/meeting claim."""
        from franco.integrations.mail_provider import referenced_ids
        refs=set(referenced_ids(message))
        if not refs:return None
        with self.runtime.transaction() as con:
            self.runtime.policy.active_grant(self.executor)
            for action in con.execute("SELECT a.* FROM axi_actions a WHERE EXISTS (SELECT 1 FROM axi_attempts t WHERE t.action_id=a.action_id AND t.state='accepted')"):
                if action['executor_id']!=self.executor.caller_id:continue
                identity=con.execute("SELECT payload FROM axi_records WHERE namespace='adam.email_identity' AND record_id=?",(action['action_id'],)).fetchone()
                if not identity or json.loads(identity[0])['rfc_message_id'] not in refs:continue
                row=con.execute('SELECT payload,scope FROM axi_proposals WHERE proposal_id=? AND revision=?',(action['proposal_id'],action['proposal_revision'])).fetchone()
                payload=json.loads(row['payload'])
                self.runtime.policy.authorize(self.executor,'adam.execute_intro.v1',payload['purpose'],scope=Scope.from_wire(json.loads(row['scope'])),effect='read')
                if payload['recipient']['email'].casefold()!=message.from_email.casefold():continue
                return dict(action_id=action['action_id'],reservation_id=action['reservation_id'],company_id=payload['company_id'],prospect_id=payload['prospect_id'])
        return None
