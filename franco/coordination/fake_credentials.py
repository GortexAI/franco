"""Independent fake-provider credential authority for cutover/restore rehearsals.

Only public-fake references accepted; not a real credential store or entitlement.
Keep this journal and the dispatch fence outside owner DB backup/restore sets.
"""
import sqlite3
from contextlib import closing
class FakeCredentialAuthority:
 def __init__(self,path):
  self.path=str(path)
  with closing(sqlite3.connect(self.path)) as con:
   con.execute('CREATE TABLE IF NOT EXISTS fake_send_credentials (reference TEXT PRIMARY KEY,account_id TEXT NOT NULL,executor_id TEXT NOT NULL,active INTEGER NOT NULL)');con.commit()
 def issue(self,reference,account,executor):
  if not reference.startswith('public-fake-'):raise ValueError('Fake credential references only')
  with closing(sqlite3.connect(self.path)) as con:
   con.execute('INSERT INTO fake_send_credentials VALUES (?,?,?,1)',(reference,account,executor));con.commit()
 def retire(self,reference):
  with closing(sqlite3.connect(self.path)) as con:
   con.execute('UPDATE fake_send_credentials SET active=0 WHERE reference=?',(reference,));con.commit()
 def authorize(self,reference,account,executor):
  with closing(sqlite3.connect(self.path)) as con:row=con.execute('SELECT account_id,executor_id,active FROM fake_send_credentials WHERE reference=?',(reference,)).fetchone()
  if row!=(account,executor,1):raise PermissionError('Fake provider credential retired or binding changed')
