import {h,replace,button,card,notice,empty,pill,money,short,label,details,toast} from './dom.js';
import {confirmReopenTrigger,uid} from './api.js';
import {state,readPosition} from './state.js';
import {navigate} from './nav.js';
import * as views from './views.js';
import {roundPanel} from './rounds.js';
import {resourceInventoryPanel} from './resource_inventory.js';
import {experimentSection} from './experiments.js';

function isReadOnly(ctx){
  return Boolean(
    state.readOnly
    || ctx?.historical
    || ctx?.data?.historical
    || ctx?.data?.read_only
    || state.capabilities?.read_only
    || (state.capabilities?.data_root_configured && !state.capabilities?.profile_writable)
  );
}

function friendlyAction(act){
  const map={
    seek_evidence:'文献检索与补证',
    admit_evidence:'论文全文入库与证据提炼',
    assess_evidence:'证据相关性与覆盖度评估',
    author_artifact:'撰写 / 修订阶段方案',
    compare_candidates:'多候选方向对比选优',
    select_candidate:'选定主研究路线',
    review_version:'独立跨家族同行评审',
    conclude:'生成闭环交付结论',
    decide:'智能体决策调度',
    inspect:'检视工作区材料',
  };
  return map[act]||label(act)||act;
}

function friendlyProfileLabel(profile){
  return ({
    linear_fast:'快速出方案',
    tree_research:'深度多分支探索',
    rsi_closed_loop:'闭环演进',
  })[profile]||profile;
}

function friendlyStatusText(st){
  return ({
    unexplored:'未探索',
    active:'当前路径',
    waiting:'等待中',
    paused:'已暂停',
    abandoned:'科学弃置',
    invalidated:'已失效',
    pruned:'已剪枝',
    falsified:'已证伪',
    plan_delivered:'完整计划已交付',
    plan_reviewed:'计划评审已通过',
    preparation_ready:'准备完成',
    completed:'已完成',
    blocked:'科学受阻',
    outcome_unknown:'网络回执待确认',
  })[st]||st;
}

function branchTone(st){
  if(['completed','plan_reviewed','plan_delivered','preparation_ready'].includes(st))return 'good';
  if(['falsified','pruned','abandoned','invalidated','blocked'].includes(st))return 'bad';
  if(['waiting','paused','unexplored','outcome_unknown'].includes(st))return 'warn';
  return 'blue';
}

function renderTriggerChip(ctx, t, ro){
  const isTierA=t.empirically_validated===1||t.empirically_validated===true;
  const confirmed=Boolean(t.confirmed);
  const row=h('div',{class:'trigger-chip-row','data-testid':'reopen-trigger-item','data-trigger-id':t.trigger_id});
  if(isTierA){
    row.append(h('span',{class:'pill good','data-testid':'tier-a-trigger-badge'},`Tier A 已实证验证 · ${t.trigger_kind||'downstream'} · ${short(t.trigger_id)}`));
  }else{
    row.append(h('span',{
      class:'pill '+(confirmed?'blue':'warn'),
      'data-testid':'tier-b-trigger-badge',
      'data-confirmed':confirmed?'true':'false',
    },`${confirmed?'Tier B 已人工确认':'Tier B 待人工确认 (隔离)'} · ${t.trigger_kind||'external'} · ${short(t.trigger_id)}`));
    if(!confirmed){
      row.append(button('确认重开 (Confirm Tier B)',async event=>{
        const btn=event.currentTarget;
        btn.disabled=true;
        try{
          await confirmReopenTrigger(ctx.run,t.trigger_id,{
            actor:'human',
            reason:'工作台人工确认 Tier B 重开触发器',
            idempotency_key:uid(),
          });
          toast('已确认 Tier B 重开触发器');
          await ctx.refresh();
        }catch(err){
          toast(err.message||'确认失败');
          btn.disabled=ro;
        }
      },{
        class:'button',
        disabled:ro,
        'data-write':'true',
        'data-testid':'confirm-reopen-trigger',
        'data-trigger-id':t.trigger_id,
        title:ro?'只读模式下禁止确认重开':'确认 Tier B 重开触发器',
      }));
    }
  }
  if(t.target_stage||t.target_version_id){
    row.append(h('span',{class:'muted small'},`目标: ${t.target_stage||''} ${t.target_version_id?short(t.target_version_id):''}`.trim()));
  }
  return row;
}

function renderEpistemicSummaryCard(eb){
  if(!eb)return null;
  const counts=eb.counts||{};
  const segments=[
    ['observed_data','[OBSERVED_DATA]','seg-observed',counts.observed_data||0],
    ['cited_literature','[CITED_LITERATURE]','seg-cited',counts.cited_literature||0],
    ['interpretation','[INTERPRETATION]','seg-interp',counts.interpretation||0],
    ['unverified_external_feedback','[UNVERIFIED_EXTERNAL_FEEDBACK]','seg-unverified',counts.unverified_external_feedback||0],
  ];
  if((counts.method_proposal||0)>0){
    segments.push(['method_proposal','[METHOD_PROPOSAL]','seg-method',counts.method_proposal]);
  }
  const total=eb.total_tagged||segments.reduce((s,x)=>s+x[3],0);
  const bar=h('div',{class:'epistemic-progress',role:'img','aria-label':'认识论标签分布'});
  if(total>0){
    for(const [,lbl,cls,cnt] of segments){
      if(cnt<=0)continue;
      const pct=Math.max(2,(cnt/total)*100);
      bar.append(h('div',{class:'epistemic-seg '+cls,style:`width:${pct.toFixed(2)}%`,title:`${lbl}: ${cnt}`}));
    }
  }else{
    bar.append(h('div',{class:'epistemic-seg seg-empty',style:'width:100%'}));
  }
  const legend=h('div',{class:'epistemic-legend'},
    ...segments.map(([,lbl,cls,cnt])=>h('span',{class:'epistemic-pill '+cls},`${lbl}: ${cnt}`))
  );
  const badges=h('div',{class:'epistemic-badges'});
  if(eb.novelty_verified===false){
    badges.append(h('span',{class:'pill bad'},`⚠ 新颖性未验证 (${eb.novelty_grounding?.status||'UNVERIFIED'})`));
  }else if(eb.novelty_verified===true){
    badges.append(h('span',{class:'pill good'},`✓ 新颖性已验证 (${eb.novelty_grounding?.status||'VERIFIED_NOVEL'})`));
  }
  if(eb.outcome_disposition){
    badges.append(h('span',{class:'pill blue'},`实证归属: ${eb.outcome_disposition}`));
  }
  return h('section',{class:'epistemic-bar-card','data-testid':'process-epistemic-summary'},
    h('div',{class:'row spread',style:'margin-bottom:8px'},
      h('strong',{style:'font-size:13.5px'},'认识论标签与科学验证摘要'),
      h('span',{class:'muted small'},`总标签数: ${total}`)
    ),
    bar,
    legend,
    badges.childNodes.length?badges:null
  );
}

function renderBranchLineageGraph(ctx, tree){
  const ro=isReadOnly(ctx);
  const section=h('section',{class:'card branch-lineage-graph','data-testid':'branch-lineage-graph'});
  const headerPills=h('div',{class:'row'});
  if(tree?.execution_profile)headerPills.append(h('span',{class:'pill blue'},friendlyProfileLabel(tree.execution_profile)));
  if(tree?.status)headerPills.append(pill(friendlyStatusText(tree.status),branchTone(tree.status)));
  if(tree?.total_branches!=null)headerPills.append(h('span',{class:'pill'},`共 ${tree.total_branches} 条分支`));
  section.append(
    h('div',{class:'row spread',style:'margin-bottom:10px'},
      h('h3',{style:'margin:0'},'研究树分支谱系'),
      headerPills
    )
  );
  if(tree?.completion_target){
    const planOnly=['plan_reviewed','plan_delivered'].includes(tree.completion_target);
    section.append(h('p',{class:'muted small','data-testid':'tree-completion-target'},
      '交付目标：'+(tree.completion_target==='plan_delivered'?'完整实验计划交付':planOnly?'实验计划独立评审通过':'准备完成')));
  }
  if(!tree?.enabled||!(tree.branches||[]).length){
    section.append(notice('当前课题尚未生成研究树分支；启动研究后将在此展示分支谱系、检查点与 Tier A/B 重开触发器。'));
    return section;
  }

  const path=tree.active_path||[];
  const branches=[...(tree.branches||[])].sort((a,b)=>{
    const left=path.indexOf(a.branch_id),right=path.indexOf(b.branch_id);
    return (left>=0?left:-1)!==(right>=0?right:-1)?(left<0?1:right<0?-1:left-right):(a.priority??Infinity)-(b.priority??Infinity);
  });
  const byId=new Map(branches.map(b=>[b.branch_id,b]));
  const ckptsByBranch=new Map();
  for(const c of (tree.checkpoints||[])){
    if(!ckptsByBranch.has(c.branch_id))ckptsByBranch.set(c.branch_id,[]);
    ckptsByBranch.get(c.branch_id).push(c);
  }
  const triggers=tree.reopen_triggers||[];
  const triggerById=new Map(triggers.map(t=>[t.trigger_id,t]));
  const renderedTriggers=new Set();
  const artifacts=ctx.data?.research?.artifacts||[];

  const listWrap=h('div',{class:'branch-tree-list'});
  for(const branch of branches){
    const parentId=branch.parent_id||branch.parent_branch_id||null;
    let depth=0,curParent=parentId;
    const seen=new Set([branch.branch_id]);
    while(curParent&&byId.has(curParent)&&!seen.has(curParent)){
      seen.add(curParent);depth++;curParent=byId.get(curParent).parent_id||byId.get(curParent).parent_branch_id;
    }
    const version=artifacts.find(v=>v.version_id===branch.version_id);
    const isInPath=path.includes(branch.branch_id);
    const isCursor=branch.branch_id===tree.active_branch_id||(path.length&&path.at(-1)===branch.branch_id);
    const bCkpts=ckptsByBranch.get(branch.branch_id)||[];
    const rawStatus=branch.status||'active';
    const bStatus=(!isInPath&&!bCkpts.length&&rawStatus==='active')?'unexplored':rawStatus;
    const isArchived=['abandoned','invalidated','pruned','falsified'].includes(bStatus);

    const bTriggers=[];
    const seenT=new Set();
    const addTrigger=tid=>{
      if(tid&&triggerById.has(tid)&&!seenT.has(tid)){
        seenT.add(tid);renderedTriggers.add(tid);bTriggers.push(triggerById.get(tid));
      }
    };
    addTrigger(branch.reopen_trigger_id);
    for(const ckpt of bCkpts)addTrigger(ckpt.reopen_trigger_id);
    const bVerSet=new Set([...(branch.version_ids||[]),branch.version_id,branch.origin_version_id].filter(Boolean));
    for(const t of triggers){
      if(t.target_version_id&&bVerSet.has(t.target_version_id))addTrigger(t.trigger_id);
    }

    const node=h('article',{
      class:'branch-node'+(isCursor?' active-branch':'')+(isArchived?' archived-branch':''),
      'data-testid':'research-branch',
      'data-branch-id':branch.branch_id,
      style:'margin-left:'+Math.min(depth,6)*20+'px',
    });

    if(parentId){
      const svgNS='http://www.w3.org/2000/svg';
      const svg=document.createElementNS(svgNS,'svg');
      svg.setAttribute('class','branch-connector');
      svg.setAttribute('width','18');
      svg.setAttribute('height','18');
      svg.setAttribute('viewBox','0 0 18 18');
      svg.setAttribute('aria-hidden','true');
      const p=document.createElementNS(svgNS,'path');
      p.setAttribute('d','M4 0 V11 H16');
      p.setAttribute('fill','none');
      p.setAttribute('stroke','currentColor');
      p.setAttribute('stroke-width','1.8');
      p.setAttribute('stroke-linecap','round');
      svg.appendChild(p);
      node.append(h('div',{class:'branch-parent-ref'},svg,h('span',{class:'small'},`分叉自 ${short(parentId)}`)));
    }

    const titleText=version?.payload?.title||version?.payload?.objective||branch.title||short(branch.branch_id);
    const badges=h('div',{class:'row'});
    if(isCursor)badges.append(h('span',{class:'pill blue','data-testid':'active-branch-cursor'},'当前游标'));
    else if(isInPath)badges.append(h('span',{class:'pill blue'},'当前路径'));
    badges.append(pill(friendlyStatusText(bStatus),branchTone(bStatus)));

    node.append(
      h('div',{class:'row spread'},h('h4',{style:'margin:0;font-size:15px'},titleText),badges),
      h('p',{class:'small',style:'margin:6px 0 4px'},
        `分支 ${short(branch.branch_id)} · 阶段 ${label(version?.kind||branch.kind)} · 优先级 ${branch.priority??'—'} · ${label(branch.qualification||version?.eligibility?.qualification||'undetermined')}`),
      (branch.fork_reason||branch.reason)?h('p',{class:'small muted',style:'margin:0 0 6px'},`分叉原因：${branch.fork_reason||branch.reason}`):null
    );

    if(bCkpts.length){
      const ckptRow=h('div',{class:'checkpoint-strip'});
      for(const ckpt of bCkpts){
        const sm=ckpt.score_metrics||{};
        const metricParts=[];
        if(sm.review_score!=null)metricParts.push(`评审 ${sm.review_score}`);
        if(sm.elo_score!=null)metricParts.push(`Elo ${Math.round(Number(sm.elo_score))}`);
        if(sm.novelty_verified===false)metricParts.push('新颖性未验证');
        else if(sm.novelty_verified===true)metricParts.push('新颖性已验证');
        ckptRow.append(h('span',{class:'ckpt-chip','data-testid':'branch-checkpoint'},
          `${ckpt.stage||'stage'} · ${ckpt.stage_status||'active'}${metricParts.length?' ('+metricParts.join(' / ')+')':''}`));
      }
      node.append(ckptRow);
    }

    if(bTriggers.length){
      node.append(h('div',{class:'stack',style:'margin-top:8px;gap:6px'},...bTriggers.map(t=>renderTriggerChip(ctx,t,ro))));
    }

    const actions=h('div',{class:'row',style:'margin-top:8px'});
    if(version){
      actions.append(
        button('查看版本详情',()=>navigate('process',{tab:'design',version:version.version_id}),{class:'button'}),
        button('查看独立评审',()=>navigate('process',{tab:'reviews',version:version.version_id}),{class:'button quiet'})
      );
    }
    if(actions.childNodes.length)node.append(actions);
    node.append(details('分支与检查点原记录',{branch,checkpoints:bCkpts}));
    listWrap.append(node);
  }
  section.append(listWrap);

  const unlinked=triggers.filter(t=>!renderedTriggers.has(t.trigger_id));
  if(unlinked.length){
    section.append(h('div',{class:'stack',style:'margin-top:12px;padding-top:12px;border-top:1px solid var(--border)'},
      h('strong',{class:'small'},'待处理 / 运行级重开触发器'),
      ...unlinked.map(t=>renderTriggerChip(ctx,t,ro))
    ));
  }
  return section;
}

export async function processView(ctx){
  const bundle=await ctx.get('/reader-bundle');
  const delivery=bundle.delivery_summary||{};
  const host=h('div',{class:'stack','data-testid':'process-view'});

  const budget=ctx.data?.budget||{};
  const runMeta=state.runs.find(r=>r.run_id===ctx.run)||{};
  const savedReading=readPosition(ctx.run);
  const fallbackVer=ctx.data?.policy?.focus?.version_id||ctx.data?.research?.current_selection?.version_id;
  const reading=savedReading||(fallbackVer?{page:'design',version:fallbackVer,scroll:0,title:'当前研究焦点'}:null);
  const statusTone=delivery.status==='delivered'?'good':delivery.status==='running'?'blue':delivery.status==='paused'?'warn':'blue';

  // Prominent back-to-reader navigation bar
  host.append(h('div',{class:'process-nav-bar'},
    h('div',{class:'row'},
      button('← 返回方案卡片流',()=>navigate('reader'),{class:'button primary','data-testid':'pnav-reader'}),
      h('span',{class:'pill blue','data-testid':'pnav-process','aria-current':'page'},'过程与树分支'),
      pill(delivery.label||label(delivery.status||'draft'),statusTone),
      delivery.primary_model?h('span',{class:'pill'},`主模型：${delivery.primary_model}`):null
    ),
    h('div',{class:'row'},
      reading?button('继续上次阅读',()=>navigate('process',{tab:reading.page==='reviews'?'reviews':'design',version:reading.version,scroll:reading.scroll}),{class:'button','data-testid':'continue-reading'}):null,
      button('⚙ 运行控制',()=>{activeTab='runtime';state.processTab='runtime';renderTab();},{class:'button quiet'})
    )
  ));

  host.append(card(
    h('p',{style:'margin:0 0 12px;font-size:14px;color:var(--muted)'},delivery.note||'查看研究树分支谱系、检索证据、方案修订、多家族独立评审意见与费用账单。'),
    h('div',{class:'grid-three'},
      h('div',{class:'dossier-card-item',style:'margin:0'},
        h('div',{class:'eyebrow'},'文献与原子证据'),
        h('strong',{style:'font-size:19px'},`${delivery.paper_count??runMeta.counts?.papers??0} 篇 / ${delivery.evidence_count??runMeta.counts?.evidence??0} 条`)
      ),
      h('div',{class:'dossier-card-item',style:'margin:0'},
        h('div',{class:'eyebrow'},'执行步数'),
        h('strong',{style:'font-size:19px'},`${delivery.step_count??runMeta.step_count??0} 步`)
      ),
      h('div',{class:'dossier-card-item',style:'margin:0'},
        h('div',{class:'eyebrow'},'累计模型费用'),
        h('strong',{style:'font-size:19px'},money(budget.settled_cost_microusd??runMeta.cost_microusd??0))
      )
    )
  ));

  let activeTab=state.processTab||'timeline';
  const bodyHost=h('div');
  const tabDefs=[
    ['timeline','分支谱系与推进轨迹'],
    ['evidence','候选方向与文献证据'],
    ['design','方案编辑'],
    ['reviews','独立多家族评审'],
    ['runtime','运行与预算控制'],
  ];
  const subnav=h('div',{class:'subnav','data-testid':'process-subnav'});

  async function renderTab(){
    replace(subnav,...tabDefs.map(([id,title])=>button(title,()=>{
      activeTab=id;state.processTab=id;renderTab();
    },{class:activeTab===id?'active':'','data-testid':'process-tab-'+id})));
    replace(bodyHost,h('div',{class:'skeleton-sheet'},h('div',{class:'sk-line sk-sub'}),h('div',{class:'sk-line'}),h('div',{class:'sk-line sk-short'})));
    try{
      if(activeTab==='timeline'){
        let tree=ctx.data?.policy?.research_tree;
        if(tree===undefined){
          tree=await ctx.get('/research-tree').catch(()=>null);
        }
        if(!ctx.current())return;
        const treeCard=renderBranchLineageGraph(ctx,tree);
        const activities=bundle.recent_activity||[];
        const extras=[];
        extras.push(roundPanel(ctx,()=>views.startResearch(ctx)));
        for(const execution of (ctx.data?.runtime?.executions||[])){
          if(execution.failure)extras.push(views.executionFailurePanel(ctx,execution));
        }
        if(ctx.data?.policy?.search_obligations){
          extras.push(views.searchObligationsPanel(ctx,ctx.data.policy.search_obligations));
        }
        const pendingReqs=(ctx.data?.policy?.requests||[]).filter(x=>!x.answered);
        if(pendingReqs.length){
          const reqCards=[];
          for(const item of pendingReqs){
            if(item.status==='needs_resources'&&item.requirements?.length){
              reqCards.push(card(
                h('div',{class:'row spread'},pill(item.status),h('h3',{},item.question||'需要补充资源')),
                h('p',{},item.reason||''),
                button('检查并补充资源',()=>views.openDeferred(ctx,'资源缺口与可用资源',()=>resourceInventoryPanel({runId:ctx.run,executionId:item.execution_id,resourceRequest:item,onChanged:()=>state.refresh?.()})),{'data-testid':'open-resource-inventory'})
              ));
            }else{
              reqCards.push(views.requestCard(item,ctx.data));
            }
          }
          extras.push(h('section',{class:'section'},h('div',{class:'section-head'},h('h2',{},'需要你的决定')),...reqCards));
        }
        const timeline=activities.length
          ? card(
              h('h3',{},'最近推进轨迹（最新 12 步）'),
              h('div',{class:'stack'},...activities.map(act=>h('div',{class:'review-item'},
                h('div',{class:'row spread'},
                  h('div',{class:'row'},
                    h('strong',{},friendlyAction(act.action)),
                    pill(friendlyStatusText(act.status))
                  ),
                  h('span',{class:'muted small'},act.created_at?new Date(act.created_at).toLocaleString():'')
                ),
                act.error?h('p',{class:'small',style:'color:var(--bad);margin:6px 0 0'},act.error):null
              )))
            )
          : empty('尚无推进轨迹','启动研究后，智能体的文献检索、起草与评审步骤将按时间顺序展示在这里。');
        const expEntry=card(
          h('h3',{},'实验与准备'),
          h('p',{class:'muted small'},'当前任务与资格已显示；按需查看完整准备、实现、实验及交接记录。'),
          button('查看实验与准备详情',()=>views.openDeferred(ctx,'实验与准备详情',()=>experimentSection(ctx,'overview')),{'data-testid':'open-experiment-history'})
        );
        const epLazyBody=h('div',{style:'margin-top:10px'},h('p',{class:'muted small'},'展开后按需读取认识论标签分布与科学验证摘要…'));
        const epLazyDetails=h('details',{class:'card compact disclosure','data-testid':'process-epistemic-details'},
          h('summary',{},'认识论标签分布与科学验证摘要'),
          epLazyBody
        );
        let epLoaded=false;
        epLazyDetails.addEventListener('toggle',async()=>{
          if(!epLazyDetails.open||epLoaded)return;
          epLoaded=true;
          try{
            const d=await ctx.get('/human-dossier?lang=bilingual&format=json');
            const summaryNode=renderEpistemicSummaryCard(d?.epistemic_breakdown);
            replace(epLazyBody,summaryNode||h('p',{class:'muted small'},'暂无认识论标签数据。'));
          }catch(err){
            replace(epLazyBody,notice('读取认识论摘要失败：'+err.message,'warning'));
          }
        });
        replace(bodyHost,h('div',{class:'stack'},treeCard,...extras,timeline,epLazyDetails,expEntry,views.historyEntry(ctx)));
      }else if(activeTab==='evidence'){
        const node=await views.candidates(ctx);
        if(ctx.current())replace(bodyHost,node);
      }else if(activeTab==='design'){
        const node=await views.design(ctx);
        if(ctx.current())replace(bodyHost,node);
      }else if(activeTab==='reviews'){
        const node=await views.reviews(ctx);
        if(ctx.current())replace(bodyHost,node);
      }else if(activeTab==='runtime'){
        const node=await views.runtime(ctx);
        if(ctx.current())replace(bodyHost,node);
      }
    }catch(err){
      if(err.name!=='AbortError'&&ctx.current()){
        replace(bodyHost,notice('加载该子视图失败：'+err.message,'error'));
      }
    }
  }

  host.append(subnav,bodyHost);
  await renderTab();
  return host;
}
