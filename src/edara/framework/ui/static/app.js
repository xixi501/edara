import {$,h,replace,button,field,notice,empty,details,label,pill,money,openDrawer,closeDrawer,toast,errorView} from './dom.js';
import {request,post,root,uid,human,RequestScope,PageReads,sameData} from './api.js';
import {state,restoreScroll,rememberScroll,commands,drafts} from './state.js';
import {pages,parseRoute,navigate} from './nav.js';
import * as views from './views.js';
import {profileView} from './profiles.js';
import {resourcesView} from './resources.js';
import {batchesView} from './batches.js';

const writeLocks=new WeakMap();function lockWrites(value){for(const element of document.querySelectorAll('[data-write]')){if(value){if(!writeLocks.has(element))writeLocks.set(element,element.disabled);element.disabled=true;}else if(writeLocks.has(element)){element.disabled=writeLocks.get(element);writeLocks.delete(element);}}}
const scope=new RequestScope();let timer,capabilities={},polling=false,rendered=null,routeController=new AbortController();
const renders={overview:views.overview,candidates:views.candidates,design:views.design,reviews:views.reviews,runtime:views.runtime,profiles:profileView,resources:resourcesView,batches:batchesView};
function navigation(){replace($('#navigation'),...pages.map(([id,title],i)=>button(h('span',{},h('span',{class:'nav-number'},String(i+1).padStart(2,'0')),title),()=>navigate(id),{class:'nav-link'+(state.page===id?' active':''),'aria-current':state.page===id?'page':null,'data-testid':'nav-'+id})));$('#profiles-nav').classList.toggle('active',state.page==='profiles');$('#resources-nav').classList.toggle('active',state.page==='resources');$('#status-strip').hidden=['profiles','resources','batches'].includes(state.page);$('#status-strip').style.display=['profiles','resources','batches'].includes(state.page)?'none':'';$('#page-title').textContent=pages.find(x=>x[0]===state.page)?.[1]||(state.page==='resources'?'资源':'配置与模型');}
function runPicker(){const select=$('#workspace-select');replace(select,...state.runs.length?state.runs.map(run=>h('option',{value:run.run_id},run.topic||run.label||run.run_id)):[h('option',{value:''},'还没有课题')]);select.value=state.run||'';}
function header(data){const research=data?.research||{};const selected=(research.artifacts||[]).find(v=>v.version_id===research.current_selection?.version_id);const chainContains=(v,id,seen=new Set())=>{if(v.version_id===id)return true;if(seen.has(v.version_id))return false;seen.add(v.version_id);return(v.dependencies||[]).some(d=>{const parent=(research.artifacts||[]).find(x=>x.version_id===d.version_id);return parent&&chainContains(parent,id,seen);});};const exactChain=views.currentChain(data);const highest=exactChain.experiment_plan||exactChain.proposal||exactChain.method||exactChain.idea;const ready=(data?.policy?.conclusions||[]).some(item=>item.status==='preparation_ready'&&item.current_applicable===true&&item.version_id===highest?.version_id);const scienceLabel=ready?label('preparation_ready'):highest?.eligibility?.qualification==='eligible'?({idea:'Idea 可进入方法设计',method:'Method 可进入提案',proposal:'Proposal 可交接计划设计',experiment_plan:'实验计划已通过独立评审'})[highest.kind]:highest?label(highest.kind)+' · '+label(highest.eligibility?.qualification):data?.policy?.research_tree?.enabled?'尚未选择研究路径':research.current_selection?'当前推荐已过期':'尚未选择候选';const executions=data?.runtime?.executions||[];const ambiguous=!!data?.runtime?.current_execution_ambiguous;const taskExecution=data?.policy?.current_task?.execution_id;const active=ambiguous?null:executions.find(e=>e.execution_id===taskExecution)||executions.find(e=>['running','queued','draining'].includes(e.status))||[...executions].reverse().find(e=>['paused','waiting'].includes(e.status))||executions.at(-1);const budget=data?.budget||{};$('#topic-title').textContent=research.topic_contract?.payload?.topic||state.runs.find(r=>r.run_id===state.run)?.topic||'尚无冻结研究契约';$('#breadcrumb').textContent=state.run?'课题 / '+(state.runs.find(r=>r.run_id===state.run)?.label||state.run):'研究工作台';replace($('#status-strip'),h('div',{class:'status-item','data-testid':'scientific-status'},h('span',{class:'label'},'科学资格'),h('strong',{},scienceLabel),h('small',{},research.current_selection&&!selected?button('需重审或重新选择 · 查看历史',()=>navigate('design',{version:research.current_selection.version_id}),{class:'button quiet','data-testid':'stale-selection-link'}):data?.historical?'历史记录只读，不授予当前轮次资格':'未宣称实证有效性')),h('div',{class:'status-item','data-testid':'runtime-status'},h('span',{class:'label'},'运行状态'),h('strong',{},ambiguous?'有多项未结束任务':active?label(active.status):(data?.runtime?.execution_count||0)>0?'当前无运行':'尚未运行'),h('small',{},ambiguous?button('核对各执行',()=>navigate('runtime'),{class:'button quiet','data-testid':'ambiguous-executions'}):active?.desired_control&&active.desired_control!=='run'?'请求：'+label(active.desired_control):'控制以服务端回执为准')),h('div',{class:'status-item','data-testid':'budget-status'},h('span',{class:'label'},'Topic累计费用与预留'),h('strong',{},money(budget.settled_cost_microusd)),h('small',{},'预留 '+money(budget.outstanding_hold_microusd)+' · 可用 '+money(budget.available_microusd))));for(const execution of executions){const requested=state.pendingControls.get(execution.execution_id);if(requested&&(execution.status===({pause:'paused',stop:'stopped',resume:'running'})[requested]||requested==='resume'&&execution.status==='completed'))state.pendingControls.delete(execution.execution_id);}}
function schedule(){clearTimeout(timer);if(document.hidden)return;const active=(state.data?.runtime?.executions||[]).some(x=>['running','queued','draining'].includes(x.status));timer=setTimeout(()=>refresh(false),active?5000:15000);}
const retainedControls=new Set(['预算范围','筛选调用执行','筛选调用阶段','搜索证据','筛选研究问题','筛选证据状态','筛选证据关系',
  '补充资源使用的配置版本','补充资源原因']);
function retainedControlName(input){
  // Filters initialize before their reads; these resource/answer handlers read
  // the DOM on submit. Editors with a separate payload keep their own node.
  const label=input.getAttribute('aria-label');
  return input.dataset.draftKey||(retainedControls.has(label)?label:null);
}
function interactionState(){
  const controls=new Map(),counts=new Map();
  for(const input of $('#content').querySelectorAll('input,textarea,select')){
    const name=retainedControlName(input);
    if(!name||input.type==='file')continue;
    const ordinal=counts.get(name)||0;counts.set(name,ordinal+1);
    controls.set(name+':'+ordinal,{value:input.value,checked:input.checked});
  }
  const open=new Set(),detailsCounts=new Map();
  for(const item of $('#content').querySelectorAll('details')){
    const name=item.dataset.disclosureKey||item.querySelector(':scope > summary')?.textContent||'';
    const ordinal=detailsCounts.get(name)||0;detailsCounts.set(name,ordinal+1);
    if(item.open)open.add(name+':'+ordinal);
  }
  return {controls,open};
}
function restoreInteractions(saved){
  const counts=new Map();
  for(const input of $('#content').querySelectorAll('input,textarea,select')){
    const name=retainedControlName(input);
    if(!name)continue;
    const ordinal=counts.get(name)||0;counts.set(name,ordinal+1);const prior=saved.controls.get(name+':'+ordinal);
    if(prior&&input.type!=='file'){if(input.tagName!=='SELECT'||[...input.options].some(o=>o.value===prior.value))input.value=prior.value;if(['checkbox','radio'].includes(input.type))input.checked=prior.checked;}
  }
  counts.clear();
  for(const item of $('#content').querySelectorAll('details')){
    const name=item.dataset.disclosureKey||item.querySelector(':scope > summary')?.textContent||'';
    const ordinal=counts.get(name)||0;counts.set(name,ordinal+1);if(saved.open.has(name+':'+ordinal))item.open=true;
  }
}
async function refresh(force=false){
  if(document.hidden&&!force||polling&&!force)return;
  polling=true;const {signal,generation}=scope.next();
  const run=state.run,page=state.page,epoch=state.viewEpoch;
  const routeCurrent=()=>run===state.run&&page===state.page&&epoch===state.viewEpoch;
  const current=()=>scope.current(generation)&&routeCurrent();
  const core=run&&!['profiles','resources','batches'].includes(page);
  let previous=core&&rendered?.epoch===epoch?rendered:null;
  const reads=new PageReads(run,signal,routeController.signal,routeCurrent);
  try{
    const data=core?await request(root(run)+'/workbench-state',{signal}):state.data;
    if(!current())return;
    if(core&&state.data&&state.round_id===null&&state.data.round_id!==data.round_id){
      state.data=data;state.editor=null;state.readingVersion=null;state.compare.clear();
      navigate('overview',{run,round_id:null},true);return;
    }
    if(previous&&(previous.data.round_id!==data.round_id||previous.data.historical!==data.historical))previous=null;
    if(previous)await reads.preload(previous.reads);
    if(!current())return;
    state.data=data;state.stale=false;state.lastLoadedAt=new Date().toLocaleTimeString();header(data);
    if(page==='batches'){$('#breadcrumb').textContent='工作台 / 跨课题批次';$('#topic-title').textContent='显式清单、固定预算与独立研究路径';}
    if(page==='resources'){$('#breadcrumb').textContent='工作台 / 全局资源';$('#topic-title').textContent='可在创建课题前登记；使用资源仍需阶段授权。';}
    lockWrites(false);replace($('#notice'));
    const editing=state.editor&&(page==='design'||!$('#drawer').hidden);
    const focused=['INPUT','TEXTAREA','SELECT'].includes(document.activeElement?.tagName)&&$('#content').contains(document.activeElement);
    const unchanged=previous&&sameData(previous.data,data)&&reads.same(previous.reads)&&sameData(previous.pending,[...state.pendingControls])&&!state.citation;
    if(!editing&&!focused&&!unchanged){
      const saved=interactionState();
      const ctx={run,round_id:data?.round_id,historical:!!data?.historical,data,signal,current:routeCurrent,get:(path,options)=>reads.get(path,options),refresh:()=>refresh(true),
        controlValue:(name,fallback='')=>saved.controls.get(name+':0')?.value??fallback};
      let view;
      if(page==='profiles')view=await profileView(ctx);
      else if(page==='resources')view=await resourcesView(ctx);
      else if(page==='batches')view=await batchesView(ctx);
      else if(!run)view=empty('从一个明确的研究问题开始','创建课题、保存研究契约，再配置模型与预算。创建不会调用模型。',button('新建课题',()=>topicForm(),{class:'button primary',disabled:!capabilities.can_create_topic}));
      else view=await (renders[page]||renders.overview)(ctx);
      if(!current())return;
      reads.finish();replace($('#content'),view);restoreInteractions(saved);
      rendered=core?{epoch,data,reads,pending:[...state.pendingControls]}:null;
      if(state.citation){const citation=state.citation;state.citation=null;await views.showEvidence(citation);}
    }else if(editing||focused){
      if(previous&&(!sameData(previous.data?.ui_actions,data?.ui_actions)||[...reads.values].some(([key,item])=>
        !sameData(item.value?.ui_actions,previous.reads.values.get(key)?.value?.ui_actions))))lockWrites(true);
      if(force)replace($('#notice'),notice('已刷新后台状态；编辑中的本地草稿保持不变。'));
    }
  }catch(error){
    if(error.name!=='AbortError'&&current()){
      state.stale=true;lockWrites(true);
      replace($('#notice'),notice('最新状态读取失败。'+(state.lastLoadedAt?'上次成功读取 '+state.lastLoadedAt+'；当前显示旧快照。':'')+' 依赖当前快照的写操作已禁用，草稿保留。','warning'),errorView(error,()=>refresh(true)));
      if(!state.data&&!state.editor)replace($('#content'),empty('数据暂时不可用','读取失败不会被显示成空研究或成功结果。'));
    }
  }finally{reads.finish();if(scope.current(generation)){polling=false;schedule();}}
}
state.refresh=()=>refresh(true);
async function commandStatus(){try{const pending=await commands.all();const relevant=pending.filter(c=>!state.run||c.path.startsWith(root(state.run))||!c.path.startsWith('/api/runs/'));replace($('#commands-status'),...relevant.map(command=>notice(h('div',{},h('strong',{},'命令回执待确认'),h('p',{class:'small'},command.path+' · '+command.createdAt),button('重放原命令取回回执',async event=>{const control=event.currentTarget;control.disabled=true;try{const result=await post(command.path,command.body);if(state.editor?.acceptReceipt)await state.editor.acceptReceipt(command,result);for(const draft of await drafts.all())if(draft.pendingCommand?.body.idempotency_key===command.body.idempotency_key)await drafts.delete(draft.key);toast('已取回原命令回执；正在读取实际状态');await refresh(true);}catch(error){toast(error.message);control.disabled=false;}},{disabled:state.inflightCommands.has(command.key),'data-testid':'replay-command'})),'warning')));}catch(error){replace($('#commands-status'),notice('不能读取本地待确认命令：'+error.message,'error'));}}
window.addEventListener('edara:commands',commandStatus);
async function route(){scope.stop();routeController.abort();routeController=new AbortController();rendered=null;polling=false;const next=parseRoute();state.viewEpoch++;state.editor=null;state.readingVersion=null;state.page=renders[next.page]?next.page:'overview';const nextRun=next.run||state.run||state.runs[0]?.run_id||null;if(nextRun!==state.run||next.round_id!==state.round_id){state.data=null;state.lastLoadedAt=null;state.compare.clear();}state.run=nextRun;state.round_id=next.round_id;state.stale=false;header(state.data);state.version=next.version;state.citation=next.citation;closeDrawer();navigation();runPicker();replace($('#content'),h('p',{class:'loading'},'正在读取最新研究状态…'));await refresh(true);await commandStatus();if(next.scroll!==null)window.scrollTo(0,next.scroll);else restoreScroll();}
async function loadRuns(){const data=await request('/api/runs');state.runs=data.runs||[];runPicker();}
function topicForm(existingRun=null){if(!existingRun&&!capabilities.can_create_topic){toast('未配置可写 data root，不能创建课题。');return;}let createdRun=existingRun;const topic=h('textarea',{'aria-label':'研究主题','data-testid':'new-topic-title',placeholder:'例如：明确的研究对象、问题及范围',value:existingRun?state.runs.find(r=>r.run_id===existingRun)?.topic||'':''});const questions=h('div');const rows=[];const addQuestion=(id='',question='')=>{const identifier=h('input',{value:id||'rq-'+(rows.length+1),'aria-label':'研究问题 ID'});const input=h('textarea',{value:question,'aria-label':'研究问题内容',rows:2});const required=h('input',{type:'checkbox',checked:rows.length===0});const row={identifier,input,required};const wrap=h('div',{class:'card compact'},field('RQ ID',identifier),field('研究问题',input),h('label',{class:'check'},required,'所有阶段必答'),button('移除此问题',()=>{rows.splice(rows.indexOf(row),1);wrap.remove();}));rows.push(row);questions.append(wrap);};addQuestion();const constraints=h('textarea',{'aria-label':'研究约束',placeholder:'每行一条明确约束'}),exclusions=h('textarea',{'aria-label':'排除范围',placeholder:'每行一条明确排除项'}),files=h('input',{type:'file',accept:'.pdf',multiple:true,'aria-label':'上传研究材料'}),status=h('div');const save=button(existingRun?'保存研究契约':'创建课题与契约',async event=>{const control=event.currentTarget;if(topic.value.trim().length<3||!rows.length||rows.some(r=>!r.identifier.value.trim()||!r.input.value.trim())){toast('请填写主题与每个研究问题');return;}if(new Set(rows.map(r=>r.identifier.value.trim())).size!==rows.length){toast('RQ ID 不能重复');return;}const required=rows.filter(r=>r.required.checked).map(r=>r.identifier.value.trim());if(!required.length){toast('请明确至少一个必答问题');return;}control.disabled=true;try{if(!createdRun){const form=new FormData();form.set('topic',topic.value.trim());form.set('mode',files.files.length?'upload':'scout');form.set('evidence_search_policy',capabilities.default_evidence_search_policy||'topic-core-first-atom/v2');for(const file of files.files)form.append('files',file);const created=await post('/api/topics',form);createdRun=created.run_id;state.run=createdRun;await loadRuns();save.textContent='保存契约到已创建课题';}const payload={topic:topic.value.trim(),questions:rows.map(r=>({rq_id:r.identifier.value.trim(),question:r.input.value.trim()})),scope_rq_ids:rows.map(r=>r.identifier.value.trim()),required_rq_ids_by_stage:{idea:required,method:required,proposal:required},user_constraints:constraints.value.split('\n').map(x=>x.trim()).filter(Boolean),exclusion:exclusions.value.split('\n').map(x=>x.trim()).filter(Boolean)};await post(root(createdRun)+'/topic-contract/versions',{payload,expected_version:null,idempotency_key:uid(),reason:'用户创建研究主题与范围',execution_context:human()});toast('课题与契约已保存；尚未启动任何模型调用');navigate('overview',{run:createdRun});}catch(error){replace(status,notice((createdRun?'课题已经保留；补齐契约时不会重复创建。 ':'')+error.message,'error'));control.disabled=false;}},{class:'button primary','data-testid':'create-topic-contract'});openDrawer(existingRun?'补齐研究契约':'新建研究课题',h('div',{},notice('这里只创建课题与契约，不调用模型。研究需另行选择配置并授权预算。'),field('研究主题',topic),h('h3',{},'研究问题与范围'),questions,button('添加研究问题',()=>addQuestion()),field('约束',constraints),field('排除范围',exclusions),!existingRun?notice('新课题使用Topic核心集合策略：先选定并评估本轮核心原子，再生成研究方案。创建课题不会启动模型。'):null,!existingRun?field('可选 PDF 材料',files):null,save,status));}
state.createContract=()=>topicForm(state.run);
let scrollTimer;window.addEventListener('scroll',()=>{clearTimeout(scrollTimer);scrollTimer=setTimeout(()=>{rememberScroll();if(state.run){const [path,query='']=location.hash.split('?');const params=new URLSearchParams(query);params.set('scroll',String(Math.round(window.scrollY)));history.replaceState(null,'',path+'?'+params);}},180);},{passive:true});
$('.skip-link').onclick=event=>{event.preventDefault();$('#content').focus();$('#content').scrollIntoView({behavior:'smooth'});};
$('#workspace-select').onchange=event=>{state.compare.clear();state.data=null;navigate('overview',{run:event.target.value});};$('#profiles-nav').onclick=()=>navigate('profiles');$('#resources-nav').onclick=()=>navigate('resources');$('#new-topic').onclick=()=>topicForm();$('#refresh').onclick=()=>refresh(true);$('#drawer-close').onclick=closeDrawer;$('#drawer-backdrop').onclick=closeDrawer;document.addEventListener('keydown',event=>{if(event.key==='Escape')closeDrawer();});window.addEventListener('hashchange',route);document.addEventListener('visibilitychange',()=>{if(document.hidden){clearTimeout(timer);scope.stop();polling=false;}else refresh(true);});
try{[capabilities]=await Promise.all([request('/api/workbench'),loadRuns()]);$('#new-topic').disabled=!capabilities.can_create_topic;$('#new-topic').title=capabilities.can_create_topic?'创建课题，不调用模型':'未配置可写 data root';await route();}catch(error){replace($('#content'),errorView(error,()=>location.reload()));}
