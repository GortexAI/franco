"""Explicit news absence does not silently become fabricated personalization."""
import json
import pytest
from franco.coordination.repository import CoordinationRepository
from .test_lead_recovery_and_admission import fixture,complete

@pytest.mark.asyncio
async def test_native_baseline_without_retained_news_keeps_separate_unknown_quality(tmp_path):
    g,app,op,journal,s,p,owner,parent=await fixture(tmp_path)
    async with s.state.transaction() as db:
        store=CoordinationRepository(db,s.state.owner_id)
        rev,document=await store.load('franco.research_observed_companies','account-a')
        document['news_document']=[]
        await store.put('franco.research_observed_companies','account-a',document,expected_revision=rev)
    async with app.router.lifespan_context(app):await complete(s,p,parent)
    read=await s.leads.get(p,{'list_id':'list-a','plan_revision':1},'research')
    assert len(read['people'])==2 and len(read['verification'])==2
    assert read['opener']==[] and read['opener_quality']==[]
    assert all(n['disposition']=='unknown' for n in read['news_relevance'])
    assert journal.counts()['requests']==5 and await s.state.get_outbox()==[]
