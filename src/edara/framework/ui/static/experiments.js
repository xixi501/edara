import {$,h,replace,button,card,field,notice,empty,details,label,pill,short,table,openDrawer,toast,permission,actionButton,errorView} from './dom.js';
import {request,post,root,uid} from './api.js';
import {state} from './state.js';
import {navigate} from './nav.js';

const actions={authorize_preparation:'授权自主准备',authorize_experiments:'授权计划阶段',prepare_resources:'准备已授权资源',implement_experiment:'生成实现与独立参考程序',verify_implementation:'核验实现',execute_experiment:'预览并执行实验',analyze_result:'分析并独立复算原始结果',handoff_writing:'交接写作材料'};
const display=version=>version.payload?.title||version.payload?.objective||version.payload?.hypothesis||label(version.kind);
function eligibleActions(snapshot,names,identity){return (snapshot.ui_actions||[]).filter(a=>names.includes(a.action)&&(!identity||Object.values(a.refs||{}).includes(identity)));}
function commandButtons(ctx,snapshot,names,identity){const available=eligibleActions(snapshot,names,identity);return h('div',{class:'row'},...available.map(action=>actionButton(actions[action.action]||action.action,action,()=>commandDialog(ctx,action),{'data-testid':'experiment-action-'+action.action})));}
const dimensions=(plan,execution,result,conclusion)=>h('div',{class:'experiment-dimensions','data-testid':'experiment-dimensions'},...[
  ['设计资格',plan],['执行事实',execution],['分析核验',result],['科学结论',conclusion]
].map(([title,value])=>h('div',{},h('small',{class:'muted'},title),h('strong',{},value))));

export async function experimentSection(ctx,area){
  const snapshot=await ctx.get('/experiment-state');if(!ctx.current())return h('div');
  const hasRealActivity=Boolean(
    (snapshot.preparations||[]).length
    ||(snapshot.preparation_tasks||[]).length
    ||(snapshot.resources||[]).length
    ||(snapshot.resource_requests||[]).length
    ||(snapshot.implementations||[]).length
    ||(snapshot.validations||[]).length
    ||(snapshot.results||[]).length
    ||(snapshot.handoffs||[]).length
    ||(snapshot.ui_actions||[]).some(a=>a.enabled)
  );
  if(area==='reviews'&&!(snapshot.validations||[]).length&&!(snapshot.results||[]).length&&!(snapshot.preparations||[]).length){
    return h('div',{hidden:true});
  }
  if(area==='design'&&!hasRealActivity){
    return h('div',{hidden:true});
  }
  if(area==='runtime'&&!hasRealActivity){
    return h('div',{hidden:true});
  }
  const host=h('section',{class:'section','data-testid':'experiment-section-'+area},h('div',{class:'section-head'},h('h2',{},area==='reviews'?'实验与结果核验':'实验研究')));
  const authorized=(snapshot.mandate?.allowed_artifact_kinds||[]).includes('experiment_plan');
  if(!authorized)host.append(notice('当前研究授权停在 Proposal。可只授权实验计划写作和单人独立评审；不会开放实现或执行。'),commandButtons(ctx,snapshot,['authorize_experiments']));
  if(snapshot.mandate?.preparation_plan_version_id)host.append(notice('已授权系统自主准备材料、环境与实现；真实被试调用和实验仍需单独授权。'));
  for(const prepared of snapshot.preparations||[])host.append(card(h('h3',{},'已保存的实验准备结果'),pill('preparation_ready'),h('p',{},'绑定的计划、资源和环境已验证；使用前会重新核对，当前没有实验执行授权。'),details('准备绑定与报价',{plan_version_id:prepared.plan_version_id,implementation_id:prepared.implementation_id,environment_id:prepared.environment_id,complete_quote_microusd:prepared.complete_quote_microusd,binding_fingerprint:prepared.binding_fingerprint})));
  if(area==='overview'){
    const results=snapshot.results||[],last=results.at(-1),analysis=(snapshot.analyses||[]).filter(a=>a.result_id===last?.id).at(-1),plan=snapshot.plans?.find(p=>p.version_id===last?.plan_version_id)||snapshot.plans?.at(-1);
    host.append(dimensions(plan?label(plan.eligibility?.qualification):'尚无计划',last?label(last.execution_status):'尚未执行',analysis?label(analysis.verification?.status):'尚未复算',last?'待独立结果评估':'尚无实验结论'));
    if(plan)host.append(button('查看实验计划',()=>navigate('design',{version:plan.version_id})));if(last)host.append(button('查看原始结果与核验',()=>resultDrawer(ctx,last.id)));
    for(const handoff of snapshot.handoffs||[])host.append(card(h('h3',{},'写作材料已交接'),notice('writing_ready 只交接经审核材料；尚未生成论文。'),details('交接记录',handoff)));return host;
  }
  if(area==='design'){
    if(!snapshot.plans?.length)host.append(empty('尚无 ExperimentPlan','在实验阶段获得明确授权后，由研究流程创建计划；文本 Proposal 不作为可执行实验计划。'));
    for(const plan of snapshot.plans||[])host.append(card(h('h3',{},display(plan)),pill(plan.eligibility?.qualification),h('p',{class:'muted small'},'精确 Proposal 父链 · '+plan.payload.purpose),button('编辑计划段落',()=>navigate('design',{version:plan.version_id}),{'data-testid':'open-experiment-plan'}),button('查看设计审核',()=>navigate('reviews',{version:plan.version_id})),commandButtons(ctx,snapshot,['authorize_preparation','implement_experiment'],plan.version_id)));
    return host;
  }
  if(area==='reviews'){
    for(const validation of snapshot.validations||[])host.append(card(h('div',{class:'row spread'},h('h3',{},'实现技术核验'),pill(validation.status)),notice('技术核验不授予实验结论的科学有效性。'),details('Smoke / 已知答案检查',validation.checks),details('独立技术审核',validation.technical_review),h('code',{},validation.implementation_id)));
    for(const result of snapshot.results||[])host.append(resultCard(ctx,snapshot,result));
    if(!snapshot.results?.length&&!snapshot.validations?.length)host.append(h('p',{class:'muted'},'尚无实验实现核验或结果。'));return host;
  }
  host.append(commandButtons(ctx,snapshot,['prepare_resources']),h('h3',{},'资源准备'));
  if(snapshot.preparation_tasks?.length)host.append(table(['准备任务','状态','等待原因'],snapshot.preparation_tasks.map(t=>[short(t.task_id),label(t.effective_state),({design:'等待设计细化',external_resources:'等待外部资源',technical:'等待技术处理',unknown:'等待核对原操作'})[t.wait_reason]||'—'])),button('查看原任务与运行控制',()=>navigate('runtime')));
  if(!snapshot.resources?.length)host.append(h('p',{class:'muted small'},'尚无准备完成的资源。资源请求、已准备内容和权限必须分别核对。'));
  else host.append(table(['资源','可见范围','内容绑定'],snapshot.resources.map(r=>[short(r.resource_id),(r.visibility||[]).join('、'),h('code',{},r.sha256||r.content_hash)])));
  for(const request of snapshot.resource_requests||[])host.append(card(h('h3',{},request.purpose||'资源待办'),pill(request.status),details('所需资源与范围',request)));
  for(const implementation of snapshot.implementations||[])host.append(card(h('h3',{},'计划的实现与独立参考程序'),h('code',{},implementation.plan_version_id),details('实现代码（只读）',implementation.implementation),details('独立参考程序（只读）',implementation.reference),commandButtons(ctx,snapshot,['verify_implementation','execute_experiment'],implementation.id)));
  for(const result of snapshot.results||[])host.append(resultCard(ctx,snapshot,result));
  for(const handoff of snapshot.handoffs||[])host.append(card(h('h3',{},'写作交接'),pill(handoff.status),h('p',{class:'muted small'},'未自动生成论文；原实验与审核记录保留。'),details('交接材料',handoff)));
  host.append(commandButtons(ctx,snapshot,['handoff_writing']));return host;
}

function resultCard(ctx,snapshot,result){const analysis=(snapshot.analyses||[]).filter(a=>a.result_id===result.id).at(-1);const plan=snapshot.plans?.find(p=>p.version_id===result.plan_version_id);return h('section',{class:'card','data-testid':'experiment-result-card'},h('h3',{},'原始实验结果'),dimensions(plan?label(plan.eligibility?.qualification):'保留原计划绑定',label(result.execution_status),analysis?label(analysis.verification?.status):'尚未复算',label(result.empirical_acceptance||'not_reviewed')),h('p',{class:'muted small'},'执行成功、两个分析实现一致与科学结论成立是不同事实。'),button('查看原结果、缺失与分析',()=>resultDrawer(ctx,result.id),{'data-testid':'open-experiment-result'}),commandButtons(ctx,snapshot,['analyze_result'],result.id),result.execution_status==='unknown'?notice('原执行结果未知。请在运行控制中处理原 execution；不能重新购买同一实验。','warning'):null);}

async function resultDrawer(ctx,id){openDrawer('原始结果与分析核验',h('p',{class:'loading'},'读取原始记录…'));try{const result=await ctx.get('/experiment-results/'+encodeURIComponent(id));if(!ctx.current())return;replace($('#drawer-content'),h('div',{},pill(result.execution_status),notice('本页只读取已保存的原始结果与独立复算，不执行新的实验。'),details('计划与实际观察单位',{plan_version_id:result.plan_version_id,commitment_id:result.commitment_id,observed_units:result.observed_units,missing_units:result.missing_units,deviations:result.deviations}),details('原始输出与运行事实',result.raw),...(result.analyses||[]).map(analysis=>card(h('h3',{},'分析核验'),pill(analysis.verification?.status),details('预先声明的分析定义',analysis.analysis_spec),details('主分析',analysis.primary),details('独立复算',analysis.reference),details('比较范围、容差与共同假设',analysis.verification))),notice('科学结果评估与研究综合仍需独立 R1 Review，不能将复算一致直接写成有效结论。')));}catch(error){replace($('#drawer-content'),errorView(error,()=>resultDrawer(ctx,id)));}}

async function configurations(ctx,action){const [saved,defaults]=await Promise.all([request('/api/execution-profiles'),request('/api/policy-defaults')]);const purpose=({implement_experiment:'implementation',verify_implementation:'implementation_verifier'})[action]||'experiment';const rows=(saved.profiles||[]).filter(p=>p.current!==false&&(!ctx.data.requires_live_mode||p.payload.mode==='live')).map(p=>({...p,ready:p.validation?.purposes?.[purpose]?.ready??false}));if(defaults.available&&(!ctx.data.requires_live_mode||defaults.mode==='live'))rows.push({version_id:'__startup__',profile_id:'使用启动时配置',payload:{mode:defaults.mode},startup:true});return rows;}

async function commandDialog(ctx,capability){
  const action=capability.action==='authorize_preparation'?'authorize_experiments':capability.action;if(!capability.enabled)return;const preparing=capability.refs?.scope==='preparation';const reason=h('textarea',{'aria-label':'实验动作原因','data-testid':'experiment-command-reason'}),feedback=h('div');
  if(action==='authorize_experiments'){openDrawer(preparing?'明确授权实验准备':'明确授权计划阶段',h('div',{},notice(preparing?'授权系统在所选资源额度内获取材料、搭建隔离环境、生成实现和合成验证；完成后等待实验授权，不运行真实被试或增加预算。':'仅绑定当前合格 Proposal，授权 Plan 写作、单人独立评审和计划收尾；不授权资源准备、实现、验证或实验执行，不增加预算。'),field('授权原因',reason),button(preparing?'确认授权准备阶段':'确认授权计划阶段',async event=>{const control=event.currentTarget;if(reason.value.trim().length<3)return reason.focus();control.disabled=true;try{await post(root(ctx.run)+'/experiment-authorizations',{...capability.refs,mode:ctx.data.requires_live_mode?'live':'fake',budget_microusd:0,idempotency_key:uid(),reason:reason.value,parameters:{}});replace(feedback,notice('授权请求已受理，等待实际回执；没有拨款或启动实验。'));state.refresh?.();}catch(error){replace(feedback,notice(error.message,'error'));control.disabled=false;}},{class:'button primary','data-write':'true','data-testid':'authorize-experiments'}),feedback));return;}
  try{const profiles=await configurations(ctx,action);const select=h('select',{'aria-label':'实验执行配置','data-testid':'experiment-profile'},h('option',{value:''},'选择明确的冻结配置'),...profiles.map(p=>h('option',{value:p.version_id},p.profile_id+(p.ready||p.startup?'':' · 资源尚未齐备'))));const budget=h('input',{type:'number',min:0,step:'0.01',value:'0.10','aria-label':'实验动作预算（美元）'}),resourcesHost=h('div');let resourceIndices=new Set(),preview=null;
    select.onchange=()=>{preview=null;resourceIndices.clear();replace(resourcesHost);const profile=profiles.find(p=>p.version_id===select.value);if(action!=='prepare_resources')return;const grants=profile?.payload.resource_grants||[];if(!grants.length){resourcesHost.append(notice('此配置未提供可选择的资源授权；请先保存精确资源配置。','warning'));return;}for(const [index,grant]of grants.entries()){const checked=h('input',{type:'checkbox','aria-label':'准备资源 '+(index+1)});checked.onchange=()=>checked.checked?resourceIndices.add(index):resourceIndices.delete(index);resourcesHost.append(h('label',{class:'check'},checked,(grant.path||grant.url)+' · '+short(grant.sha256)));}};
    const dispatch=async control=>{const profile=profiles.find(p=>p.version_id===select.value);if(!profile||reason.value.trim().length<3||Number(budget.value)<0){toast('请选择配置、明确原因和预算');return;}const parameters={};if(action==='prepare_resources'){if(!resourceIndices.size){toast('请选择配置已明确授权的资源');return;}parameters.resources=[...resourceIndices].map(index=>{const grant=profile.payload.resource_grants[index];return {...(grant.kind==='local'?{path:grant.path}:{url:grant.url}),expected_sha256:grant.sha256,visibility:grant.visibility,media_type:grant.media_type,max_bytes:grant.max_bytes};});}
      if(action==='implement_experiment'&&capability.refs.scope==='preparation'){control.disabled=true;try{await post(root(ctx.run)+'/policy-runs/start',{mode:profile.payload.mode,execute:true,budget_microusd:Math.round(Number(budget.value)*1e6),allow_new_version:true,idempotency_key:uid(),...(profile.startup?{}:{execution_profile_version:profile.version_id})});replace(feedback,notice('自主准备已受理；系统将在准备完成后等待实验授权。'));state.refresh?.();}catch(error){replace(feedback,notice(error.message,'error'));control.disabled=false;}return;}const body={action,...capability.refs,mode:profile.payload.mode,budget_microusd:Math.round(Number(budget.value)*1e6),idempotency_key:uid(),reason:reason.value,parameters,...(profile.startup?{}:{execution_profile_version:profile.version_id}),...(preview?{expected_preview_fingerprint:preview.binding_fingerprint,expected_snapshot_token:preview.snapshot_token}:{})};control.disabled=true;try{await post(root(ctx.run)+'/experiment-commands',body);replace(feedback,notice('命令已受理。运行、结果与科学审核状态会分别更新；尚未声明成功。'));state.refresh?.();}catch(error){replace(feedback,notice(error.message,'error'));control.disabled=false;}};
    const submit=button(action==='execute_experiment'?'生成只读执行预览':'确认'+(actions[action]||'自主实验准备'),async event=>{const control=event.currentTarget;if(action!=='execute_experiment'){await dispatch(control);return;}const profile=profiles.find(p=>p.version_id===select.value);if(!profile){toast('请选择明确的执行配置');return;}control.disabled=true;try{const refs=capability.refs;preview=await post(root(ctx.run)+'/experiment-previews',{plan_version_id:refs.plan_version_id,expected_plan_head:refs.expected_plan_head,expected_topic_contract_version:refs.expected_topic_contract_version,implementation_id:refs.implementation_id,mandate_version:refs.mandate_version,...(profile.startup?{}:{execution_profile_version:profile.version_id})});replace(feedback,notice(preview.can_execute?'精确版本与技术前提已核验。请确认执行这份冻结计划。':'当前不能执行；没有启动任何实验。',preview.can_execute?'':'warning'),details('执行前检查',preview),button('执行这份冻结计划',event=>dispatch(event.currentTarget),{class:'button primary',disabled:!preview.can_execute,'data-write':'true','data-testid':'execute-preview-confirm'}));}catch(error){replace(feedback,notice(error.message,'error'));}finally{control.disabled=false;}},{class:'button primary','data-write':'true','data-testid':'submit-experiment-command'});
    openDrawer((actions[action]||'自主实验准备'),h('div',{},notice(action==='analyze_result'?'只分析与独立复算同一原始结果，不重新运行实验。':'所有操作使用冻结配置与共享 R2 预算；技术检查不授予科学结论。'),field('执行配置',select),field('动作预算（美元）',budget),field('原因',reason),resourcesHost,submit,feedback));
  }catch(error){toast(error.message);}
}
