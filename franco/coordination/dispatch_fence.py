"""Owner/sender-bound retained fence; startup cannot silently recreate lost state."""
import json,os
from pathlib import Path
from gortex_gateway.execution import DispatchFence
from gortex_axi.tasks.runtime import TaskError
class RetainedDispatchFence(DispatchFence):
 def __init__(self,directory,*,owner_id,sender_account_id,initialize=False):
  path=Path(directory);identity=path/'IDENTITY';expected={'version':1,'owner_id':owner_id,'sender_account_id':sender_account_id}
  if path.is_symlink():raise PermissionError('Unsafe fence path')
  if initialize:
   if path.exists() and any(path.iterdir()):raise ValueError('External fence already initialized; reopen retained state')
   super().__init__(path)
   fd=os.open(identity,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
   with os.fdopen(fd,'w') as out:json.dump(expected,out,sort_keys=True);out.flush();os.fsync(out.fileno())
   fd=os.open(path,os.O_RDONLY)
   try:os.fsync(fd)
   finally:os.close(fd)
  else:
   try:
    if identity.is_symlink():raise PermissionError('Unsafe fence identity')
    actual=json.loads(identity.read_text())
   except (OSError,ValueError):raise TaskError('dispatch_fence_unavailable',recovery='request_review') from None
   if actual!=expected:raise PermissionError('External fence owner/sender mismatch')
   super().__init__(path)
