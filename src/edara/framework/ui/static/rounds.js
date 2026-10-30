import {h,card,field,notice,button,details,empty,replace,openDrawer,closeDrawer,toast,short,money,text} from './dom.js';
import {post,root,uid,human} from './api.js';
import {navigate} from './nav.js';

export function roundPanel(ctx,onStart){
  const identity=ctx.data.round_id,old=ctx.data.historical;
  return card(h('h3',{'data-testid':'research-round-title'},old?'历史轮次 · 只读':identity?'当前研究轮次':'尚未创建研究轮次'),
    identity?h('code',{'data-testid':'research-round-id'},identity):null,
    h('p',{class:'muted small'},'科学方案与Review按轮次隔离；费用和未确认占用始终累计在同一个Topic。'),
    h('div',{class:'row'},button('查看 / 切换轮次',()=>chooseRound(ctx),{'data-testid':'choose-round'}),
      button('预览新轮次',()=>openRoundDialog(ctx),{disabled:old,'data-testid':'new-round'}),
      identity&&!old?button('启动本轮研究',onStart,{disabled:(ctx.data.runtime.executions||[]).some(x=>['running','queued','waiting','paused','draining'].includes(x.status)),'data-testid':'start-round-research','data-write':'true'}):null));
}

async function chooseRound(ctx){
  const value=await ctx.get('/rounds');
  const selected=h('select',{'aria-label':'选择研究轮次'},h('option',{value:''},'当前轮次（自动）'),
    ...[...(value.rounds||[])].reverse().map(item=>h('option',{value:item.round_id},(item.round_id===value.active_round_id?'当前 · ':'历史 · ')+(item.created_at||'')+' · '+short(item.round_id))),
    value.legacy_available?h('option',{value:'legacy'},'未分轮历史（只读）'):null);
  selected.value=ctx.data.historical?(ctx.data.round_id||'legacy'):ctx.data.round_id||'';
  openDrawer('研究轮次',h('div',{},field('轮次',selected),notice('切换只读取所选轮次；不会恢复旧执行或把旧Idea、Method、Review加入当前轮次。'),
    button('查看该轮',()=>navigate('overview',{run:ctx.run,round_id:selected.value||null}),{'data-testid':'view-round'}),
    button('完整轮次回执',async()=>{if(!selected.value||selected.value==='legacy'){toast('该项没有独立轮次回执');return;}
      const record=await ctx.get('/rounds/'+encodeURIComponent(selected.value));
      openDrawer('轮次回执（只读）',details('原始轮次与材料绑定',record));})));
}

export async function openRoundDialog(ctx){
  if(ctx.data.historical){toast('请切换到当前轮次后创建新轮');return;}
  const [index,materials]=await Promise.all([ctx.get('/rounds'),ctx.get('/rounds/materials')]);
  const selectedPapers=new Set(),selectedDocuments=new Set(),paperHost=h('div'),documentHost=h('div'),status=h('div');
  const reason=h('textarea',{'aria-label':'新轮次原因',placeholder:'说明本轮要重新探索的问题与范围',rows:3});
  const retain=h('input',{type:'checkbox',checked:!!index.start_inputs.retained_billing_liabilities,'aria-label':'保留已授权的旧未确认计费占用'});
  let next=materials.next_cursor;
  const appendPapers=items=>{for(const paper of items||[]){const choose=h('input',{type:'checkbox','aria-label':'复用论文 '+paper.paper_id});
    choose.onchange=()=>{selectedPapers[choose.checked?'add':'delete'](paper.paper_id);};paperHost.append(h('label',{class:'check'},choose,paper.title||paper.paper_id));}};
  appendPapers(materials.papers);
  for(const document of materials.documents||[]){const choose=h('input',{type:'checkbox',checked:!!document.exists,disabled:!document.exists,'aria-label':'复用输入文件 '+document.document_sha256});
    if(choose.checked)selectedDocuments.add(document.document_sha256);choose.onchange=()=>selectedDocuments[choose.checked?'add':'delete'](document.document_sha256);
    documentHost.append(h('label',{class:'check'},choose,document.title||short(document.document_sha256)));}
  const more=button('加载更多论文',async()=>{if(next===null)return;const value=await ctx.get('/rounds/materials?cursor='+next);appendPapers(value.papers);next=value.next_cursor;more.disabled=next===null;},{disabled:next===null});
  const preview=button('预览新轮次（零模型调用）',async event=>{
    const control=event.currentTarget;
    if(reason.value.trim().length<3){reason.focus();toast('请填写新轮次原因');return;}
    control.disabled=true;
    const request={...index.start_inputs,reason:reason.value.trim(),
      material_carryover:{paper_ids:[...selectedPapers],document_sha256s:[...selectedDocuments]},
      retained_billing_liabilities:retain.checked?index.start_inputs.retained_billing_liabilities:null};
    try{
      const proposed=await post(root(ctx.run)+'/rounds/preview',request);
      const blockers={bootstrap_required:'需先通过已有开题入口完成bootstrap；此预览不会调用模型。',
        research_round_not_quiescent:'原执行尚未停止或仍有在途请求。',research_round_changed:'当前轮次已变化，请重新预览。'};
      replace(status,notice(proposed.applicable?'预览通过。创建轮次仅记录新的科学范围，尚不启动研究模型。':'暂不能创建轮次。',proposed.applicable?'':'warning'),
        ...(proposed.blocking_reasons||[]).map(code=>h('p',{},blockers[code]||code)),
        proposed.topic_budget?h('p',{},'Topic累计：已结算 '+money(proposed.topic_budget.settled_cost_microusd)+' · 未确认占用 '+money(proposed.topic_budget.unknown_hold_microusd)+' · 可用 '+money(proposed.topic_budget.available_microusd)):null,
        h('p',{},'仅复用所选来源；旧Idea、Method、Proposal和Review保留在历史，不进入新轮。'),
        details('材料及冻结预览',proposed),
        button('创建新轮次（不运行模型）',async event=>{
          const control=event.currentTarget;control.disabled=true;
          try{const created=await post(root(ctx.run)+'/rounds/start',{preview:proposed,idempotency_key:uid(),execution_context:human()});
            closeDrawer();toast('新轮次已创建；研究模型尚未启动');navigate('overview',{run:ctx.run,round_id:created.round_id});}
          catch(error){control.disabled=false;status.append(notice(error.message,'error'));}
        },{disabled:!proposed.applicable,'data-testid':'create-round','data-write':'true'}));
    }catch(error){replace(status,notice(error.message,'error'));}
    finally{control.disabled=false;}
  },{'data-testid':'preview-round'});
  openDrawer('新研究轮次',h('div',{},notice('这里只预览或记录新轮次，不发送科研请求，也不追加Topic预算。'),
    field('原因',reason),h('h3',{},'复用已提供的输入文件'),documentHost,
    h('details',{class:'disclosure'},h('summary',{},'按需选择已解析论文'),paperHost,more),
    index.start_inputs.retained_billing_liabilities?h('label',{class:'check'},retain,'保留原已授权的未知计费占用，继续计入Topic累计预算'):null,
    preview,status));
}

const sourceStates={not_created:'尚未提出',drafted:'草案待独立审核',needs_revision:'待修订',accepted:'已通过独立审核'};
const sourceReviewStates={accepted:'通过',needs_revision:'需修订'};

function coreSourceSummary(value){
  const approved=value.status==='accepted',selected=value.selected_count??value.counts?.core??0;
  const limit=value.limit??value.policy?.max_sources;
  const processing=value.processing;
  return h('div',{'data-testid':'topic-core-source-selection'},h('h4',{},'本轮核心来源（论文）'),
    h('p',{'data-testid':'topic-core-source-candidates'},'相关候选 '+(value.relevant_count??'—')+' 篇 · 候选总数 '+(value.candidate_count??'—')+' 篇'),
    h('p',{'data-testid':'topic-core-source-count'},(approved?'本轮核心来源：':value.draft_id?'核心来源草案：':'核心来源尚未选定：')+
      (value.draft_id||approved?selected+' 篇 · ':'')+'上限 '+(limit??'未冻结')+' 篇'),
    h('p',{'data-testid':'topic-core-source-review'},'来源选择：'+(sourceStates[value.status]||value.status)+' · 独立审核：'+
      (sourceReviewStates[value.review_status]||(value.review_id?value.review_status||'已记录':'待审核'))),
    approved&&processing?h('p',{'data-testid':'topic-core-source-progress'},'核心来源处理：完成 '+processing.processed+' / '+processing.required+
      ' · 待处理 '+processing.pending+' · 技术等待 '+processing.technical_wait):
      h('p',{'data-testid':'topic-core-source-unestablished'},approved?'核心来源处理进度待核对。':'来源尚未通过独立审核，不计算核心来源完成比例。'),
    h('p',{'data-testid':'topic-core-source-auxiliary'},'非核心候选 '+(value.noncore_count??'—')+' · 明确辅助 '+(value.auxiliary_count??value.counts?.auxiliary??0)+
      ' · 明确候补 '+(value.reserve_count??value.counts?.reserve??0)+'；不计入核心来源处理完成度。'),
    h('p',{'data-testid':'topic-core-source-unselected'},'未列入本次选择 '+(value.unselected_count??value.counts?.unselected??0)+' 篇：沿用原相关性判断。'),
    h('p',{class:'muted small'},'上限按论文计算，入选种子计入上限。种子与已处理状态仅记录来源事实。'));
}

function coreSourceDetail(value){
  const items=value.items||[],node=h('div',{'data-testid':'topic-core-source-detail'},coreSourceSummary(value));
  const dispositions={accepted:'相关候选',supporting:'支持材料',rejected:'排除',deferred:'暂缓'};
  if(value.coverage_gaps?.length)node.append(h('p',{},'覆盖缺口：'+value.coverage_gaps.map(gap=>typeof gap==='string'?gap:gap.rq_id+'：'+gap.reason).join('；')));
  for(const [role,title] of [['core','本轮核心来源'],['auxiliary','明确辅助材料'],['reserve','明确候补材料'],['unselected','未列入本次选择 · 沿用原判断']]){
    const selected=items.filter(item=>item.role===role);
    const group=h('details',{class:'disclosure','data-testid':'topic-core-source-items-'+role},h('summary',{},title+' · '+selected.length));
    group.open=role==='core';
    for(const item of selected)group.append(card(h('h4',{},item.title||item.candidate_id),
      h('p',{class:'muted small'},[item.source==='original_input'?'原始种子输入':null,
        item.parsed===true?'已解析':item.parsed===false?'未解析':null,
        item.processed===true?'已处理':item.processed===false?'待处理':null,item.technical_wait?'技术等待':null].filter(Boolean).join(' · ')),
      role==='unselected'?h('div',{},h('p',{class:'muted small'},'未列入本次选择；系统保留原相关性判断。'),
        h('p',{},'原相关性判断：'+(dispositions[item.original_verdict]||item.original_verdict||'尚未记录')),
        item.original_reason?h('p',{},'原判断理由：'+item.original_reason):null):h('p',{},'选择理由：'+(item.reason||'未提供')),
      item.technical_approach?h('p',{},'技术覆盖：'+text(item.technical_approach)):null,
      item.rq_ids?.length?h('p',{},'研究问题：'+item.rq_ids.join('、')):null,
      item.limitations?.length?h('p',{},'限制：'+item.limitations.map(text).join('；')):null,
      details('来源身份与选择记录',item)));
    node.append(group);
  }
  const criteria={topic_relevance:'Topic相关性',technical_coverage:'技术覆盖',redundancy:'重复与互补',selection_bound:'来源数量边界'};
  const findings=value.review?.result?.findings||[];
  if(findings.length)node.append(h('h4',{},'独立来源审核'),...findings.map(finding=>card(
    h('h4',{},(criteria[finding.criterion]||finding.criterion)+' · '+(sourceReviewStates[finding.verdict]||finding.verdict)),
    h('p',{},finding.reason),finding.candidate_ids?.length?h('p',{class:'muted small'},'涉及来源：'+finding.candidate_ids.map(id=>items.find(item=>item.candidate_id===id)?.title||id).join('；')):null)));
  node.append(details('核心来源草案、覆盖与去重依据',value.draft||{}),details('核心来源独立审核',value.review||{}));
  return node;
}

export function topicCorePanel(ctx,value,showEvidence){
  const names={not_created:'本轮核心集合尚未建立',selecting:'正在选择本轮核心集合',exploring:'正在探索核心原子',
    ready:'本轮核心评估已满足进入Idea的条件',technical_wait:'核心处理存在技术等待',historical:'该历史策略没有TopicCoreSet记录',
    startup_required:'本轮研究尚待启动审核'};
  const counts=value.counts||{},papers=value.paper_counts||{},established=!!value.core_set_id,sources=value.source_selection;
  const sourceReady=!sources||sources.status==='accepted',usable=sourceReady&&value.usable_for_idea;
  const node=card(h('h3',{},sources?'Topic核心来源与原子':'Topic核心集合'),
    h('p',{'data-testid':'topic-core-status'},!sourceReady?'核心来源：'+(sourceStates[sources.status]||sources.status):names[value.status]||value.status),
    !sources&&Object.keys(papers).length?h('p',{'data-testid':'topic-core-papers'},'论文筛选：接受 '+(papers.accepted||0)+' · 支持材料 '+(papers.supporting||0)+' · 拒绝 '+(papers.rejected||0)+' · 暂缓 '+(papers.deferred||0)):null,
    sources?coreSourceSummary(sources):null,
    value.source_recovery?h('div',{'data-testid':'source-recovery'},
      h('p',{},value.stage==='core_sources_review'?'替代来源清单等待独立审核。':value.source_recovery.status==='revision_available'?'系统可通过来源重选与独立审核放弃或替换不可访问论文。':'来源恢复已到边界：'+(value.source_recovery.status==='exhausted'?'本轮来源修订次数已用完。':'当前候选池没有可用替代来源。')),
      h('p',{class:'muted small'},'来源修订 '+value.source_recovery.attempts+' / '+value.source_recovery.max_attempts+' · 可选候选 '+value.source_recovery.available_candidate_count+'。原失败、来源选择与费用均保留；无需手工提供论文。'),
      ...(value.source_recovery.context?.blocked_sources||[]).map(item=>h('p',{class:'muted small'},item.requested_url+' · '+item.status))):null,
    sources?h('h4',{},'核心原子集合与逐核心探索'):null,
    established?h('code',{},value.core_set_id):h('p',{'data-testid':'topic-core-unestablished'},'未建立核心集合，不计算0/0完成比例。'),
    established?h('div',{},h('p',{'data-testid':'topic-core-exploration'},'探索：核心 '+(counts.required||0)+' · 证据单元 '+(counts.evidence_units||0)+' · 待处理 '+(counts.pending||0)+' · 技术等待 '+(counts.technical_wait||0)),
      h('p',{'data-testid':'topic-core-assessment'},'评估：已评估 '+(counts.reviewed||0)+' · 充分 '+(counts.sufficient||0)+' · 存在缺口 '+(counts.gap||0))):null,
    h('p',{'data-testid':'topic-core-idea-gate'},'进入Idea的条件：'+(usable?'已满足':'尚未满足')),
    h('p',{class:'muted small'},sources?'来源处理完成后仍需核心原子独立审核与全核心跨论文补证评估；当前方案实际引用的原子闭包另列。':'这里显示从Topic确定的核心集合；当前方案实际引用的原子闭包另列。'),
    ...(value.blocking_reasons||[]).map(item=>h('p',{class:'muted small'},typeof item==='string'?item:item.reason||item.code||'')),
    button('查看核心成员、论文筛选与评估',async()=>{
      const detail=await ctx.get('/topic-core');
      const body=h('div',{},notice('读取原始绑定与独立评估，不改变核心成员或科学资格。'),
        detail.source_selection?coreSourceDetail(detail.source_selection):null,
        details('论文相关性筛选原始记录',detail.paper_selection||[]),details('核心原子提议与独立审核',
          {proposal:detail.proposal||detail.core_set,review:detail.review}),details('逐核心独立评估',detail.reviews||[]));
      const members=Array.isArray(detail.members)?detail.members:Object.values(detail.members||{});
      if(!members.length)body.append(empty('尚无核心成员记录','核心集合尚未建立，或该历史协议未登记。'));
      for(const member of members)body.append(card(h('h3',{},member.title||member.proposition||short(member.atom_id||member.member_id)),
        member.atom_id?button('查看原子来源',()=>showEvidence(member.atom_id)):null,details('成员、探索与评估记录',member)));
      openDrawer('Topic核心集合详情',body);
    },{'data-testid':'open-topic-core'}));
  node.dataset.testid='topic-core-panel';return node;
}
