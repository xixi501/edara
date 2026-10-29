"""Task-private immutable text drafts over the existing resource store."""
from __future__ import annotations
from copy import deepcopy
from pathlib import PurePosixPath, Path
import hashlib
from pydantic import Field, create_model
from ..domain.contracts import Contract, FrameworkError
from ..execution.context import require_job
from . import store
from .models import ImplementationBundle
from .resources import ResourceService, publish_bytes

ImplementationSubmission=create_model('ImplementationSubmission',__base__=Contract,
    **{k:(f.annotation,deepcopy(f)) for k,f in ImplementationBundle.model_fields.items() if k not in {'files','analysis_definition'}},
    manifest_id=(str,Field(min_length=1)))

class PutDraftFile(Contract):
    path:str=Field(min_length=1)
    content:str
    expected_version:str|None

class ReadDraftFile(Contract):
    version_id:str
    offset:int=Field(default=0,ge=0)
    max_chars:int=Field(default=16000,ge=1,le=64000)

class ListDraftFiles(Contract):
    pass

TOOLS={'put_draft_file':PutDraftFile,'read_draft_file':ReadDraftFile,'list_draft_files':ListDraftFiles}

class DraftService:
    def __init__(self,service,task_id,plan_id,candidate_id='working'):
        if Path(service.root).is_symlink():raise FrameworkError('draft_path_invalid','Draft storage root cannot be a link')
        self.service,self.conn,self.task_id,self.plan_id=service,service.conn,task_id,plan_id
        self.resources=ResourceService(self.conn,service.root)
        self.candidate_id=candidate_id

    def _check(self,job_id):
        context=require_job(self.conn,job_id)
        task=store.row(self.conn,'SELECT execution_id FROM jobs WHERE job_id=?',(self.task_id,))
        if not task or task['execution_id']!=context['execution_id']:
            raise FrameworkError('draft_scope','Drafts belong to one preparation task and execution')
        from ..policy.science import PolicyScienceService
        self.service._check_plan(self.plan_id,mandate_version=(PolicyScienceService(self.conn).mandate() or {}).get('mandate_version'),action='implement_experiment')
        from .acquisition import preparation_policy
        policy,_=preparation_policy(self.conn,job_id)
        return context,policy

    def list(self):
        values=[v for v in store.values(self.conn,'draft_manifests',task_id=self.task_id) if v.get('candidate_id','working')==self.candidate_id]
        result=store.public(values[-1])|{'manifest_id':values[-1]['id']} if values else {'task_id':self.task_id,'files':{},'manifest_id':None}
        candidates={}
        for value in store.values(self.conn,'draft_manifests',task_id=self.task_id):
            candidate=value.get('candidate_id','working')
            if candidate!=self.candidate_id:candidates[candidate]={'manifest_id':value['id'],'files':value['files'],'accepted':False}
        result['candidates']=candidates
        return result

    def put(self,job_id,path,content,expected_version):
        context,policy=self._check(job_id)
        p=PurePosixPath(path)
        if (not path or p.is_absolute() or '\\' in path or ':' in path or any(x in {'','.','..'} for x in path.split('/'))):
            raise FrameworkError('draft_path_invalid','Use an exact relative task path')
        raw=content.encode('utf8');sha=hashlib.sha256(raw).hexdigest()
        command={'task_id':self.task_id,'candidate_id':self.candidate_id,'path':path,'sha256':sha,'expected_version':expected_version}
        with store.transaction(self.conn):
            require_job(self.conn,job_id,publish=True)
            old=[v for v in store.values(self.conn,'draft_files',task_id=self.task_id) if v['job_id']==job_id and v['path']==path and v.get('candidate_id','working')==self.candidate_id]
            if old:
                if old[0]['command']!=command:raise FrameworkError('idempotency_conflict','Original file write differs')
                manifests=[v for v in store.values(self.conn,'draft_manifests',task_id=self.task_id) if v.get('write_id')==old[0]['id']]
                return {'file_version':old[0]['id'],'manifest_id':manifests[0]['id'],'sha256':sha,'path':path,'accepted':False}
            files=dict(self.list()['files'])
            if any(k.casefold()==path.casefold() and k!=path for k in files):
                raise FrameworkError('draft_path_invalid','Case-colliding draft paths are ambiguous')
            if files.get(path)!=expected_version:raise FrameworkError('stale_snapshot','Draft version changed')
            if expected_version and store.get(self.conn,expected_version)['sha256']==sha:
                return {'file_version':expected_version,'manifest_id':self.list()['manifest_id'],'sha256':sha,'path':path,'accepted':False}
            from .acquisition import AcquisitionService
            stored=AcquisitionService(self.conn,self.service.root)._usage(context['execution_id'])[2]
            if len(raw)>policy.max_item_bytes or stored+len(raw)>policy.max_storage_bytes:
                raise FrameworkError('resource_capacity_exceeded','Draft storage exceeds the original preparation allowance')
            publish_bytes(self.resources._path(sha),raw)
            resource_id='resource-'+store.digest([sha,['worker','executor'],'text/plain'])[:32]
            value={'resource_id':resource_id,'sha256':sha,'size_bytes':len(raw),'media_type':'text/plain','visibility':['worker','executor'],
                'source':{'kind':'generated_draft','execution_id':context['execution_id'],'task_id':self.task_id,'job_id':job_id},
                'effect_id':None,'scientific_validity':'not_assessed','license_basis':'task_generated','expires_at':None}
            self.conn.execute('INSERT OR IGNORE INTO experiment_resources VALUES(?,?,?)',(resource_id,store.canonical(value),store.now()))
            self.resources.read(resource_id,'worker')
            version=store.put(self.conn,'draft_files',self.plan_id,job_id,{**command,'command':command,'resource_id':resource_id,'accepted':False})
            files[path]=version['id']
            manifest=store.put(self.conn,'draft_manifests',self.plan_id,job_id,{'task_id':self.task_id,'candidate_id':self.candidate_id,'files':files,'write_id':version['id'],'accepted':False})
            return {'file_version':version['id'],'manifest_id':manifest['id'],'sha256':sha,'path':path,'accepted':False}

    def read(self,version_id,offset=0,max_chars=16000):
        version=store.get(self.conn,version_id)
        if not version or version.get('fact_kind')!='draft_files' or version.get('task_id')!=self.task_id:
            raise FrameworkError('draft_scope','File version belongs to another task')
        text=self.resources.read(version['resource_id'],'worker').decode('utf8')
        return {'version_id':version_id,'path':version['path'],'text':text[offset:offset+max_chars],
                'next_offset':offset+max_chars if offset+max_chars<len(text) else None}

    def assemble(self,submission):
        manifest=store.get(self.conn,submission.manifest_id)
        if (not manifest or manifest.get('fact_kind')!='draft_manifests' or manifest.get('task_id')!=self.task_id
                or manifest['plan_version_id']!=self.plan_id):raise FrameworkError('draft_scope','Manifest must bind this exact task and Plan')
        files={}
        for path,version in manifest['files'].items():
            value=self.read(version,0,2**63)
            if value['path']!=path:raise FrameworkError('draft_scope','Manifest path differs from the frozen file')
            files[path]=value['text']
        values=submission.model_dump(mode='json');values.pop('manifest_id')
        return ImplementationBundle.model_validate({**values,'files':files,'analysis_definition':None})
