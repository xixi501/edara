import {resourceInventoryPanel} from './resource_inventory.js';
import {experimentSection} from './experiments.js';
import {$,h,replace,button,card,field,notice,empty,details,text,label,pill,money,short,table,openDrawer,toast,permission,actionButton,errorView} from './dom.js';
import {request,post,root,uid,human} from './api.js';
import {state,readPosition,rememberReading} from './state.js';
import {navigate} from './nav.js';
import {roundPanel,topicCorePanel,openRoundDialog} from './rounds.js';
import {mountEditor,previewCommand} from './editor.js';

const section=(title,...children)=>h('section',{class:'section'},h('div',{class:'section-head'},h('h2',{},title)),...children);
const reviewSection=(title,...children)=>{const node=section(title,...children);node.dataset.testid=title==='逐项仲裁'?'arbiter-review':'reviewer-vote';return node;};
const list=items=>h('ul',{class:'list'},...(items||[]).map(item=>h('li',{},text(item))));
const artifacts=data=>data.research.artifacts||[];
function criterionText(criterion,questions=[]){const key=String(criterion||'');if(key.startsWith('rq:')){const question=questions.find(q=>q.rq_id===key.slice(3));return question?'研究问题：'+question.question:'必答研究问题尚未落实';}const named=({grounding:'论断与证据依据',alignment:'研究目标一致性',constraints:'研究约束',consistency:'内容一致性',falsifiability:'可证伪性',identifiability:'方法可识别性',fidelity:'方法与假说表述保真'})[key]||label(key);return named===key?'需要落实的阶段要求':named;}
function reviewBlockers(items,questions){return h('section',{class:'section','data-testid':'review-blockers'},h('h3',{},'仍然阻断下一阶段的事项'),card(...items.map(item=>{const code=typeof item==='string'?item:item.criterion||item.code;return h('div',{class:'review-item'},h('strong',{class:'small'},criterionText(code,questions)),typeof item==='object'&&item.reason?h('p',{},item.reason):null,details('原始阻断记录',item));})));}
export function currentChain(data){
  const all=data?.research?.artifacts||[],selected=data?.research?.current_selection?.version_id;
  const tree=data?.policy?.research_tree;
  if(tree?.enabled){const path=(tree.active_version_ids||[]).map(id=>all.find(v=>v.version_id===id)).filter(Boolean);return Object.fromEntries(['idea','method','proposal','experiment_plan'].map(kind=>[kind,path.find(v=>v.kind===kind)||null]));}
  const idea=all.find(v=>v.kind==='idea'&&v.version_id===selected),focus=all.find(v=>v.version_id===data?.policy?.focus?.version_id);
  if(!idea)return {idea:null,method:null,proposal:null};
  const methods=all.filter(v=>v.kind==='method'&&(v.dependencies||[]).some(d=>d.version_id===idea.version_id));
  const focusMethod=focus?.kind==='method'?focus:focus?.kind==='proposal'?methods.find(m=>(focus.dependencies||[]).some(d=>d.version_id===m.version_id)):null;
  const method=methods.find(m=>m.version_id===focusMethod?.version_id)||(methods.length===1?methods[0]:null);
  const proposals=method?all.filter(v=>v.kind==='proposal'&&(v.dependencies||[]).some(d=>d.version_id===method.version_id)):[];
  const proposal=proposals.find(p=>p.version_id===focus?.version_id)||(proposals.length===1?proposals[0]:null);
  const plans=proposal?all.filter(v=>v.kind==='experiment_plan'&&(v.dependencies||[]).some(d=>d.version_id===proposal.version_id)):[];
  const experiment_plan=plans.find(p=>p.version_id===focus?.version_id)||(plans.length===1?plans[0]:null);
  return {idea,method,proposal,experiment_plan,ambiguousMethod:methods.length>1&&!method,ambiguousProposal:proposals.length>1&&!proposal};
}
const requirements=items=>(items||[]).length?h('div',{class:'requirements'},h('strong',{class:'small'},'待落实要求 / 继承限制'),...(items||[]).map(item=>h('p',{},typeof item==='string'?item:item.text||item.reason||text(item),item.required_by?h('small',{class:'muted'},' · '+item.required_by):null))):null;
export function evidenceLinks(ids,packet=null){return h('div',{},...(ids||[]).map(id=>button(short(id),()=>{if(id.startsWith('packet:/')){let value=packet;for(const key of id.slice(8).split('/').map(x=>x.replaceAll('~1','/').replaceAll('~0','~')))value=value?.[key];openDrawer('审核材料引用',h('div',{},h('code',{},id),value===undefined?notice('请在本审核的输入包中查看该引用。'):h('div',{class:'readonly-value'},text(value))));}else showEvidence(id);},{class:'evidence-link',title:id,'data-testid':id.startsWith('packet:/')?'packet-reference':'evidence-link','data-evidence-id':id})));}
export async function showEvidence(id){const run=state.run;const epoch=state.viewEpoch;openDrawer('证据 · '+short(id),h('p',{class:'loading'},'正在定位原文…'));try{const data=await request(root(run)+'/evidence/'+encodeURIComponent(id));if(run!==state.run||epoch!==state.viewEpoch)return;const evidence=data.evidence||{};const location=data.location||{};const source=data.source||{};const content=h('div',{},h('p',{class:'eyebrow'},label(evidence.review_status||evidence.status)),h('h3',{},evidence.claim||'来源片段'),h('p',{class:'muted small'},source.title||evidence.paper_id),location.located?h('div',{class:'source-context'},location.before||'',h('mark',{'data-testid':'located-quote'},location.quote||evidence.quote||''),location.after||''):notice('无法可靠定位原文：'+(location.reason||'来源缺少可验证 span。以下仅为已存引用。'),'warning'),!location.located?h('blockquote',{class:'quote'},evidence.quote||'没有保存引用'):null,requirements(evidence.limitations||[]),details('证据与位置标识',{evidence_id:id,paper_id:evidence.paper_id,section_id:evidence.section_id,quote_start:evidence.quote_start,quote_end:evidence.quote_end,location_status:location.reason}));if(evidence.paper_id)content.append(h('a',{class:'button',href:root(run)+'/sources/'+encodeURIComponent(evidence.paper_id)+'/content',target:'_blank',rel:'noopener'},'打开已核验的原始文件'));if(evidence.paper_id&&evidence.section_id)content.append(button('查看完整章节',async()=>{try{const data=await request(root(run)+'/sources/'+encodeURIComponent(evidence.paper_id)+'/sections/'+encodeURIComponent(evidence.section_id));openDrawer('来源章节',h('div',{},h('h3',{},data.section?.title),h('div',{class:'source-context'},data.section?.text||'')));}catch(e){toast(e.message);}}));replace($('#drawer-content'),content);const hash=new URL(window.location.href);hash.hash='#/'+state.page+'?'+new URLSearchParams({run, ...(state.version?{version:state.version}:{}),citation:id});history.replaceState(null,'',hash);}catch(error){if(run===state.run)replace($('#drawer-content'),errorView(error,()=>showEvidence(id)));}}
export async function showDecision(stepId){try{const item=await request(root(state.run)+'/policy/decisions/'+encodeURIComponent(stepId));openDrawer('Policy 决定',h('div',{},pill(item.status),h('h3',{},label(item.action)),details('观察输入',item.observation||item.observation_json),details('决定与理由',item.decision||item.decision_json),details('独立动作审计',item.audit||item.audit_json),details('执行结果',item.result||item.result_json)));}catch(error){toast(error.message);}}
function requestCard(item,data){const answer=h('textarea',{'aria-label':'回答研究待办',placeholder:'填写你的决定；这不会自动拨款或启动模型。','data-testid':'research-answer','data-draft-key':'research-answer:'+item.request_id});const status=h('div');return card(h('div',{class:'row spread'},pill(item.status),item.answered?pill('complete'):null),h('h3',{},item.question||'研究需要你的输入'),h('p',{class:'muted small'},item.reason||''),item.options?.length?list(item.options):null,item.answered?notice('回答已记录。预算和运行控制仍需单独操作。'):h('div',{},field('你的回答',answer),button('保存回答',async event=>{const control=event.currentTarget;if(!answer.value.trim()){answer.focus();return;}control.disabled=true;try{await post(root(state.run)+'/research-requests/'+encodeURIComponent(item.request_id)+'/responses',{expected_mandate_version:data.policy.mandate?.version_id||data.policy.mandate?.mandate_version||null,idempotency_key:uid(),answer:answer.value,actor:'user'});replace(status,notice('回答已保存；没有追加预算或发起模型调用。'));state.refresh?.();}catch(e){replace(status,notice(e.message,'error'));control.disabled=false;}},{class:'button primary','data-write':'true','data-testid':'save-research-answer'}),status));}
export async function overview(ctx){const data=ctx.data,contract=data.research.topic_contract,selected=data.research.current_selection,chain=currentChain(data),current=chain.idea;
  const latest=(data.policy.conclusions||[]).at(-1),saved=readPosition(ctx.run),fallback=data.policy.focus?.version_id||selected?.version_id;
  const reading=saved||(fallback?{page:'design',version:fallback,scroll:0,title:'当前研究焦点'}:null);
  const node=h('div',{},h('section',{class:'card hero'},h('div',{class:'eyebrow'},'当前研究'),h('h2',{},contract?.payload?.topic||'先明确研究问题'),h('p',{class:'muted'},current?(data.policy?.research_tree?.enabled?'当前路径：':'当前推荐：')+current.payload.title+' · 版本 '+current.revision_number:data.policy?.research_tree?.enabled?'尚未选择推进路径；其他候选保留。':selected?'先前推荐已过期，请查看原版本并重新评估。':'尚未选择候选。先从证据与独立审核开始。'),h('div',{class:'row'},reading?button('继续上次阅读',()=>navigate(reading.page,{version:reading.version,scroll:reading.scroll}),{class:'button primary','data-testid':'continue-reading'}):button('查看候选与依据',()=>navigate('candidates'),{class:'button primary'}),button('📖 成果阅读器',()=>navigate('reader'),{class:'button','data-testid':'open-reader-view'}),button('研究契约',()=>editContract(ctx)),h('a',{class:'button',href:root(ctx.run)+'/research-delivery?'+new URLSearchParams({format:'html',...(state.round_id?{round_id:state.round_id}:{})}),target:'_blank',rel:'noopener','data-testid':'export-progress'},'导出已有成果')),reading?h('p',{class:'muted small'},'打开原精确版本：'+reading.title):null));
  node.append(roundPanel(ctx,()=>startResearch(ctx)));
  if(data.policy?.topic_core&&(data.policy.topic_core.protocol!=='idea-first-evidence/v3'||data.policy.topic_core.core_set_id))node.append(topicCorePanel(ctx,data.policy.topic_core,showEvidence));
  for(const execution of data.runtime?.executions||[])if(execution.failure)node.append(executionFailurePanel(ctx,execution));
  if(data.policy?.search_obligations)node.append(searchObligationsPanel(ctx,data.policy.search_obligations));
  if(selected){const recommended=artifacts(data).find(item=>item.version_id===selected.version_id);const capability=permission(data.ui_actions,'rollback_preview');node.append(card(h('div',{class:'row spread'},h('span',{class:'small'},recommended?'当前推荐：'+recommended.payload.title+' · 版本 '+recommended.revision_number:'当前推荐已过期'),actionButton('预览撤销选择',capability,()=>withdrawSelection(ctx,capability),{'data-testid':'rollback-selection'})),details('选择记录',selected)));}
  for(const pending of data.policy?.pending_author_reviews||[])node.append(notice('待独立评审：'+label(pending.kind)+' · '+short(pending.version_id)+'。程序安排评审，尚未授予资格。'));
  const lastOutcome=data.policy?.outcomes?.at(-1);if(lastOutcome?.result?.author_result==='unchanged')node.append(notice('最近一次作者任务未改变研究内容；这不表示科研进展，也不表示审核通过。'));
  const feedback=(data.policy?.problems||[]).filter(p=>p.feedback?.length);if(feedback.length)node.append(section('当前稿与历史审核反馈',...feedback.map(p=>card(h('strong',{},criterionText(p.criterion,contract?.payload?.questions||[])),h('p',{},({current_blocker:'核心阻断',advisory:'未解决建议',awaiting_review:'旧版意见 · 当前稿待核验',resolved:'当前评审已解决',historical:'历史意见'})[p.applicability]||'待核验'),details('来源版本与原始意见',p.feedback)))));
  if(!contract)node.append(notice('尚无冻结的研究契约。先定义研究问题和允许范围，再启动研究。','warning'));
  const questions=contract?.payload?.questions||[];node.append(section('研究问题',questions.length?card(...questions.map(q=>h('div',{class:'review-item'},h('div',{class:'row'},h('code',{},q.rq_id),...(contract.payload.required_rq_ids_by_stage?.proposal||[]).includes(q.rq_id)?[h('span',{class:'pill blue'},'必答')]:[]),h('p',{},q.question)))):empty('还没有研究问题','可以创建或编辑研究契约，不会调用模型。')));
  const pending=(data.policy.requests||[]).filter(x=>!x.answered);if(pending.length){const cards=[];for(const item of pending){if(item.status==='needs_resources'&&item.requirements?.length){cards.push(card(h('div',{class:'row spread'},pill(item.status),h('h3',{},item.question||'需要补充资源')),h('p',{},item.reason||''),requirements(item.requirements),button('检查并补充资源',()=>openDeferred(ctx,'资源缺口与可用资源',()=>resourceInventoryPanel({runId:ctx.run,executionId:item.execution_id,resourceRequest:item,onChanged:()=>state.refresh?.()})),{'data-testid':'open-resource-inventory'})));}else cards.push(requestCard(item,data));}node.append(section('需要你的决定',...cards));}
  const blockers=(current?.eligibility?.blocking_reasons||[]);if(blockers.length)node.append(section('当前阻塞',card(list(blockers))));
  if(latest)node.append(section('最新研究结论',card(h('div',{class:'row'},pill(latest.status),h('span',{class:'muted small'},'实证有效性：'+(latest.empirically_validated?'已声明':'未证明'))),latest.status==='plan_delivered'?notice('完整计划已交付；评审资格与未解决缺陷单独保留，未授权实验执行。'):latest.status==='plan_reviewed'?notice('实验计划已完成单人独立评审；实现和实验执行尚未授权。'):latest.status==='proposal_reviewed'?notice('流程已完成；设计资格：'+label(latest.design_qualification)+ '。未解决意见保留，未进行实验。'):null,h('p',{},latest.reason),h('p',{class:'small'},text(latest.scope)),requirements(latest.unresolved),latest.detail_url?button('查看完整结论',()=>historyDetail(ctx,latest),{'data-testid':'conclusion-detail'}):details('替代方案与重开条件',{alternatives:latest.alternatives,reopen_conditions:latest.reopen_conditions,r5_todos:latest.r5_todos}))));
  node.append(section('当前研究链',...['idea','method','proposal','experiment_plan'].map(kind=>{const item=chain[kind];const missing={idea:'尚未选择候选',method:chain.ambiguousMethod?'需要明确当前方法':'尚未形成方法',proposal:chain.ambiguousProposal?'需要明确当前提案':'尚未形成提案',experiment_plan:'尚未形成实验计划'}[kind];return card(h('div',{class:'row spread'},h('div',{},h('div',{class:'eyebrow'},label(kind)),h('h3',{},item?.payload?.title||item?.payload?.objective||missing)),item?pill(item.eligibility?.qualification):null),item?button('继续阅读'+label(kind),()=>navigate('design',{version:item.version_id})):h('p',{class:'muted small'},kind==='method'?'先选择合格 Idea，再形成绑定该版本的方法。':kind==='proposal'?'先完成精确方法链，再形成可独立审核的提案。':kind==='experiment_plan'?'从合格提案形成计划，独立评审后准备实现。':'通过候选比较明确研究方向。'));})));
  node.append(section('实验与准备',h('p',{class:'muted small'},'当前任务与资格已显示；按需查看完整准备、实现、实验及交接记录。'),button('查看实验与准备详情',()=>openDeferred(ctx,'实验与准备详情',()=>experimentSection(ctx,'overview')),{'data-testid':'open-experiment-history'})));
  node.append(historyEntry(ctx));
  node.append(h('details',{class:'disclosure'},h('summary',{},'历史材料与技术记录'),h('p',{class:'muted small'},'旧协议材料保留只读；历史 accepted 不改变当前 R1 科学资格。'),button('打开历史材料',()=>legacyMaterials(ctx),{'data-testid':'legacy-materials'})));
  return node;
}
function executionFailurePanel(ctx,execution){
  const failure=execution.failure,operation=failure.latest_operation||{},budget=execution.budget||{};
  const reasons={model_context_exceeded:'上下文超限'};
  const title=['最近相关执行失败',failure.status,operation.http_status>=400?'HTTP '+operation.http_status:null,reasons[operation.error_code]||operation.error_code].filter(Boolean).join(' · ');
  const panel=section('执行停止原因',card(h('h3',{'data-testid':'current-execution-failure'},title),
    h('p',{'data-testid':'current-execution-error'},failure.message||'失败已记录，完整详情按需查看。'),
    failure.message_truncated?h('p',{class:'muted small'},'此处为错误摘要；原错误全文保留在执行详情。'):null,
    h('p',{'data-testid':'failure-billing-state'},'本执行已结算 '+money(budget.settled_cost_microusd)+' · '+(budget.unknown_hold_microusd>0?'计费未确认，占用继续保留 '+money(budget.unknown_hold_microusd):'未确认计费占用 '+money(budget.unknown_hold_microusd||0))),
    operation.operation_id?h('p',{class:'muted small'},'原操作 '+short(operation.operation_id)+' · '+label(operation.transport_status)+' · '+label(operation.billing_status)):null,
    h('div',{class:'row'},button('查看原执行详情',()=>historyDetail(ctx,{title:'原执行详情',detail_url:execution.detail_url}),{'data-testid':'failed-execution-detail'}),
      operation.detail_url?button('完整操作记录（按需）',()=>historyDetail(ctx,{title:'完整操作记录',detail_url:operation.detail_url}),{'data-testid':'failed-operation-detail'}):null)));
  panel.dataset.testid='current-failure-panel';
  return panel;
}
function searchObligationsPanel(ctx,value){
  const states={not_required:'尚未冻结此检索策略',topic_search_required:'待完成Topic初始检索',atom_search_required:'关键技术原子待定向补搜',technical_basis_unbound:'关键技术原子尚未绑定',atom_search_technical_pending:'原子补搜遇到技术阻塞',atom_search_unknown:'原子补搜结果待核对',ready:'当前版本的检索义务已完成'};
  const topic=value.topic_search||{},atoms=value.atoms||{},bound=!!value.version_id;
  const phase=!bound&&value.protocol?(topic.completed?'Topic初检已完成；尚未选定技术依据':'待完成Topic初检；尚未选定技术依据'):states[value.status]||value.status;
  const panel=section('Topic检索与当前版本引用闭包',h('p',{'data-testid':'search-obligations-status'},phase),
    h('p',{'data-testid':'topic-search-progress'},'Topic初始检索：'+(topic.completed?'已完成':value.status==='not_required'?'尚未启用':'待完成')+' · '+(topic.count||0)+' 条有效处置记录'),
    h('p',{'data-testid':'atom-search-progress'},bound?'当前绑定依据的关键技术原子：'+(atoms.completed||0)+' / '+(atoms.required||0)+' 已完成定向检索 · '+(atoms.pending||0)+' 待补搜':'当前绑定依据：尚未选定，不统计完成或待补搜数量；课题补搜记录另见详情。'),
    h('p',{class:'muted small'},'检索处置完成不表示科学充分；支持、反驳、边界条件与缺口仍由独立Review判断。'));
  panel.dataset.testid='search-obligations';
  if(value.blocking_reasons?.length)panel.append(h('div',{'data-testid':'search-obligations-blockers'},list(value.blocking_reasons.map(item=>typeof item==='string'?states[item]||item:item.message||item.reason||states[item.code]||item.code))));
  panel.append(h('div',{class:'row'},button('查看原子检索与来源审核',()=>openDeferred(ctx,'原子检索与来源审核',async()=>{const detail=await ctx.get('/atom-evidence');const needs=Array.isArray(detail)?detail:detail.needs||[];return needs.length?atomEvidencePanel(needs,ctx):empty('尚无原子补搜记录','查询、失败、证据关系和来源Review会按原记录保留。');}),{'data-testid':'open-search-evidence'}),button('查看检索决策历史',()=>historyDrawer(ctx,'decisions'),{'data-testid':'open-search-history'})));
  return panel;
}
function legacyMaterials(ctx){const options=[['/proposal','历史 Proposal'],['/versions','历史版本'],['/rubrics','历史 Rubrics'],['/baseline','历史 Baseline'],['/ledger','原始技术账本'],['/api/comparison','跨课题历史 Comparison']];const select=h('select',{'aria-label':'历史材料类型'},...options.map(([value,title])=>h('option',{value},title)));const body=h('div');const load=async()=>{replace(body,h('p',{class:'loading'},'正在读取历史材料…'));try{const path=select.value.startsWith('/api/')?select.value:root(ctx.run)+select.value;const value=await request(path);if(state.run!==ctx.run)return;replace(body,details('旧协议原始记录（只读）',value));body.querySelector('details').open=true;}catch(error){replace(body,errorView(error,load));}};select.onchange=load;openDrawer('历史材料与技术记录',h('div',{},notice('以下材料不授予当前阶段资格，也不会触发模型或修改版本。'),field('材料',select),body));load();}

async function openDeferred(ctx,title,load){
  const host=h('div',{},h('p',{class:'loading'},'正在读取已保存的详情…'));
  openDrawer(title,host);
  const perform=async()=>{try{const content=await load();if(ctx.current())replace(host,content);}catch(error){if(error.name!=='AbortError'&&ctx.current())replace(host,errorView(error,perform));}};
  await perform();
}

const historyCollections=[['decisions','Policy 决定'],['versions','科学版本'],['executions','执行记录'],['families','研究路线'],['admissions','委派与输入'],['outcomes','动作结果'],['strategy_windows','策略与停滞'],['conclusions','研究结论'],['operations','操作与费用'],['calls','原始调用']];
function historyEntry(ctx,initial='decisions'){
  const titles=new Map(historyCollections),counts=(ctx.data.history?.collections||[]).filter(item=>item.total>0)
    .map(item=>(titles.get(item.collection)||item.collection)+' '+item.total+' 条').join(' · ');
  return section('完整研究历史',h('p',{class:'muted small'},'原始输入、响应、Review、失败及费用保留；展开后按页读取，详情按精确记录打开。'),
    counts?h('p',{class:'muted small','data-testid':'history-counts'},counts):null,
    h('div',{class:'row'},button(initial==='executions'?'查看全部执行历史':'查看完整研究历史',()=>historyDrawer(ctx,initial),{'data-testid':'workbench-history'}),
      ...[['research_requests_url','问题与回答','open-request-history'],['contract_versions_url','契约版本','open-contract-history'],['ledger_url','原始账本','open-ledger-history'],['full_view_url','完整研究状态（按需）','open-full-history']]
        .filter(([key])=>ctx.data.history?.[key]).map(([key,title,testid])=>button(title,
          ()=>historyDetail(ctx,{title,detail_url:ctx.data.history[key]}),{'data-testid':testid}))));
}

async function historyDetail(ctx,item){
  const prefix=root(ctx.run),path=item.detail_url;
  if(typeof path!=='string'||!path.startsWith(prefix+'/'))throw new Error('历史详情必须引用当前课题的记录。');
  await openDeferred(ctx,item.title||'完整历史记录',async()=>{
    const value=await ctx.get(path.slice(prefix.length));
    const record=value&&typeof value==='object'&&!Array.isArray(value)?value:{value};
    const nested=record.stored_record||record.item;
    const brief=nested&&typeof nested==='object'&&!Array.isArray(nested)?nested:record;
    const summaryKeys=['schema_version','status','phase','action','kind','created_at','id','step_id','execution_id','version_id','job_id','operation_id','call_id','bundle_id'];
    const names={observation:'观察输入',decision:'决定与理由',audit:'独立动作审计',result:'执行结果',stored_record:'原保存记录',requests:'研究问题',responses:'用户回答'};
    const content=h('div',{'data-testid':'history-record'},notice('原记录按字段完整保留，展开所需字段后读取正文；不会修改历史或触发科研执行。'),
      item.id?h('code',{},item.id):null,
      ...summaryKeys.filter(key=>Object.hasOwn(brief,key)&&['string','number','boolean'].includes(typeof brief[key])&&String(brief[key]).length<=240)
        .map(key=>h('p',{class:'muted small','data-testid':'history-summary'},key+': '+String(brief[key]))));
    for(const [key,body]of Object.entries(record)){
      // The wrapper also preserves a top-level null/false/empty value exactly.
      const field=h('details',{class:'disclosure','data-history-field':key,'data-testid':'history-field'},
        h('summary',{},(names[key]?names[key]+' · ':'')+key));
      let loaded=false;
      field.addEventListener('toggle',()=>{
        if(!field.open||loaded)return;
        const serialized=JSON.stringify({[key]:body},null,2),limit=64*1024,starts=[0];
        for(let begin=0;begin<serialized.length;){
          let end=Math.min(begin+limit,serialized.length);
          if(end<serialized.length&&serialized.charCodeAt(end-1)>=0xD800&&serialized.charCodeAt(end-1)<=0xDBFF
              &&serialized.charCodeAt(end)>=0xDC00&&serialized.charCodeAt(end)<=0xDFFF)end--;
          starts.push(end);begin=end;
        }
        loaded=true;let page=0;const pages=starts.length-1;
        const pre=h('pre',{class:'json-detail','data-testid':'history-field-text'}),position=h('span',{'data-testid':'history-field-position'});
        const previous=button('上一页',()=>{page--;render();},{'data-testid':'history-field-previous'});
        const next=button('下一页',()=>{page++;render();},{'data-testid':'history-field-next'});
        const download=button('下载此字段完整 JSON',()=>{
          const url=URL.createObjectURL(new Blob([serialized],{type:'application/json;charset=utf-8'}));
          const link=document.createElement('a');link.href=url;
          link.download=('history-'+(item.id||'record')+'-'+key).replace(/[^a-z0-9_.-]/gi,'_').slice(0,180)+'.json';
          link.hidden=true;document.body.append(link);link.click();link.remove();
          setTimeout(()=>URL.revokeObjectURL(url),1000);
        },{'data-testid':'history-field-download'});
        const render=()=>{
          pre.textContent=serialized.slice(starts[page],starts[page+1]);
          position.textContent='第 '+(page+1)+' / '+pages+' 页 · 文本位置 '+(starts[page]+1)+'–'+starts[page+1]+' / '+serialized.length;
          previous.disabled=page===0;next.disabled=page===pages-1;
        };
        field.append(pre,h('div',{class:'row'},...(pages>1?[previous,position,next]:[]),download));render();
      });
      content.append(field);
    }
    return content;
  });
}

function historyDrawer(ctx,initial){
  const select=h('select',{'aria-label':'研究历史类型'},...historyCollections.map(([value,title])=>h('option',{value},title)));
  select.value=initial;const body=h('div'),pager=h('div',{class:'pagination'});let cursor='0',next=null,generation=0;
  const load=async(reset=false)=>{
    if(reset){cursor='0';replace(body);}
    const current=++generation,collection=select.value;replace(pager,h('p',{class:'loading'},'正在读取历史摘要…'));
    try{
      const value=await ctx.get('/workbench-history?'+new URLSearchParams({collection,cursor,limit:'20'}));
      if(current!==generation||!ctx.current())return;
      if(reset&&!value.items?.length)body.append(empty('没有这类历史记录','空集合不代表科研结论已被证明。'));
      for(const item of value.items||[])body.append(card(h('div',{class:'row spread'},h('strong',{},item.title||short(item.id)),item.status?pill(item.status):null),
        h('p',{class:'muted small'},item.created_at||''),h('code',{},item.id),
        button('查看完整记录',()=>historyDetail(ctx,item),{'data-testid':'history-detail'})));
      next=value.next_cursor;replace(pager,h('span',{class:'muted'},'共 '+value.total+' 条'),next!==null&&next!==undefined?
        button('加载更多历史',()=>{cursor=String(next);return load();},{'data-testid':'history-next'}):null);
    }catch(error){if(error.name!=='AbortError'&&current===generation&&ctx.current())replace(pager,errorView(error,()=>load(reset)));}
  };
  select.onchange=()=>load(true);
  openDrawer('完整研究历史',h('div',{},field('记录类型',select),body,pager));
  load(true);
}
export async function editContract(ctx){const contract=ctx.data.research.topic_contract;if(!contract){state.createContract?.();return;}const host=h('div');openDrawer('研究契约',host);await mountEditor(host,contract,{actions:ctx.data.ui_actions,contract:true,isCurrent:()=>state.run===ctx.run});}
export async function candidates(ctx){const original=ctx.data;const detailRows=await Promise.all((original.research.candidates||[]).map(async item=>item.summary?await ctx.get('/versions/'+encodeURIComponent(item.version_id)):null));const candidates=(original.research.candidates||[]).map((item,index)=>detailRows[index]?{...detailRows[index].version,eligibility:detailRows[index].eligibility,active:item.active}:item);const data={...original,research:{...original.research,candidates},ui_actions:[...(original.ui_actions||[]),...detailRows.flatMap(item=>item?.ui_actions||[])]};ctx={...ctx,data};const panel=h('div'),historicalHost=h('div');const activeCandidates=candidates.filter(item=>item.active!==false),historicalCandidates=candidates.filter(item=>item.active===false);const compareHost=h('div');const renderCompare=()=>{const picked=candidates.filter(x=>state.compare.has(x.version_id));replace(compareHost);if(!picked.length)return;const grid=h('div',{class:'compare-grid',style:'--columns:'+picked.length},...picked.map(item=>card(h('h3',{},(item.payload.title||item.payload.objective||label(item.kind))),pill(item.eligibility.qualification),...['mechanism','prediction','falsifier'].map(key=>h('div',{},h('div',{class:'comparison-label'},({mechanism:'机制',prediction:'预测',falsifier:'反证'})[key]),h('p',{class:'small'},item.payload[key]||'未提供'))),requirements(item.eligibility.open_requirements),evidenceLinks(item.evidence.map(x=>x.evidence_id)))));compareHost.append(section('并列比较 · '+picked.length+'/3',grid));};
  panel.append(h('div',{class:'section-head'},h('h2',{},'候选方向'),h('span',{class:'muted small'},'最多并列比较 3 个；资格由后端判定')));
  if(!candidates.length)panel.append(empty('尚无候选','先准备研究契约与证据，再显式启动研究。'));
  for(const item of [...activeCandidates,...historicalCandidates]){const target=item.active===false?historicalHost:panel;const check=h('input',{type:'checkbox',checked:state.compare.has(item.version_id),'aria-label':'比较 '+(item.payload.title||item.payload.objective||label(item.kind))});check.onchange=()=>{if(check.checked&&state.compare.size>=3){check.checked=false;toast('最多同时比较 3 个候选');return;}check.checked?state.compare.add(item.version_id):state.compare.delete(item.version_id);renderCompare();};const selected=data.research.current_selection?.version_id===item.version_id;target.append(h('article',{class:'card'+(selected?' selected':''),'data-testid':'candidate-card'},h('div',{class:'row spread'},h('div',{class:'row'},pill(item.eligibility.qualification),selected?h('span',{class:'pill blue'},'当前推荐'):null,item.active===false?h('span',{class:'pill'},'非活跃'):null),h('label',{class:'check'},check,'比较')),h('h3',{class:'candidate-title'},(item.payload.title||item.payload.objective||label(item.kind))),h('p',{class:'small'},item.payload.mechanism),h('p',{class:'muted small'},'预测：'+(item.payload.prediction||'未提供')),evidenceLinks((item.evidence||[]).map(x=>x.evidence_id)),h('div',{class:'row'},button('查看与编辑',()=>navigate('design',{version:item.version_id})),button('查看审核',()=>navigate('reviews',{version:item.version_id})),actionButton('选择此候选',permission(data.ui_actions,'promote',item.version_id),()=>promote(ctx,item),{'data-testid':'promote-candidate'}))));}
  if(historicalCandidates.length)panel.append(h('details',{class:'disclosure','data-testid':'historical-candidates'},h('summary',{},'历史候选 · '+historicalCandidates.length),h('p',{class:'muted small'},'活跃状态来自研究记录；历史内容、审核与比较仍可查看。'),historicalHost));
  if(data.policy?.research_tree?.enabled)panel.append(section('研究树',h('p',{class:'muted small'},'当前路径：'+(data.policy.research_tree.active_version_ids||[]).map(short).join(' → ')),button('展开研究树与分支历史',()=>openDeferred(ctx,'研究树与分支历史',async()=>researchTreePanel({...data,policy:{...data.policy,research_tree:await ctx.get('/research-tree')}})),{'data-testid':'open-research-tree'})));panel.append(compareHost);renderCompare();panel.append(section('原子补证',button('查看补证需求与证据卡',()=>openDeferred(ctx,'原子补证需求与证据卡',async()=>{const value=await ctx.get('/atom-evidence');const needs=Array.isArray(value)?value:value.needs||[];return needs.length?atomEvidencePanel(needs,ctx):empty('尚无原子补证记录','查询、关系、限制与审核引用会在这里按原记录显示。');}),{'data-testid':'open-atom-evidence'})));panel.append(historyEntry(ctx));const evidenceHost=h('div');panel.append(section('证据浏览',evidenceHost));await evidenceBrowser(ctx,evidenceHost);return panel;
}
function withdrawSelection(ctx,capability){const reason=h('textarea',{'aria-label':'撤销选择原因'});openDrawer('撤销当前选择',h('div',{},notice('先查看只读预览；原版本、审核和费用都会保留。'),field('原因',reason),button('预览撤销',()=>{if(reason.value.trim().length<3){reason.focus();return;}previewCommand('撤销选择预览','/rollbacks/preview','/rollbacks',{...capability.refs,reason:reason.value});},{'data-testid':'preview-rollback'})));}
async function promote(ctx,item){const capability=permission(ctx.data.ui_actions,'promote',item.version_id);if(!capability.enabled)return;const reason=h('textarea',{'aria-label':'候选选择依据',placeholder:'说明与其他候选比较后选择此版本的具体理由。'});const status=h('div');openDrawer('选择候选',h('div',{},h('h3',{},(item.payload.title||item.payload.objective||label(item.kind))),notice('选择只保存决策，不代表假设已得到证明。'),field('选择依据',reason),button('确认选择',async event=>{const control=event.currentTarget;if(reason.value.trim().length<3){reason.focus();return;}control.disabled=true;try{await post(root(ctx.run)+'/promotions',{...capability.refs,idempotency_key:uid(),reason:reason.value,comparison_refs:[...new Set([item.version_id,...state.compare])],execution_context:human()});toast('已保存选择，正在核对最新状态');state.refresh?.();}catch(e){replace(status,notice(e.message,'error'));control.disabled=false;}},{class:'button primary','data-write':'true','data-testid':'confirm-promote'}),status));}
async function evidenceBrowser(ctx,host){const search=h('input',{type:'search',placeholder:'搜索论断或来源',class:'search-input','aria-label':'搜索证据'});const rq=h('select',{'aria-label':'筛选研究问题'},h('option',{value:''},'所有研究问题'),...(ctx.data.research.topic_contract?.payload?.questions||[]).filter(q=>(ctx.data.research.topic_contract.payload.scope_rq_ids||[]).includes(q.rq_id)).map(q=>h('option',{value:q.rq_id},q.rq_id)));const status=h('select',{'aria-label':'筛选证据状态'},...['','admitted','rejected'].map(x=>h('option',{value:x},x||'所有准入状态')));const relation=h('select',{'aria-label':'筛选证据关系'},...['','supports','contradicts','mixed','insufficient'].map(x=>h('option',{value:x},x||'所有关系')));const rows=h('div');const pages=h('div',{class:'pagination'});let cursor=null,generation=0,controller;
  const load=async(append=false)=>{controller?.abort();controller=new AbortController();const current=++generation;const params=new URLSearchParams({limit:'20'});for(const [k,v]of Object.entries({q:search.value,rq_id:rq.value,status:status.value,relation:relation.value,cursor:append?cursor:null}))if(v)params.set(k,v);try{const response=await ctx.get('/evidence-browser?'+params,{watch:true,signal:controller.signal});if(current!==generation||!ctx.current())return;if(!append)replace(rows);const items=response.items||[];if(!items.length&&!append)rows.append(empty('没有匹配的证据','调整筛选条件；空结果不表示研究问题已被回答。'));for(const item of items){const evidence=item.evidence||item;rows.append(card(h('div',{class:'row spread'},pill(evidence.review_status||evidence.status),h('span',{class:'mono'},short(evidence.evidence_id))),h('p',{class:'small'},evidence.claim),button(evidence.quote||'查看原文位置',()=>showEvidence(evidence.evidence_id),{class:'evidence-link',style:'text-align:left;white-space:normal','data-testid':'evidence-quote'})));}cursor=response.next_cursor;replace(pages,h('span',{class:'muted'},'共 '+(response.total??items.length)+' 条'),cursor?button('加载更多',()=>load(true)):null);}catch(error){if(error.name!=='AbortError')replace(rows,errorView(error,()=>load()));}};
  for(const input of [search,rq,status,relation])input.value=ctx.controlValue?.(input.getAttribute('aria-label'),input.value)??input.value;
  const form=h('form',{class:'card compact',onsubmit:e=>{e.preventDefault();load();}},search,h('div',{class:'row'},field('研究问题',rq),field('准入',status),field('关系',relation),h('button',{class:'button',type:'submit'},'筛选')));replace(host,form,rows,pages);await load();
}
export async function design(ctx){const data=ctx.data;const all=artifacts(data);const host=h('div');let version=all.find(x=>x.version_id===state.version);let detail=null;if(state.version&&!version){detail=await ctx.get('/versions/'+encodeURIComponent(state.version));version=detail.version;}if(!version){const chain=currentChain(data);version=chain.experiment_plan||chain.proposal||chain.method||chain.idea||all.find(x=>x.version_id===data.policy.focus?.version_id)||all.find(x=>x.kind==='idea');}if(!version)return empty('还没有研究方案','选定独立审核合格的 Idea 后，Method 与 Proposal 才能进入对应阶段。');
  if(!detail)detail=await ctx.get('/versions/'+encodeURIComponent(version.version_id));version={...detail.version,eligibility:detail.eligibility};const chain=[];const visit=async item=>{for(const dep of item.dependencies||[]){if(chain.some(x=>x.version_id===dep.version_id))continue;const known=all.find(x=>x.version_id===dep.version_id)||(await ctx.get('/versions/'+encodeURIComponent(dep.version_id))).version;await visit(known);}if(!chain.some(x=>x.version_id===item.version_id))chain.push(item);};await visit(version);host.append(h('div',{class:'chain'},...chain.map(item=>button(h('span',{},h('strong',{},label(item.kind)),short(item.version_id)),()=>navigate('design',{version:item.version_id}),{class:item.version_id===version.version_id?'active':'','data-testid':'chain-'+item.kind}))),h('div',{class:'row',style:'margin-bottom:16px'},button('查看此版本审核',()=>navigate('reviews',{version:version.version_id})),button('历史版本',()=>showHistory(ctx,version)),actionButton('恢复此历史内容',permission(detail.ui_actions,'restore',version.version_id),()=>previewCommand('恢复为新版本','/versions/restore/preview','/versions/restore',{...permission(detail.ui_actions,'restore',version.version_id).refs,reason:'从历史版本恢复内容以重新审核'}))));const requirementNode=requirements(detail.eligibility?.open_requirements);if(requirementNode)host.append(requirementNode);const editorHost=h('div');host.append(editorHost);await mountEditor(editorHost,version,{actions:detail.ui_actions||data.ui_actions,isCurrent:ctx.current});if(ctx.current())rememberReading(ctx.run,'design',version);try{host.append(await experimentSection(ctx,'design'));}catch(error){host.append(notice('实验计划列表读取失败：'+error.message,'error'));}return host;
}
async function showHistory(ctx,version){try{const data=await ctx.get('/artifacts/'+encodeURIComponent(version.artifact_id)+'/versions');openDrawer('版本历史',h('div',{},notice('历史内容只读；恢复会创建新版本，不覆盖旧审核。'),...data.versions.map(item=>card(h('h3',{},'版本 '+item.revision_number+' · '+(item.payload?.title||label(item.kind))),h('code',{},item.version_id),h('p',{class:'muted small'},item.created_at),button('查看此版本',()=>navigate('design',{version:item.version_id}))))));}catch(e){toast(e.message);}}
export async function reviews(ctx){const all=[...artifacts(ctx.data)],chain=currentChain(ctx.data);
  const chosen=chain.experiment_plan||chain.proposal||chain.method||chain.idea||all.find(x=>x.version_id===ctx.data.policy.focus?.version_id)||all[0];
  const identity=state.version||chosen?.version_id;if(!identity)return empty('还没有可审核的版本','创建科学版本后，才能提交独立阶段审核。');
  const [detail,history,experiment]=await Promise.all([ctx.get('/versions/'+encodeURIComponent(identity)),ctx.get('/versions/'+encodeURIComponent(identity)+'/reviews'),experimentSection(ctx,'reviews').catch(error=>notice('实验核验状态读取失败：'+error.message,'error'))]);
  const version=detail.version;if(!all.some(x=>x.version_id===version.version_id))all.push(version);const eligibility=detail.eligibility;if(ctx.current())rememberReading(ctx.run,'reviews',version);const panel=h('div',{},h('div',{class:'section-head'},h('h2',{},'独立阶段审核'),pill(eligibility.qualification)),h('p',{},(version.payload.title||version.payload.objective||label(version.kind))),h('div',{class:'row'},button('查看版本',()=>navigate('design',{version:version.version_id})),button('审核输入包',async()=>{try{openDrawer('系统构造的 ReviewPacket',details('绑定内容、范围与材料',await ctx.get('/versions/'+encodeURIComponent(version.version_id)+'/review-packet')));}catch(e){toast(e.message);}}),actionButton('提交审核',permission(detail.ui_actions||ctx.data.ui_actions,'review',version.version_id),()=>startReview(ctx,version),{class:'button primary','data-testid':'start-review'})),requirements(eligibility.open_requirements),requirements(eligibility.carried_limits));
  panel.append(h('p',{class:'muted small','data-testid':'review-policy-status'},'策略：'+(eligibility.review_policy_version||'research-stage/v1')+' · 有效评审 '+(eligibility.completed_reviewer_count??0)+' / '+(eligibility.required_reviewer_count??3)+(eligibility.review_completed?' · 评审已完成，设计资格另列':'')));
  if(eligibility.advisory_findings?.length)panel.append(section('保留的建议与限制',notice('这些意见未被删除，也不表示已经解决；在当前策略下不单独阻断中间推进。'),...eligibility.advisory_findings.map(item=>card(details('原意见',item)))));
  if(eligibility.requirement_applicability?.length)panel.append(details('原要求在当前策略下的适用性',eligibility.requirement_applicability));
  if(eligibility.blocking_reasons?.length)panel.insertBefore(reviewBlockers(eligibility.blocking_reasons,ctx.data.research.topic_contract?.payload?.questions||[]),panel.children[2]);
  const select=h('select',{'aria-label':'选择审核版本'},...all.map(item=>h('option',{value:item.version_id},label(item.kind)+' · '+(item.payload.title||item.payload.objective||label(item.kind)))));select.value=version.version_id;select.onchange=()=>navigate('reviews',{version:select.value});panel.prepend(field('版本',select));if(!history.bundles?.length){panel.append(empty('此版本尚无审核包','提交审核会使用明确模型配置和预算；不会复用其他版本的票。'),experiment);return panel;}
  const bundle=history.bundles.find(b=>b.bundle_id===eligibility.review_bundle_id)||history.bundles[0];if(history.bundles.length>1)panel.append(details('此版本的其它审核批次',history.bundles.filter(b=>b.bundle_id!==bundle.bundle_id)));const attempts=bundle.attempts||[];panel.append(h('p',{class:'muted small'},'审核绑定 '+short(bundle.binding_sha256)+' · '+(bundle.policy?.mode||'')+' · '+attempts.length+' 个评审记录'));
  for(const attempt of attempts){
    const result=attempt.result||{},items=result.items||{};
    const itemViews=Object.entries(items).map(([criterion,item])=>h('div',{class:'review-item'},
      h('div',{class:'row spread'},h('strong',{class:'small',title:criterion},criterionText(criterion,bundle.packet?.topic?.questions||[])),pill(item.verdict||item.decision||item.status)),
      h('p',{class:'review-reason'},item.reason||''),evidenceLinks([...new Set([...(item.evidence_ids||[]),...(item.evidence_refs||[]),...(item.artifact_refs||[])])],bundle.packet),requirements(item.required_changes)));
    const body=card(h('div',{class:'row spread'},pill(attempt.status),h('span',{class:'muted small'},attempt.model_family||'')),
      ...itemViews,result.decisions?details('逐项裁决',result.decisions):null,
      result.carried_limits?.length?requirements(result.carried_limits):null,
      attempt.error?notice(attempt.error,'warning'):null,
      details('调用与版本绑定',{attempt_id:attempt.attempt_id,call_ids:attempt.call_ids,job_id:attempt.job_id,recovery_id:attempt.recovery_id,binding:bundle.binding}));
    panel.append(reviewSection(attempt.role==='arbiter'?'逐项仲裁':attempt.reviewer_id,body));
  }
  panel.append(experiment);
  return panel;
}
async function profileChoice(purpose,requiresLive=false){
  const [data,defaults]=await Promise.all([request('/api/execution-profiles'),request('/api/policy-defaults')]);
  const profiles=(data.profiles||[]).filter(p=>p.current!==false&&(!requiresLive||p.payload.mode==='live')).map(p=>({...p,ready:p.validation?.purposes?.[purpose]?.ready??p.validation?.ready??false}));
  if(defaults.available&&(!requiresLive||defaults.mode==='live'))profiles.push({profile_id:'使用启动时配置',version_id:'__startup__',startup:true,payload:{mode:defaults.mode},ready:true});
  return profiles;
}
async function startReview(ctx,version){try{const profiles=await profileChoice('review',ctx.data.requires_live_mode);const select=h('select',{'aria-label':'审核执行配置'},h('option',{value:''},'选择显式审核配置'),...profiles.map(p=>h('option',{value:p.version_id},p.profile_id+(p.ready?'':' · 尚未就绪'))));const budget=h('input',{type:'number',min:'0.000001',step:'0.01',value:'0.10','aria-label':'审核预算（美元）'});const status=h('div');openDrawer('提交独立审核',h('div',{},notice((ctx.data.requires_live_mode?'此课题只接受 Live 审核配置。':'Fake 只用于隔离的离线示例。')+' 评审人数由当前版本的阶段策略决定；轻量策略 Idea / Method 一人、Proposal 三人，不自动仲裁。预算由共享账本核验。'),field('执行配置',select),field('本次预算（美元）',budget),button('确认提交审核',async event=>{const control=event.currentTarget;const profile=profiles.find(p=>p.version_id===select.value);if(!profile||!Number(budget.value)){toast('请选择配置并填写预算');return;}control.disabled=true;try{const capability=permission(ctx.data.ui_actions,'review',version.version_id);await post(root(ctx.run)+'/reviews'+(profile.startup?'':'?execution_profile_version='+encodeURIComponent(profile.version_id)),{...capability.refs,idempotency_key:uid(),mode:profile.payload.mode,budget_microusd:Math.round(Number(budget.value)*1e6),execution_context:human()});replace(status,notice('请求已受理，等待后台确认。页面会显示实际审核状态。'));state.refresh?.();}catch(e){replace(status,notice(e.message,'error'));control.disabled=false;}},{class:'button primary','data-write':'true','data-testid':'confirm-review'}),status));}catch(e){toast(e.message);}}
export async function runtime(ctx){const data=ctx.data;const panel=h('div');const executions=data.runtime.executions||[];const budgetHost=h('div');panel.append(section('费用与授权',budgetHost));const pending=[renderBudget(ctx,budgetHost)];panel.append(h('div',{class:'section-head'},h('h2',{},'执行记录'),button('启动研究',()=>startResearch(ctx),{class:'button primary','data-testid':'start-research'})));
  const current=data.policy?.current_task;if(current){const statuses={satisfied:'已满足',open:'待修改',awaiting_review:'待评审',not_in_current_review:'本次未评审',pending:'待验收',pending_authorization:'待执行授权',not_applicable:'不适用'};panel.append(h('section',{class:'card','data-testid':'current-preparation-state'},h('h3',{},'当前准备对象'),h('code',{},current.plan_version_id),pill(current.qualification?.qualification),h('p',{class:'muted small'},'当前设计资格与准备事实分别显示；历史选择理由不作为当前缺陷。'),table(['原要求','设计','准备','执行'],(current.requirements||[]).map(r=>[short(r.original_requirement_id),statuses[r.design_status]||r.design_status,statuses[r.preparation_status]||r.preparation_status,statuses[r.execution_status]||r.execution_status])),details('当前任务与原操作引用',current)));}
  if(!executions.length)panel.append((data.runtime.execution_count||0)>0?empty('当前没有未完成执行','完整执行记录保留，可从全部执行历史读取。'):empty('尚未启动执行','启动需要明确执行配置与预算；创建课题或编辑版本不会自动运行。'));
  for(const execution of executions){const actions=execution.available_actions||[];const pending=state.pendingControls.get(execution.execution_id);panel.append(h('section',{class:'card run-item '+(['running','queued','draining'].includes(execution.status)?'active':''),'data-testid':'execution-card','data-execution-id':execution.execution_id},h('div',{class:'row spread'},h('strong',{},label(execution.command?.kind||'执行')),pill(execution.status)),h('p',{class:'mono'},execution.execution_id),h('p',{class:'muted small'},'请求状态：'+label(execution.desired_control)+' · 控制版本 '+execution.control_revision),pending?notice('已请求'+label(pending)+'，等待服务端确认。'):null,h('div',{class:'row'},...['pause','resume','stop'].map(action=>button(label(action),()=>controlExecution(ctx,execution,action),{disabled:!actions.includes(action)||!!pending,class:'button '+(action==='stop'?'danger':''),title:actions.includes(action)?'请求'+label(action):execution.http_resume_blocker?.message||'当前状态不可用','data-write':'true','data-testid':'control-'+action})),button('查看此执行详情',()=>executionDetail(ctx,execution.execution_id),{'data-testid':'execution-detail'}),button('冻结配置（只读）',()=>openDeferred(ctx,'此执行的冻结配置',async()=>{const detail=await ctx.get('/executions/'+encodeURIComponent(execution.execution_id));return h('div',{},notice('已启动的执行配置不能原地修改。新配置用于新的执行。'),details('配置快照',detail.config));}),{'data-testid':'execution-config'})),recoveryNotice(execution.recovery_state),execution.error?notice(execution.error,'error'):null));}
  panel.append(historyEntry(ctx,'executions'));
  const experiments=h('div');panel.append(experiments);
  pending.push(experimentSection(ctx,'runtime').then(view=>replace(experiments,view)).catch(error=>replace(experiments,notice('实验运行状态读取失败：'+error.message,'error'))));
  const decisions=h('div');panel.append(section('近期 Policy 决定',decisions));
  pending.push(ctx.get('/policy/recent-steps').then(observation=>{replace(decisions,...(observation.recent_steps||[]).map(step=>card(h('div',{class:'row spread'},h('span',{},label(step.action)),pill(step.status)),button('查看决定、材料和审计',()=>showDecision(step.step_id),{'data-testid':'decision-detail'}))));if(!observation.recent_steps?.length)decisions.append(h('p',{class:'muted small'},'尚无 Policy 决定。'));}).catch(error=>decisions.append(notice(error.message,'error'))));
  const ops=h('div');panel.append(section('调用账本',ops));pending.push(operationBrowser(ctx,ops,executions));await Promise.all(pending);return panel;
}
function recoveryNotice(value){
  if(!value)return null;
  const labels={gathering_evidence:'正在补证',correcting_output:'正在纠正输出字段',rerouting:'正在改走其他路径',revising_core:'正在修订核心清单',waiting_engineering:'等待工程修复',waiting_reconciliation:'等待状态对账',source_alternatives_exhausted:'来源替代路径已用尽',retry_waiting:'等待自动重试',retry_ready:'可继续原调用',retry_exhausted:'模型重试已用尽',budget_exceeded:'预算不足',not_retryable:'原调用需要处理',review_pending:'待补审',review_completing:'正在补审',review_incomplete:'两轮补审后仍有未完成项',review_ready_for_gate:'补审结果待原科学 Gate 核验',review_complete:'补审已完成',scientific_revision:'需要科学修订'};
  return h('div',{},notice((labels[value.status]||value.status)+(value.retry_at?' · 下次尝试 '+new Date(value.retry_at*1000).toLocaleString():'')+(value.held_microusd?' · 保留费用预留 '+money(value.held_microusd):'')),
    value.remaining_checks?.length?table(['未完成对象','检查维度','允许引用'],value.remaining_checks.map(c=>[c.atom_id||'整体组合',c.criterion,(c.source_material_refs||[]).join(', ')])):null);
}
async function executionDetail(ctx,identity){
  await openDeferred(ctx,'精确执行详情',async()=>{
    const value=await ctx.get('/executions/'+encodeURIComponent(identity));
    return h('div',{'data-execution-id':identity},h('code',{},identity),pill(value.status),recoveryNotice(value.recovery_state),
      h('p',{class:'muted small'},'这里仅操作所选执行；任何控制仍会重新核对当前版本和服务端许可。'),
      h('div',{class:'row'},...['pause','resume','stop'].map(action=>button(label(action),()=>controlExecution(ctx,value,action,{explicit:true}),
        {disabled:!(value.available_actions||[]).includes(action),'data-write':'true','data-testid':'control-'+action}))),
      ['paused','waiting'].includes(value.status)?button('模型故障与补审恢复预检',()=>modelRecoveryPreview(ctx,identity),{'data-testid':'model-recovery-preview'}):null,
      details('此执行的完整原记录',value));
  });
}
async function modelRecoveryPreview(ctx,identity){
  await openDeferred(ctx,'模型故障与补审恢复',async()=>{
    const path='/executions/'+encodeURIComponent(identity);
    const value=await ctx.get(path+'/model-recovery-preview');
    return h('div',{},notice('最多 4 次模型尝试、2 轮漏项补审；已有响应、失败和未知费用预留全部保留。保存恢复策略后，使用原执行的恢复按钮继续运行。'),
      table(['调用','已尝试 / 上限','下一次费用上限'],(value.transport||[]).map(x=>[short(x.operation_id),x.attempts_used+' / '+x.max_attempts,money(x.next_attempt_quote_microusd)])),
      table(['审核','待补检查','补审上限'],(value.core_reviews||[]).map(x=>[short(x.operation_id),x.missing_checks.length,x.max_rounds])),
      ...(value.blocking_reasons||[]).map(x=>notice(x.message,'warning')),
      value.applicable?button('保存有界恢复策略',async event=>{const control=event.currentTarget;control.disabled=true;try{
        await post(root(ctx.run)+path+'/model-recovery',{expected_preview_id:value.preview_id,expected_control_revision:value.control_revision,idempotency_key:uid(),actor:'user',reason:'用户按预检结果采用有界模型重试与漏项补审'});
        toast('恢复策略已保存；执行仍暂停，可从原执行详情恢复运行。');state.refresh?.();
      }catch(error){toast(error.message);control.disabled=false;}},{'data-write':'true','data-testid':'model-recovery-apply'}):null,
      details('恢复绑定、费用与检查清单',value));
  });
}
async function controlExecution(ctx,execution,action,{explicit=false}={}){execution=explicit?await ctx.get('/executions/'+encodeURIComponent(execution.execution_id)):(state.data?.runtime?.executions||[]).find(item=>item.execution_id===execution.execution_id)||execution;if(!(execution.available_actions||[]).includes(action)){toast('当前运行状态已改变，请查看最新控制状态。');return;}if(action==='stop'&&!confirm('停止这个 execution？已付费响应和历史记录会保留，停止后不能恢复同一 execution。'))return;state.pendingControls.set(execution.execution_id,action);for(const node of document.querySelectorAll('[data-execution-id]'))if(node.dataset.executionId===execution.execution_id)node.querySelectorAll('[data-testid^=control-]').forEach(button=>button.disabled=true);try{await post(root(ctx.run)+'/executions/'+encodeURIComponent(execution.execution_id)+'/controls',{action,expected_control_revision:execution.control_revision,idempotency_key:uid(),actor:'user',reason:'用户在研究工作台请求'+label(action)});state.pendingControls.set(execution.execution_id,action);toast('请求已受理，等待后台确认'+label(action));state.refresh?.();}catch(e){if(e.code!=='command_pending')state.pendingControls.delete(execution.execution_id);toast(e.message);state.refresh?.();}}
async function renderBudget(ctx,host){const scope=h('select',{'aria-label':'预算范围'},h('option',{value:'topic'},'整个课题'),...(ctx.data.runtime.executions||[]).map(item=>h('option',{value:'run:'+item.execution_id},'执行 '+short(item.execution_id))));const body=h('div');const load=async()=>{try{const budget=await ctx.get('/budget?scope_id='+encodeURIComponent(scope.value),{watch:true});for(const item of budget.scopes||[])if(['action','run'].includes(item.kind)&&!Array.from(scope.options).some(x=>x.value===item.scope_id))scope.append(h('option',{value:item.scope_id},(item.kind==='run'?'执行 ':'动作 ')+short(item.scope_id)));replace(body,h('div',{class:'grid-two'},...[["已结算",budget.settled_cost_microusd],["在途预留",budget.inflight_hold_microusd],["未知费用预留",budget.unknown_hold_microusd],["可用",budget.available_microusd]].map(([title,value])=>card(h('div',{class:'eyebrow'},title),h('div',{class:'budget-number'},money(value))))),h('p',{class:'muted small','data-testid':'budget-hold-explanation'},'总预留 '+money(budget.outstanding_hold_microusd)+'；旧系统未归属费用 '+money(budget.legacy_unattributed_microusd)+' 已包含在上述费用与预留中，不另加。'),button(budget.initialized?'追加授权额度':'建立课题预算',()=>grantBudget(ctx,budget,scope.value)),details('授权与费用历史',{grants:budget.grants,ledger:budget.ledger,unknown_hold_microusd:budget.unknown_hold_microusd}));}catch(e){replace(body,errorView(e,load));}};scope.value=ctx.controlValue?.('预算范围','topic')||'topic';if(!scope.value)scope.value='topic';scope.onchange=load;replace(host,field('范围',scope),body);await load();}
function grantBudget(ctx,budget,scope){const amount=h('input',{type:'number',min:0,step:0.01,'aria-label':'追加额度（美元）'});const reason=h('textarea',{'aria-label':'预算授权原因'});const status=h('div');openDrawer('明确授权预算',h('div',{},notice('授权不会释放旧 unknown 的预留，也不会自动恢复或启动执行。'),field('额度（美元）',amount),field('原因',reason),button('保存预算授权',async event=>{const control=event.currentTarget;if(!Number(amount.value)||reason.value.trim().length<3){toast('请填写正数额度和具体原因');return;}control.disabled=true;try{await post(root(ctx.run)+(budget.initialized?'/budget/grants?scope_id='+encodeURIComponent(scope):'/budget/open'),{amount_microusd:Math.round(Number(amount.value)*1e6),reason:reason.value,actor:'user',idempotency_key:uid()});replace(status,notice('预算授权已保存。'));state.refresh?.();}catch(e){replace(status,notice(e.message,'error'));control.disabled=false;}},{class:'button primary','data-write':'true','data-testid':'grant-budget'}),status));}
async function operationBrowser(ctx,host,executions){let cursor=null;const listHost=h('div'),page=h('div',{class:'pagination'});const execution=h('select',{'aria-label':'筛选调用执行'},h('option',{value:''},'所有执行'),...executions.map(x=>h('option',{value:x.execution_id},short(x.execution_id))));const phase=h('select',{'aria-label':'筛选调用阶段'},...['','policy','policy_audit','p2','p3','research_review','technical_repair'].map(x=>h('option',{value:x},x||'所有阶段')));let generation=0;const load=async(append=false)=>{const seq=++generation;const params=new URLSearchParams({limit:'20'});for(const [k,v]of Object.entries({cursor:append?cursor:null,execution_id:execution.value,phase:phase.value}))if(v)params.set(k,v);try{const data=await ctx.get('/operations?'+params,{watch:true});if(seq!==generation||!ctx.current())return;if(!append)replace(listHost);if(!data.operations?.length&&!append)listHost.append(empty('没有匹配的调用','这里展示实际 operation 记录；不会把空数据当成功。'));for(const op of data.operations||[]){const attempt=op.attempts?.at(-1)||{};listHost.append(card(h('div',{class:'row spread'},h('code',{},short(op.operation_id)),pill(attempt.transport_status||op.status)),h('p',{class:'operation-state'},'费用：'+label(attempt.billing_status)+' · '+money(attempt.cost_microusd)+' / 预留 '+money(attempt.held_microusd)),button('查看调用事实',()=>showOperation(ctx,op.operation_id)),attempt.transport_status==='outcome_unknown'?h('p',{class:'muted small'},'结果未知，费用预留保留。仅已关闭的纯模型传输可按已授权策略继续；详情显示剩余次数。'):null));}cursor=data.next_cursor;replace(page,h('span',{class:'muted'},'全量 '+(data.total??data.operations?.length??0)+' 条 · '+money(data.aggregate_cost_microusd)),cursor?button('加载更多',()=>load(true)):null);}catch(e){replace(listHost,errorView(e,()=>load()));}};execution.value=ctx.controlValue?.('筛选调用执行','')||'';phase.value=ctx.controlValue?.('筛选调用阶段','')||'';execution.onchange=()=>load();phase.onchange=()=>load();replace(host,h('div',{class:'row'},field('执行',execution),field('阶段',phase)),listHost,page);await load();}
async function showOperation(ctx,id){
  try{
    const op=await ctx.get('/operations/'+encodeURIComponent(id));
    const recovery=op.output_recovery||{};
    const correction=recovery.correction||{};
    const history=op.processing_history||[];
    openDrawer('调用账本',h('div',{},h('code',{},id),
      details('不可变输入与归属',{job_id:op.job_id,request_hash:op.request_hash,profile:op.profile,prepared:op.prepared?{profile_id:op.prepared.profile_id,request_fingerprint:op.prepared.request_fingerprint}:null}),
      table(['Attempt','传输','计费','费用 / 预留'],(op.attempts||[]).map(a=>[a.number,pill(a.transport_status),pill(a.billing_status),money(a.cost_microusd)+' / '+money(a.held_microusd)])),
      op.transport_recovery?notice(({retry_waiting:'等待自动重试',retry_ready:'可继续原调用',retry_exhausted:'模型重试已用尽',not_retryable:'需要处理原调用错误',response_ready:'响应已保存',ready:'等待首次尝试'}[op.transport_recovery.status]||op.transport_recovery.status)+' · 已尝试 '+op.transport_recovery.attempts_used+'/'+op.transport_recovery.max_attempts+(op.transport_recovery.retry_at?' · 下次尝试 '+new Date(op.transport_recovery.retry_at*1000).toLocaleString():'')):null,
      details('所有原始响应与选用记录',{selected_raw_id:op.selected_raw_id,responses:op.responses,transport_recovery:op.transport_recovery}),
      table(['处理版本','状态','原始错误'],history.map(item=>[item.processor_version,pill(item.status),item.error||item.result?.original_error||'—'])),
      details('处理历史与结算事实',{processing_history:history,processing_history_truncated:op.processing_history_truncated,settlements:op.settlements,continuations:op.continuations}),
      notice(recovery.status==='not_applicable'?'此操作不是模型输出，按原资源或执行回执处理。':recovery.status==='ready'?'原响应可在执行恢复时进行本地处理；此预览不授予科学接受。':recovery.status==='legacy_unbound'?'原调用没有可核验的输出契约；需要明确的历史解释协议。':'输出恢复仍被阻塞，保留原响应与错误。',recovery.status==='ready'?'info':'warning'),
      details('恢复预览与合法动作',{status:recovery.status,allowed_actions:recovery.allowed_actions||[],diagnostics:recovery.diagnostics,metadata:recovery.metadata,changes:recovery.changes,processing_id:recovery.processing_id,recovery_kind:recovery.recovery_kind,source_protocol:recovery.source_protocol,target_protocol:recovery.target_protocol,delivery_bindings:recovery.delivery_bindings,audit:recovery.audit,scientific_requirements_fulfilled:recovery.scientific_requirements_fulfilled,publication_allowed:recovery.publication_allowed,contract_recovery_error:recovery.contract_recovery_error}),
      correction.mode==='review_completion'?recoveryNotice(correction.review_completion):correction.mode?notice(correction.status==='corrected_pending_consumer'?'草稿已纠正，仍须核对执行条件并接受行动审计或阶段评审。':correction.status==='waiting_original_correction'?'纠正调用仍在途或结果未知，等待原操作核对。':correction.status==='exhausted'?'两次纠正已用尽，保留失败并等待处理。':'原输出需要处理；允许的草稿纠正由原任务执行，不代表科学通过。'):null,
      correction.mode?details(correction.mode==='review_completion'?'补审权限、报价与剩余清单':'草稿纠正权限、报价与差异',{review_completion:correction.review_completion,status:correction.status,remaining_attempts:correction.remaining_attempts,existing_attempt_pending:correction.existing_attempt_pending,consumer_valid:correction.consumer_valid,consumer_correctable:correction.consumer_correctable,consumer_diagnostics:correction.consumer_diagnostics,locked_fields:correction.locked_fields,allowed_changes:correction.allowed_changes,quote:correction.quote,quote_status:correction.quote_status,budget_blockers:correction.budget_blockers,required_rechecks:correction.required_rechecks,history:correction.history,reason:correction.reason}):null,
      recovery.allowed_actions?.includes('apply_local_recovery')&&op.raw?button('应用本地输出恢复',async event=>{const control=event.currentTarget;control.disabled=true;try{const result=await post(root(ctx.run)+'/operations/'+encodeURIComponent(id)+'/output-recoveries',{idempotency_key:uid(),actor:'user',reason:'按原回执进行本地输出处理',expected_request_hash:op.request_hash,evidence:{kind:'saved_raw',raw_id:op.raw.raw_id}});toast('本地处理已受理：'+short(result.execution_id)+'；Policy 需单独恢复。');state.refresh?.();}catch(e){toast(e.message);control.disabled=false;}},{'data-write':'true','data-testid':'recover-operation-output'}):null,
      op.raw?notice('已保存原始响应 '+short(op.raw.raw_id)+'；本地恢复不重买。允许的模型草稿纠正另记调用与费用。'):notice('没有可验证的完整响应。未知结果继续保留预留。','warning')));
  }catch(e){toast(e.message);}
}

export async function startResearch(ctx){if(ctx.data.historical){toast('历史轮次只读，请切换当前轮次');return;}if(!ctx.data.round_id)return openRoundDialog(ctx);try{const profiles=(await profileChoice('policy',ctx.data.requires_live_mode)).filter(item=>item.payload.evidence_search_policy===(ctx.data.effective_evidence_search_policy||ctx.data.evidence_search_policy||'idea-first-evidence/v3'));const select=h('select',{'aria-label':'研究执行配置'},h('option',{value:''},'选择执行配置'),...profiles.map(p=>h('option',{value:p.version_id},p.profile_id+' · '+p.payload.mode+(p.ready?'':' · 尚未就绪'))));const amount=h('input',{type:'number',value:'1.00',min:0.01,step:0.1,'aria-label':'执行预算（美元）'});const status=h('div');openDrawer('显式启动研究',h('div',{},notice((ctx.data.requires_live_mode?'此课题只接受 Live 执行配置。':'Fake 只用于隔离的离线示例。')+' 此操作可能使用所选模型并计费。配置冻结到新 execution，预算不覆盖旧费用。'),field('执行配置',select),field('本次授权（美元）',amount),button('启动研究',async event=>{const control=event.currentTarget;const profile=profiles.find(p=>p.version_id===select.value);if(!profile||Number(amount.value)<=0){toast('请选择配置并填写正数预算');return;}control.disabled=true;try{await post(root(ctx.run)+'/policy-runs/start',{mode:profile.payload.mode,...(profile.startup?{}:{execution_profile_version:profile.version_id}),budget_microusd:Math.round(Number(amount.value)*1e6),round_id:ctx.data.round_id,idempotency_key:uid()});replace(status,notice('启动请求已受理，等待后台确认运行状态。'));state.refresh?.();}catch(e){replace(status,notice(e.message,'error'));control.disabled=false;}},{class:'button primary','data-write':'true','data-testid':'confirm-start-research'}),status,button('管理配置',()=>navigate('profiles'))));}catch(e){toast(e.message);}}

function atomEvidencePanel(needs,ctx){
  const rounds=needs.flatMap(need=>need.history||[]),done=rounds.filter(round=>round.status==='done').length;
  const unfinished=rounds.filter(round=>['running','queued','pending'].includes(round.status)).length;
  const targets=new Set(needs.map(need=>need.target?.atom_id).filter(Boolean));
  const verified=(ctx?.data?.runtime?.executions||[]).filter(item=>item.status==='running'&&item.worker?.lease_valid===true);
  const panel=h('div',{'data-testid':'atom-evidence-needs'},
    section('本课题的实际补搜记录',
      h('p',{'data-testid':'atom-need-round-counts'},needs.length+' 个需求 · '+targets.size+' 个目标原子 · '+rounds.length+' 轮记录：'+done+' 轮完成、'+unfinished+' 轮记录未结束、'+(rounds.length-done-unfinished)+' 轮其他状态'),
      h('p',{class:'muted small'},'轮次数不等于完成原子数；这些需求不代表全库原子都是必搜目标。'),
      h('p',{'data-testid':'atom-execution-observation'},verified.length?'课题执行：已核对 '+verified.length+' 项运行中的执行及有效租约；此处未将执行绑定到具体原子轮次。':'课题执行：当前没有可核实的运行态；未结束轮次记录不证明工作进程仍在运行。')),
    section('全库可用原子与来源',
      h('p',{'data-testid':'atom-library-scope'},'此接口未提供全库可用原子总数，不从补搜需求推算。请在证据浏览查看准入和来源Review记录。'),
      button('打开全库证据浏览',()=>navigate('candidates'),{'data-testid':'open-atom-library'})));
  for(const need of needs){
    const cards=(need.history||[]).flatMap(round=>round.result?.cards||[]);
    panel.append(section('原子补证 · '+need.target.proposition,
      h('p',{class:'muted','data-testid':'atom-round-status'},'需求：'+need.target.requested_need+' · '+need.rounds+' 轮 · '+need.queries+' 次查询 · '+need.reads+' 次阅读 · '+(need.stop_reason==='recover_original_round'?'该轮尚未结束，继续使用原轮次':need.stop_reason||'可继续补证')),
      h('p',{class:'small'},'已结算 '+money(need.costs?.settled_microusd||0)+' · 未知占用 '+money(need.costs?.unknown_microusd||0)+'；证据充分性待科学评审。'),
      ...cards.map(item=>card(h('div',{class:'row'},pill(item.actual_relation),pill(item.review_verdict)),
        h('p',{},item.reason),button(item.quote||'查看来源',()=>showEvidence(item.evidence_id),{class:'evidence-link','data-testid':'atom-evidence-quote'}),
        h('p',{class:'small'},'条件：'+text(item.conditions||[])+' · 测量：'+text(item.measurement||[])),requirements(item.limitations||[]),
        h('p',{class:'muted small'},'独立复现尚未确立'),details('来源与审核引用',{source:item.source_ref,paper:item.paper_id,section:item.section_id,review:item.review_id,edge:item.edge_id}))),
      details('查询、未读、获取失败与关系不足记录',need.history||[])));
  }
  return panel;
}

function researchTreePanel(data){
  const tree=data.policy?.research_tree;
  if(!tree?.enabled)return h('div');
  const path=tree.active_path||[],branches=[...(tree.branches||[])].sort((a,b)=>{
    const left=path.indexOf(a.branch_id),right=path.indexOf(b.branch_id);
    return (left>=0?left:-1)!==(right>=0?right:-1)?(left<0?1:right<0?-1:left-right):(a.priority??Infinity)-(b.priority??Infinity);
  }),byId=new Map(branches.map(b=>[b.branch_id,b]));
  const stateNames={unexplored:'未探索',active:'当前路径',waiting:'等待',paused:'暂停',abandoned:'科学弃置',plan_delivered:'完整计划已交付',plan_reviewed:'计划评审已完成',preparation_ready:'准备完成',completed:'已完成',blocked:'科学受阻'};
  const planOnly=['plan_reviewed','plan_delivered'].includes(tree.completion_target);
  const panel=section('研究树 · 当前路径优先',h('p',{class:'muted'},planOnly?'按优先级深度推进；第一条实验计划通过独立评审即停止，不进入实现或实验。推荐选择单独保留，不改变其他分支资格。':'按优先级深度推进；第一条准备完成的路线即停止。推荐选择单独保留，不改变其他分支资格。'),
    h('p',{'data-testid':'tree-completion-target'},'停止目标：'+(planOnly?'实验计划独立评审通过':'准备完成')),
    h('p',{},'当前状态：'+(stateNames[tree.status]||tree.status||'未开始')));
  for(const branch of branches){
    let depth=0,parent=branch.parent_branch_id,seen=new Set([branch.branch_id]);
    while(parent&&byId.has(parent)&&!seen.has(parent)){seen.add(parent);depth++;parent=byId.get(parent).parent_branch_id;}
    const version=(data.research.artifacts||[]).find(v=>v.version_id===branch.version_id);
    const active=(tree.active_path||[]).includes(branch.branch_id);
    panel.append(h('article',{class:'card','data-testid':'research-branch','data-branch-id':branch.branch_id,style:'margin-left:'+Math.min(depth,8)*18+'px'},
      h('div',{class:'row spread'},h('h3',{},version?.payload?.title||version?.payload?.objective||branch.title||short(branch.branch_id)),pill(active?'当前路径':stateNames[branch.status]||branch.status)),
      h('p',{class:'small'},'阶段：'+label(version?.kind||branch.kind)+' · 优先次序 '+(branch.priority??'待选择')+' · '+label(branch.qualification||version?.eligibility?.qualification||'undetermined')),
      branch.reason?h('p',{},branch.reason):null,branch.wait_reason?notice('等待：'+text(branch.wait_reason)):null,
      branch.costs?h('p',{class:'muted small'},'已结算 '+money(branch.costs.settled_microusd||0)+' · 未知占用 '+money(branch.costs.unknown_microusd||0)):null,
      version?button('查看版本与独立评审',()=>navigate('design',{version:version.version_id}),{class:'button'}):null,
      evidenceLinks((version?.evidence||[]).map(e=>e.evidence_id)),details('分支依据和历史',branch)));
  }
  return panel;
}
