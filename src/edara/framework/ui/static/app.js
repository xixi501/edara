import {$,h,replace,button,field,notice,empty,label,money,openDrawer,closeDrawer,toast,errorView} from './dom.js';
import {request,post,root,uid,human,RequestScope,PageReads,sameData} from './api.js';
import {state,restoreScroll,rememberScroll,commands,drafts} from './state.js';
import {primaryPages,settingsPages,parseRoute,navigate} from './nav.js';
import * as views from './views.js';
import {readerView,openQuickStartWizard} from './reader_view.js';
import {processView} from './process_view.js';
import {profileView} from './profiles.js';
import {resourcesView} from './resources.js';
import {batchesView} from './batches.js';

// Defensive bootstrap: heal shared state singleton even if a browser held a cached older state.js
state.compare ||= new Set();
state.pendingControls ||= new Map();
state.inflightCommands ||= new Set();
state.capabilities ||= {};
state.readOnly ??= false;
state.autoTranslatedRuns ||= new Set();
state.translatingRuns ||= new Set();
state.topicQuery ??= '';
state.topicFilter ||= 'all';

const writeLocks=new WeakMap();
function lockWrites(value){
  for(const element of document.querySelectorAll('[data-write]')){
    if(value){
      if(!writeLocks.has(element))writeLocks.set(element,element.disabled);
      element.disabled=true;
    }else if(writeLocks.has(element)){
      element.disabled=writeLocks.get(element);
      writeLocks.delete(element);
    }
  }
}

const scope=new RequestScope();
let timer,capabilities={},polling=false,rendered=null,routeController=new AbortController(),eventStream=null,eventStreamRun=null,lastStreamFp=null;
const renders={
  reader:readerView,
  process:processView,
  profiles:profileView,
  resources:resourcesView,
  batches:batchesView,
};

function skeletonView(){
  return h('div',{class:'skeleton-sheet'},
    h('div',{class:'sk-line sk-title'}),
    h('div',{class:'sk-line sk-sub'}),
    h('div',{class:'sk-line'}),
    h('div',{class:'sk-line'}),
    h('div',{class:'sk-line sk-short'})
  );
}

function closeEventStream(){if(eventStream){eventStream.close();eventStream=null;eventStreamRun=null;}}
function syncEventStream(data){
  const executions=data?.runtime?.executions||[];
  const taskExecution=data?.policy?.current_task?.execution_id;
  const primary=executions.find(e=>e.execution_id===taskExecution)||executions.find(e=>['running','queued','draining'].includes(e.status));
  const active=!data?.runtime?.current_execution_ambiguous&&primary&&['running','queued','draining'].includes(primary.status);
  if(!active||document.hidden||!state.run){closeEventStream();return;}
  if(eventStream&&eventStreamRun===state.run)return;
  closeEventStream();
  try{
    eventStreamRun=state.run;
    eventStream=new EventSource('/api/events/'+encodeURIComponent(state.run));
    eventStream.addEventListener('state',ev=>{
      try{
        const msg=JSON.parse(ev.data);
        const fpKey=(msg.fingerprint||[]).join(':');
        if(lastStreamFp&&lastStreamFp!==fpKey&&!polling)refresh(true);
        lastStreamFp=fpKey;
      }catch{}
    });
    eventStream.onerror=()=>closeEventStream();
  }catch{closeEventStream();}
}

function runStatusLabel(st){
  return ({delivered:'已交付',running:'研究中',paused:'已暂停',in_progress:'进行中',draft:'待启动'})[st]||'研究课题';
}

function renderTopicFilters(){
  const filterBar=$('#topic-filters');
  if(!filterBar)return;
  const defs=[
    ['all','全部'],
    ['delivered','已交付'],
    ['active','进行中'],
  ];
  replace(filterBar,...defs.map(([id,title])=>button(
    title,
    ()=>{
      state.topicFilter=id;
      renderTopicFilters();
      runPicker();
    },
    {class:'filter-pill'+(state.topicFilter===id?' active':''),'data-testid':'topic-filter-'+id,'aria-pressed':state.topicFilter===id?'true':'false'}
  )));
}

function navigation(){
  const settingsNav=$('#settings-nav');
  if(settingsNav){
    replace(settingsNav,...settingsPages.map(([id,title,icon,testId])=>button(
      h('span',{class:'snav-inner'},h('span',{class:'pnav-icon'},icon),title),
      ()=>navigate(id),
      {class:'snav-btn'+(state.page===id?' active':''),'aria-current':state.page===id?'page':null,'data-testid':testId}
    )));
  }
  const settingsMenu=$('#settings-menu');
  if(settingsMenu&&['profiles','batches','resources'].includes(state.page)){
    settingsMenu.open=true;
  }

  const hideMeta=!state.run||['profiles','resources','batches'].includes(state.page);
  const metaEl=$('#topbar-meta');
  if(metaEl){
    metaEl.hidden=hideMeta;
    metaEl.style.display=hideMeta?'none':'';
  }

  const pageTitles={
    reader:'研究方案',
    process:'过程与树分支',
    profiles:'模型配置',
    batches:'批量任务',
    resources:'资源清单',
  };
  $('#page-title').textContent=pageTitles[state.page]||'研究方案';
}

function matchesTopicFilter(run){
  const st=run.display_status||'draft';
  if(state.topicFilter==='delivered'&&st!=='delivered')return false;
  if(state.topicFilter==='active'&&st==='delivered')return false;
  const q=String(state.topicQuery||'').trim().toLowerCase();
  if(!q)return true;
  const hay=[run.title_zh,run.display_title,run.topic,run.topic_statement,run.label,run.run_tag,run.run_id]
    .filter(Boolean).join(' ').toLowerCase();
  return hay.includes(q);
}

function runPicker(){
  const filtered=state.runs.filter(matchesTopicFilter);
  const countEl=$('#topic-count');
  if(countEl){
    countEl.textContent=filtered.length===state.runs.length
      ? String(state.runs.length)
      : `${filtered.length}/${state.runs.length}`;
  }

  const list=$('#workspace-list');
  if(!list)return;
  if(!state.runs.length){
    replace(list,h('p',{class:'muted small',style:'padding:10px 6px'},state.readOnly?'暂无已挂载的研究课题。':'暂无课题，点击上方「＋ 新建研究」开始。'));
    return;
  }
  if(!filtered.length){
    replace(list,h('p',{class:'muted small',style:'padding:10px 6px'},'未找到匹配的研究课题。'));
    return;
  }
  const stagesOrder=['idea','method','proposal','experiment_plan'];
  replace(list,...filtered.map(run=>{
    const isActive=run.run_id===state.run;
    const title=run.title_zh||run.display_title||run.topic||run.label||run.run_id;
    const st=run.display_status||'draft';
    const present=new Set(run.stages_present||[]);
    const papers=run.total_papers??run.counts?.papers??0;
    const targetPage=state.page==='process'?'process':'reader';
    const tooltip=[run.title_zh,run.display_title||run.topic,run.run_tag].filter(Boolean).join(' · ');
    return h('button',{
      type:'button',
      role:'listitem',
      class:'topic-card'+(isActive?' active':''),
      'data-testid':'topic-card-'+run.run_id,
      'data-run-id':run.run_id,
      'aria-current':isActive?'true':null,
      title:tooltip,
      onclick:()=>{
        if(run.run_id===state.run&&state.page===targetPage)return;
        state.compare.clear();state.data=null;
        navigate(targetPage,{run:run.run_id});
      }
    },
      h('div',{class:'topic-card-title'},title),
      h('div',{class:'topic-card-meta'},
        h('div',{class:'topic-card-badges'},
          h('span',{class:'status-badge '+st},runStatusLabel(st)),
          run.is_public_demo?h('span',{class:'demo-tag'},'公共样例'):null,
          run.has_zh_translation?h('span',{class:'lang-tag'},'中文'):null,
          papers>0?h('span',{class:'topic-papers'},`${papers} 篇`):null
        ),
        h('span',{class:'mini-stages',title:'阶段进度：构思 / 方法 / 提案 / 实验计划'},
          ...stagesOrder.map(k=>h('span',{class:'mini-dot '+(present.has(k)?(st==='delivered'?'done':'active'):'')}))
        )
      )
    );
  }));
}

function header(data){
  const research=data?.research||{};
  const runMeta=state.runs.find(r=>r.run_id===state.run);
  const selected=(research.artifacts||[]).find(v=>v.version_id===research.current_selection?.version_id);
  const exactChain=views.currentChain(data);
  const highest=exactChain.experiment_plan||exactChain.proposal||exactChain.method||exactChain.idea;
  const treeStatus=data?.policy?.research_tree?.status;
  const isDelivered=treeStatus==='plan_delivered'||treeStatus==='plan_reviewed'||(treeStatus==='completed'&&!!exactChain.experiment_plan)||runMeta?.policy_status==='plan_delivered'||runMeta?.policy_status==='plan_reviewed';
  const ready=(data?.policy?.conclusions||[]).some(item=>item.status==='preparation_ready'&&item.current_applicable===true&&item.version_id===highest?.version_id);

  const scienceLabel=ready
    ? label('preparation_ready')
    : isDelivered
      ? '实验计划已交付'
      : highest?.eligibility?.qualification==='eligible'
        ? ({idea:'构思已通过评审',method:'方法已通过评审',proposal:'提案已通过评审',experiment_plan:'实验计划已通过独立评审'})[highest.kind]
        : highest
          ? label(highest.kind)+' · '+label(highest.eligibility?.qualification)
          : data?.policy?.research_tree?.enabled
            ? '尚未选择研究路径'
            : research.current_selection ? '当前推荐已过期' : '尚未选择候选';

  const executions=data?.runtime?.executions||[];
  const ambiguous=!!data?.runtime?.current_execution_ambiguous;
  const taskExecution=data?.policy?.current_task?.execution_id;
  const active=ambiguous?null:executions.find(e=>e.execution_id===taskExecution)||executions.find(e=>['running','queued','draining'].includes(e.status))||[...executions].reverse().find(e=>['paused','waiting'].includes(e.status))||executions.at(-1);
  const budget=data?.budget||{};

  $('#topic-title').textContent=research.topic_contract?.payload?.topic||runMeta?.topic_statement||runMeta?.topic||'请选择或新建研究课题';

  const roBadge=$('#readonly-pill');
  if(roBadge)roBadge.hidden=!(state.readOnly||data?.historical);

  const sciTone=(isDelivered||ready||highest?.eligibility?.qualification==='eligible')?'good':'neutral';
  const runText=ambiguous?'有多项未结束任务':active?label(active.status):(data?.runtime?.execution_count||0)>0?'当前无运行':'尚未运行';
  const runTone=ambiguous?'warn':active?.status==='failed'?'bad':(['running','queued','draining'].includes(active?.status)?'blue':'neutral');

  const metaEl=$('#topbar-meta');
  if(metaEl){
    replace(metaEl,
      h('span',{class:'meta-chip tone-'+sciTone,'data-testid':'scientific-status'},
        h('span',{class:'meta-dot'}),
        scienceLabel,
        research.current_selection&&!selected
          ? button('查看历史',()=>navigate('process',{tab:'design',version:research.current_selection.version_id}),{class:'meta-link','data-testid':'stale-selection-link'})
          : null
      ),
      h('span',{class:'meta-chip tone-'+runTone,'data-testid':'runtime-status'},
        runText,
        active?.desired_control&&active.desired_control!=='run' ? `（${label(active.desired_control)}）` : '',
        ambiguous
          ? button('核对各执行',()=>navigate('process',{tab:'runtime'}),{class:'meta-link','data-testid':'ambiguous-executions'})
          : null
      ),
      h('span',{
        class:'meta-chip tone-neutral',
        'data-testid':'budget-status',
        title:`已结算 ${money(budget.settled_cost_microusd)} · 预留 ${money(budget.outstanding_hold_microusd)} · 可用 ${money(budget.available_microusd)}`,
      },`费用 ${money(budget.settled_cost_microusd)}`+(budget.available_microusd!=null?` · 可用 ${money(budget.available_microusd)}`:''))
    );
  }

  for(const execution of executions){
    const requested=state.pendingControls.get(execution.execution_id);
    if(requested&&(execution.status===({pause:'paused',stop:'stopped',resume:'running'})[requested]||requested==='resume'&&execution.status==='completed'))state.pendingControls.delete(execution.execution_id);
  }
  syncEventStream(data);
}

function schedule(){
  clearTimeout(timer);
  if(document.hidden)return;
  const active=(state.data?.runtime?.executions||[]).some(x=>['running','queued','draining'].includes(x.status));
  if(!active)return;
  timer=setTimeout(()=>{if(!polling)refresh(false);},5000);
}

const retainedControls=new Set(['预算范围','筛选调用执行','筛选调用阶段','搜索证据','筛选研究问题','筛选证据状态','筛选证据关系','补充资源使用的配置版本','补充资源原因']);
function retainedControlName(input){
  const lbl=input.getAttribute('aria-label');
  return input.dataset.draftKey||(retainedControls.has(lbl)?lbl:null);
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
    if(prior&&input.type!=='file'){
      if(input.tagName!=='SELECT'||[...input.options].some(o=>o.value===prior.value))input.value=prior.value;
      if(['checkbox','radio'].includes(input.type))input.checked=prior.checked;
    }
  }
  counts.clear();
  for(const item of $('#content').querySelectorAll('details')){
    const name=item.dataset.disclosureKey||item.querySelector(':scope > summary')?.textContent||'';
    const ordinal=counts.get(name)||0;counts.set(name,ordinal+1);
    if(saved.open.has(name+':'+ordinal))item.open=true;
  }
}

async function renderPageWithData(data, run, page, epoch, signal, routeCurrent, reads, saved){
  const ctx={
    run,round_id:data?.round_id,historical:!!data?.historical,data,signal,current:routeCurrent,
    get:(path,options)=>reads.get(path,options),
    refresh:()=>refresh(true),
    controlValue:(name,fallback='')=>saved.controls.get(name+':0')?.value??fallback,
  };
  let view;
  if(page==='profiles')view=await profileView(ctx);
  else if(page==='resources')view=await resourcesView(ctx);
  else if(page==='batches')view=await batchesView(ctx);
  else if(!run)view=empty(
    '从一个明确的研究问题开始',
    '点击下方按钮填写研究方向与可选参考论文，系统将自动完成文献核验、方案设计与多家族独立评审。',
    !state.readOnly?h('div',{class:'row',style:'justify-content:center;margin-top:12px'},
      button('＋ 新建研究',()=>launchQuickStart(),{class:'button primary',disabled:!capabilities.can_create_topic})
    ):null
  );
  else view=await (renders[page]||renders.reader)(ctx);
  return view;
}

async function refresh(force=false,{skipInitialFetch=false}={}){
  if(document.hidden&&!force||polling&&!force)return;
  clearTimeout(timer);
  polling=true;
  const {signal,generation}=scope.next();
  const run=state.run,page=state.page,epoch=state.viewEpoch;
  const routeCurrent=()=>run===state.run&&page===state.page&&epoch===state.viewEpoch;
  const current=()=>scope.current(generation)&&routeCurrent();
  const core=run&&!['profiles','resources','batches'].includes(page);
  let previous=core&&rendered?.epoch===epoch?rendered:null;
  const reads=new PageReads(run,signal,routeController.signal,routeCurrent);
  try{
    const data=(core&&!skipInitialFetch)?await request(root(run)+'/workbench-state',{signal}):state.data;
    if(!current())return;
    if(core&&state.data&&state.round_id===null&&data&&state.data.round_id!==data.round_id){
      state.data=data;state.editor=null;state.readingVersion=null;state.compare.clear();
      navigate(page==='process'?'process':'reader',{run,round_id:null},true);return;
    }
    if(previous&&(previous.data.round_id!==data.round_id||previous.data.historical!==data.historical))previous=null;
    if(previous)await reads.preload(previous.reads);
    if(!current())return;
    state.data=data;state.stale=false;state.lastLoadedAt=new Date().toLocaleTimeString();header(data);
    if(page==='batches')$('#topic-title').textContent='显式清单、固定预算与独立研究路径';
    if(page==='resources')$('#topic-title').textContent='可在创建课题前登记；使用资源仍需阶段授权。';
    if(page==='profiles')$('#topic-title').textContent='管理四层能力路由（fast_extract / author_reasoning / review_panel / arbiter）与执行策略。';
    lockWrites(false);replace($('#notice'));
    const editing=state.editor&&((page==='process'&&state.processTab==='design')||!$('#drawer').hidden);
    const focused=['INPUT','TEXTAREA','SELECT'].includes(document.activeElement?.tagName)&&$('#content').contains(document.activeElement);
    const unchanged=previous&&sameData(previous.data,data)&&reads.same(previous.reads)&&sameData(previous.pending,[...state.pendingControls])&&!state.citation;
    if(!editing&&!focused&&!unchanged){
      const saved=interactionState();
      const view=await renderPageWithData(data,run,page,epoch,signal,routeCurrent,reads,saved);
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
  }finally{
    reads.finish();
    if(scope.current(generation)){polling=false;schedule();}
  }
}
state.refresh=()=>refresh(true);

async function commandStatus(){
  try{
    const pending=await commands.all();
    const relevant=pending.filter(c=>!state.run||c.path.startsWith(root(state.run))||!c.path.startsWith('/api/runs/'));
    replace($('#commands-status'),...relevant.map(command=>notice(h('div',{},
      h('strong',{},'命令回执待确认'),
      h('p',{class:'small'},command.path+' · '+command.createdAt),
      button('重放原命令取回回执',async event=>{
        const control=event.currentTarget;control.disabled=true;
        try{
          const result=await post(command.path,command.body);
          if(state.editor?.acceptReceipt)await state.editor.acceptReceipt(command,result);
          for(const draft of await drafts.all())if(draft.pendingCommand?.body.idempotency_key===command.body.idempotency_key)await drafts.delete(draft.key);
          toast('已取回原命令回执；正在读取实际状态');
          await refresh(true);
        }catch(error){toast(error.message);control.disabled=false;}
      },{disabled:state.inflightCommands.has(command.key),'data-testid':'replay-command'})
    ),'warning')));
  }catch(error){replace($('#commands-status'),notice('不能读取本地待确认命令：'+error.message,'error'));}
}
window.addEventListener('edara:commands',commandStatus);

async function route(){
  clearTimeout(timer);
  scope.stop();routeController.abort();routeController=new AbortController();
  rendered=null;polling=false;
  const next=parseRoute();
  const nextPage=renders[next.page]?next.page:'reader';
  const nextRun=next.run||state.run||state.runs[0]?.run_id||null;
  if(next.redirected){
    const rp=new URLSearchParams();
    for(const [k,v] of Object.entries({run:nextRun,round_id:next.round_id,version:next.version,citation:next.citation,execution:next.execution,tab:next.tab,scroll:next.scroll})){
      if(v!==null&&v!==undefined&&v!=='')rp.set(k,v);
    }
    history.replaceState(null,'','#/'+nextPage+(rp.size?'?'+rp:''));
  }
  const sameRunAndRound=(nextRun===state.run&&next.round_id===state.round_id&&state.data!==null);
  if(!sameRunAndRound){state.data=null;state.lastLoadedAt=null;state.compare.clear();}
  state.viewEpoch++;state.editor=null;state.readingVersion=null;state.page=nextPage;
  state.run=nextRun;state.round_id=next.round_id;state.stale=false;
  if(next.tab)state.processTab=next.tab;else if(nextPage==='process'&&!state.processTab)state.processTab='timeline';
  header(state.data);state.version=next.version;state.citation=next.citation;
  closeDrawer();navigation();runPicker();
  const isCore=nextRun&&!['profiles','resources','batches'].includes(nextPage);
  replace($('#content'),skeletonView());
  if(sameRunAndRound&&isCore){
    await refresh(true,{skipInitialFetch:true});
  }else{
    await refresh(true);
  }
  await commandStatus();
  if(next.scroll!==null)window.scrollTo(0,next.scroll);else restoreScroll();
}

async function loadRuns(){
  const data=await request('/api/runs');
  state.runs=data.runs||[];
  runPicker();
}
state.refreshRuns=loadRuns;

function launchQuickStart(){
  openQuickStartWizard(async newRunId=>{
    await loadRuns();
    state.data=null;
    navigate('reader',{run:newRunId});
  });
}
state.openQuickStart=launchQuickStart;

function topicForm(existingRun=null){
  if(!existingRun&&!capabilities.can_create_topic){toast('未配置可写 data root，不能创建课题。');return;}
  let createdRun=existingRun;
  const topic=h('textarea',{'aria-label':'研究主题','data-testid':'new-topic-title',placeholder:'例如：明确的研究对象、问题及范围',value:existingRun?state.runs.find(r=>r.run_id===existingRun)?.topic||'':''});
  const questions=h('div');
  const rows=[];
  const addQuestion=(id='',question='')=>{
    const identifier=h('input',{value:id||'rq-'+(rows.length+1),'aria-label':'研究问题 ID'});
    const input=h('textarea',{value:question,'aria-label':'研究问题内容',rows:2});
    const required=h('input',{type:'checkbox',checked:rows.length===0});
    const row={identifier,input,required};
    const wrap=h('div',{class:'card compact'},field('RQ ID',identifier),field('研究问题',input),h('label',{class:'check'},required,'所有阶段必答'),button('移除此问题',()=>{rows.splice(rows.indexOf(row),1);wrap.remove();}));
    rows.push(row);questions.append(wrap);
  };
  addQuestion();
  const constraints=h('textarea',{'aria-label':'研究约束',placeholder:'每行一条明确约束'}),exclusions=h('textarea',{'aria-label':'排除范围',placeholder:'每行一条明确排除项'}),files=h('input',{type:'file',accept:'.pdf',multiple:true,'aria-label':'上传研究材料'}),status=h('div');
  const save=button(existingRun?'保存研究契约':'创建课题与契约',async event=>{
    const control=event.currentTarget;
    if(topic.value.trim().length<3||!rows.length||rows.some(r=>!r.identifier.value.trim()||!r.input.value.trim())){toast('请填写主题与每个研究问题');return;}
    if(new Set(rows.map(r=>r.identifier.value.trim())).size!==rows.length){toast('RQ ID 不能重复');return;}
    const required=rows.filter(r=>r.required.checked).map(r=>r.identifier.value.trim());
    if(!required.length){toast('请明确至少一个必答问题');return;}
    control.disabled=true;
    try{
      if(!createdRun){
        const form=new FormData();form.set('topic',topic.value.trim());form.set('mode',files.files.length?'upload':'scout');
        form.set('evidence_search_policy',capabilities.default_evidence_search_policy||'idea-first-evidence/v3');
        for(const file of files.files)form.append('files',file);
        const created=await post('/api/topics',form);createdRun=created.run_id;state.run=createdRun;state.data=null;await loadRuns();save.textContent='保存契约到已创建课题';
      }
      const payload={topic:topic.value.trim(),questions:rows.map(r=>({rq_id:r.identifier.value.trim(),question:r.input.value.trim()})),scope_rq_ids:rows.map(r=>r.identifier.value.trim()),required_rq_ids_by_stage:{idea:required,method:required,proposal:required},user_constraints:constraints.value.split('\n').map(x=>x.trim()).filter(Boolean),exclusion:exclusions.value.split('\n').map(x=>x.trim()).filter(Boolean)};
      await post(root(createdRun)+'/topic-contract/versions',{payload,expected_version:null,idempotency_key:uid(),reason:'用户创建研究主题与范围',execution_context:human()});
      toast('课题与契约已保存；尚未启动任何模型调用');
      state.data=null;await loadRuns();
      navigate('process',{run:createdRun,tab:'timeline'});
    }catch(error){replace(status,notice((createdRun?'课题已经保留；补齐契约时不会重复创建。 ':'')+error.message,'error'));control.disabled=false;}
  },{class:'button primary','data-testid':'create-topic-contract'});
  openDrawer(existingRun?'补齐研究契约':'手动创建契约课题（高级）',h('div',{},notice('这里只创建课题与契约，不调用模型。研究需另行选择配置并授权预算。'),field('研究主题',topic),h('h3',{},'研究问题与范围'),questions,button('添加研究问题',()=>addQuestion()),field('约束',constraints),field('排除范围',exclusions),!existingRun?field('可选 PDF 材料',files):null,save,status));
}
state.createContract=()=>topicForm(state.run);
state.openManualContract=()=>topicForm();

let scrollTimer;
window.addEventListener('scroll',()=>{
  clearTimeout(scrollTimer);
  scrollTimer=setTimeout(()=>{
    rememberScroll();
    if(state.run){
      const [path,query='']=location.hash.split('?');
      const params=new URLSearchParams(query);
      params.set('scroll',String(Math.round(window.scrollY)));
      history.replaceState(null,'',path+'?'+params);
    }
  },180);
},{passive:true});

$('.skip-link').onclick=event=>{event.preventDefault();$('#content').focus();$('#content').scrollIntoView({behavior:'smooth'});};
const topicSearch=$('#topic-search');
if(topicSearch){
  topicSearch.addEventListener('input',event=>{
    state.topicQuery=event.target.value||'';
    runPicker();
  });
}
renderTopicFilters();
const qsBtn=$('#quick-start-btn');if(qsBtn)qsBtn.onclick=()=>launchQuickStart();
$('#refresh').onclick=()=>refresh(true);
$('#drawer-close').onclick=closeDrawer;$('#drawer-backdrop').onclick=closeDrawer;
document.addEventListener('keydown',event=>{if(event.key==='Escape')closeDrawer();});
window.addEventListener('hashchange',route);
document.addEventListener('visibilitychange',()=>{if(document.hidden){clearTimeout(timer);scope.stop();closeEventStream();polling=false;}else if(!polling)refresh(true);});

function renderBetaUserBox(){
  const box=$('#beta-user-box');
  if(!box)return;
  if(!capabilities?.auth_required||!capabilities?.user){
    box.hidden=true;
    replace(box);
    return;
  }
  box.hidden=false;
  const uname=capabilities.user.username||'内测用户';
  replace(box,
    h('div',{class:'beta-user-head'},
      h('span',{class:'beta-user-name','data-testid':'beta-username'},`👤 ${uname}`),
      button('退出',async()=>{
        try{await request('/api/auth/logout',{method:'POST'});}catch{}
        location.reload();
      },{class:'button quiet small','data-testid':'beta-logout-btn'})
    ),
    button('🔑 我的 API 密钥',()=>openApiVaultDrawer(),{class:'button side-vault-btn','data-testid':'open-api-vault-btn'})
  );
}

async function openApiVaultDrawer(){
  const host=h('div',{class:'stack'},h('p',{class:'loading'},'正在加载已加密保存的密钥列表…'));
  openDrawer('我的 API 密钥（加密保管）',host);
  const COMMON_ENVS=[
    ['AUTODL_API_KEY','AutoDL 聚合网关（单 Key · DeepSeek + GLM + Kimi + Qwen + MiniMax 替补）'],
    ['DASHSCOPE_API_KEY','阿里云百炼 DashScope（单 Key · DeepSeek + Qwen + GLM + Kimi）'],
    ['SILICONFLOW_API_KEY','硅基流动 SiliconFlow（单 Key · DeepSeek + Qwen + GLM + Kimi + MiniMax 替补）'],
    ['OPENROUTER_API_KEY','OpenRouter 国际聚合网关（单 Key · 多家族盲审 + 替补）'],
    ['DEEPSEEK_API_KEY','DeepSeek 官方接口'],
    ['OPENAI_API_KEY','OpenAI 官方接口'],
    ['__CUSTOM__','自定义环境变量名…'],
  ];
  async function loadAndRender(){
    try{
      const data=await request('/api/auth/secrets');
      const items=data.secrets||[];
      const statusBox=h('div');
      const envSelect=h('select',{'aria-label':'选择密钥类型','data-testid':'vault-env-select'},
        ...COMMON_ENVS.map(([val,lbl])=>h('option',{value:val},lbl))
      );
      const customEnvInput=h('input',{placeholder:'例如 MY_GATEWAY_API_KEY','aria-label':'自定义环境变量名','data-testid':'vault-custom-env',hidden:true});
      envSelect.addEventListener('change',()=>{customEnvInput.hidden=envSelect.value!=='__CUSTOM__';});
      const keyInput=h('input',{type:'password',placeholder:'粘贴您的 API Key（将使用服务器主密钥加密落盘）','aria-label':'API Key 密文值','data-testid':'vault-key-input'});
      const saveBtn=button('加密保存密钥',async event=>{
        const btn=event.currentTarget;
        const envName=(envSelect.value==='__CUSTOM__'?customEnvInput.value:envSelect.value).trim();
        const apiKey=keyInput.value.trim();
        if(!envName||!apiKey){replace(statusBox,notice('请填写环境变量名与 API Key','warning'));return;}
        btn.disabled=true;
        try{
          await request('/api/auth/secrets',{method:'PUT',body:{env_name:envName,api_key:apiKey}});
          keyInput.value='';
          await refreshCapabilities();
          toast(`${envName} 已加密保存`);
          await loadAndRender();
        }catch(err){
          replace(statusBox,notice(err.message,'error'));
          btn.disabled=false;
        }
      },{class:'button primary','data-testid':'vault-save-btn'});

      const listEl=items.length
        ? h('div',{class:'stack','data-testid':'vault-secret-list'},...items.map(item=>h('div',{class:'vault-secret-row','data-testid':'vault-item-'+item.env_name},
            h('div',{},
              h('strong',{},item.env_name),
              h('div',{class:'muted small'},`已加密保存 · ${item.key_hint}`)
            ),
            button('删除',async()=>{
              try{
                await request('/api/auth/secrets/'+encodeURIComponent(item.env_name),{method:'DELETE'});
                await refreshCapabilities();
                toast(`已删除 ${item.env_name}`);
                await loadAndRender();
              }catch(err){toast(err.message);}
            },{class:'button quiet small','data-testid':'vault-delete-'+item.env_name})
          )))
        : h('p',{class:'muted small'},'暂未保存任何 API Key。填入您自己的模型 Key 后即可创建研究与执行中文翻译。');

      replace(host,
        notice('密钥经 Fernet 服务端加密保管，仅用于您自己的课题与翻译，绝不与其他内测用户共享，也不会回传明文。'),
        h('div',{class:'card compact stack'},
          h('strong',{},'已保存的个人密钥'),
          listEl
        ),
        h('div',{class:'card compact stack'},
          h('strong',{},'新增或更新密钥'),
          field('模型通道 / 环境变量',envSelect),
          customEnvInput,
          field('API Key',keyInput),
          saveBtn,
          statusBox
        )
      );
    }catch(err){
      replace(host,notice('无法读取密钥列表：'+err.message,'error'));
    }
  }
  await loadAndRender();
}
state.openApiVault=openApiVaultDrawer;

function renderAuthGate(){
  const gate=$('#auth-gate'),appEl=$('#app');
  if(!gate||!appEl)return;
  appEl.hidden=true;
  gate.hidden=false;
  let mode='login';
  const statusBox=h('div');
  const unameInput=h('input',{placeholder:'3–32 位字母/数字/下划线','aria-label':'用户名','data-testid':'auth-username',autocomplete:'username'});
  const pwdInput=h('input',{type:'password',placeholder:'至少 8 位密码','aria-label':'密码','data-testid':'auth-password',autocomplete:'current-password'});
  const inviteInput=h('input',{placeholder:'请输入内测邀请码','aria-label':'内测邀请码','data-testid':'auth-invite-code'});
  const inviteField=field('内测邀请码',inviteInput);
  const tabLogin=button('账号登录',()=>{mode='login';syncMode();},{class:'mode-btn active','data-testid':'auth-tab-login'});
  const tabReg=button('邀请码注册',()=>{mode='register';syncMode();},{class:'mode-btn','data-testid':'auth-tab-register'});
  const submitBtn=button('登录工作台',handleSubmit,{class:'button primary',style:'width:100%;padding:11px;font-size:14.5px','data-testid':'auth-submit-btn'});

  function syncMode(){
    tabLogin.classList.toggle('active',mode==='login');
    tabReg.classList.toggle('active',mode==='register');
    inviteField.hidden=(mode==='login');
    submitBtn.textContent=mode==='login'?'登录工作台':'注册并进入工作台';
    replace(statusBox);
  }
  syncMode();

  async function handleSubmit(ev){
    if(ev)ev.preventDefault();
    const username=unameInput.value.trim(),password=pwdInput.value,invite_code=inviteInput.value.trim();
    if(!username||!password||(mode==='register'&&!invite_code)){
      replace(statusBox,notice(mode==='register'?'请完整填写用户名、密码和内测邀请码':'请填写用户名和密码','warning'));
      return;
    }
    submitBtn.disabled=true;
    replace(statusBox);
    try{
      const path=mode==='register'?'/api/auth/register':'/api/auth/login';
      const body=mode==='register'?{username,password,invite_code}:{username,password};
      await request(path,{method:'POST',body});
      gate.hidden=true;
      appEl.hidden=false;
      await bootstrapApp();
    }catch(err){
      replace(statusBox,notice(err.message,'error'));
      submitBtn.disabled=false;
    }
  }

  const form=h('form',{class:'stack',onsubmit:handleSubmit},
    field('用户名',unameInput),
    field('密码',pwdInput),
    inviteField,
    submitBtn,
    statusBox
  );

  replace(gate,
    h('div',{class:'auth-card'},
      h('div',{class:'auth-brand'},
        h('span',{class:'brand-mark'},'E'),
        h('div',{},h('h1',{style:'margin:0;font-size:20px'},'E-DARA · 内测科研工作台'),h('p',{class:'muted small',style:'margin:2px 0 0'},'独立账号隔离 · 自带 API Key 加密保管 · 零共享付费额度'))
      ),
      h('div',{class:'mode-switch auth-tabs'},tabLogin,tabReg),
      form
    )
  );
}

async function refreshCapabilities(){
  capabilities=await request('/api/workbench');
  state.capabilities=capabilities;
  state.readOnly=Boolean(capabilities?.read_only||(capabilities?.data_root_configured&&!capabilities?.profile_writable));
  renderBetaUserBox();
  return capabilities;
}
state.refreshCapabilities=refreshCapabilities;

async function bootstrapApp(){
  try{
    capabilities=await request('/api/workbench');
    state.capabilities=capabilities;
    if(capabilities?.auth_required&&!capabilities?.authenticated){
      renderAuthGate();
      return;
    }
    const gate=$('#auth-gate'),appEl=$('#app');
    if(gate)gate.hidden=true;
    if(appEl)appEl.hidden=false;
    await loadRuns();
    state.readOnly=Boolean(capabilities?.read_only||(capabilities?.data_root_configured&&!capabilities?.profile_writable));
    renderBetaUserBox();
    if(qsBtn){
      if(state.readOnly){
        qsBtn.hidden=true;
      }else{
        qsBtn.hidden=false;
        qsBtn.disabled=!capabilities.can_create_topic;
        qsBtn.title=capabilities.can_create_topic?'新建并启动研究':'未配置可写 data root';
      }
    }
    const roBadge=$('#readonly-pill');
    if(roBadge)roBadge.hidden=!state.readOnly;
    await route();
  }catch(error){replace($('#content'),errorView(error,()=>location.reload()));}
}

await bootstrapApp();
