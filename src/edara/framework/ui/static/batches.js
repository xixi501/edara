import {h,replace,button,field,notice,empty,card,details,pill,money,toast,openDrawer,closeDrawer} from './dom.js';
import {request,post,uid} from './api.js';
import {navigate} from './nav.js';

const targetName=target=>target==='plan_reviewed'?'实验计划独立评审通过':target==='plan_delivered'?'完整计划交付（单独报告评审资格）':'准备完成';
const statuses={queued:'排队',starting:'启动中',running:'推进中',draining:'停止派发中',waiting:'等待',paused:'暂停',stopped:'已停止',completed:'已完成',plan_reviewed:'计划评审已完成',plan_delivered:'完整计划已交付',preparation_ready:'准备完成',inconclusive:'未得结论',failed:'需处理'};

export async function batchesView(ctx){
  const response=await request('/api/batches',{signal:ctx.signal});
  const panel=h('div',{},h('section',{class:'card hero'},h('h2',{},'跨课题批次'),
    h('p',{class:'muted'},'不同课题并行，每个课题沿一条研究路径推进。首条路线达到该课题的冻结目标即停。'),
    button('创建批次',()=>createBatch(ctx),{class:'button primary',disabled:!response.writable,'data-testid':'create-batch'})));
  if(!(response.batches||[]).length)panel.append(empty('尚无批次','显式选择课题、配置和固定预算后创建；已有暂停课题不会自动加入。'));
  for(const batch of response.batches||[]){
    const rows=h('div',{'data-testid':'batch-entries'});
    for(const entry of batch.entries||[]){
      const budget=entry.budget||{},status=entry.status,target=entry.completion_target||'preparation_ready';
      const control=action=>async()=>{try{await post('/api/batches/'+encodeURIComponent(batch.batch_id)+'/entries/'+encodeURIComponent(entry.entry_id)+'/control',
        {action,idempotency_key:uid(),reason:'User requested '+action+' for this batch entry'});await ctx.refresh();}catch(error){toast(error.message);}};
      rows.append(card(h('div',{class:'row spread'},h('h3',{},entry.title||entry.entry_id),pill(statuses[status]||status)),
        h('p',{'data-testid':'batch-entry-target'},'停止目标：'+targetName(target)),
        h('p',{class:'small'},'阶段：'+(entry.stage||'待推进')+' · 当前分支：'+(entry.current_branch_id||'尚未选择')),
        (entry.pending_user_requests||[]).length?details('等待你的决定',entry.pending_user_requests):null,
        entry.waiting_details?details('等待信息',entry.waiting_details):null,
        h('p',{class:'small'},'完整交付：'+(entry.delivery_verified?'已核对':'尚未完成')+' · 科学评审：'+(entry.plan_reviewed_verified?'通过':'未通过或未完成')),
        entry.wait_reason?notice('等待：'+(typeof entry.wait_reason==='string'?entry.wait_reason:JSON.stringify(entry.wait_reason))):null,
        h('p',{class:'muted small'},'上限 '+money(budget.limit_microusd??entry.allocation_microusd??0)+' · 已结算 '+money(budget.settled_cost_microusd||0)+
          ' · 占用 '+money(budget.outstanding_hold_microusd||0)+' · 未知占用 '+money(budget.unknown_hold_microusd||0)),
        h('div',{class:'row'},button('进入研究树',()=>navigate('process',{run:entry.run_id,tab:'evidence'}),{'data-testid':'batch-open-topic'}),
          ['queued','starting','running'].includes(status)?button('暂停此课题',control('pause')):null,
          ['paused','waiting'].includes(status)?button('继续此课题',control('resume')):null,
          ['queued','starting','running','waiting','paused','failed'].includes(status)?button('停止此课题',control('stop')):null),
        entry.scientific_qualification?h('p',{'data-testid':'batch-entry-qualification',class:'small'},'交付资格：'+(entry.scientific_qualification.qualification||'未确定')+' · 独立评审 '+(entry.scientific_qualification.completed_reviewers??0)+'/'+(entry.scientific_qualification.required_reviewers??'?')+' · '+(entry.goal_verified?'当前目标证据有效':'请查看目标证据')):null,
        (entry.deliverables||[]).length?details(target.startsWith('plan_')?'计划与评审交付物':'准备交付物',entry.deliverables):null,
        details('固定配置与执行记录',{completion_target:target,configuration_sha256:entry.configuration_sha256,execution_id:entry.execution_id,final_version_id:entry.final_version_id,final_conclusion_id:entry.final_conclusion_id,completion_execution_id:entry.completion_execution_id,completion_origin:entry.completion_origin,timing:entry.timing})));
    }
    panel.append(h('section',{class:'section','data-testid':'batch-card'},h('h2',{},batch.batch_id),
      h('p',{class:'muted'},'最多 '+batch.max_active_topics+' 个活跃课题 · 授权总额 '+money(batch.authorized_total_microusd||0)),rows));
  }
  return panel;
}

async function createBatch(ctx){
  try{
    const [topics,profiles]=await Promise.all([request('/api/runs'),request('/api/execution-profiles')]);
    const choices=(profiles.profiles||[]).filter(p=>['research_plan','research_preparation'].includes(p.payload?.authorization_scope));
    const selected=new Map(),name=h('input',{value:'batch-'+Date.now(),'aria-label':'批次名称'}),
      total=h('input',{type:'number',min:'0',step:'0.01',value:'0','aria-label':'批次授权总额 USD'}),
      concurrent=h('input',{type:'number',min:'1',step:'1',value:'2','aria-label':'最大活跃课题数'}),
      accounts=h('textarea',{rows:4,'aria-label':'共享账号配置',placeholder:'[{"account_id":"...","base_url":"...","credential_env":"...","capacity":1}]'}),
      resources=h('textarea',{rows:3,'aria-label':'共享计算资源配置',placeholder:'[{"resource_id":"...","kind":"engine","identity":"...","capacity":1}]'}),
      message=h('div'),shared=h('div'),form=h('div',{},field('批次名称',name),field('授权总额（USD）',total),field('最大活跃课题数',concurrent));
    let preview=null,submit;
    const invalidate=()=>{preview=null;if(submit)submit.disabled=true;replace(shared);};
    for(const input of [name,total,concurrent,accounts,resources])input.oninput=invalidate;
    for(const topic of topics.runs||[]){
      const check=h('input',{type:'checkbox','aria-label':'加入批次 '+(topic.topic||topic.run_id)}),
        budget=h('input',{type:'number',min:'0',step:'0.01',value:'0','aria-label':'课题预算 '+topic.run_id}),
        profile=h('select',{'aria-label':'课题配置 '+topic.run_id},h('option',{value:''},'选择研究停止目标配置'),
          ...choices.map(p=>h('option',{value:p.version_id},p.profile_id+' · '+targetName(p.payload.research_tree?.completion_target)+' · '+p.payload.mode)));
      const save=()=>{if(check.checked)selected.set(topic.run_id,{topic,budget,profile});else selected.delete(topic.run_id);invalidate();};
      check.onchange=save;budget.oninput=save;profile.onchange=save;
      form.append(card(h('label',{class:'check'},check,topic.topic||topic.run_id),field('固定课题预算（USD）',budget),field('执行配置',profile)));
    }
    const inputs=()=>{
      const entries=[...selected].map(([run_id,item])=>{const profile=choices.find(p=>p.version_id===item.profile.value);
          if(!profile)throw new Error('每个所选课题需要明确停止目标的执行配置。');
          return {entry_id:run_id,run_id,allocation_microusd:Math.round(Number(item.budget.value)*1e6),mode:profile.payload.mode,execution_profile_version:profile.version_id};});
        if(!entries.length)throw new Error('请显式选择至少一个课题。');
        const authorized=Math.round(Number(total.value)*1e6);
        if(entries.some(e=>e.allocation_microusd<=0)||entries.reduce((n,e)=>n+e.allocation_microusd,0)>authorized)throw new Error('各课题固定预算之和必须不超过授权总额。');
      return {batch_id:name.value.trim(),authorized_total_microusd:authorized,max_active_topics:Number(concurrent.value),entries,
        accounts:accounts.value.trim()?JSON.parse(accounts.value):null,resources:resources.value.trim()?JSON.parse(resources.value):null};
    };
    const previewButton=button('读取配置中的共享资源',async()=>{
      try{
        const value=inputs(),key=JSON.stringify(value);
        const result=await post('/api/batches/preview',{...value,idempotency_key:'preview:'+value.batch_id});
        if(JSON.stringify(inputs())!==key)return;
        preview={key,...result};replace(shared,h('h3',{},'停止目标与共享容量'));
        for(const entry of preview.entries||[])shared.append(h('p',{'data-testid':'batch-preview-target'},entry.entry_id+'：'+targetName(entry.completion_target)));
        for(const [kind,items]of [['账号',preview.accounts],['资源',preview.resources]])for(const identity of new Set(items.map(item=>item.account_id||item.resource_id))){
          const group=items.filter(item=>(item.account_id||item.resource_id)===identity),input=h('input',{type:'number',min:'1',step:'1',value:group[0].capacity,'aria-label':kind+'容量 '+identity});
          input.oninput=()=>{for(const item of group)item.capacity=Number(input.value);};
          shared.append(field(kind+' · '+identity,input),h('p',{class:'muted small'},group.map(item=>item.base_url||item.identity).join(' · ')));
        }
        if(!preview.accounts.length&&!preview.resources.length)shared.append(h('p',{class:'muted'},'所选配置没有需要共享排队的账号或计算资源。计划评审目标不要求Docker环境。'));
        for(const issue of preview.unresolved||[])shared.append(notice(issue.message,'warning'));
        replace(message);submit.disabled=false;
      }catch(error){replace(message,notice(error.message,'warning'));}
    },{'data-testid':'preview-batch'});
    submit=button('创建并启动所选批次',async()=>{
      try{
        const value=inputs();if(!preview||JSON.stringify(value)!==preview.key)throw new Error('请读取当前所选配置的共享资源。');
        submit.disabled=true;
        await post('/api/batches',{...value,idempotency_key:uid(),accounts:preview.accounts,resources:preview.resources});
        closeDrawer();await ctx.refresh();
      }catch(error){replace(message,notice(error.message,'warning'));submit.disabled=false;}
    },{class:'button primary','data-testid':'submit-batch',disabled:true});
    const advanced=h('details',{},h('summary',{},'高级：自定义共享身份映射'),field('共享账号完整配置（JSON）',accounts),field('共享资源完整配置（JSON）',resources));
    form.append(notice('先验证单课题，再使用固定课题清单进行并行比较。各课题按所选配置的停止目标推进；预算静态分配，不自动挪用，现有课题额度必须与所填上限一致。共享账号和计算资源按同一身份排队。'),
      advanced,previewButton,shared,message,submit);
    openDrawer('创建批次',form);
  }catch(error){toast(error.message);}
}
