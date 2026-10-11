"""Durable pre-send waiting for one captured native model request."""
from __future__ import annotations

import math
import time
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateStoreError, StateUpdate
from .network_state import NetworkJournal

SCHEMA = 'edara.agent-connection-recovery/v1'
WAIT_SECONDS = 600
DELAYS = (1, 5, 15, 30, 60)


class ConnectionUnavailable(StateStoreError):
    """The unsent request can resume without inventing a new decision."""


def validate_recovery(value):
    fields = {'schema_version','call_id','request_ref','attempts','first_failure_at','deadline',
              'next_attempt_at','phase','last_error','reservation_id','manual_resume_ref'}
    if not isinstance(value,dict) or set(value)!=fields or value['schema_version']!=SCHEMA:
        raise StateStoreError('Connection recovery fields differ.')
    ObjectRef.parse(value['request_ref'])
    if type(value['attempts']) is not int or value['attempts']<0 or value['phase'] not in {
            'waiting','connecting','connected','blocked','exhausted'}:
        raise StateStoreError('Connection recovery phase or count is invalid.')
    for key in ('first_failure_at','deadline','next_attempt_at'):
        v=value[key]
        if v is not None and (type(v) not in (int,float) or not math.isfinite(v) or v<0):
            raise StateStoreError('Connection recovery time is invalid.')
    first=value['first_failure_at']
    if (first is None) != (value['deadline'] is None) or first is not None and value['deadline']!=first+WAIT_SECONDS:
        raise StateStoreError('Connection waiting window differs.')
    for key in ('reservation_id','manual_resume_ref'):
        if value[key] is not None and (not isinstance(value[key],str) or not value[key]):
            raise StateStoreError('Connection recovery binding is invalid.')
    return value


CODEC = ObjectCodec('connection_recovery',SCHEMA,validate_recovery)


def validate_recovery_transition(view,batch):
    for u in batch.updates:
        if u.collection!='connection_recovery':continue
        row=validate_recovery(view.read_object(u.value));call=view.get('model_calls',u.key)
        if (u.value.kind!='connection_recovery' or row['call_id']!=u.key or call is None
                or call['phase']!='prepared' or row['request_ref']!=call['request_ref']):
            raise StateStoreError('Recovery requires its captured unsent model request.')
        old=view.get('connection_recovery',u.key)
        if old:
            if (row['attempts']<old['attempts'] or any(row[k]!=old[k] for k in ('call_id','request_ref'))
                    or any(old[k] is not None and row[k]!=old[k] for k in ('first_failure_at','deadline','reservation_id'))
                    or old['manual_resume_ref'] is not None and row['manual_resume_ref'] is None):
                raise StateStoreError('Recovery cannot reset its identity, window or reservation.')
        if row['manual_resume_ref'] is not None and (old is None or row['manual_resume_ref']!=old['manual_resume_ref']):
            control=view.get('run_control','current')
            if control is None or control['reason_code']!='resumed' or control['control_id']!=row['manual_resume_ref']:
                raise StateStoreError('Extra connection requires an explicit resume.')


class ConnectionRecovery:
    def __init__(self,store,call_id,*,clock=None,sleep=None):
        if validate_recovery_transition not in store._validators.values():
            raise StateStoreError('Native connection recovery validator is required.')
        self.store,self.call_id=store,call_id
        self.clock,self.sleep=clock or time.time,sleep or time.sleep
        self.network=NetworkJournal(store)
        self.active=None
        self.manual=False
        if self.row() is None:
            call=store.view().get('model_calls',call_id)
            self.save(dict(schema_version=SCHEMA,call_id=call_id,request_ref=call['request_ref'],attempts=0,
                first_failure_at=None,deadline=None,next_attempt_at=None,phase='waiting',last_error=None,
                reservation_id=None,manual_resume_ref=None))

    def row(self):return self.store.view().get('connection_recovery',self.call_id)

    def save(self,row,extra=()):
        self.store.commit(self.store.head(),CommitBatch((StateUpdate('connection_recovery',self.call_id,
            self.store.put_object('connection_recovery',row)),*extra),reason='model_connection_recovery'))

    def reserve(self,ledger,**kwargs):
        from edara.llm.budget import BudgetReservation
        row=self.row()
        if self.store.view().get('model_calls',self.call_id)['phase']!='prepared':
            raise StateStoreError('Reservation reuse requires an unsent request.')
        identifier=row['reservation_id']
        attempts=ledger.receipt()['attempts']
        if identifier is None:
            # Persist the intended ledger slot before allocation. A crash in
            # allocation must not cause a second reservation on recovery.
            identifier=f"call-{len(attempts)+1:04d}"
            self.save(row | dict(reservation_id=identifier))
        exists=any(a['reservation_id']==identifier for a in attempts)
        if hasattr(ledger,'find_native_reservation'):
            existing=ledger.find_native_reservation(self.store,self.call_id)
            if (exists and existing!=identifier) or (existing is not None and existing!=identifier):
                raise StateStoreError('Campaign and native reservation differ.')
        if not exists:
            if identifier!=f"call-{len(attempts)+1:04d}":
                raise StateStoreError('Interrupted reservation slot is no longer available.')
            reservation=ledger.reserve(**kwargs)
            if reservation.reservation_id!=identifier:
                raise StateStoreError('Allocated reservation differs from its captured slot.')
        else:
            reservation=BudgetReservation(identifier)
            # Only this native boundary may reactivate an interrupted reserve;
            # the durable call proves HTTP request writing never began.
            with ledger._lock:
                attempt=ledger._attempt_locked(reservation,reconcile=True)
                if any(attempt[k]!=v for k,v in kwargs.items()):
                    raise StateStoreError('Restored request reservation parameters differ.')
                attempt['status']='reserved'
                attempt['error_category']=None
                ledger._persist_locked()
        return reservation

    def before_attempt(self):
        from .cooperative_pause import check_pause
        check_pause()
        row=self.row()
        now=self.clock()
        control=self.store.view().get('run_control','current')
        if row['phase']=='blocked' or row['deadline'] is not None and now>=row['deadline']:
            if (control is None or control['reason_code']!='resumed'
                    or control['control_id']==row['manual_resume_ref']):
                if row['phase']!='blocked':self.save(row | dict(phase='exhausted'))
                raise ConnectionUnavailable('Connection requires correction and an explicit resume.')
            self.manual=True
            row=row | dict(manual_resume_ref=control['control_id'])
            self.save(row)
        elif control is not None and control['reason_code']=='resumed' and control['control_id']!=row['manual_resume_ref']:
            # A resume inside the original window is not a future entitlement
            # to an extra attempt after that window subsequently expires.
            row=row | dict(manual_resume_ref=control['control_id'])
            self.save(row)
        if not self.manual and row['next_attempt_at'] is not None:
            while True:
                check_pause()
                remaining=min(row['next_attempt_at'],row['deadline'])-self.clock()
                if remaining<=0:break
                self.sleep(min(1,remaining))
            if self.clock()>=row['deadline']:
                self.save(row | dict(phase='exhausted'))
                raise ConnectionUnavailable('Automatic connection waiting window exhausted.')
        check_pause()
        # A process may die during a handshake. No model dispatch means its
        # unfinished network reservation cannot authorize HTTP request replay.
        rows=[self.store.view().read_object(r) for _,r in self.store.view().references('network_operations')
              if self.store.view().read_object(r)['invocation_id']==self.call_id]
        for r in rows:
            if r['phase']=='prepared':self.network.receive(r['operation_id'],byte_count=0,outcome='uncertain')
        number=len(rows)+1
        self.active=self.network.prepare(self.call_id,dict(model_request_ref=row['request_ref'],
            connection_attempt=number),byte_limit=0)
        self.save(self.row() | dict(attempts=number,phase='connecting',next_attempt_at=None))
        return None if row['deadline'] is None or self.manual else max(.001,row['deadline']-self.clock())

    def finish(self,outcome,error=None):
        from edara.llm.https_connection import transient_connection_error
        network=self.store.view().get('network_operations',self.active) | dict(phase='received',received_bytes=0,outcome=outcome)
        update=StateUpdate('network_operations',self.active,self.store.put_object('network_operation',network))
        row=self.row()
        if error is None:
            self.save(row | dict(phase='connected',last_error=None),(update,))
            return
        now=self.clock();first=row['first_failure_at'] if row['first_failure_at'] is not None else now
        delay=DELAYS[min(row['attempts']-1,len(DELAYS)-1)]
        self.save(row | dict(first_failure_at=first,deadline=first+WAIT_SECONDS,
            next_attempt_at=min(now+delay,first+WAIT_SECONDS),
            phase='waiting' if transient_connection_error(error) else 'blocked',
            last_error=dict(type=type(error).__name__,errno=getattr(error,'errno',None))),(update,))

    def can_retry(self,error):
        from edara.llm.https_connection import transient_connection_error
        if not transient_connection_error(error) or self.manual:
            raise ConnectionUnavailable('Unsent connection failed; request and reservation preserved.') from error
        return True


def connection_status(view):
    from .evaluation_closure import excluded_calls
    excluded = excluded_calls(view)
    return [dict(call_id=r['call_id'],phase=r['phase'],attempts=r['attempts'],deadline=r['deadline'],
                 next_attempt_at=r['next_attempt_at'],last_error=r['last_error'])
            for _,ref in view.references('connection_recovery') if (r:=view.read_object(ref))
            and r['call_id'] not in excluded and view.get('model_calls',r['call_id'])['phase']=='prepared']
