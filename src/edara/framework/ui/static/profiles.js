import {experimentProfileFields} from './experiment_profiles.js';
import {h,replace,button,field,card,notice,empty,details,pill,openDrawer,toast} from './dom.js';
import {request,post,uid} from './api.js';
const canonicalTiers=[
  ['fast_extract','快速抽取与核验 (fast_extract)'],
  ['author_reasoning','作者深度推理 (author_reasoning)'],
  ['arbiter','仲裁与终审 (arbiter)'],
];
const LEGACY_KEYS=['policy_model_config','audit_model_config','topic_model_config','p2_critic_model_config','p2_model_config','p3_editor_model_config','p3_reviewer_model_config','coverage_model_config','supplement_admission_model_config','review_arbiter_model_config','portfolio_review_model_config','experiment_plan_model_config','result_assessment_model_config','study_synthesis_model_config','implementation_model_config','implementation_verifier_model_config','reference_analyst_model_config','p4b_generator_model_config','p4b_judge_model_config','author_model_config','fast_extract_model_config','verifier_model_config','review_model_configs','standby_review_model_configs'];
function resolveLegacyTo4Tier(roles){
  const r=roles||{};
  const first=(...keys)=>keys.map(k=>r[k]).find(v=>typeof v==='string'?Boolean(v):Array.isArray(v)&&v.length);
  return {
    fast_extract:first('fast_extract','fast_extract_model_config','coverage_model_config','supplement_admission_model_config','p2_critic_model_config','audit_model_config','verifier_model_config','reference_analyst_model_config','implementation_verifier_model_config')||'',
    author_reasoning:first('author_reasoning','author_model_config','topic_model_config','p2_model_config','p3_editor_model_config','experiment_plan_model_config','policy_model_config','implementation_model_config','result_assessment_model_config','study_synthesis_model_config','p4b_generator_model_config')||'',
    review_panel:first('review_panel','review_model_configs')||(r.p3_reviewer_model_config?[r.p3_reviewer_model_config]:[]),
    standby_review_panel:first('standby_review_panel','standby_review_model_configs')||[],
    arbiter:first('arbiter','review_arbiter_model_config','portfolio_review_model_config','p4b_judge_model_config')||'',
  };
}
const blankModel=()=>({profile_id:'',account_id:'',rate_group:'',base_url:'',model:'',credential_env:'',model_family:'',context_window:null,max_output_tokens:null,context_margin:4096,capability_source:'',capability_verified:false,capability_basis:'endpoint',pricing:{version:'',input_microusd_per_million:null,output_microusd_per_million:null,cached_input_microusd_per_million:null,source_url:'',checked_on:'',verified:false},parameters:{}});
function inputFields(object,entries,change){return entries.map(([name,title,type='text'])=>{const input=h('input',{type,value:object[name]??'','aria-label':title});input.oninput=()=>{object[name]=type==='number'?(input.value===''?null:Number(input.value)):input.value;change();};return field(title,input);});}
function checked(object,key,title,change){const input=h('input',{type:'checkbox',checked:object[key]});input.onchange=()=>{object[key]=input.checked;change();};return h('label',{class:'check'},input,title);}
export async function profileView(ctx){const [models,executions]=await Promise.all([request('/api/model-profiles',{signal:ctx.signal}),request('/api/execution-profiles',{signal:ctx.signal})]);const panel=h('div',{},notice('配置校验只检查结构、能力声明、价格和环境变量是否存在；不会发起模型请求。已启动执行继续使用原冻结配置。'),h('div',{class:'section-head'},h('h2',{},'模型配置'),button('新建模型配置',()=>editModel(null,models.writable,()=>ctx.refresh()),{class:'button primary',disabled:!models.writable,'data-testid':'new-model-profile'})));
  if(!models.writable)panel.append(notice('未配置可写 data root，模型配置只能查看。','warning'));
  for(const model of (models.profiles||[]).filter(x=>x.current!==false))panel.append(card(h('div',{class:'row spread'},h('h3',{},model.profile_id),h('span',{class:'pill '+(model.validation?.ready?'good':'warn')},model.validation?.ready?'静态配置就绪':'配置待补齐')),h('p',{class:'muted small'},model.payload.model+' · '+model.payload.model_family),h('p',{class:'small'},'凭据引用：'+model.payload.credential_env),button('查看 / 编辑新版本',()=>editModel(model,models.writable,()=>ctx.refresh()),{'data-testid':'edit-model-profile'}),details('版本与静态检查',{version_id:model.version_id,validation:model.validation})));
  if(!models.profiles?.length)panel.append(empty('尚无模型配置','填写模型参数与环境变量名称；不要粘贴 API 密钥。'));
  panel.append(h('div',{class:'section-head'},h('h2',{},'执行配置'),button('新建执行配置',()=>editExecution(null,models.profiles||[],executions.writable,()=>ctx.refresh()),{class:'button primary',disabled:!executions.writable,'data-testid':'new-execution-profile'})));
  for(const profile of (executions.profiles||[]).filter(x=>x.current!==false)){
    const execProf=profile.payload.execution_profile||profile.payload.research_tree?.execution_profile;
    panel.append(card(h('div',{class:'row spread'},h('h3',{},profile.profile_id),h('div',{class:'row'},execProf?h('span',{class:'pill blue'},execProf):null,h('span',{class:'pill'},profile.payload.mode))),h('p',{class:'muted small'},'此配置引用固定模型版本，后续编辑不会改变旧执行。'),profile.payload.research_tree?h('p',{'data-testid':'profile-completion-target'},'推进终点：'+(profile.payload.research_tree.completion_target==='plan_reviewed'?'实验计划独立评审通过':profile.payload.research_tree.completion_target==='plan_delivered'?'完整计划交付，单独报告评审资格':'准备完成')):null,profile.payload.evidence_search_policy?h('p',{'data-testid':'profile-evidence-search'},profile.payload.evidence_search_policy==='idea-first-evidence/v3'?'证据检索：候选草稿、实际依赖补证与独立审核（v3）':profile.payload.evidence_search_policy==='topic-core-first-atom/v2'?'证据检索：Topic核心集合与逐原子评估（历史 v2）':'证据检索：引用闭包补搜（冻结历史v1）'):null,button('查看 / 编辑组合',()=>editExecution(profile,models.profiles||[],executions.writable,()=>ctx.refresh())),details('各用途就绪状态',profile.validation)));
  }
  return panel;
}
export function profileForm(title,path,record,payload,fields,writable,onSaved){let validated=false;const id=h('input',{value:record?.profile_id||payload.profile_id||'','aria-label':'配置名称',disabled:!!record});const messages=h('div');const save=button('保存配置新版本',async event=>{const control=event.currentTarget;if(!validated)return;control.disabled=true;try{await post(path,{profile_id:id.value.trim(),payload,expected_version:record?.version_id||null,idempotency_key:uid()});replace(messages,notice('配置版本已保存；没有发起模型调用。'));toast('配置已保存');onSaved();}catch(error){replace(messages,notice(error.status===409?'配置已在别处变化。当前填写内容已保留，请重新读取最新版本后合并。':error.message,'error'));control.disabled=false;}},{class:'button primary',disabled:true,'data-testid':'save-profile'});const changed=()=>{validated=false;save.disabled=true;};
  const validate=button('静态校验（不调用模型）',async event=>{const control=event.currentTarget;const invalid=Array.from(host.querySelectorAll('input,textarea,select')).find(input=>!input.checkValidity());if(invalid){invalid.reportValidity();return;}control.disabled=true;try{if(Object.hasOwn(payload,'profile_id'))payload.profile_id=id.value.trim();const result=await post(path+'/validate',{payload});validated=!!result.valid;save.disabled=!validated||!writable||!id.value.trim();replace(messages,notice(result.valid?(result.ready?'结构合法，静态配置已就绪。':'结构合法，但运行资源尚未齐备；可保存配置。'):'配置未通过结构校验。',result.valid?'':'warning'),...(result.errors||[]).map(e=>h('p',{class:'small'},(e.field?e.field+'：':'')+e.message)),result.credential?h('p',{'data-testid':'credential-readiness',class:'small'},'凭据环境变量：'+(result.credential.configured?'已配置（不显示值）':'尚未配置')):null,details('校验细节（零网络）',result));}catch(error){replace(messages,notice(error.message,'error'));}finally{control.disabled=false;}},{disabled:!writable,'data-testid':'validate-profile'});id.oninput=changed;const host=h('div',{},field('配置名称',id),...fields(changed),h('div',{class:'form-actions'},validate,save),messages);if(!writable){host.querySelectorAll('input,textarea,select').forEach(x=>x.disabled=true);host.prepend(notice('没有可写 data root；当前为只读。'));}openDrawer(title,host);}
export function editModel(record,writable,onSaved){const payload=record?structuredClone(record.payload):blankModel();payload.pricing||={};payload.parameters||={};profileForm('模型配置 · 静态编辑','/api/model-profiles',record,payload,change=>[
  notice('只填写凭据环境变量名称，例如 PROVIDER_API_KEY。界面不会读取或展示密钥值。'),
  ...inputFields(payload,[['model','模型名称'],['base_url','API 基础地址','url'],['credential_env','凭据环境变量名称'],['model_family','模型家族'],['account_id','账户引用'],['rate_group','限流分组'],['context_window','上下文窗口（token）','number'],['max_output_tokens','最大输出（token）','number'],['context_margin','上下文预留（token）','number'],['capability_source','能力声明来源']],change),
  checked(payload,'capability_verified','我已核对模型能力声明',change),
  h('h3',{},'价格声明（microUSD / 百万 token）'),
  ...inputFields(payload.pricing,[['version','价格版本'],['input_microusd_per_million','输入价格','number'],['output_microusd_per_million','输出价格','number'],['cached_input_microusd_per_million','缓存输入价格','number'],['source_url','价格来源地址','url'],['checked_on','价格核对日期','date']],change),checked(payload.pricing,'verified','我已核对价格声明',change),
  (()=>{const input=h('textarea',{class:'code',value:JSON.stringify(payload.parameters,null,2),'aria-label':'高级 provider parameters'});input.oninput=()=>{try{payload.parameters=JSON.parse(input.value);input.setCustomValidity('');}catch{input.setCustomValidity('请输入有效 JSON');}change();};return h('details',{class:'disclosure'},h('summary',{},'高级 provider parameters'),field('参数 JSON',input,'只用于 provider 参数；不要填写任何密钥。'));})()
],writable,onSaved);}
function editExecution(record,models,writable,onSaved){
  const payload=record?structuredClone(record.payload):{mode:'live',execution_profile:'tree_research',roles:{},settings:{},evidence_search_policy:'idea-first-evidence/v3',authorization_scope:'research_plan',research_tree:{protocol:'tree-pipeline/v2',execution_profile:'tree_research',completion_target:'plan_reviewed'}};
  payload.roles||={};payload.settings||={};
  const legacyEntries=Object.fromEntries(Object.entries(payload.roles).filter(([k])=>LEGACY_KEYS.includes(k)));
  const resolvedTiers=resolveLegacyTo4Tier(payload.roles);
  profileForm('执行配置 · 四层能力路由','/api/execution-profiles',record,payload,change=>{
    const mode=h('select',{'aria-label':'执行模式'},h('option',{value:'live'},'Live · 实际模型'),h('option',{value:'fake'},'Fake · 离线夹具'));
    mode.value=payload.mode;mode.onchange=()=>{payload.mode=mode.value;change();};
    const execProfile=h('select',{'aria-label':'执行流配置','data-testid':'profile-execution-profile'},
      h('option',{value:'tree_research'},'tree_research · 树形回溯研究（推荐）'),
      h('option',{value:'linear_fast'},'linear_fast · 线性快速通道'),
      h('option',{value:'rsi_closed_loop'},'rsi_closed_loop · 闭环自进化研究（待开发）'));
    execProfile.value=payload.execution_profile||payload.research_tree?.execution_profile||'tree_research';
    execProfile.onchange=()=>{
      payload.execution_profile=execProfile.value;
      if(payload.research_tree&&payload.research_tree.protocol==='tree-pipeline/v2')payload.research_tree.execution_profile=execProfile.value;
      change();
    };
    const evidenceSearch=h('select',{'aria-label':'证据检索策略'},h('option',{value:''},'历史未声明'),h('option',{value:'topic-first-atom/v1',disabled:record?.payload?.evidence_search_policy!=='topic-first-atom/v1'},'冻结历史v1 · 引用闭包补搜'),h('option',{value:'topic-core-first-atom/v2'},'历史 v2 · 全核心探索'),h('option',{value:'idea-first-evidence/v3'},'v3 · 候选草稿与实际依赖补证'));
    evidenceSearch.value=payload.evidence_search_policy||'';
    evidenceSearch.onchange=()=>{if(evidenceSearch.value)payload.evidence_search_policy=evidenceSearch.value;else delete payload.evidence_search_policy;change();};
    const ensureCanonicalRoles=()=>{
      const next={};
      for(const [k] of canonicalTiers){if(resolvedTiers[k])next[k]=resolvedTiers[k];}
      if(Array.isArray(resolvedTiers.review_panel)&&resolvedTiers.review_panel.length)next.review_panel=resolvedTiers.review_panel;
      if(Array.isArray(resolvedTiers.standby_review_panel)&&resolvedTiers.standby_review_panel.length)next.standby_review_panel=resolvedTiers.standby_review_panel;
      payload.roles=next;
    };
    const choose=(name,title,index)=>{
      const current=index===undefined?resolvedTiers[name]:(resolvedTiers[name]||[])[index];
      const select=h('select',{'aria-label':title},h('option',{value:''},'暂未配置'),...models.map(p=>h('option',{value:p.version_id},p.profile_id+' · '+p.payload.model+' · '+p.version_id.slice(-8))));
      select.value=current||'';
      select.onchange=()=>{
        if(index===undefined){resolvedTiers[name]=select.value||'';}
        else{
          const list=[...(resolvedTiers[name]||['','',''])];
          list[index]=select.value;
          while(list.length&&!list.at(-1))list.pop();
          resolvedTiers[name]=list;
        }
        ensureCanonicalRoles();
        change();
      };
      return field(title,select);
    };
    return [
      notice('统一四层能力路由（tree-pipeline/v2）：fast_extract 负责文献抽取与核验，author_reasoning 负责研究推理与方案撰写，review_panel（1/3 异构家族槽位）独立盲审，arbiter 可选仲裁。'),
      field('模式',mode),
      field('执行流配置 (execution_profile)',execProfile),
      field('证据检索策略',evidenceSearch),
      Object.keys(legacyEntries).length?details('历史 14 角色配置映射摘要（只读）',legacyEntries):null,
      ...canonicalTiers.map(([name,title])=>choose(name,title)),
      h('h3',{},'独立评审团槽位 (review_panel · 1 或 3 席)'),
      ...[0,1,2].map(i=>choose('review_panel','Review Panel '+(i+1),i)),
      h('details',{class:'disclosure'},h('summary',{},'可选备用评审面板 (standby_review_panel)'),...[0,1,2].map(i=>choose('standby_review_panel','Standby Reviewer '+(i+1),i))),
      ...inputFields(payload.settings,[['supplement_source','检索来源'],['min_papers','最少论文参考值','number'],['max_papers','最多论文参考值','number']],change),
      ...experimentProfileFields(payload,change,models),
    ];
  },writable,onSaved);
}
