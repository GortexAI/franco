"""Optional combined owner dashboard using Adam's existing exact-origin boundary.

Adam is imported only when this explicitly configured integration is requested.
The browser receives a short owner session, never a peer/executor bearer token.
"""
def review_application(operations,adam,adam_owner,franco_owner,login_secret,origin):
 from adam.web import Review,page,pretty
 from adam.introductions.validate import decide
 from fastapi import Request
 from fastapi.responses import RedirectResponse
 from html import escape
 from urllib.parse import quote
 review=Review(adam,adam_owner,login_secret,origin);app=review.application()
 @app.get('/operations/accounts/{company_id}')
 async def account(company_id:str,request:Request):
  review.session(request)
  view=await operations.inspect(franco_owner,company_id)
  context=view['context'];hold=context.get('reservation');reason=', '.join(context['reasons']) or context['context_status']
  actions=''.join('<tr><td>'+escape(a['action_id'])+'</td><td>'+escape(a['state'])+'</td><td>'+escape(a['acceptance_level'])+'</td><td>'+escape(', '.join(a['evidence_refs']) or 'No positive evidence')+'</td><td>'+escape(a['next_action'])+'</td></tr>' for a in view['actions'])
  links=[]
  if operations.service.warm_workflows:
   from franco.coordination.repository import rows
   import json
   async with operations.state.read_snapshot() as db:records=await rows(db,"SELECT payload FROM axi_records WHERE namespace='franco.warm_workflows' AND json_extract(payload,'$.selection.company_id')=?",(company_id,))
   for row in records:
    w=json.loads(row[0]);proposal=w.get('proposal')
    if proposal:links.append('<p><a href="/proposals/'+quote(proposal['proposal_id'],safe='')+'">Review exact proposal revision '+str(proposal['revision'])+'</a></p>')
  body='<style>table{width:100%;table-layout:fixed;border-collapse:collapse}td,th{overflow-wrap:anywhere;text-align:left;vertical-align:top;padding:.5rem;border-bottom:1px solid #ccd7cc}</style><p>Account status: <strong>'+escape(context['context_status'])+'</strong>. '+escape(reason)+'</p><h2>Account ownership</h2><p>Holder: '+escape(view['hold_owner'] or 'none')+'</p>'+pretty(hold or {'state':'no reservation'})+'<h2>Draft and review</h2><p>'+escape(view['pending_decision'] or 'No pending workflow review')+'</p>'+''.join(links)+'<h2>Provider submission</h2><p>Acceptance records submission only. Delivery remains unknown.</p><table><tr><th>Action</th><th>Attempt</th><th>Acceptance</th><th>Last verified evidence</th><th>Next action</th></tr>'+actions+'</table><h2>Business outcome</h2>'+pretty(view['workflows'])+'<p>Next action: '+escape(view['next_action'])+'</p><details><summary>Machine projection</summary>'+pretty(view)+'</details>'
  return page('Selected account operations: '+company_id,body)
 @app.post('/control/v1/proposals/{proposal_id}/decision')
 async def exact_decision(proposal_id:str,request:Request):
  value=await review.form(request);value['expected_revision']=int(value['expected_revision'])
  await decide(adam.introductions,adam_owner,proposal_id,value)
  return RedirectResponse('/proposals/'+quote(proposal_id,safe=''),303)
 return app
