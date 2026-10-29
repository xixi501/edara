import {h,field,button,notice,table,short,details,replace} from './dom.js';
import {request,post,uid} from './api.js';

export async function resourceInventoryPanel({runId,executionId=null,resourceRequest=null,onChanged=()=>{},signal=null}){
  const base='/api/runs/'+encodeURIComponent(runId),query=executionId?'?execution_id='+encodeURIComponent(executionId):'';
  const catalog=await request(base+'/resource-inventory'+query,{signal});
  const panel=h('section',{class:'card','data-testid':'resource-inventory'},h('h3',{},'可用资源'));
  const kind={model:'模型 API',compute:'计算环境',material:'材料',environment:'已构建环境'};
  panel.append(notice('目录展示实际登记与授权情况。尚未探测的能力保持未知；保存配置不会自动调用模型或运行实验。'));
  if((catalog.entries||[]).length)panel.append(table(['资源','类型','任务授权','状态'],catalog.entries.map(item=>[
    h('span',{},item.label||item.model||short(item.id),h('small',{class:'muted'},' '+short(item.id))),
    kind[item.kind]||item.kind,item.authorized?'已授权':'未授权',
    item.verification==='verified'?'已验证':item.available?'已配置／未探测':'缺配置或不可用'
  ])));
  else panel.append(notice('目录暂无已登记资源。可先保存模型或执行配置，或由准备 Agent 在授权范围内获取材料。'));
  const needs=resourceRequest?.requirements||[];
  if(needs.length)panel.append(h('h4',{},'当前资源缺口'),...needs.map(need=>h('div',{class:'compact'},
    h('p',{},need.reason),details((kind[need.kind]||need.kind)+' · 至少 '+need.count+' 项',{
      最低能力:need.minimum||{},不同模型身份:!!need.distinct_models,需要实际验证:!!need.require_verified,可选方向:need.alternatives||[]
    }))));
  if(!executionId||!resourceRequest||resourceRequest.answered||!needs.length)return panel;
  const profiles=await request('/api/execution-profiles',{signal});
  const select=h('select',{'aria-label':'补充资源使用的配置版本'},h('option',{value:''},'选择已保存的执行配置'));
  for(const profile of profiles.profiles||[])select.append(h('option',{value:profile.version_id},profile.profile_id+' · '+short(profile.version_id)));
  const reason=h('input',{value:'补充所需资源并继续当前准备任务','aria-label':'补充资源原因'}),result=h('div');
  let key=uid();select.onchange=()=>{key=uid();replace(result);};
  const state=catalog.execution||{};
  const supply=button('补充并继续',async()=>{
    if(!select.value){replace(result,notice('请先选择保存了所需资源的配置。','warning'));return;}
    supply.disabled=true;
    try{
      const value=await post(base+'/research-requests/'+encodeURIComponent(resourceRequest.request_id)+'/resources',{
        execution_id:executionId,execution_profile_version:select.value,
        expected_revision:catalog.resource_binding_revision||0,expected_control_revision:state.control_revision,
        expected_mandate_version:resourceRequest.expected_mandate_version??null,
        idempotency_key:key,reason:reason.value,actor:'user'
      });
      replace(result,notice(value.status==='needs_validation'&&value.resumed?'资源配置已保存，正在原任务预算内验证；尚未宣布需求满足。':value.resumed?'资源已验证，关联准备任务已继续。':value.can_continue?'资源已满足，任务当前控制状态未允许继续。':'部分资源已保存，仍需补充剩余缺口。'),
        value.remaining?.length?details('尚未满足',value.remaining):null);
      await onChanged(value);
    }finally{supply.disabled=state.desired_control!=='run'||!['waiting','queued'].includes(state.status);}
  },{class:'button primary',disabled:state.desired_control!=='run'||!['waiting','queued'].includes(state.status),'data-testid':'supply-resources-and-continue'});
  let revisionKey=uid();
  const revise=button('选择调整方案',async()=>{
    revise.disabled=true;
    try{
      await post(base+'/research-requests/'+encodeURIComponent(resourceRequest.request_id)+'/responses',{
        expected_mandate_version:resourceRequest.expected_mandate_version??null,idempotency_key:revisionKey,
        answer:{resolution:'revise_plan',reason:reason.value},actor:'user'});
      replace(result,notice('已保存调整方案的选择；科学版本尚未修改，后续仍需独立评审。'));
      await post(base+'/executions/'+encodeURIComponent(executionId)+'/controls',{
        action:'resume',expected_control_revision:state.control_revision,idempotency_key:revisionKey+':resume',
        reason:'用户选择调整方案，继续关联准备任务',actor:'user'});
      await onChanged({resolution:'revise_plan'});
    }catch(error){replace(result,notice('选择可能已保存，请核对待办与运行控制。'+error.message,'warning'));throw error;}
    finally{revise.disabled=state.desired_control!=='run'||!['waiting','queued'].includes(state.status);}
  },{disabled:state.desired_control!=='run'||!['waiting','queued'].includes(state.status),'data-testid':'choose-resource-plan-revision'});
  panel.append(field('选择资源配置',select),field('原因',reason),notice('补充资源只应用到关联任务，不增加预算。选择调整方案会交给系统生成新版本并独立评审。'),h('div',{class:'form-actions'},supply,revise),result);
  return panel;
}
