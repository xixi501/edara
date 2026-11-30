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
state.runsLoaded=false;state.runsLoading=false;state.runsError=null;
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

function isExecActivelyRunning(e){
  if(!e)return false;
  if(e.status==='running'||e.status==='queued')return true;
  if(e.status==='draining'){
    if(e.worker)return Boolean(e.worker.lease_valid);
    if((e.owner_epoch||0)>0)return false;
    return true;
  }
  return false;
}

function closeEventStream(){if(eventStream){eventStream.close();eventStream=null;eventStreamRun=null;}}
function syncEventStream(data){
  const executions=data?.runtime?.executions||[];
  const taskExecution=data?.policy?.current_task?.execution_id;
  const primary=executions.find(e=>e.execution_id===taskExecution)||executions.find(isExecActivelyRunning);
  const active=!data?.runtime?.current_execution_ambiguous&&isExecActivelyRunning(primary);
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
  return ({delivered:'已交付',running:'研究中',paused:'已暂停',stopped:'已停止',failed:'已失败',in_progress:'进行中',draft:'待启动'})[st]||'研究课题';
}

function pad2(n){return String(n).padStart(2,'0');}
function formatTopicTime(iso){
  if(!iso)return '';
  const d=new Date(iso);
  if(Number.isNaN(d.getTime()))return '';
  const now=new Date();
  const hhmm=`${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  const startToday=new Date(now.getFullYear(),now.getMonth(),now.getDate()).getTime();
  const startTarget=new Date(d.getFullYear(),d.getMonth(),d.getDate()).getTime();
  const dayDiff=Math.round((startToday-startTarget)/86400000);
  if(dayDiff===0)return `今天 ${hhmm}`;
  if(dayDiff===1)return `昨天 ${hhmm}`;
  if(d.getFullYear()===now.getFullYear())return `${pad2(d.getMonth()+1)}-${pad2(d.getDate())} ${hhmm}`;
  return `${d.getFullYear()}-${pad2(d.getMonth()+1)}-${pad2(d.getDate())}`;
}
function formatFullTime(iso){
  if(!iso)return '';
  const d=new Date(iso);
  if(Number.isNaN(d.getTime()))return '';
  return `${d.getFullYear()}-${pad2(d.getMonth()+1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

async function toggleArchiveRun(runOrId, nextArchived){
  const runId=typeof runOrId==='string'?runOrId:runOrId?.run_id;
  if(!runId)return;
  const res=await post('/api/runs/'+encodeURIComponent(runId)+'/archive',{archived:Boolean(nextArchived)});
  const target=state.runs.find(r=>r.run_id===runId);
  if(target)target.archived=Boolean(res.archived);
  renderTopicFilters();
  runPicker();
  toast(res.archived?'已归档该课题，可在左侧「已归档」中找回':'已从归档恢复到课题列表');
  if(res.archived&&state.run===runId&&state.topicFilter!=='archived'){
    const nextActive=state.runs.find(r=>!r.archived&&r.run_id!==runId);
    if(nextActive){
      state.compare.clear();state.data=null;
      navigate(state.page==='process'?'process':'reader',{run:nextActive.run_id});
      return;
    }
  }
  if(state.run===runId)await refresh(true);
}
state.toggleArchiveRun=toggleArchiveRun;

function renderTopicFilters(){
  const filterBar=$('#topic-filters');
  if(!filterBar)return;
  const archivedCnt=state.runs.filter(r=>r.archived).length;
  const defs=[
    ['all','全部'],
    ['delivered','已交付'],
    ['active','进行中'],
    ['archived',archivedCnt>0?`归档(${archivedCnt})`:'已归档'],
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
    const visibleSettings=capabilities?.auth_required
      ? settingsPages.filter(([id])=>id!=='profiles')
      : settingsPages;
    replace(settingsNav,...visibleSettings.map(([id,title,icon,testId])=>button(
      h('span',{class:'snav-inner'},h('span',{class:'pnav-icon'},icon),title),
      ()=>navigate(id),
      {class:'snav-btn'+(state.page===id?' active':''),'aria-current':state.page===id?'page':null,'data-testid':testId}
    )));
  }
  const settingsMenu=$('#settings-menu');
  if(settingsMenu){
    const hideSettingsInBeta=Boolean(capabilities?.auth_required);
    settingsMenu.hidden=hideSettingsInBeta;
    if(!hideSettingsInBeta&&['profiles','batches','resources'].includes(state.page)){
      settingsMenu.open=true;
    }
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
  const archived=Boolean(run.archived);
  if(state.topicFilter==='archived'){
    if(!archived)return false;
  }else if(archived){
    return false;
  }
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
  const list=$('#workspace-list');
  const countEl=$('#topic-count');
  if(!state.runsLoaded&&!state.runs.length){
    if(state.runsLoading){
      if(countEl)countEl.textContent='…';
      if(list)replace(list,h('p',{class:'muted small',style:'padding:10px 6px'},'正在加载课题列表…'));
      return;
    }
    if(state.runsError){
      if(countEl)countEl.textContent='!';
      if(list)replace(list,h('div',{style:'padding:10px 6px'},
        h('p',{class:'muted small',style:'margin:0 0 8px'},'课题列表暂时无法加载：'+state.runsError),
        button('重新加载',()=>{loadRuns().catch(()=>{});},{class:'button small'})
      ));
      return;
    }
  }
  const filtered=state.runs.filter(matchesTopicFilter);
  const archivedTotal=state.runs.filter(r=>r.archived).length;
  const activeTotal=state.runs.length-archivedTotal;
  const bucketTotal=state.topicFilter==='archived'?archivedTotal:activeTotal;
  if(countEl){
    countEl.textContent=filtered.length===bucketTotal
      ? String(bucketTotal)
      : `${filtered.length}/${bucketTotal}`;
  }

  if(!list)return;
  if(!state.runs.length){
    replace(list,h('p',{class:'muted small',style:'padding:10px 6px'},state.readOnly?'暂无已挂载的研究课题。':'暂无课题，点击上方「＋ 新建研究」开始。'));
    return;
  }
  if(!filtered.length){
    const emptyMsg=state.topicFilter==='archived'
      ? '暂无已归档的研究课题。'
      : (archivedTotal>0&&activeTotal===0?'所有课题均已归档，可点击上方「归档」查看。':'未找到匹配的研究课题。');
    const clearBtn=(state.topicQuery||state.topicFilter!=='all')
      ? button(state.topicFilter==='archived'?'返回全部课题':'清空筛选',()=>{
          state.topicQuery='';
          state.topicFilter='all';
          const inp=$('#topic-search');
          if(inp)inp.value='';
          renderTopicFilters();
          runPicker();
        },{class:'button quiet',style:'margin-top:6px;padding:4px 10px;font-size:12px','data-testid':'clear-topic-filter'})
      : null;
    replace(list,h('div',{style:'padding:10px 6px'},h('p',{class:'muted small',style:'margin:0'},emptyMsg),clearBtn));
    return;
  }
  const canArchive=!state.readOnly&&!capabilities?.read_only;
  const stagesOrder=['idea','method','proposal','experiment_plan'];
  replace(list,...filtered.map(run=>{
    const isActive=run.run_id===state.run;
    const title=run.title_zh||run.display_title||run.topic||run.label||run.run_id;
    const st=run.display_status||'draft';
    const present=new Set(run.stages_present||[]);
    const papers=run.total_papers??run.counts?.papers??0;
    const targetPage=state.page==='process'?'process':'reader';
    const timeIso=run.updated_at||run.created_at;
    const timeText=formatTopicTime(timeIso);
    const fullCreated=formatFullTime(run.created_at);
    const fullUpdated=formatFullTime(run.updated_at);
    const timeTip=[
      fullCreated?`创建于 ${fullCreated}`:'',
      fullUpdated&&fullUpdated!==fullCreated?`更新于 ${fullUpdated}`:'',
    ].filter(Boolean).join(' · ');
    const tooltip=[run.title_zh,run.display_title||run.topic,timeTip,run.run_tag].filter(Boolean).join(' · ');
    const cardBtn=h('button',{
      type:'button',
      class:'topic-card'+(isActive?' active':'')+(run.archived?' is-archived':''),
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
      ),
      (timeText||canArchive)?h('div',{class:'topic-card-foot'},
        h('span',{class:'topic-time','data-testid':'topic-time-'+run.run_id,title:timeTip||timeText},timeText||''),
        canArchive?h('span',{class:'topic-archive-spacer','aria-hidden':'true'}):null
      ):null
    );
    const archiveBtn=canArchive?h('button',{
      type:'button',
      class:'topic-archive-btn'+(run.archived?' restore':''),
      'data-testid':'topic-archive-'+run.run_id,
      'data-archived':run.archived?'true':'false',
      title:run.archived?'从归档恢复到默认列表':'归档此课题（不删除数据，可随时找回）',
      onclick:async ev=>{
        ev.stopPropagation();
        const btn=ev.currentTarget;
        btn.disabled=true;
        try{
          await toggleArchiveRun(run,!run.archived);
        }catch(err){
          toast(err.message||'更新归档状态失败');
          btn.disabled=false;
        }
      }
    },run.archived?'恢复':'归档'):null;
    return h('div',{class:'topic-card-wrap',role:'listitem'},cardBtn,archiveBtn);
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
  const active=ambiguous?null:executions.find(e=>e.execution_id===taskExecution)||executions.find(isExecActivelyRunning)||[...executions].reverse().find(e=>['paused','waiting','stopped','draining'].includes(e.status))||executions.at(-1);
  const activeIsStaleDraining=Boolean(active&&active.status==='draining'&&!isExecActivelyRunning(active));
  const budget=data?.budget||{};

  $('#topic-title').textContent=research.topic_contract?.payload?.topic||runMeta?.topic_statement||runMeta?.topic||'请选择或新建研究课题';

  const roBadge=$('#readonly-pill');
  if(roBadge)roBadge.hidden=!(state.readOnly||data?.historical);

  const sciTone=(isDelivered||ready||highest?.eligibility?.qualification==='eligible')?'good':'neutral';
  const effectiveActiveStatus=activeIsStaleDraining?(active.desired_control==='pause'?'paused':'stopped'):active?.status;
  const runText=ambiguous?'有多项未结束任务':effectiveActiveStatus?label(effectiveActiveStatus):(data?.runtime?.execution_count||0)>0?'当前无运行':'尚未运行';
  const runTone=ambiguous?'warn':effectiveActiveStatus==='failed'?'bad':(isExecActivelyRunning(active)?'blue':'neutral');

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
        (!activeIsStaleDraining&&active?.desired_control&&active.desired_control!=='run') ? `（${label(active.desired_control)}）` : '',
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
  const active=(state.data?.runtime?.executions||[]).some(isExecActivelyRunning);
  if(!active)return;
  const delayMs=eventStream?10000:5000;
  timer=setTimeout(()=>{if(!polling)refresh(false);},delayMs);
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
    if(core&&!skipInitialFetch&&!previous&&page==='reader'){
      // Prefetch reader payloads in parallel with workbench-state to eliminate an extra RTT.
      reads.get('/reader-bundle').catch(()=>{});
      reads.get('/human-dossier?lang=bilingual&format=json').catch(()=>{});
    }
    const data=(core&&!skipInitialFetch)?await request(root(run)+'/workbench-state',{signal}):state.data;
    if(!current())return;
    if(core&&state.data&&state.round_id===null&&data&&state.data.round_id!==data.round_id){
      state.data=data;state.editor=null;state.readingVersion=null;state.compare.clear();
      navigate(page==='process'?'process':'reader',{run,round_id:null},true);return;
    }
    if(previous&&(previous.data.round_id!==data.round_id||previous.data.historical!==data.historical))previous=null;
    if(previous)await reads.preload(previous.reads);
    if(!current())return;
    const prevActive=(previous?.data?.runtime?.executions||[]).some(isExecActivelyRunning);
    const nowActive=(data?.runtime?.executions||[]).some(isExecActivelyRunning);
    state.data=data;state.stale=false;state.lastLoadedAt=new Date().toLocaleTimeString();header(data);
    const sidebarRun=state.runs.find(r=>r.run_id===run);
    if(core&&((prevActive&&!nowActive)||(sidebarRun&&sidebarRun.display_status==='running'&&!nowActive))){
      loadRuns().catch(()=>{});
    }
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
  const nextRun=next.run||state.run||state.runs.find(r=>!r.archived)?.run_id||state.runs[0]?.run_id||null;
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
  state.runsLoading=true;
  state.runsError=null;
  if(!state.runs.length)runPicker();
  let lastErr=null;
  for(let attempt=0;attempt<2;attempt++){
    try{
      const data=await request('/api/runs');
      state.runs=data.runs||[];
      state.runsLoaded=true;
      state.runsLoading=false;
      state.runsError=null;
      renderTopicFilters();
      runPicker();
      return;
    }catch(err){
      lastErr=err;
      if(attempt===0&&(!err?.status||err.status>=500)){
        await new Promise(r=>setTimeout(r,1200));
        continue;
      }
      break;
    }
  }
  state.runsLoading=false;
  state.runsError=lastErr?.message||'网络请求失败';
  runPicker();
  throw lastErr;
}
state.refreshRuns=loadRuns;

function launchQuickStart(prefill=null){
  openQuickStartWizard(async newRunId=>{
    await loadRuns();
    state.data=null;
    navigate('reader',{run:newRunId});
  },prefill);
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
  // Prevent browser password managers (Edge/Chrome) from autofilling login username into the topic search bar
  // whenever API-key password inputs appear inside the role config drawer.
  topicSearch.value='';
  topicSearch.readOnly=true;
  const unlockSearch=()=>{if(topicSearch.readOnly)topicSearch.readOnly=false;};
  topicSearch.addEventListener('pointerdown',unlockSearch);
  topicSearch.addEventListener('focus',unlockSearch);
  topicSearch.addEventListener('blur',()=>{if(!topicSearch.value)topicSearch.readOnly=true;});
  topicSearch.addEventListener('input',event=>{
    if(topicSearch.readOnly){
      topicSearch.value='';
      state.topicQuery='';
      runPicker();
      return;
    }
    state.topicQuery=event.target.value||'';
    runPicker();
  });
}
renderTopicFilters();
const qsBtn=$('#quick-start-btn');if(qsBtn)qsBtn.onclick=()=>launchQuickStart();
const refreshBtn=$('#refresh');
if(refreshBtn){
  refreshBtn.onclick=async()=>{
    if(refreshBtn.disabled)return;
    const origText=refreshBtn.textContent;
    refreshBtn.disabled=true;
    refreshBtn.textContent='↻ 刷新中…';
    try{
      await Promise.all([loadRuns().catch(()=>{}),refresh(true)]);
      toast('已刷新最新状态');
    }finally{
      refreshBtn.disabled=false;
      refreshBtn.textContent=origText||'↻ 刷新';
    }
  };
}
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
  const isReady=Boolean(capabilities.role_config_ready);
  replace(box,
    h('div',{class:'beta-user-head'},
      h('span',{class:'beta-user-name','data-testid':'beta-username'},`👤 ${uname}`),
      button('退出',async()=>{
        try{await request('/api/auth/logout',{method:'POST'});}catch{}
        location.reload();
      },{class:'button quiet small','data-testid':'beta-logout-btn'})
    ),
    button(
      h('span',{class:'side-vault-btn-inner'},
        h('span',{},'🔑 模型与 API 配置'),
        h('span',{class:'beta-ready-pill '+(isReady?'ok':'pending'),'data-testid':'role-config-ready-pill'},isReady?'已就绪':'待配置')
      ),
      ()=>openRoleConfigDrawer(),
      {class:'button side-vault-btn','data-testid':'open-api-vault-btn'}
    )
  );
}

function _inferFamilyJs(modelName){
  const m=String(modelName||'').trim().toLowerCase();
  if(!m)return '';
  if(m.includes('deepseek'))return 'deepseek';
  if(m.includes('qwen')||m.includes('qwq'))return 'qwen';
  if(m.includes('glm')||m.includes('chatglm'))return 'glm';
  if(m.includes('kimi')||m.includes('moonshot'))return 'moonshot';
  if(m.includes('minimax')||m.includes('abab'))return 'minimax';
  if(m.includes('claude'))return 'anthropic';
  if(m.includes('gemini'))return 'gemini';
  if(m.includes('gpt')||/^o[134](-|$)/.test(m))return 'openai';
  if(m.includes('llama'))return 'llama';
  if(m.includes('mistral')||m.includes('mixtral'))return 'mistral';
  return '';
}

async function openRoleConfigDrawer({onSaved=null}={}){
  const host=h('div',{class:'stack'},h('p',{class:'loading'},'正在加载系统角色模型与加密密钥配置…'));
  openDrawer('模型与 API 密钥配置（按角色统一入口）',host);
  const drawerEl=$('#drawer');
  if(drawerEl)drawerEl.classList.add('drawer-wide');
  const origClose=closeDrawer;
  const restoreWidth=()=>{if(drawerEl)drawerEl.classList.remove('drawer-wide');};
  $('#drawer-close').onclick=()=>{restoreWidth();origClose();};
  $('#drawer-backdrop').onclick=()=>{restoreWidth();origClose();};

  async function loadAndRender(){
    try{
      const data=await request('/api/role-config');
      const roles=data.roles||[];
      const templates=data.templates||[];
      const statusBox=h('div');
      const liveCheckBox=h('div');

      // Per-role state & input refs
      const rowRefs=new Map();

      function updateCrossFamilyHint(){
        const authorFam=(rowRefs.get('author_reasoning')?.fam.value||'').trim().toLowerCase();
        const revFams=['reviewer_1','reviewer_2','reviewer_3'].map(id=>(rowRefs.get(id)?.fam.value||'').trim().toLowerCase());
        const arbFam=(rowRefs.get('arbiter')?.fam.value||'').trim().toLowerCase();
        const standbyRef=rowRefs.get('standby');
        const standbyOn=standbyRef?standbyRef.enabled.checked:false;
        const standbyFam=(standbyRef?.fam.value||'').trim().toLowerCase();
        const msgs=[];
        if(authorFam){
          revFams.forEach((rf,i)=>{if(rf&&rf===authorFam)msgs.push(`盲审席位 ${i+1}（${rf}）不能与主笔（${authorFam}）同家族`);});
          if(arbFam&&arbFam===authorFam)msgs.push(`仲裁官（${arbFam}）不能与主笔（${authorFam}）同家族`);
          if(standbyOn&&standbyFam&&standbyFam===authorFam)msgs.push(`替补席（${standbyFam}）不能与主笔（${authorFam}）同家族`);
        }
        const filledRevs=revFams.filter(Boolean);
        if(filledRevs.length===3&&new Set(filledRevs).size<3){
          msgs.push(`三个盲审席位必须是 3 个互不相同的模型家族（当前：${filledRevs.join(' / ')}）`);
        }
        if(msgs.length){
          replace(liveCheckBox,notice('跨家族隔离提醒：'+msgs.join('；'),'warning'));
        }else if(authorFam&&filledRevs.length===3&&arbFam){
          replace(liveCheckBox,h('div',{class:'role-check-ok'},`✓ 跨家族盲审校验通过：主笔 ${authorFam} ↔ 盲审 [${filledRevs.join(' / ')}] · 仲裁 ${arbFam}`));
        }else{
          replace(liveCheckBox);
        }
      }

      // Quick-fill bar at the top (1-key fill for all 7 roles, still editable per role!)
      const tplSelect=h('select',{'aria-label':'选择服务商模板一键填充','data-testid':'role-template-select'},
        ...templates.map(t=>h('option',{value:t.template_id},t.title))
      );
      const tplPreview=h('div',{class:'muted small',style:'margin-top:4px;line-height:1.5','data-testid':'role-template-preview'});
      function renderTemplatePreview(){
        const tpl=templates.find(t=>t.template_id===tplSelect.value);
        if(!tpl||!tpl.roles){replace(tplPreview);return;}
        const r=tpl.roles;
        const revModels=['reviewer_1','reviewer_2','reviewer_3'].map(k=>r[k]?.model||'—').join(' / ');
        tplPreview.textContent=`所选模板阵容：主笔 ${r.author_reasoning?.model||'—'} · 盲审 [${revModels}] · 仲裁 ${r.arbiter?.model||'—'} · 替补 ${r.standby?.model||'—'}`;
      }
      tplSelect.addEventListener('change',renderTemplatePreview);
      renderTemplatePreview();

      const sharedKeyInput=h('input',{
        type:'password',
        name:'edara-shared-api-key',
        autocomplete:'new-password',
        'data-lpignore':'true',
        'data-1p-ignore':'true',
        placeholder:'粘贴单个聚合平台 API Key（可选，已有加密密钥可留空沿用）',
        'aria-label':'统一 API Key（一键填充用）',
        'data-testid':'role-shared-key-input',
      });
      function applyTemplateToInputs(tpl){
        if(!tpl)return false;
        const sharedKey=sharedKeyInput.value.trim();
        for(const [rid,ref]of rowRefs.entries()){
          const spec=tpl.roles?.[rid];
          if(spec){
            ref.url.value=spec.base_url||'';
            ref.model.value=spec.model||'';
            ref.fam.value=spec.model_family||'';
            if(rid==='standby'&&ref.enabled&&!ref.role.required)ref.enabled.checked=true;
          }
          if(sharedKey){
            ref.key.value=sharedKey;
          }
        }
        updateCrossFamilyHint();
        return true;
      }
      const fillAllBtn=button('一键填充下方全部 7 个角色',()=>{
        const tpl=templates.find(t=>t.template_id===tplSelect.value);
        if(!applyTemplateToInputs(tpl))return;
        const sharedKey=sharedKeyInput.value.trim();
        const allSavedKeys=[...rowRefs.values()].every(ref=>Boolean(ref.role.key_configured)||Boolean(ref.key.value.trim()));
        toast(sharedKey
          ? '已按所选模板一键填充全部 7 个角色与密钥，点底部「加密保存」生效'
          : (allSavedKeys
            ? '已更新下方 7 个角色为所选模板阵容（将沿用已保存密钥），请点底部「加密保存并应用全部角色配置」生效'
            : '已按所选模板填充全部 7 个角色的模型与地址，请填入 API Key 后保存'));
      },{class:'button','data-testid':'role-quickfill-btn'});

      const quickFillCard=h('div',{class:'card compact role-quickfill-card'},
        h('div',{class:'role-qf-head'},
          h('strong',{},'⚡ 快捷一键填充（同平台单 Key 省事通道）'),
          h('span',{class:'muted small'},'填充后仍可单独把任意角色改成其他服务商或独立 Key')
        ),
        h('div',{class:'role-qf-row'},
          field('推荐服务商模板',tplSelect),
          field('统一 API Key（可选）',sharedKeyInput)
        ),
        tplPreview,
        h('div',{class:'row spread',style:'margin-top:4px'},
          h('span',{class:'muted small'},'支持混用任意 OpenAI 兼容 HTTPS 接口（GLM 官方、OpenAI gpt-5/o3/gpt-4o、DeepSeek、Kimi、百炼、OpenRouter 等），按角色独立加密保管。'),
          fillAllBtn
        )
      );

      function collectRolePayload(onlyRoleId=null){
        const items=[];
        for(const [rid,ref]of rowRefs.entries()){
          if(onlyRoleId&&rid!==onlyRoleId)continue;
          items.push({
            role_id:rid,
            enabled:ref.role.required?true:Boolean(ref.enabled.checked),
            base_url:ref.url.value.trim(),
            model:ref.model.value.trim(),
            model_family:ref.fam.value.trim(),
            api_key:ref.key.value.trim()||null,
          });
        }
        return items;
      }

      const testedSignatures=new Map();
      function roleSig(rid){
        const ref=rowRefs.get(rid);
        if(!ref)return '';
        return JSON.stringify([
          ref.role.required?true:Boolean(ref.enabled.checked),
          ref.url.value.trim(),
          ref.model.value.trim(),
          ref.key.value.trim(),
        ]);
      }

      function renderRoleTestResult(rid,res){
        const ref=rowRefs.get(rid);
        if(!ref||!ref.testBox)return;
        if(!res){replace(ref.testBox);return;}
        if(res.pending){
          replace(ref.testBox,h('div',{class:'role-test-pill pending'},'⏳ 正在探测接口连通性…'));
          return;
        }
        if(res.skipped){
          replace(ref.testBox,h('div',{class:'role-test-pill skipped'},res.message||'已跳过'));
          return;
        }
        const cls=res.ok?'role-test-pill ok':'role-test-pill err';
        const prefix=res.ok?'✓ ':'✗ ';
        replace(ref.testBox,h('div',{class:cls},prefix+(res.message||(res.ok?'连通正常':'连接失败'))));
      }

      // Build all 7 explicit role cards
      const roleCards=roles.map(role=>{
        const urlInput=h('input',{
          value:role.base_url||'',
          placeholder:'https://.../v1（如 open.bigmodel.cn/api/paas/v4）',
          'aria-label':`${role.title} API Base URL`,
          'data-testid':`role-url-${role.role_id}`,
        });
        const modelInput=h('input',{
          value:role.model||'',
          placeholder:'例如 gpt-5 / glm-5 / DeepSeek-V4.1-Flash-1017',
          'aria-label':`${role.title} 模型名称`,
          'data-testid':`role-model-${role.role_id}`,
        });
        const famInput=h('input',{
          value:role.model_family||'',
          placeholder:'如 deepseek / glm / qwen / moonshot / openai',
          'aria-label':`${role.title} 模型家族`,
          'data-testid':`role-family-${role.role_id}`,
        });
        const keyInput=h('input',{
          type:'password',
          name:`edara-role-key-${role.role_id}`,
          autocomplete:'new-password',
          'data-lpignore':'true',
          'data-1p-ignore':'true',
          value:'',
          placeholder:role.key_configured
            ? `已加密保存${role.key_hint?`（${role.key_hint}）`:''}，留空沿用原密钥，填入则更新`
            : '请粘贴该角色使用的 API Key（Fernet 加密落盘）',
          'aria-label':`${role.title} API Key`,
          'data-testid':`role-key-${role.role_id}`,
        });
        const enabledCheck=h('input',{
          type:'checkbox',
          checked:role.enabled!==false,
          disabled:Boolean(role.required),
          'aria-label':`启用 ${role.title}`,
          'data-testid':`role-enabled-${role.role_id}`,
        });
        const testBox=h('div',{class:'role-test-slot','data-testid':`role-test-result-${role.role_id}`});

        modelInput.addEventListener('input',()=>{
          const guessed=_inferFamilyJs(modelInput.value);
          if(guessed){famInput.value=guessed;updateCrossFamilyHint();}
        });
        famInput.addEventListener('input',updateCrossFamilyHint);
        enabledCheck.addEventListener('change',updateCrossFamilyHint);

        rowRefs.set(role.role_id,{role,url:urlInput,model:modelInput,fam:famInput,key:keyInput,enabled:enabledCheck,testBox});

        const keyBadge=role.key_configured
          ? h('span',{class:'role-key-badge ok','data-testid':`role-key-badge-${role.role_id}`},`已加密保存${role.key_hint?` · ${role.key_hint}`:''}`)
          : h('span',{class:'role-key-badge missing','data-testid':`role-key-badge-${role.role_id}`},role.required?'待填密钥':'可选');

        const singleTestBtn=button('测试连通',async event=>{
          const btn=event.currentTarget;
          btn.disabled=true;
          renderRoleTestResult(role.role_id,{pending:true});
          const sig=roleSig(role.role_id);
          try{
            const res=await request('/api/role-config/test',{
              method:'POST',
              body:{roles:collectRolePayload(role.role_id),probe_capabilities:true},
            });
            const item=(res.results||[])[0];
            if(item?.ok)testedSignatures.set(role.role_id,sig);
            else testedSignatures.delete(role.role_id);
            renderRoleTestResult(role.role_id,item||{ok:false,message:'未收到测试结果'});
          }catch(err){
            testedSignatures.delete(role.role_id);
            renderRoleTestResult(role.role_id,{ok:false,message:err.message});
          }finally{
            btn.disabled=false;
          }
        },{class:'button role-test-mini-btn','data-testid':`role-test-${role.role_id}`});

        return h('div',{class:'card compact role-config-card','data-testid':`role-card-${role.role_id}`},
          h('div',{class:'role-card-head'},
            h('div',{class:'role-card-title-wrap'},
              h('span',{class:'role-order-badge'},String(role.order)),
              h('div',{},
                h('div',{class:'role-card-title'},
                  h('strong',{},role.title),
                  role.required?h('span',{class:'role-req-tag'},'必填'):h('label',{class:'check role-opt-toggle'},enabledCheck,'启用')
                ),
                h('div',{class:'muted small'},`${role.subtitle} · ${role.cross_family_note}`)
              )
            ),
            h('div',{class:'role-card-head-actions'},singleTestBtn,keyBadge)
          ),
          h('div',{class:'role-card-grid'},
            field('接口地址（Base URL）',urlInput),
            field('模型名称（Model）',modelInput),
            field('模型家族（Family）',famInput),
            field('API Key（加密保管）',keyInput)
          ),
          testBox
        );
      });

      updateCrossFamilyHint();

      const testAllBtn=button('一键测试全部连通性',async event=>{
        const btn=event.currentTarget;
        btn.disabled=true;
        replace(statusBox);
        const sigSnap=new Map([...rowRefs.keys()].map(rid=>[rid,roleSig(rid)]));
        for(const rid of rowRefs.keys())renderRoleTestResult(rid,{pending:true});
        try{
          const res=await request('/api/role-config/test',{
            method:'POST',
            body:{roles:collectRolePayload(),probe_capabilities:true},
          });
          for(const item of (res.results||[])){
            if(item.ok)testedSignatures.set(item.role_id,sigSnap.get(item.role_id)||'');
            else testedSignatures.delete(item.role_id);
            renderRoleTestResult(item.role_id,item);
          }
          if(res.all_ok){
            replace(statusBox,h('div',{class:'role-check-ok'},`✓ 全部 ${res.tested_count} 个启用角色连通测试与协议适配均通过，可以直接保存并开始研究！`));
          }else{
            replace(statusBox,notice(`${res.passed_count}/${res.tested_count} 个角色连通通过，请检查上方标红角色的接口地址、模型名或 API Key。`,'warning'));
          }
        }catch(err){
          replace(statusBox,notice('连通测试请求失败：'+err.message,'error'));
        }finally{
          btn.disabled=false;
        }
      },{class:'button',style:'padding:11px 14px;font-size:13.5px;white-space:nowrap','data-testid':'role-config-test-all-btn'});

      async function doApplyRoleConfig(btn){
        const payloadRoles=collectRolePayload();
        btn.textContent='⏳ 正在加密保存配置…';
        const res=await request('/api/role-config/apply',{
          method:'POST',
          body:{
            execution_profile:data.execution_profile||'linear_fast',
            roles:payloadRoles,
            idempotency_key:uid(),
          },
        });
        await refreshCapabilities();
        toast('全部角色模型与 API 密钥已加密保存并就绪！');
        if(onSaved){
          restoreWidth();
          origClose();
          await onSaved(res);
          return;
        }
        await loadAndRender();
      }

      const saveBtn=button('加密保存并应用全部角色配置',async event=>{
        const btn=event.currentTarget;
        const origLabel='加密保存并应用全部角色配置';
        btn.disabled=true;
        replace(statusBox);
        try{
          // Automatically probe any enabled role that has not been verified yet with current URL/model/key.
          const allPayload=collectRolePayload();
          const untested=allPayload.filter(item=>{
            const ref=rowRefs.get(item.role_id);
            const active=ref?.role?.required?true:Boolean(item.enabled);
            if(!active)return false;
            return testedSignatures.get(item.role_id)!==roleSig(item.role_id);
          });
          if(untested.length){
            btn.textContent=`⏳ 正在自动探测 ${untested.length} 个角色连通与协议…`;
            const sigSnap=new Map(untested.map(it=>[it.role_id,roleSig(it.role_id)]));
            for(const it of untested)renderRoleTestResult(it.role_id,{pending:true});
            const probeRes=await request('/api/role-config/test',{
              method:'POST',
              body:{roles:untested,probe_capabilities:true},
            });
            const failedItems=[];
            for(const item of (probeRes.results||[])){
              if(item.ok)testedSignatures.set(item.role_id,sigSnap.get(item.role_id)||'');
              else{
                testedSignatures.delete(item.role_id);
                if(!item.skipped)failedItems.push(item);
              }
              renderRoleTestResult(item.role_id,item);
            }
            if(failedItems.length){
              const forceBtn=button('忽略探测失败，仍强制保存',async()=>{
                forceBtn.disabled=true;
                btn.disabled=true;
                try{
                  await doApplyRoleConfig(btn);
                }catch(err){
                  replace(statusBox,notice(err.message,'error'));
                  btn.disabled=false;
                  btn.textContent=origLabel;
                }
              },{class:'button',style:'margin-top:8px','data-testid':'role-config-force-save-btn'});
              replace(statusBox,notice(
                h('div',{},
                  h('div',{},`保存前自动检测发现 ${failedItems.length} 个角色未连通（${failedItems.map(x=>x.title||x.role_id).join('、')}），请按上方标红提示修正后再保存。`),
                  forceBtn
                ),
                'warning'
              ));
              btn.disabled=false;
              btn.textContent=origLabel;
              return;
            }
          }
          await doApplyRoleConfig(btn);
        }catch(err){
          replace(statusBox,notice(err.message,'error'));
          btn.disabled=false;
          btn.textContent=origLabel;
        }
      },{class:'button primary',style:'flex:1;padding:11px;font-size:14.5px','data-testid':'role-config-save-btn'});

      const goNewBtn=data.ready?button('去「＋ 新建研究」开始课题 →',()=>{
        restoreWidth();
        origClose();
        launchQuickStart();
      },{class:'button','data-testid':'role-config-go-quickstart-btn'}):null;

      // If the user's saved roles match a preset gateway URL (e.g. AutoDL) but differ from the latest recommended preset lineup,
      // offer a clear one-click sync+save banner so upgrading takes a single click without re-entering saved keys.
      let upgradeBanner=null;
      const matchedTpl=templates.find(t=>{
        const tplUrl=(t.roles?.author_reasoning?.base_url||'').trim().replace(/\/+$/,'').toLowerCase();
        if(!tplUrl||!roles.length)return false;
        const allSameUrl=roles.every(r=>(r.base_url||'').trim().replace(/\/+$/,'').toLowerCase()===tplUrl);
        if(!allSameUrl)return false;
        return ['reviewer_1','reviewer_2','reviewer_3','arbiter','standby'].some(rid=>{
          const cur=roles.find(x=>x.role_id===rid);
          const rec=t.roles?.[rid];
          return cur&&rec&&((cur.model||'').trim()!==(rec.model||'').trim());
        });
      });
      if(matchedTpl&&roles.every(r=>r.key_configured)){
        const r=matchedTpl.roles;
        const syncNowBtn=button('一键更新并保存为推荐稳定阵容',async()=>{
          tplSelect.value=matchedTpl.template_id;
          renderTemplatePreview();
          applyTemplateToInputs(matchedTpl);
          saveBtn.click();
        },{class:'button primary small',style:'margin-top:8px','data-testid':'role-upgrade-recommended-btn'});
        upgradeBanner=notice(
          h('div',{},
            h('strong',{},'检测到推荐模板已升级（当前保存的仍是旧版阵容）'),
            h('div',{class:'small',style:'margin-top:4px'},`最新推荐：主笔 ${r.author_reasoning?.model} · 盲审 [${r.reviewer_1?.model} / ${r.reviewer_2?.model} / ${r.reviewer_3?.model}] · 仲裁 ${r.arbiter?.model} · 替补 ${r.standby?.model}（将自动沿用已加密保存的密钥）`),
            syncNowBtn
          ),
          'warning'
        );
      }

      replace(host,
        notice('所有 API Key 均经服务端 Fernet 加密并严格按账号隔离，永不回传明文，也不与其他用户共享。此处为系统唯一模型与密钥配置入口。'),
        upgradeBanner,
        quickFillCard,
        liveCheckBox,
        h('div',{class:'stack','data-testid':'role-config-list'},...roleCards),
        statusBox,
        h('div',{class:'role-sticky-bar'},
          testAllBtn,
          saveBtn,
          goNewBtn
        )
      );
    }catch(err){
      replace(host,notice('无法读取角色配置：'+err.message,'error'));
    }
  }
  await loadAndRender();
}
state.openApiVault=openRoleConfigDrawer;
state.openRoleConfig=openRoleConfigDrawer;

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
    if(parseRoute().run){
      // URL already identifies target run; load sidebar runs and active view in parallel.
      await Promise.all([loadRuns().catch(()=>{}),route()]);
    }else{
      await loadRuns();
      await route();
    }
  }catch(error){replace($('#content'),errorView(error,()=>location.reload()));}
}

await bootstrapApp();
