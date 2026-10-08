"""Synthetic waiting ports for the actual batch child-process lifecycle test."""
from pathlib import Path
import time
from edara.agent import runtime
from edara.agent.cooperative_pause import check_pause
import runtime_fixture


def install():
    def build_ports(store, workspace, config, context):
        result=runtime_fixture.build_ports(store,workspace,config,context)
        marker=Path(store.run_dir)/'fake-port-ready'
        if marker.exists():marker=marker.with_name('fake-resume-ready')
        policy=result[1]
        def waiting(*args,**kwargs):
            marker.write_text('Only fake ports; no HTTP request.')
            while True:
                check_pause()
                time.sleep(.05)
        policy.transport.obtain=waiting
        return result
    runtime.build_live_ports=build_ports


def ready_configuration(config):
    from test_subject_api import _subject_runtime_config
    from test_api_analysis import ContentPort
    from edara.agent.subject_api import SUBJECT_CATALOG_SCHEMA
    setting=_subject_runtime_config()
    setting['identity']=dict(ContentPort.identity)
    setting['ledger_path']=str(Path(config['campaign']['directory']).parent/'run'/'subject-budget.json')
    setting['billing_policy']['pricing'][0].update(model='subject-a',response_model_aliases=['subject-a'])
    config['subject_api']=dict(schema_version=SUBJECT_CATALOG_SCHEMA,ports={'subject-a':setting})
    config['control']['target']='exploratory-experiment'
    config['control']['limits'].update(max_steps=256,max_executor_calls=224)
    return config


def install_ready():
    """Mature native topic-to-design fixture, initialized empty in each worker.

    Only fixture assembly is injected. The real CLI loop, batch processes,
    policy/model journals, Gate validators and boundary determine the result.
    No completed state or successful Review is written directly by this fixture.
    """
    import json
    import hashlib
    from unittest.mock import patch
    import api_research_fixture as api
    from test_api_analysis import native_plan
    from test_agent_stage_boundary import attach_ledger
    from edara.agent import stage_boundary
    from edara.agent.campaign_budget import CampaignLedger
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.proposal_skills import MinimumExperimentDesignSkill
    from edara.agent.research_evidence_skills import build_research_topic_input
    from edara.agent.task_state import CAPSULE_SCHEMA

    def create(path, *, topic_path, config, target, reference_urls=(), until=None):
        source=Path(topic_path).read_bytes()
        store=api.open_store(path,source_manifest=dict(runtime_schema='edara.agent-runtime/v1',package_sources=runtime.package_sources()))
        (Path(path)/'inputs').mkdir()
        (Path(path)/'inputs/topic.md').write_bytes(source)
        original=api.initialize_task
        def initialize(store,root):
            root['config_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
            from edara.agent.runtime_config import model_authorization
            root['budget_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(model_authorization(config))).as_dict()
            spec=MinimumExperimentDesignSkill(None,api.native.p.FakeProposer(),composite='v2').skill_spec
            root['skill_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes([spec])).as_dict()
            return original(store,root)
        original_payload=api.native.c.f.payload
        def payload(store,**kwargs):
            root=original_payload(store,**kwargs)
            topic=build_research_topic_input(topic=source.decode().strip().splitlines()[0].lstrip('# '),
                intent=config['research']['intent'],source_id='captured-topic',source_sha256=hashlib.sha256(source).hexdigest(),source_text=source.decode().strip())
            root['initial_input_capsules']=[store.put_object('research_artifact',topic).as_dict()]
            root['objective']=topic['topic']
            return root
        with patch.object(api,'initialize_task',initialize),patch.object(api,'plan',native_plan),patch.object(api.native.c.f,'payload',payload):
            loop,policy,subject,_=api.setup(store,Path(path)/'unused-compiler')
        ledger=CampaignLedger(config['campaign'],scope_id=store.run_id)
        attach_ledger(loop,policy,ledger)
        stage_boundary.arm(store,created_at=api.NOW)
        return runtime.Runtime(store,loop,policy,loop.research_context,subject)
    runtime.create_run=create
