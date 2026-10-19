"""Offline checkpoint10: independent drainers, lost acknowledgment and reply retry.

The separate SQLite file is a fake mail server's acceptance journal, not a
provider-money ledger. This module never constructs a network mail provider.
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from franco.config import FrancoConfig
from franco.state import StateManager
from franco.dispatch import Dispatch
from franco.inbox import Inbox
from franco.integrations.mail_provider import InboundBatch, InboundMessage, SendResult
from franco.models.company import Company
from franco.models.prospect import Prospect
from franco.outreach import build_footer, with_footer
from franco.coordination.repository import one


def configuration():
    config = FrancoConfig(
        persona=dict(name='Synthetic Owner', company='Synthetic', role='Research',
                     email='owner@example.com', linkedin='', tone='direct'),
        product=dict(name='Synthetic', description='Research', pricing='',
                     key_benefits=[], objection_responses={}),
        icp=dict(industries=[], company_size='', titles=[], geography=[]))
    config.channels.email.provider = 'smtp'
    config.compliance.postal_address = '1 Synthetic Way'
    config.outreach.preview_accounts = 0
    return config


class FakeMail:
    name = 'fake'

    def __init__(self, path):
        self.path = path

    def is_configured(self):
        return True

    async def send_email(self, to_email, subject, body, thread_ref='', in_reply_to='', headers=None):
        with sqlite3.connect(self.path) as con:
            # No uniqueness constraint masks a second invocation in this demo.
            con.execute('INSERT INTO submissions(rfc) VALUES (?)', (headers['Message-ID'],))
        return SendResult(False, outcome='unknown', evidence_ref='fake:acknowledgment-lost')

    async def reconcile(self, *, rfc_message_id, **kwargs):
        with sqlite3.connect(self.path) as con:
            found = con.execute('SELECT rowid FROM submissions WHERE rfc=?', (rfc_message_id,)).fetchone()
        if not found:
            return SendResult(False, outcome='unknown', evidence_ref='fake:search-miss')
        return SendResult(True, message_id=rfc_message_id, provider_message_id='fake-'+str(found[0]),
                          outcome='accepted', evidence_ref='fake:acceptance-journal')


async def worker(directory, item):
    state = StateManager(str(directory/'owner.db'), owner_id='checkpoint10-synthetic')
    dispatch = Dispatch(state, configuration(), FakeMail(directory/'fake-mail.db'))
    receipt = await dispatch.execute(item, 1)
    return {'state': receipt['state']}


class FakeBrain:
    fail = True

    def load_skills_for_agent(self, *args):
        return ''

    def load_prompt(self, *args, **kwargs):
        return ''

    async def think(self, *args, **kwargs):
        from franco.brain import BrainUnavailable
        if self.fail:
            raise BrainUnavailable('Synthetic model unavailable')
        return 'question' if kwargs.get('task') == 'classify_intent' else 'Synthetic reviewed draft.'


class FakeInbox:
    name = 'fake'

    async def get_inbound(self, cursor=None, limit=50):
        from franco.integrations.mail_provider import mailbox_id
        return InboundBatch(self.name, mailbox_id(self.name, self.config.persona.email),
                            [InboundMessage('reply-1', 'person@a.example.com', subject='Research',
                                            body='Please explain the synthetic research.')],
                            previous_cursor=cursor, cursor='synthetic-covered', completeness='complete')


async def demo(directory):
    directory.mkdir(parents=True, exist_ok=True)
    config = configuration()
    state = StateManager(str(directory/'owner.db'), owner_id='checkpoint10-synthetic')
    await state.init_db()
    with sqlite3.connect(directory/'fake-mail.db') as con:
        con.execute('CREATE TABLE submissions(rfc TEXT NOT NULL)')
    await state.add_company(Company(id='a', name='Synthetic A', domain='a.example.com'))
    await state.add_prospect(Prospect(id='p', company_id='a', first_name='Synthetic', last_name='Person',
                                    title='Researcher', email='person@a.example.com', email_status='verified'))
    item = await state.add_outbox_item(prospect_id='p', to_email='person@a.example.com',
        subject='A synthetic research question',
        body=with_footer('Would a short discussion be useful?', build_footer(config.compliance, config.persona)),
        provider='fake', send_at='2020-01-01T00:00:00')
    dispatch = Dispatch(state, config, FakeMail(directory/'fake-mail.db'))
    await Inbox(state, 'fake', dispatch.account).ingest(InboundBatch('fake', dispatch.account, completeness='complete'))
    await dispatch.approve(item, 1)
    args = [sys.executable, '-m', 'franco.mail_demo', '--worker', str(directory.resolve()), item]
    processes = [await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                  stderr=asyncio.subprocess.PIPE) for _ in range(2)]
    responses = []
    for process in processes:
        stdout, stderr = await asyncio.wait_for(process.communicate(), 30)
        if process.returncode:
            raise RuntimeError('Synthetic drainer failed: '+stderr.decode()[-1000:])
        responses.append(json.loads(stdout))
    row = await state.get_outbox_item(item)
    assert row['status'] == 'delivery_unknown'
    async with state.transaction() as db:
        attempts = (await one(db, 'SELECT COUNT(*) FROM axi_attempts'))[0]
        pins = (await one(db, "SELECT COUNT(*) FROM account_admissions WHERE state='claimed'"))[0]
        quota = (await one(db, "SELECT COUNT(*) FROM franco_send_quota WHERE state='reserved'"))[0]
    assert attempts == pins == quota == 1
    restarted = Dispatch(StateManager(state.db_path, owner_id=state.owner_id), config, FakeMail(directory/'fake-mail.db'))
    reconciled = await restarted.reconcile(row['operation_ref'])
    assert reconciled['state'] == 'accepted' and reconciled['acceptance_level'] == 'submission_accepted'
    with sqlite3.connect(directory/'fake-mail.db') as con:
        submissions = con.execute('SELECT COUNT(*) FROM submissions').fetchone()[0]
    assert submissions == 1
    followup = await state.add_outbox_item(prospect_id='p', to_email='person@a.example.com',
        subject='Synthetic follow-up', body='Synthetic follow-up.', provider='fake', send_at='2099-01-01T00:00:00')
    from franco.agents.handler import Handler
    brain = FakeBrain()
    handler = Handler(brain, state, config, SimpleNamespace(instantly_api_key=''))
    handler.provider = FakeInbox()
    assert not await handler._run_native()
    assert (await state.get_outbox_item(followup))['status'] == 'cancelled'
    brain.fail = False
    assert await handler._run_native() and await handler._run_native()
    async with state.transaction() as db:
        drafts = (await one(db, "SELECT COUNT(*) FROM outbox WHERE kind='reply'"))[0]
        observed = (await one(db, "SELECT COUNT(*) FROM franco_domain_events WHERE event_type='reply.observed'"))[0]
        intents = (await one(db, "SELECT COUNT(*) FROM franco_domain_events WHERE event_type='intent.classified'"))[0]
        pending = (await one(db, "SELECT COUNT(*) FROM franco_inbox_work WHERE state!='processed'"))[0]
        schema = (await one(db, 'PRAGMA user_version'))[0]
    assert drafts == observed == intents == 1 and pending == 0
    return dict(independent_drainer_processes=2, drainer_observations=responses,
                fake_submissions=submissions, native_attempts=attempts, unknown_pins=pins,
                unknown_quota_reservations=quota, reconciled=reconciled['state'],
                acceptance_level=reconciled['acceptance_level'], retry_reply_drafts=drafts,
                reply_events=observed, intent_events=intents, pending_inbox=pending,
                franco_schema=schema, real_external_effects=0, live_validation='not_run')


def main():
    if len(sys.argv) > 1 and sys.argv[1] == '--worker':
        print(json.dumps(asyncio.run(worker(Path(sys.argv[2]), sys.argv[3]))))
    else:
        with tempfile.TemporaryDirectory(prefix='franco10-synthetic-') as directory:
            print(json.dumps(asyncio.run(demo(Path(directory))), indent=2))


if __name__ == '__main__':
    main()
