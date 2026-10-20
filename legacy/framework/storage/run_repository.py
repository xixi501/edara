"""Run-scoped scientific facts over the shared application database."""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..domain.contracts import FrameworkError, WorkerDraft, Issue
from ..domain.workspace import (ScopedBlob, Material, Task, Target, Observation, Event,
    Decision, DecisionDraft, Result, Receipt, ExperimentSpec, JobObservation)
from ..domain.dispatch import CAPABILITIES, legal_actions, validate_decision, authorize_tool
from ..version import source_version
from .blobs import Blobs, canonical, check_root, publish_immutable


def dump(value):
    return canonical(value.model_dump(mode="json") if hasattr(value,"model_dump") else value).decode()


class RunBlobs(Blobs):
    def __init__(self, root, run_id):
        super().__init__(root)
        self.run_id = run_id

    def put(self, value):
        # Base put calls get on existing content; perform the scoped check here.
        import hashlib
        raw = canonical(value)
        ref = ScopedBlob(run_id=self.run_id,sha256=hashlib.sha256(raw).hexdigest(),size_bytes=len(raw))
        path = self.root / (ref.sha256+".json")
        if path.exists(): self.get(ref)
        else:
            publish_immutable(path,raw)
            self.get(ref)
        return ref

    def get(self, ref):
        if not isinstance(ref,ScopedBlob) or ref.run_id != self.run_id:
            raise FrameworkError("unauthorized", "Blob belongs to another run.")
        return super().get(ref)


class RunRepository:
    def __init__(self, workspace, run_id, verify=True):
        if not re.fullmatch(r"[0-9a-f]{32}",run_id):
            raise FrameworkError("invalid_run", "Invalid run identity.")
        self.workspace, self.run_id = workspace, run_id
        self.root = check_root(workspace.root / "runs" / run_id)
        self.blobs = RunBlobs(self.root / "blobs",run_id)
        if verify:
            with workspace.connection() as db: self._info(db)

    def _info(self,db):
        row=db.execute("SELECT * FROM runs WHERE run_id=?",(self.run_id,)).fetchone()
        if not row: raise FrameworkError("invalid_run","Run does not belong to this workspace.")
        return row

    def live_config(self):
        from .live_binding import config_for
        with self.workspace.connection() as db:
            self._info(db)
            return config_for(self, db)

    def verify_source_version(self):
        with self.workspace.connection() as db:
            if self._info(db)["source_version"] != source_version():
                raise FrameworkError("source_version_mismatch","Execution requires the original source and dependency identity.")

    def _task(self,db,task_id):
        row=db.execute("SELECT data FROM tasks WHERE run_id=? AND task_id=?",(self.run_id,task_id)).fetchone()
        if not row: raise FrameworkError("unauthorized","Task does not belong to this run.")
        return Task.model_validate_json(row[0])

    def _check_task(self,db,task):
        if self._task(db,task.task_id) != task or task.run_id != self.run_id:
            raise FrameworkError("unauthorized","Task differs from its saved authorization.")

    def task(self,task_id):
        with self.workspace.connection() as db: return self._task(db,task_id)

    def root_task(self): return self.task(self.run_id+":policy")

    def tasks(self):
        with self.workspace.connection() as db:
            return tuple(Task.model_validate_json(r[0]) for r in db.execute("SELECT data FROM tasks WHERE run_id=? ORDER BY rowid",(self.run_id,)))

    def _put_material(self,db,source_id,condition,text,target_id):
        if condition not in {"unknown","supported","contradicted"}:
            raise FrameworkError("invalid_material","Unknown synthetic observation.")
        content=self.blobs.put({"condition":condition,"text":text})
        version=db.execute("SELECT COALESCE(MAX(version),0)+1 FROM materials WHERE run_id=? AND source_id=?",(self.run_id,source_id)).fetchone()[0]
        ref=Material(run_id=self.run_id,source_id=source_id,version=version,content=content)
        db.execute("INSERT INTO materials VALUES (?,?,?,?,?)",(self.run_id,target_id,source_id,version,dump(ref)))
        return ref

    def put_material(self,source_id,condition,text,target_id=None):
        with self.workspace.transaction() as db:
            old=db.execute("SELECT target_id FROM materials WHERE run_id=? AND source_id=?",(self.run_id,source_id)).fetchone()
            if old and target_id is not None and target_id != old[0]:
                raise FrameworkError("unauthorized", "A source cannot be reassigned to a different research target.")
            target_id=target_id or (old[0] if old else None)
            if target_id is None:
                # New unrelated material is still run-owned, not part of any task's read set.
                target_id=db.execute("SELECT target_id FROM targets WHERE run_id=? ORDER BY rowid LIMIT 1",(self.run_id,)).fetchone()[0]
            return self._put_material(db,source_id,condition,text,target_id)

    def _current_material(self,db,source_id):
        row=db.execute("SELECT data FROM materials WHERE run_id=? AND source_id=? ORDER BY version DESC LIMIT 1",(self.run_id,source_id)).fetchone()
        if not row: raise FrameworkError("unauthorized","Source does not belong to this run.")
        return Material.model_validate_json(row[0])

    def current_material(self,source_id):
        with self.workspace.connection() as db: return self._current_material(db,source_id)

    def _current(self,db,refs):
        return all(ref.run_id==self.run_id and self._current_material(db,ref.source_id)==ref for ref in refs)

    def list_materials(self,task):
        with self.workspace.connection() as db: self._check_task(db,task)
        authorize_tool(task,"list_materials",{})
        return [{"source_id":r.source_id,"version":r.version,"title":"Synthetic "+r.source_id} for r in task.materials]

    def read_material(self,task,source_id):
        authorize_tool(task,"read_material",{"source_id":source_id})
        with self.workspace.transaction() as db:
            self._check_task(db,task)
            ref=next(r for r in task.materials if r.source_id==source_id)
            payload=self.blobs.get(ref.content)
            db.execute("INSERT OR IGNORE INTO reads VALUES (?,?,?,?,?)",(self.run_id,task.task_id,source_id,ref.version,dump(ref)))
        return {"source_id":source_id,"version":ref.version,**payload}

    def _reads(self,db,task_id):
        self._task(db,task_id)
        return tuple(Material.model_validate_json(r[0]) for r in db.execute("SELECT data FROM reads WHERE run_id=? AND task_id=? ORDER BY source_id,version",(self.run_id,task_id)))

    def read_set(self,task_id):
        with self.workspace.connection() as db: return self._reads(db,task_id)

    def record_tool_use(self,task,operation_id,name,arguments):
        authorize_tool(task,name,arguments)
        with self.workspace.transaction() as db:
            self._check_task(db,task)
            row=db.execute("SELECT task_id,name,args FROM tools WHERE run_id=? AND operation_id=?",(self.run_id,operation_id)).fetchone()
            value=(task.task_id,name,dump(arguments))
            if row:
                if tuple(row)!=value: raise FrameworkError("identity_conflict","Tool operation identity has changed.")
                return
            count=db.execute("SELECT COUNT(*) FROM tools WHERE run_id=? AND task_id=?",(self.run_id,task.task_id)).fetchone()[0]
            if task.resources.max_tool_calls is not None and count >= task.resources.max_tool_calls: raise FrameworkError("resource_limit","Tool allowance exhausted.")
            db.execute("INSERT INTO tools VALUES (?,?,?,?,?)",(self.run_id,operation_id,*value))

    def _observe(self,db):
        info=self._info(db)
        tasks=tuple(Task.model_validate_json(r[0]) for r in db.execute("SELECT data FROM tasks WHERE run_id=? ORDER BY rowid",(self.run_id,)))
        receipts=tuple(Receipt.model_validate_json(r[0]) for r in db.execute("SELECT data FROM commits WHERE run_id=? ORDER BY rowid",(self.run_id,)))
        blocked=tuple(r[0] for r in db.execute("SELECT task_id FROM failures WHERE run_id=? ORDER BY rowid",(self.run_id,)))
        cancelled={r[0] for r in db.execute("SELECT task_id FROM tasks WHERE run_id=? AND cancelled=1",(self.run_id,))}
        finished={r.task_id for r in receipts}
        pending=tuple(t.task_id for t in tasks if t.role!="policy" and t.task_id not in finished|cancelled|set(blocked))
        initial=self._task(db,self.run_id+":policy")
        targets=[]
        for row in db.execute("SELECT * FROM targets WHERE run_id=? ORDER BY target_id",(self.run_id,)):
            target_id=row["target_id"]
            sources={r[0] for r in db.execute("SELECT source_id FROM materials WHERE run_id=? AND target_id=?",(self.run_id,target_id))}
            refs=tuple(self._current_material(db,m.source_id) for m in initial.materials if m.source_id in sources)
            condition=self.blobs.get(self._current_material(db,row["primary_source"]).content)["condition"]
            design_ready=False
            local=[r for r in receipts if r.target_id==target_id]
            for receipt in local:
                if receipt.status=="recorded" and self._current(db,receipt.dependencies):
                    payload=self.blobs.get(receipt.content)
                    if payload.get("kind")=="evidence": condition=payload["condition"]
                    if payload.get("kind")=="design": design_ready=True
            targets.append(Target(target_id=target_id,condition=condition,materials=refs,design_ready=design_ready,
                no_progress=row["no_progress"],task_ids=tuple(t.task_id for t in tasks if t.target_id==target_id),
                receipt_ids=tuple(r.commit_id for r in local)))
        events=tuple(Event(event_id=r["event_id"],run_id=self.run_id,task_id=r["task_id"],kind=r["kind"],reference=r["reference"])
                     for r in db.execute("SELECT * FROM events WHERE run_id=? AND consumed_by IS NULL ORDER BY rowid",(self.run_id,)))
        jobs=tuple(json.loads(r[0]) for r in db.execute("SELECT observation FROM jobs WHERE run_id=? ORDER BY rowid",(self.run_id,)))
        return Observation(run_id=self.run_id,goal=info["goal"],targets=tuple(targets),events=events,tasks=tasks,
            pending_task_ids=pending,blocked_task_ids=blocked,jobs=jobs,experiment_requested=bool(info["experiment_requested"]),
            paused=bool(info["paused"]),stopped=bool(info["stopped"]))

    def observe(self):
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            return self._observe(db)

    def legal_actions(self,observation): return legal_actions(observation)

    def _operation(self,db,operation_id,task_id=None):
        row=db.execute("SELECT * FROM operations WHERE operation_id=? AND run_id=?",(operation_id,self.run_id)).fetchone()
        if not row or (task_id and row["task_id"]!=task_id):
            raise FrameworkError("unauthorized","Call does not belong to this run and task.")
        return row

    def _bind_response(self,db,task_id,call_ids,draft):
        for call_id in call_ids:
            row=self._operation(db,call_id,task_id)
            if not row["response_ref"]: continue
            response=self.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))
            data=response.get("data",response)
            candidates=[c["args"] for c in data.get("tool_calls",()) if c["name"]==type(draft).__name__]
            try: candidates.append(json.loads(data.get("content","")))
            except (ValueError,TypeError): pass
            for value in candidates:
                try: parsed=type(draft).model_validate(value)
                except ValueError: continue
                if parsed==draft: return row
        raise FrameworkError("unbound_response","Submitted content is not in a saved response for this task.")

    def _consume(self,db,task_id,call_ids,owner_id):
        if not call_ids: raise FrameworkError("unbound_response","Saved responses are required.")
        # An admitted decision also consumes the exact invalid choices it
        # explicitly corrected; none can later serve another decision.
        from .policy_feedback import original_operation
        from .format_repair import repair_row_for_operation
        pending, ancestors = list(call_ids), []
        while pending:
            identity = pending.pop()
            if identity in ancestors: continue
            ancestors.append(identity)
            from .policy_context import ancestors as memory_ancestors
            pending.extend(memory_ancestors(db, identity))
            found = repair_row_for_operation(db, self.run_id, identity)
            if found is not None:
                row, data, _ = found
                pending.append(row["original_operation_id"])
                pending.extend(item["operation_id"] for item in data.get("attempts", ())
                               if item.get("operation_id") and db.execute(
                                   "SELECT 1 FROM operations WHERE run_id=? AND operation_id=? AND phase IN ('received','received_unsettled')",
                                   (self.run_id, item["operation_id"])).fetchone())
            prior = original_operation(db, identity)
            if prior: pending.append(prior)
        call_ids = tuple(ancestors)
        for call_id in call_ids:
            row=self._operation(db,call_id,task_id)
            if not row["response_ref"] or row["phase"] not in {"received","received_unsettled"}:
                raise FrameworkError("unbound_response","Response is not durably received.")
            old=db.execute("SELECT run_id,owner_id FROM consumption WHERE operation_id=?",(call_id,)).fetchone()
            if old and tuple(old)!=(self.run_id,owner_id): raise FrameworkError("response_consumed","Response already belongs to another result.")
            db.execute("INSERT OR IGNORE INTO consumption VALUES (?,?,?)",(self.run_id,call_id,owner_id))

    def decide(self,round_index,draft,observation,call_id):
        draft=DecisionDraft.model_validate(draft.model_dump(mode="json"))
        decision_id=f"{self.run_id}:decision:{round_index}"
        with self.workspace.transaction() as db:
            old=db.execute("SELECT data FROM decisions WHERE run_id=? AND decision_id=?",(self.run_id,decision_id)).fetchone()
            if old:
                decision=Decision.model_validate_json(old[0])
                if decision.draft!=draft or decision.observation!=observation: raise FrameworkError("identity_conflict","Decision identity has changed.")
                return decision
            root=self._task(db,self.run_id+":policy")
            row=self._bind_response(db,root.task_id,(call_id,),draft)
            request=self.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
            from .format_repair import original_request
            request = original_request(self, db, call_id, request)
            from .policy_context import validate_observation
            if not validate_observation(self, db, root, request, round_index, observation, call_id):
                decision = Decision(decision_id=decision_id, round_index=round_index, draft=draft,
                    observation=observation, task_ids=(), admission_status="stale",
                    admission_reason="Scientific facts changed after the frozen Policy observation")
                self._consume(db, root.task_id, (call_id,), decision_id)
                db.execute("INSERT INTO decisions VALUES (?,?,?,?)", (self.run_id, decision_id, round_index, dump(decision)))
                for event in observation.events:
                    db.execute("UPDATE events SET consumed_by=? WHERE run_id=? AND event_id=? AND consumed_by IS NULL",
                        (decision_id, self.run_id, event.event_id))
                self._event(db, root.task_id, "control", decision_id + ":stale")
                return decision
            current=self._observe(db)
            validate_decision(draft,observation); validate_decision(draft,current)
            created=[]
            if draft.action=="dispatch":
                for target_id in draft.targets:
                    target=next(t for t in observation.targets if t.target_id==target_id)
                    if not self._current(db,target.materials): raise FrameworkError("stale_dependency","Dispatch input changed before admission.")
                    task=Task(task_id=decision_id+":"+target_id+":"+draft.role,run_id=self.run_id,parent_task_id=root.task_id,
                        target_id=target_id,goal=root.goal,role=draft.role,allowed_capabilities=CAPABILITIES[draft.role],
                        materials=target.materials,budget_scope_id=self.run_id+":target:"+target_id,
                        account_id=root.account_id,rate_group=root.rate_group)
                    db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)",(self.run_id,task.task_id,dump(task)))
                    created.append(task.task_id)
            if draft.action=="cancel":
                for task_id in draft.cancel_task_ids:
                    self._task(db,task_id)
                    db.execute("UPDATE tasks SET cancelled=1 WHERE run_id=? AND task_id=?",(self.run_id,task_id))
            if draft.action=="stop":
                db.execute("UPDATE runs SET stopped=1,stop_reason=? WHERE run_id=?",(draft.reason,self.run_id))
            decision=Decision(decision_id=decision_id,round_index=round_index,draft=draft,observation=observation,task_ids=tuple(created))
            self._consume(db,root.task_id,(call_id,),decision_id)
            db.execute("INSERT INTO decisions VALUES (?,?,?,?)",(self.run_id,decision_id,round_index,dump(decision)))
            for event in observation.events:
                db.execute("UPDATE events SET consumed_by=? WHERE run_id=? AND event_id=? AND consumed_by IS NULL",(decision_id,self.run_id,event.event_id))
            return decision

    def _event(self,db,task_id,kind,reference):
        event_id=reference+":"+kind
        db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,NULL)",(self.run_id,event_id,task_id,kind,reference))

    def _receipt(self,db,task_id):
        row=db.execute("SELECT data FROM commits WHERE run_id=? AND task_id=?",(self.run_id,task_id)).fetchone()
        return Receipt.model_validate_json(row[0]) if row else None

    def receipt(self,task_id):
        with self.workspace.connection() as db:
            self._task(db,task_id)
            return self._receipt(db,task_id)

    def submit(self,task,result):
        result=Result.model_validate(result.model_dump(mode="json"))
        fingerprint=self.blobs.put(result.model_dump(mode="json")).sha256
        with self.workspace.transaction() as db:
            self._check_task(db,task)
            old=db.execute("SELECT fingerprint,data FROM commits WHERE run_id=? AND task_id=?",(self.run_id,task.task_id)).fetchone()
            if old:
                if old[0]!=fingerprint: raise FrameworkError("identity_conflict","Scientific result identity changed.")
                return Receipt.model_validate_json(old[1])
            self._bind_response(db,task.task_id,result.call_ids,result.draft)
            reads=self._reads(db,task.task_id)
            draft=result.draft
            status,reason="recorded",None
            if result.read_set!=reads or not reads or task.role!=draft.kind or not draft.source_ids or not set(draft.source_ids)<={r.source_id for r in reads}:
                status,reason="rejected","Result role, provenance or actual read set differs."
            elif not self._current(db,reads): status,reason="stale","Actual material dependency changed."
            elif db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?",(self.run_id,task.task_id)).fetchone()[0]:
                status,reason="rejected","Task was cancelled; preserve its returned draft."
            else:
                conditions={self.blobs.get(m.content)["condition"] for m in reads}
                condition="contradicted" if "contradicted" in conditions else "supported" if "supported" in conditions else "unknown"
                if condition!=draft.condition or (draft.kind=="design" and condition!="supported"):
                    status,reason="rejected","Synthetic result contradicts its bound material observations."
            receipt=Receipt(commit_id=task.task_id+":result",run_id=self.run_id,task_id=task.task_id,target_id=task.target_id,
                status=status,reason=reason,content=self.blobs.put(draft.model_dump(mode="json")),dependencies=reads)
            if status=="recorded" and draft.kind=="evidence":
                before=next(t.condition for t in self._observe(db).targets if t.target_id==task.target_id)
                db.execute("UPDATE targets SET no_progress=CASE WHEN ?=? THEN no_progress+1 ELSE 0 END WHERE run_id=? AND target_id=?",
                           (before,draft.condition,self.run_id,task.target_id))
            self._consume(db,task.task_id,result.call_ids,receipt.commit_id)
            if draft.issue:
                issue = Issue(issue_id=receipt.commit_id+":issue",description=draft.issue,
                              affected_claim=task.target_id,responsible_task_id=task.task_id,
                              handling_evidence=(receipt.commit_id,))
                db.execute("INSERT INTO issues VALUES (?,?,?)",(self.run_id,issue.issue_id,dump(issue)))
            db.execute("INSERT INTO commits VALUES (?,?,?,?,?,?)",(self.run_id,receipt.commit_id,task.task_id,task.target_id,fingerprint,dump(receipt)))
            self._event(db,task.task_id,"committed" if status=="recorded" else status,receipt.commit_id)
            return receipt

    def report_failure(self,task_id,code,message):
        with self.workspace.transaction() as db:
            self._task(db,task_id)
            from .execution_maintenance import record_recovery_failure
            record_recovery_failure(db,task_id,code,message)
            db.execute("INSERT OR IGNORE INTO failures VALUES (?,?,?,?)",(self.run_id,task_id,code,message))
            self._event(db,task_id,"failed",task_id+":"+code)

    def is_cancelled(self,task_id):
        with self.workspace.connection() as db:
            self._task(db,task_id)
            return bool(db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?",(self.run_id,task_id)).fetchone()[0])

    def pause(self,paused=True):
        with self.workspace.transaction() as db:
            if not paused:
                from .research_progress import require_current_execution
                require_current_execution(self, db)
            info=self._info(db)
            if bool(info["paused"])!=paused:
                db.execute("UPDATE runs SET paused=? WHERE run_id=?",(int(paused),self.run_id))

    def job_binding(self,task_id):
        with self.workspace.connection() as db:
            self._task(db,task_id)
            row=db.execute("SELECT * FROM jobs WHERE run_id=? AND task_id=?",(self.run_id,task_id)).fetchone()
            return {"spec":json.loads(row["spec"]),"observation":json.loads(row["observation"]),"operation_id":row["operation_id"]} if row else None

    def bind_job(self,task,spec,observation):
        with self.workspace.transaction() as db:
            self._check_task(db,task)
            if task.role!="experiment" or spec.run_id!=self.run_id or spec.task_id!=task.task_id or observation.run_id!=self.run_id or spec.dependencies!=task.materials:
                raise FrameworkError("unauthorized","Job binding differs from the authorized experiment.")
            old=db.execute("SELECT spec,observation FROM jobs WHERE run_id=? AND task_id=?",(self.run_id,task.task_id)).fetchone()
            if old:
                if old[0]!=dump(spec) or json.loads(old[1])["job_id"]!=observation.job_id:
                    raise FrameworkError("identity_conflict","Experiment identity changed.")
                return
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?)",(self.run_id,task.task_id,dump(spec),dump(observation),task.task_id+"/job"))

    def update_job(self,task,observation):
        with self.workspace.transaction() as db:
            self._check_task(db,task)
            old=db.execute("SELECT observation FROM jobs WHERE run_id=? AND task_id=?",(self.run_id,task.task_id)).fetchone()
            if not old or json.loads(old[0])["job_id"]!=observation.job_id or observation.run_id!=self.run_id:
                raise FrameworkError("unauthorized","Unknown job identity.")
            before=JobObservation.model_validate_json(old[0])
            if before.status!="running" and observation!=before:
                raise FrameworkError("identity_conflict","A terminal job observation, result and cost are immutable.")
            db.execute("UPDATE jobs SET observation=? WHERE run_id=? AND task_id=?",(dump(observation),self.run_id,task.task_id))
            if observation.status!="running" and before!=observation:
                self._event(db,task.task_id,"job",observation.job_id+":"+observation.status)

    def commit_job(self,task,observation):
        with self.workspace.transaction() as db:
            self._check_task(db,task)
            old=self._receipt(db,task.task_id)
            if old: return old
            binding=db.execute("SELECT * FROM jobs WHERE run_id=? AND task_id=?",(self.run_id,task.task_id)).fetchone()
            if not binding or json.loads(binding["observation"])!=observation.model_dump(mode="json") or observation.status=="running" or observation.result is None:
                raise FrameworkError("unbound_result","A collected terminal backend result is required.")
            spec=ExperimentSpec.model_validate_json(binding["spec"])
            row=self._operation(db,binding["operation_id"],task.task_id)
            if not row["response_ref"] or self.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))!=observation.model_dump(mode="json"):
                raise FrameworkError("unbound_result","Collected result does not match the saved operation response.")
            status="recorded" if self._current(db,spec.dependencies) else "stale"
            ref=self.blobs.put(observation.model_dump(mode="json"))
            receipt=Receipt(commit_id=task.task_id+":result",run_id=self.run_id,task_id=task.task_id,target_id=task.target_id,
                            status=status,content=ref,dependencies=spec.dependencies,
                            reason=None if status=="recorded" else "Experiment dependencies changed.")
            self._consume(db,task.task_id,(binding["operation_id"],),receipt.commit_id)
            db.execute("INSERT INTO commits VALUES (?,?,?,?,?,?)",(self.run_id,receipt.commit_id,task.task_id,task.target_id,ref.sha256,dump(receipt)))
            self._event(db,task.task_id,"committed" if status=="recorded" else status,receipt.commit_id)
            return receipt

    def snapshot(self):
        from .resources import ResourceLedger
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            info=dict(self._info(db)); obs=self._observe(db)
            decisions=[json.loads(r[0]) for r in db.execute("SELECT data FROM decisions WHERE run_id=? ORDER BY round_index",(self.run_id,))]
            receipts=[json.loads(r[0]) for r in db.execute("SELECT data FROM commits WHERE run_id=? ORDER BY rowid",(self.run_id,))]
            events=[dict(r) for r in db.execute("SELECT * FROM events WHERE run_id=? ORDER BY rowid",(self.run_id,))]
            issues=[json.loads(r[0]) for r in db.execute("SELECT data FROM issues WHERE run_id=? ORDER BY rowid",(self.run_id,))]
        return {"schema_version":"edara.framework-delivery/v2","run_id":self.run_id,"source_version":info["source_version"],
            "observation":obs.model_dump(mode="json"),"decisions":decisions,"receipts":receipts,"events":events,"issues":issues,
            "calls":ResourceLedger(self).rows(),"resources":ResourceLedger(self).summary(),
            "review_status":"not_reviewed","scientific_acceptance":False,
            "actual_paid_cost_microusd":0 if self.workspace.identity["mode"] == "simulation" else None,
            "real_experiments_run":0,"backend_mode":"simulation"}

    def close(self): pass
    def __enter__(self): return self
    def __exit__(self,*_): self.close()
