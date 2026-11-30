import {h,replace,button,field,notice,empty,pill,money,short,openDrawer,closeDrawer,toast} from './dom.js';
import {request,post,root,uid,confirmReopenTrigger,getDownstreamHandoff,postDownstreamFeedback} from './api.js';
import {state} from './state.js';
import {navigate} from './nav.js';
import {showEvidence} from './views.js';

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

function downloadText(filename, content, mime='text/markdown;charset=utf-8'){
  const url=URL.createObjectURL(new Blob([content],{type:mime}));
  const link=document.createElement('a');
  link.href=url;link.download=filename;link.hidden=true;
  document.body.append(link);link.click();link.remove();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

function renderFormattedBody(bodyText){
  const wrap=h('div',{class:'reader-prose'});
  for(const block of String(bodyText||'').split(/\n{2,}/)){
    const trimmed=block.trim();
    if(!trimmed)continue;
    if(trimmed.startsWith('### ')){
      wrap.append(h('h4',{class:'reader-subhead'},trimmed.slice(4)));
      continue;
    }
    const lines=trimmed.split('\n');
    if(lines.every(l=>l.trim().startsWith('- '))){
      wrap.append(h('ul',{class:'reader-list'},...lines.map(l=>h('li',{},l.trim().slice(2)))));
    }else{
      wrap.append(h('p',{},trimmed));
    }
  }
  return wrap;
}

function friendlyFamilyName(fam){
  const key=String(fam||'').toLowerCase();
  const map={
    glm:'GLM',
    qwen:'Qwen',
    deepseek:'DeepSeek',
    minimax:'MiniMax',
    moonshot:'Moonshot (Kimi)',
    kimi:'Kimi',
    openai:'OpenAI',
    anthropic:'Claude',
    gemini:'Gemini',
    fixture:'Fixture',
  };
  return map[key]||(fam?String(fam).toUpperCase():'独立评委');
}

function friendlyCriterion(crit){
  const str=String(crit||'');
  const map={
    alignment:'研究问题对齐',
    grounding:'文献证据支撑',
    constraints:'用户约束遵守',
    consistency:'逻辑自洽性',
    falsifiability:'可证伪性',
    identifiability:'因果/对比可识别性',
    fidelity:'上游保真度',
    experimental_design:'实验设计严谨性',
    result_validity:'结果有效性',
    claim_completeness:'论断完整性',
  };
  if(map[str])return map[str];
  if(str.startsWith('rq:'))return `研究问题 ${str.slice(3)}`;
  if(str.startsWith('validation:'))return `验证条款 ${str.slice(11)}`;
  if(str.startsWith('requirement:'))return `前置要求 (${short(str.slice(12))})`;
  if(str.startsWith('review_output:'))return `评审交付项 (${str.slice(14)})`;
  return str;
}

function friendlyVerdict(v){
  return ({
    pass:'通过',
    partial:'部分满足',
    insufficient:'信息不足',
    misaligned:'存在偏差',
    dismissed:'驳回异议（通过）',
    upheld:'维持异议（需修订）',
    unresolved:'未决（需复核）',
  })[v]||v;
}

function openInstantCitation(eid, evMap){
  const item=evMap?.[eid];
  if(!item){showEvidence(eid);return;}
  const body=h('div',{class:'provenance-card'},
    h('div',{class:'row spread',style:'margin-bottom:10px'},pill(item.status||'admitted','good'),h('code',{},short(eid))),
    h('h3',{},item.paper_title||item.paper_id||'已核验文献来源'),
    item.claim?h('div',{class:'provenance-claim'},h('span',{class:'eyebrow'},'提炼原子论断'),h('p',{style:'margin:4px 0 0'},item.claim)):null,
    item.quote?h('div',{},h('span',{class:'eyebrow'},'原文逐字摘录'),h('blockquote',{class:'quote'},h('mark',{'data-testid':'located-quote'},item.quote))):null,
    h('div',{class:'row',style:'margin-top:16px'},
      button('定位完整章节上下文',()=>showEvidence(eid),{class:'button'}),
      item.content_url?h('a',{class:'button primary',href:item.content_url,target:'_blank',rel:'noopener'},'打开原始 PDF 文件 ↗'):null
    )
  );
  openDrawer('文献原文溯源',body);
}

function renderCitationText(text, refByNum, evMap){
  const frag=document.createDocumentFragment();
  const str=String(text||'');
  const re=/\[(\d+(?:\s*,\s*\d+)*)\]/g;
  let last=0,m;
  while((m=re.exec(str))!==null){
    if(m.index>last)frag.append(document.createTextNode(str.slice(last,m.index)));
    const sup=h('sup',{class:'dossier-cit-sup'});
    const nums=m[1].split(',').map(x=>Number(x.trim())).filter(Number.isFinite);
    nums.forEach((n,i)=>{
      if(i>0)sup.append(document.createTextNode(', '));
      const ref=refByNum.get(n);
      if(ref){
        sup.append(button(`[${n}]`,()=>openInstantCitation(ref.evidence_id,evMap),{
          class:'cit-inline-btn',
          title:`[${n}] ${ref.paper_title||ref.evidence_id}`
        }));
      }else{
        sup.append(document.createTextNode(`[${n}]`));
      }
    });
    frag.append(sup);
    last=re.lastIndex;
  }
  if(last<str.length)frag.append(document.createTextNode(str.slice(last)));
  return frag;
}

function renderBilingualBlock(blk, langMode, refByNum, evMap){
  if(!blk)return h('div');
  const hasZh=Boolean(blk.zh_text&&blk.zh_text.trim());
  const mode=(langMode==='en'||!hasZh)?'en':langMode;
  const wrap=h('div',{class:'dossier-bi-block'});
  if(mode==='zh'||mode==='bilingual'){
    const zhEl=h('div',{class:'dossier-zh'});
    zhEl.append(renderCitationText(blk.zh_text,refByNum,evMap));
    wrap.append(zhEl);
  }
  if(mode==='en'||mode==='bilingual'){
    const enEl=h('div',{class:mode==='bilingual'?'dossier-en-sub':'dossier-en-primary'});
    if(mode==='bilingual')enEl.append(h('span',{class:'en-badge'},'EN'));
    enEl.append(renderCitationText(blk.en_text,refByNum,evMap));
    wrap.append(enEl);
  }
  return wrap;
}

function stageReviewBadgeSpec(review, stageItem){
  if(review&&review.completed_reviewers>0){
    const parts=[];
    if(review.status==='pass'){
      parts.push(`✓ ${review.completed_reviewers} 审通过`);
    }else if(review.status==='needs_revision'){
      parts.push(`⚠ ${review.completed_reviewers}/${review.required_reviewers} 审待修订`);
    }else{
      parts.push(`${review.completed_reviewers}/${review.required_reviewers} 审已评`);
    }
    if(review.arbiter_used)parts.push('仲裁裁决');
    else if(review.panel_resilience_mode==='standby_failover')parts.push('替补补位');
    else if(review.panel_resilience_mode==='degraded_quorum')parts.push('降级法定人数');
    if(review.revision_count>1)parts.push(`第 ${review.revision_count} 版`);
    return {
      text:parts.join(' · '),
      tone:review.status==='pass'?'good':review.status==='needs_revision'?'warn':'blue',
    };
  }
  if(stageItem){
    const qual=stageItem.qualification;
    if(qual==='eligible')return {text:`✓ 已通过 · 第 ${stageItem.revision_number||1} 版`,tone:'good'};
    return {text:`第 ${stageItem.revision_number||1} 版`,tone:'neutral'};
  }
  return null;
}

function openStageReviewDrawer(stageMeta, review, stageItem){
  const body=h('div',{class:'stack','data-testid':'stage-review-drawer'});
  const qualTone=review?.status==='pass'||stageItem?.qualification==='eligible'?'good':review?.status==='needs_revision'?'warn':'blue';
  const qualText=review?.status==='pass'?'独立评审通过':review?.status==='needs_revision'?'评审发现待修订项':'评审记录';

  body.append(h('div',{class:'drawer-summary-box'},
    h('div',{class:'row spread'},
      h('strong',{},`${stageMeta.num} ${stageMeta.title}`),
      pill(qualText,qualTone)
    ),
    h('p',{class:'muted small',style:'margin:6px 0 0'},
      `版本 ${short(review?.version_id||stageItem?.version_id||'—')} · 第 ${review?.revision_count||stageItem?.revision_number||1} 版`
      +(review?.completed_reviewers?` · 已完成 ${review.completed_reviewers}/${review.required_reviewers} 位跨家族独立盲审`:''))
  ));

  if(review?.panel_resilience_mode==='standby_failover'){
    body.append(notice('本阶段启用了独立异构替补席位自动补位机制，最终维持完整跨家族 3 审法定人数。'));
  }else if(review?.panel_resilience_mode==='degraded_quorum'){
    body.append(notice('本阶段因上游模型短暂不可用启用了降级法定人数，未完成席位已透明记录于保留边界条件。','warning'));
  }

  const reviewers=review?.reviewers||[];
  const completed=reviewers.filter(r=>r.status==='complete');
  const failed=reviewers.filter(r=>r.status!=='complete');

  if(!completed.length){
    body.append(empty('暂无该阶段的独立评审详情','该版本尚未完成或未记录多家族盲审尝试。'));
  }else{
    for(const r of completed){
      const allPass=r.total_criteria>0&&r.pass_count===r.total_criteria;
      const cardEl=h('div',{class:'review-drawer-card','data-testid':'stage-reviewer-card'},
        h('div',{class:'row spread',style:'margin-bottom:8px'},
          h('div',{class:'row',style:'gap:6px'},
            h('strong',{},friendlyFamilyName(r.model_family)),
            r.is_standby?h('span',{class:'pill blue'},'替补席位'):null
          ),
          pill(allPass?`✓ ${r.pass_count}/${r.total_criteria} 项通过`:`${r.pass_count}/${r.total_criteria} 通过`,allPass?'good':'warn')
        ),
        r.summary?h('p',{class:'small',style:'margin:0 0 8px;color:var(--text-body)'},r.summary):null
      );

      if(r.non_pass_items?.length){
        const issuesBox=h('div',{class:'review-issues-box'});
        for(const item of r.non_pass_items){
          issuesBox.append(h('div',{class:'review-issue-row'},
            h('div',{class:'row spread'},
              h('strong',{class:'small'},friendlyCriterion(item.criterion)),
              pill(friendlyVerdict(item.verdict),'warn')
            ),
            item.reason?h('p',{class:'small muted',style:'margin:4px 0 0'},item.reason):null,
            item.required_changes?.length
              ? h('ul',{class:'list small',style:'margin:6px 0 0'},...item.required_changes.map(c=>h('li',{},c)))
              : null
          ));
        }
        cardEl.append(issuesBox);
      }

      if(r.items?.length){
        cardEl.append(h('details',{class:'disclosure',style:'padding:6px 0 0;margin-top:6px'},
          h('summary',{},`展开评审条款明细（共 ${r.total_criteria} 项）`),
          h('div',{class:'stack',style:'margin-top:8px;gap:8px'},...r.items.map(it=>h('div',{class:'criterion-mini-row'},
            h('div',{class:'row spread'},
              h('strong',{class:'small'},friendlyCriterion(it.criterion)),
              pill(friendlyVerdict(it.verdict),it.verdict==='pass'?'good':'warn')
            ),
            it.reason?h('p',{class:'small muted',style:'margin:3px 0 0'},it.reason):null
          )))
        ));
      }
      body.append(cardEl);
    }
  }

  if(review?.arbiter&&review.arbiter.status==='complete'){
    const arb=review.arbiter;
    body.append(h('div',{class:'review-drawer-card arbiter-card','data-testid':'stage-arbiter-card'},
      h('div',{class:'row spread',style:'margin-bottom:8px'},
        h('strong',{},`⚖ 独立仲裁裁决 · ${friendlyFamilyName(arb.model_family)}`),
        pill(`${arb.items?.length||0} 项争议裁决`,'blue')
      ),
      ...(arb.items||[]).map(it=>h('div',{class:'criterion-mini-row'},
        h('div',{class:'row spread'},
          h('strong',{class:'small'},friendlyCriterion(it.criterion)),
          pill(friendlyVerdict(it.decision),it.decision==='dismissed'?'good':it.decision==='upheld'?'bad':'warn')
        ),
        it.reason?h('p',{class:'small',style:'margin:4px 0 0'},it.reason):null
      ))
    ));
  }

  if(failed.length){
    body.append(h('p',{class:'muted small',style:'margin:2px 0 0'},
      `注：${failed.map(f=>`${friendlyFamilyName(f.model_family)} (${f.status})`).join('、')} 未计入有效席位。`));
  }

  if(review?.version_id||stageItem?.version_id){
    body.append(h('div',{class:'row',style:'margin-top:6px'},
      button('在「过程与树分支」查看完整评审历史 →',()=>{
        closeDrawer();
        state.processTab='reviews';
        navigate('process',{tab:'reviews',version:review?.version_id||stageItem?.version_id});
      },{class:'button'})
    ));
  }

  openDrawer(`阶段同行评审 · ${stageMeta.shortTitle}`,body);
}

export async function readerView(ctx){
  state.autoTranslatedRuns ||= new Set();
  state.translatingRuns ||= new Set();
  const [bundle, initialDossier]=await Promise.all([
    ctx.get('/reader-bundle'),
    ctx.get('/human-dossier?lang=bilingual&format=json').catch(()=>null)
  ]);
  let dossier=initialDossier;
  const delivery=bundle.delivery_summary||{};
  const runMeta=state.runs.find(r=>r.run_id===ctx.run)||{};
  const stageReviews=bundle.stage_reviews||{};
  const host=h('div',{class:'reader-shell','data-testid':'reader-view'});

  // Unified evidence lookup merging bundle + dossier references
  const evMap={...(bundle.evidence_map||{})};
  function syncEvMap(){
    for(const ref of (dossier?.references||[])){
      if(ref.evidence_id&&!evMap[ref.evidence_id])evMap[ref.evidence_id]=ref;
    }
  }
  syncEvMap();

  // Live, Stopped, Paused, or Failed human-friendly status banner
  const isEffectivelyRunning=e=>{
    if(!e)return false;
    if(e.status==='running'||e.status==='queued')return true;
    if(e.status==='draining'){
      if(e.worker)return Boolean(e.worker.lease_valid);
      if((e.owner_epoch||0)>0)return false;
      return true;
    }
    return false;
  };
  const formatLocalDateTime=iso=>{
    if(!iso)return '';
    const d=new Date(iso);
    if(Number.isNaN(d.getTime()))return '';
    const p=n=>String(n).padStart(2,'0');
    return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const execList=(ctx.data?.runtime?.executions?.length?ctx.data.runtime.executions:bundle.runtime?.executions)||[];
  const runningExec=execList.find(isEffectivelyRunning);
  const latestExec=execList.length?execList[execList.length-1]:null;
  const isDelivered=delivery.status==='delivered'||delivery.status==='plan_delivered'||Boolean((bundle.chain||{}).experiment_plan);
  const isFailed=!runningExec&&!isDelivered&&(latestExec?.status==='failed'||delivery.tree_status==='exhausted'||delivery.policy_status==='failed');
  const isStopped=!runningExec&&!isDelivered&&!isFailed&&(
    delivery.status==='stopped'
    ||latestExec?.status==='stopped'
    ||(latestExec?.status==='draining'&&latestExec?.desired_control==='stop')
  );
  const isPaused=!runningExec&&!isDelivered&&!isFailed&&!isStopped&&(
    delivery.status==='paused'
    ||latestExec?.status==='paused'
    ||(latestExec?.status==='draining'&&latestExec?.desired_control==='pause')
  );
  const buildRerunPrefill=()=>{
    const cp=bundle.topic_contract?.payload||{};
    const prof=ctx.data?.policy?.research_tree?.execution_profile;
    return {
      topic:cp.topic||bundle.topic_title||'',
      constraints:(cp.constraints||[]).join('\n'),
      exclusions:(cp.out_of_scope||[]).join('\n'),
      execution_profile:(prof==='linear_fast'||prof==='tree_research')?prof:'tree_research',
      reuse_inputs_from_run_id:ctx.run,
      reuse_pdf_count:bundle.uploaded_input_count||0,
    };
  };
  const canRerun=!isReadOnly(ctx)&&Boolean(state.openQuickStart);
  const canArchive=!state.readOnly&&!state.capabilities?.read_only&&Boolean(state.toggleArchiveRun);
  const makeArchiveActionBtn=(cls='button')=>{
    if(!canArchive)return null;
    const isArch=Boolean(runMeta.archived);
    return button(isArch?'↩ 取消归档':'归档',async ev=>{
      const btn=ev.currentTarget;
      btn.disabled=true;
      try{
        await state.toggleArchiveRun(ctx.run,!isArch);
      }catch(err){
        toast(err.message||'更新归档状态失败');
        btn.disabled=false;
      }
    },{class:cls,'data-testid':'reader-archive-btn'});
  };
  if(runMeta.archived){
    host.append(h('div',{class:'archive-banner','data-testid':'archived-topic-banner'},
      h('div',{},
        h('strong',{},'此课题已归档'),
        h('p',{},'已从左侧默认列表中隐藏，原文献、证据与方案记录均完整保留。')
      ),
      makeArchiveActionBtn('button')
    ));
  }
  if(runningExec){
    const latestStep=(bundle.recent_activity||[])[0];
    const isLiveDraining=runningExec.status==='draining';
    const stepText=isLiveDraining
      ? '已收到停止/暂停指令，等待当前在途模型请求收尾；也可以直接点击「同题重跑」在新工作区启动。'
      : latestStep
        ? `当前进展：${latestStep.label||latestStep.action}${latestStep.detail?' · '+latestStep.detail:''}`
        : '正在进行文献检索与方案设计，页面将自动实时更新…';
    host.append(h('div',{class:'live-banner','data-testid':'live-run-banner'},
      h('span',{class:'pulse-dot'}),
      h('div',{},
        h('strong',{},isLiveDraining?'正在停止当前运行，等待在途请求收尾':'研究智能体正在后台推进中'),
        h('p',{class:'muted small',style:'margin:2px 0 0'},stepText)
      ),
      h('div',{class:'row',style:'flex-shrink:0;gap:8px'},
        (isLiveDraining&&canRerun)?button('↻ 同题重跑',()=>state.openQuickStart(buildRerunPrefill()),{class:'button primary','data-testid':'rerun-topic-btn'}):null,
        button('查看进度',()=>navigate('process'),{class:'button'})
      )
    ));
  }else if(isFailed){
    const errText=String(latestExec?.error||delivery.last_error||'执行过程中发生异常，请查看运行日志。');
    host.append(h('div',{class:'fail-banner','data-testid':'fail-summary-banner'},
      h('div',{style:'min-width:0;flex:1'},
        h('strong',{},'本次研究运行异常中止 · 已保留此前全部已通过的文献与阶段成果'),
        h('p',{},errText.length>260?errText.slice(0,260)+'…':errText)
      ),
      h('div',{class:'row',style:'flex-shrink:0;gap:8px;flex-wrap:wrap'},
        canRerun?button('↻ 重跑此课题',()=>state.openQuickStart(buildRerunPrefill()),{class:'button primary','data-testid':'rerun-topic-btn'}):null,
        (!runMeta.archived)?makeArchiveActionBtn('button'):null,
        button('查看运行详情',()=>{
          state.processTab='runtime';
          navigate('process',{tab:'runtime'});
        },{class:'button'})
      )
    ));
  }else if(isStopped){
    host.append(h('div',{class:'pause-banner','data-testid':'stopped-summary-banner'},
      h('div',{style:'min-width:0;flex:1'},
        h('strong',{},'研究已停止 · 已保留此前全部文献与阶段成果'),
        h('p',{},delivery.note||'当前运行已结束，点击右侧按钮可直接基于相同课题与已上传论文发起新一轮运行，或归档整理。')
      ),
      h('div',{class:'row',style:'flex-shrink:0;gap:8px;flex-wrap:wrap'},
        canRerun?button('↻ 重跑此课题',()=>state.openQuickStart(buildRerunPrefill()),{class:'button primary','data-testid':'rerun-topic-btn'}):null,
        (!runMeta.archived)?makeArchiveActionBtn('button'):null,
        button('查看运行详情',()=>{
          state.processTab='runtime';
          navigate('process',{tab:'runtime'});
        },{class:'button'})
      )
    ));
  }else if(isPaused){
    host.append(h('div',{class:'pause-banner','data-testid':'pause-summary-banner'},
      h('div',{style:'min-width:0;flex:1'},
        h('strong',{},'课题已暂停 · 当前展示已形成的阶段成果'),
        h('p',{},delivery.note||'研究已暂停，已保留此前全部入库文献、证据与评审通过的阶段版本。')
      ),
      h('div',{class:'row',style:'flex-shrink:0;gap:8px;flex-wrap:wrap'},
        canRerun?button('↻ 同题重跑',()=>state.openQuickStart(buildRerunPrefill()),{class:'button primary','data-testid':'rerun-topic-btn'}):null,
        (!runMeta.archived)?makeArchiveActionBtn('button'):null,
        button('查看过程与详情',()=>navigate('process'),{class:'button'})
      )
    ));
  }

  const chain=bundle.chain||{};
  const hasAnyStage=Boolean(chain.idea||chain.method||chain.proposal||chain.experiment_plan);
  let langMode=(dossier?.translation?.available)?'zh':'en';
  let userPickedEnglish=false;
  let autoTranslateFailed=false;
  let allExpanded=false;

  const roundQuery=state.round_id?'&round_id='+encodeURIComponent(state.round_id):'';
  const fileSlug=()=>(dossier?.title_en||bundle.topic_title||'edara-dossier').replace(/[^a-z0-9\u4e00-\u9fa5_-]+/gi,'_').slice(0,56);

  const STAGE_DEFS=[
    {id:'idea',num:'01',title:'研究缺口与核心构思',shortTitle:'构思 Idea',enTag:'Idea',defaultOpen:true},
    {id:'method',num:'02',title:'核心方法设计',shortTitle:'方法 Method',enTag:'Method',defaultOpen:true},
    {id:'proposal',num:'03',title:'完整研究提案',shortTitle:'提案 Proposal',enTag:'Proposal',defaultOpen:false},
    {id:'experiment_plan',num:'04',title:'可执行实验计划',shortTitle:'实验计划 Plan',enTag:'Experiment Plan',defaultOpen:true},
  ];

  // Right-hand Bibliography Drawer
  function openBibliographyDrawer(){
    const refs=dossier?.references||[];
    const fallbackEntries=!refs.length?Object.values(evMap):[];
    const blocksById=new Map((dossier?.blocks||[]).map(b=>[b.block_id,b]));
    const refByNum=new Map(refs.map(r=>[r.num,r]));
    const effectiveLang=(dossier?.translation?.available&&langMode!=='en')?langMode:'en';
    const searchInput=h('input',{type:'search',class:'search-input',placeholder:'按论文标题或论断检索文献…','aria-label':'检索参考文献'});
    const listWrap=h('div',{class:'stack',style:'margin-top:12px'});

    function renderBibList(){
      const q=searchInput.value.trim().toLowerCase();
      replace(listWrap);
      if(refs.length){
        const matched=refs.filter(ref=>{
          if(!q)return true;
          const blk=blocksById.get(ref.claim_block_id||'');
          const hay=[ref.paper_title,ref.quote,blk?.zh_text,blk?.en_text].filter(Boolean).join(' ').toLowerCase();
          return hay.includes(q);
        });
        if(!matched.length){
          listWrap.append(h('p',{class:'muted small'},'未找到匹配的参考文献。'));
          return;
        }
        for(const ref of matched){
          const cBlk=blocksById.get(ref.claim_block_id||'');
          listWrap.append(h('div',{class:'dossier-ref-card'},
            h('div',{class:'row spread',style:'margin-bottom:6px'},
              button(
                h('span',{},h('strong',{},`[${ref.num}]`),` ${ref.paper_title}`),
                ()=>openInstantCitation(ref.evidence_id,evMap),
                {class:'citation-chip','data-testid':'reader-citation-chip'}
              ),
              ref.content_url?h('a',{class:'small',href:ref.content_url,target:'_blank',rel:'noopener'},'PDF ↗'):null
            ),
            cBlk?renderBilingualBlock(cBlk,effectiveLang,refByNum,evMap):null,
            ref.quote?h('details',{class:'disclosure',style:'padding:6px 0 0;margin-top:6px'},
              h('summary',{},'展开原文逐字摘录'),
              h('blockquote',{class:'quote',style:'margin:8px 0 0'},ref.quote)
            ):null
          ));
        }
      }else if(fallbackEntries.length){
        const matched=fallbackEntries.filter(ev=>!q||`${ev.paper_title||''} ${ev.claim||''} ${ev.quote||''}`.toLowerCase().includes(q));
        for(const ev of matched){
          listWrap.append(h('div',{class:'dossier-ref-card'},
            h('div',{class:'row spread',style:'margin-bottom:6px'},
              button(ev.paper_title||short(ev.evidence_id),()=>openInstantCitation(ev.evidence_id,evMap),{class:'citation-chip','data-testid':'reader-citation-chip'}),
              ev.content_url?h('a',{class:'small',href:ev.content_url,target:'_blank',rel:'noopener'},'PDF ↗'):null
            ),
            ev.claim?h('p',{class:'small',style:'margin:0'},ev.claim):null
          ));
        }
      }else{
        listWrap.append(empty('暂无入库参考文献','文献核验完成后将在此列出全部可溯源论文。'));
      }
    }

    searchInput.addEventListener('input',renderBibList);
    renderBibList();
    const totalCount=refs.length||fallbackEntries.length;
    openDrawer(`参考文献库（${totalCount}）`,h('div',{'data-testid':'bibliography-drawer'},searchInput,listWrap));
  }

  // Right-hand Export & Downstream /v2 Handoff Drawer
  function openExportAndHandoffDrawer(){
    const hasZh=Boolean(dossier?.translation?.available);
    const effectiveLang=hasZh?langMode:'en';
    const htmlExportUrl=root(ctx.run)+`/human-dossier?lang=${encodeURIComponent(effectiveLang)}&format=html${roundQuery}`;
    const mdExportUrl=root(ctx.run)+`/human-dossier?lang=${encodeURIComponent(effectiveLang)}&format=markdown${roundQuery}`;
    const ro=isReadOnly(ctx);

    const exportActions=h('div',{class:'card compact'},
      h('h3',{style:'margin-bottom:10px'},'导出研究方案'),
      h('p',{class:'muted small',style:'margin-bottom:12px'},`当前导出语言版本：${effectiveLang==='zh'?'纯中文':effectiveLang==='bilingual'?'中英对照':'English 原稿'}。`),
      h('div',{class:'stack',style:'gap:8px'},
        h('a',{class:'button primary',href:htmlExportUrl,target:'_blank',rel:'noopener','data-testid':'open-print-html',style:'width:100%'},'打印 / 存为 PDF ↗'),
        button('下载 Markdown 研究方案',async()=>{
          try{
            const resp=await fetch(mdExportUrl);
            const text=resp.ok?await resp.text():bundle.markdown_report;
            downloadText(`${fileSlug()}-${effectiveLang}.md`,text);
            toast('已下载 Markdown 研究方案');
          }catch{
            downloadText(`${fileSlug()}.md`,bundle.markdown_report);
            toast('已下载 Markdown 研究报告');
          }
        },{class:'button','data-testid':'download-markdown-report',style:'width:100%'}),
        button('导出下游实验契约 JSON',()=>{
          downloadText(`edara-handoff-${bundle.run_id}.json`,JSON.stringify(bundle.downstream_contract,null,2),'application/json;charset=utf-8');
          toast('已导出下游实验系统联调 JSON 契约');
        },{class:'button','data-testid':'download-downstream-json',style:'width:100%'})
      )
    );

    const v2Body=h('div',{class:'stack',style:'margin-top:12px'},h('p',{class:'muted small'},'展开后按需加载 /v2 下游交接清单与 Tier A/B 触发器状态…'));
    const v2Panel=h('details',{class:'card compact disclosure downstream-v2-panel','data-testid':'downstream-v2-panel'},
      h('summary',{'data-testid':'downstream-v2-summary'},'下游交接与实证反馈 (/v2)'),
      v2Body
    );
    let v2Loaded=false;
    async function loadV2Panel(){
      replace(v2Body,h('p',{class:'loading'},'正在读取 /v2 下游交接清单…'));
      try{
        const handoff=await getDownstreamHandoff(ctx.run);
        const eb=dossier?.epistemic_breakdown||{};
        const treeTriggers=ctx.data?.policy?.research_tree?.reopen_triggers||[];
        const tierATriggers=eb.tier_a_triggers||treeTriggers.filter(t=>t.empirically_validated===1||t.empirically_validated===true);
        const tierBTriggers=eb.tier_b_triggers||treeTriggers.filter(t=>!t.empirically_validated);

        const manifestId=handoff.handoff_id||handoff.handoff_sha256||'—';
        const noveltyVal=handoff.novelty_verified??eb.novelty_verified;
        const outcomeVal=handoff.outcome_disposition??eb.outcome_disposition??'—';

        const summaryCard=h('div',{class:'v2-manifest-grid'},
          h('div',{class:'dossier-card-item',style:'margin:0'},h('div',{class:'eyebrow'},'Schema 版本'),h('code',{},handoff.schema_version||'—')),
          h('div',{class:'dossier-card-item',style:'margin:0'},h('div',{class:'eyebrow'},'Handoff 标识'),h('code',{},short(manifestId))),
          h('div',{class:'dossier-card-item',style:'margin:0'},h('div',{class:'eyebrow'},'新颖性验证'),h('strong',{},noveltyVal===true?'true (已验证)':noveltyVal===false?'false (未验证)':'—')),
          h('div',{class:'dossier-card-item',style:'margin:0'},h('div',{class:'eyebrow'},'实证结论归属'),h('strong',{},String(outcomeVal)))
        );

        const triggerSection=h('div',{class:'stack'});
        if(tierBTriggers.some(t=>!t.confirmed)){
          triggerSection.append(notice('检测到未确认的 Tier B 外部反馈 ([UNVERIFIED_EXTERNAL_FEEDBACK])：已隔离存储，未人工确认前严禁自动改写上游方案。','warning'));
        }
        for(const t of tierATriggers){
          triggerSection.append(h('div',{class:'trigger-chip-row'},
            h('span',{class:'pill good','data-testid':'v2-tier-a-badge'},`Tier A 已实证验证 · ${t.trigger_kind||'downstream'} · ${short(t.trigger_id)}`)
          ));
        }
        for(const t of tierBTriggers){
          const confirmed=Boolean(t.confirmed);
          const row=h('div',{class:'trigger-chip-row'},
            h('span',{class:'pill '+(confirmed?'blue':'warn'),'data-testid':'v2-tier-b-badge'},`${confirmed?'Tier B 已人工确认':'Tier B 待人工确认 (隔离)'} · ${short(t.trigger_id)}`)
          );
          if(!confirmed){
            row.append(button('确认 Tier B 触发器',async event=>{
              const btn=event.currentTarget;btn.disabled=true;
              try{
                await confirmReopenTrigger(ctx.run,t.trigger_id,{actor:'human',reason:'读者视图确认 Tier B 触发器',idempotency_key:uid()});
                toast('已确认 Tier B 触发器');
                closeDrawer();
                await ctx.refresh();
              }catch(err){
                toast(err.message||'确认失败');
                btn.disabled=ro;
              }
            },{class:'button',disabled:ro,'data-write':'true','data-testid':'confirm-tier-b-trigger'}));
          }
          triggerSection.append(row);
        }

        const execStatus=h('select',{'aria-label':'下游执行状态',disabled:ro},
          ...['succeeded','failed','partial','resource_blocked','infra_error'].map(v=>h('option',{value:v},v)));
        const attribution=h('select',{'aria-label':'失败归因级别',disabled:ro},
          ...['none','plan_protocol','method_design','core_hypothesis','execution_infra'].map(v=>h('option',{value:v},v)));
        const recAction=h('select',{'aria-label':'建议后续动作',disabled:ro},
          ...['complete','conclude_design','revise_plan','revise_proposal','revise_method','revise_idea','retry_infra'].map(v=>h('option',{value:v},v)));
        const affectedFieldsInput=h('input',{
          value:'',
          'aria-label':'受影响字段（逗号分隔）',
          'data-testid':'downstream-feedback-affected-fields',
          placeholder:'科学重开必填，如 sampling_plan / steps / method / mechanism',
          disabled:ro,
        });
        const lineageByKind=Object.fromEntries((handoff.upstream_lineage||[]).map(item=>[item.kind,item]));
        const CANONICAL_FIELD_DEFAULTS={
          experiment_plan:['sampling_plan','protocol','conditions','hypothesis','analysis'],
          method:['steps','validation','risks','title'],
          proposal:['method','validation','problem','gap','idea'],
          idea:['mechanism','prediction','falsifier','title'],
        };
        const COMPATIBLE_ACTIONS={
          none:['complete','conclude_design'],
          plan_protocol:['revise_plan'],
          method_design:['revise_method','revise_proposal'],
          core_hypothesis:['revise_idea'],
          execution_infra:['retry_infra'],
        };
        function resolveTargetKind(attr,action){
          if(!attr||attr==='none'||attr==='execution_infra')return null;
          if(attr==='plan_protocol'){
            return handoff.source_stage==='experiment_plan'?'experiment_plan':(handoff.source_stage||'experiment_plan');
          }
          if(attr==='method_design'){
            if(action==='revise_proposal'&&lineageByKind.proposal)return 'proposal';
            if(lineageByKind.method)return 'method';
            if(lineageByKind.proposal)return 'proposal';
            return action==='revise_proposal'?'proposal':'method';
          }
          if(attr==='core_hypothesis')return 'idea';
          return null;
        }
        function resolveDefaultAffected(attr,action){
          const targetKind=resolveTargetKind(attr,action);
          if(!targetKind)return '';
          const allowed=lineageByKind[targetKind]?.editable_fields;
          const prefs=CANONICAL_FIELD_DEFAULTS[targetKind]||[];
          if(Array.isArray(allowed)&&allowed.length){
            const match=prefs.find(f=>allowed.includes(f));
            return match||allowed[0];
          }
          return prefs[0]||'';
        }
        let affectedCustomized=false;
        let lastAutoAffected='';
        affectedFieldsInput.addEventListener('input',()=>{
          affectedCustomized=affectedFieldsInput.value.trim()!==lastAutoAffected;
        });
        function syncDefaults({attributionChanged=false}={}){
          const attr=attribution.value;
          const compat=COMPATIBLE_ACTIONS[attr]||[];
          if(attributionChanged&&compat.length&&!compat.includes(recAction.value)){
            recAction.value=compat[0];
          }
          const nextDefault=resolveDefaultAffected(attr,recAction.value);
          if(!affectedCustomized||attributionChanged){
            affectedFieldsInput.value=nextDefault;
            lastAutoAffected=nextDefault;
            affectedCustomized=false;
          }
        }
        attribution.addEventListener('change',()=>syncDefaults({attributionChanged:true}));
        recAction.addEventListener('change',()=>syncDefaults({attributionChanged:false}));

        const fbSummary=h('textarea',{'aria-label':'实证反馈摘要',rows:2,disabled:ro,placeholder:'描述下游实验观察结果与失败归因（至少 3 个字符）'});
        const fbMetrics=h('input',{value:'{}','aria-label':'观测指标 JSON',disabled:ro});
        const fbResult=h('div');
        const submitBtn=button('提交下游实证反馈 (/v2)',async event=>{
          const btn=event.currentTarget;
          if(fbSummary.value.trim().length<3){toast('请填写至少 3 个字符的反馈摘要');fbSummary.focus();return;}
          let parsedMetrics={};
          try{parsedMetrics=JSON.parse(fbMetrics.value.trim()||'{}');}catch{toast('观测指标需为合法 JSON');return;}
          const parsedAffected=affectedFieldsInput.value.split(',').map(s=>s.trim()).filter(Boolean);
          btn.disabled=true;
          try{
            const res=await postDownstreamFeedback(ctx.run,{
              feedback:{
                schema_version:'edara.downstream-result-feedback/v2',
                run_id:ctx.run,
                handoff_sha256:handoff.handoff_sha256||('0'.repeat(64)),
                target_version_id:handoff.source_version_id||bundle.chain?.experiment_plan?.version_id||bundle.chain?.proposal?.version_id||'',
                branch_id:handoff.branch_id||null,
                checkpoint_id:handoff.checkpoint_id||null,
                lineage_id:handoff.lineage_id||null,
                execution_status:execStatus.value,
                failure_attribution:attribution.value,
                recommended_action:recAction.value,
                affected_fields:parsedAffected,
                summary:fbSummary.value.trim(),
                observed_metrics:parsedMetrics,
              },
              idempotency_key:uid(),
              actor:'human',
            });
            replace(fbResult,notice(`反馈已写入 (${res.empirically_validated?'Tier A 实证通过':'Tier B 已隔离待确认'})`));
            toast('已提交下游反馈');
            btn.disabled=ro;
          }catch(err){
            replace(fbResult,notice(err.message||'提交反馈失败','error'));
            btn.disabled=ro;
          }
        },{class:'button primary',disabled:ro,'data-write':'true','data-testid':'submit-downstream-feedback'});

        replace(v2Body,
          ro?notice('当前处于只读模式：可查看 /v2 交接清单，Tier B 确认与反馈提交已禁用。','warning'):null,
          summaryCard,
          h('div',{class:'row'},
            button('导出 /v2 Handoff JSON',()=>{
              downloadText(`edara-handoff-v2-${bundle.run_id}.json`,JSON.stringify(handoff,null,2),'application/json;charset=utf-8');
              toast('已导出 /v2 下游交接清单');
            },{class:'button','data-testid':'export-v2-handoff-json'})
          ),
          triggerSection.childNodes.length?triggerSection:null,
          h('div',{class:'stack',style:'margin-top:8px;padding-top:10px;border-top:1px solid var(--border)'},
            h('strong',{class:'small'},'提交结构化下游反馈 (edara.downstream-result-feedback/v2)'),
            field('执行状态',execStatus),
            field('失败归因',attribution),
            field('建议动作',recAction),
            field('受影响字段 (逗号分隔)',affectedFieldsInput),
            field('反馈摘要',fbSummary),
            field('观测指标 (JSON)',fbMetrics),
            submitBtn,
            fbResult
          )
        );
      }catch(err){
        replace(v2Body,notice('无法读取 /v2 下游交接信息：'+err.message,'warning'));
      }
    }
    v2Panel.addEventListener('toggle',()=>{
      if(v2Panel.open&&!v2Loaded){
        v2Loaded=true;
        loadV2Panel();
      }
    });

    openDrawer('导出与下游交接',h('div',{class:'stack','data-testid':'export-handoff-drawer'},exportActions,v2Panel));
  }

  async function runTranslation({force=false,silent=false}={}){
    if(state.translatingRuns.has(ctx.run))return;
    state.translatingRuns.add(ctx.run);
    autoTranslateFailed=false;
    if(ctx.current())renderToolbar();
    try{
      const updated=await post(root(ctx.run)+'/human-dossier/translate',{force});
      state.translatingRuns.delete(ctx.run);
      // Silently update sidebar list so Chinese title & badge appear without page reload
      state.refreshRuns?.().catch(()=>{});
      if(!ctx.current())return;
      dossier=updated;
      syncEvMap();
      if(!userPickedEnglish)langMode='zh';
      renderToolbar();
      renderEpistemicAlert();
      renderStageCards();
      if(!silent){
        toast(dossier?.alignment_audit?.passed?'中文版已生成，引文与定量锚点全部校验通过！':'中文版已生成');
      }
    }catch(err){
      state.translatingRuns.delete(ctx.run);
      autoTranslateFailed=true;
      if(ctx.current())renderToolbar();
      if(!silent)toast('生成中文版失败：'+err.message);
    }
  }

  // 1. Single compact reading toolbar
  const toolbar=h('div',{class:'reader-toolbar','data-testid':'reader-toolbar'});
  function renderToolbar(){
    const hasZh=Boolean(dossier?.translation?.available);
    const isTranslating=state.translatingRuns.has(ctx.run);
    const audit=dossier?.alignment_audit||{};
    const effectiveLang=hasZh?langMode:'en';
    const refCount=(dossier?.references||[]).length||Object.keys(evMap).length;
    const eb=dossier?.epistemic_breakdown;

    const modeGroup=h('div',{class:'mode-switch','data-testid':'dossier-lang-switch'},
      ...[['zh','纯中文'],['bilingual','中英对照'],['en','English']].map(([m,lbl])=>button(
        lbl,
        ()=>{
          langMode=m;
          userPickedEnglish=(m==='en');
          renderToolbar();
          renderStageCards();
        },
        {
          class:'mode-btn'+(effectiveLang===m?' active':''),
          disabled:m!=='en'&&!hasZh,
          title:m!=='en'&&!hasZh?(isTranslating?'正在后台生成中文版…':'点击生成中文版后可切换'):''
        }
      ))
    );

    let transIndicator=null;
    if(isTranslating){
      transIndicator=h('span',{class:'pill blue translating-pill','data-testid':'translation-status-pill'},
        h('span',{class:'mini-spinner','aria-hidden':'true'}),
        '正在后台生成中文版…'
      );
    }else if(hasZh){
      const titleTip=audit.passed
        ? `1:1 零偏移校验通过：${audit.citation_anchors_matched}/${audit.citation_anchors_expected} 引文 · ${audit.numeric_anchors_matched}/${audit.numeric_anchors_expected} 数值`
        : `已翻译 ${audit.translated_blocks}/${audit.total_blocks} 块，点击可重新校验`;
      transIndicator=button(
        audit.passed?'✓ 中文已对齐':'⚠ 复核译文',
        ()=>runTranslation({force:true,silent:false}),
        {class:'pill-btn '+(audit.passed?'good':'warn'),title:titleTip,'data-testid':'translate-dossier-btn'}
      );
    }else if(dossier&&hasAnyStage){
      transIndicator=button(
        autoTranslateFailed?'↻ 重试中文翻译':'✨ 生成中文版',
        ()=>runTranslation({force:false,silent:false}),
        {class:'pill-btn blue','data-testid':'translate-dossier-btn'}
      );
    }

    let noveltyChip=null;
    if(eb?.novelty_verified===true){
      noveltyChip=h('span',{class:'pill good','data-testid':'novelty-verified-badge'},'✓ 新颖性已验证');
    }

    const leftGroup=h('div',{class:'toolbar-group'},modeGroup,transIndicator,noveltyChip);
    const rightGroup=h('div',{class:'toolbar-group'},
      button(`文献库 (${refCount})`,openBibliographyDrawer,{class:'button quiet-border','data-testid':'open-bibliography-drawer'}),
      button('过程与树分支',()=>navigate('process'),{class:'button quiet-border','data-testid':'pnav-process'}),
      button('导出 / 交接',openExportAndHandoffDrawer,{class:'button quiet-border','data-testid':'open-export-drawer'}),
      canRerun?button('↻ 同题重跑',()=>state.openQuickStart(buildRerunPrefill()),{class:'button quiet-border','data-testid':'reader-rerun-btn',title:'沿用本课题内容与已上传论文，在独立新工作区重跑'}):null,
      canArchive?button(runMeta.archived?'↩ 取消归档':'归档',async ev=>{
        const btn=ev.currentTarget;
        btn.disabled=true;
        try{
          await state.toggleArchiveRun(ctx.run,!runMeta.archived);
        }catch(err){
          toast(err.message||'更新归档状态失败');
          btn.disabled=false;
        }
      },{class:'button quiet','data-testid':'toolbar-archive-btn'}):null,
      hasAnyStage?button(allExpanded?'全部收起':'全部展开',()=>{
        allExpanded=!allExpanded;
        for(const el of cardsHost.querySelectorAll('details.stage-card'))el.open=allExpanded;
        renderToolbar();
      },{class:'button quiet','data-testid':'toggle-all-stages'}):null
    );

    replace(toolbar,leftGroup,rightGroup);
  }
  renderToolbar();
  host.append(toolbar);

  // 2. Compact 4-stage horizontal progress track
  const stageIcons={done:'✓',active:'●',reviewing:'◐',pending:'○'};
  const stageById=new Map((bundle.stages||[]).map(s=>[s.id,s]));
  const progressTrack=h('nav',{class:'stage-track-4','data-testid':'stage-progress-track','aria-label':'四阶段科研进度'},
    ...STAGE_DEFS.map((def,idx)=>{
      const s=stageById.get(def.id)||{state:chain[def.id]?'done':'pending',qualification:chain[def.id]?'已生成':'待生成'};
      const exists=Boolean(chain[def.id]);
      return h('button',{
        type:'button',
        class:'stage-pill state-'+(s.state||'pending')+(exists?' clickable':''),
        disabled:!exists,
        onclick:()=>{
          const target=cardsHost.querySelector(`#stage-card-${def.id}`);
          if(target){
            target.open=true;
            target.scrollIntoView({behavior:'smooth',block:'start'});
          }
        },
        title:s.title||def.title
      },
        h('span',{class:'stage-dot'},stageIcons[s.state]||String(idx+1)),
        h('span',{class:'stage-pill-label'},def.shortTitle),
        h('span',{class:'stage-pill-state'},s.qualification||'')
      );
    })
  );
  host.append(progressTrack);

  // 3. Smart Verification / Epistemic Alert Strip (ONLY rendered when non-empty / triggers / unverified novelty / empirical outcome exist!)
  const ebHost=h('div');
  host.append(ebHost);
  function renderEpistemicAlert(){
    replace(ebHost);
    const eb=dossier?.epistemic_breakdown;
    if(!eb)return;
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
    const tierA=eb.tier_a_triggers||[];
    const tierB=eb.tier_b_triggers||[];
    const shouldShow=total>0||eb.novelty_verified===false||Boolean(eb.outcome_disposition)||tierA.length>0||tierB.length>0;
    if(!shouldShow)return;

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
      const ngStatus=eb.novelty_grounding?.status||'UNVERIFIED';
      badges.append(h('span',{class:'pill bad','data-testid':'novelty-unverified-badge'},`⚠ 新颖性未验证 (${ngStatus})`));
    }
    if(eb.outcome_disposition){
      const dispTone=eb.outcome_disposition==='positive_supported'?'good':eb.outcome_disposition==='execution_failed'?'bad':'warn';
      badges.append(h('span',{class:'pill '+dispTone,'data-testid':'outcome-disposition-badge'},`实证归属: ${eb.outcome_disposition}`));
    }
    for(const t of tierA){
      badges.append(h('span',{class:'pill good','data-testid':'tier-a-trigger-badge'},`Tier A 已实证验证 · ${short(t.trigger_id)}`));
    }
    for(const t of tierB){
      const confirmed=Boolean(t.confirmed);
      badges.append(h('span',{
        class:'pill '+(confirmed?'blue':'warn'),
        'data-testid':'tier-b-trigger-badge',
        'data-confirmed':confirmed?'true':'false',
      },`${confirmed?'Tier B 已人工确认':'Tier B 待人工确认 (隔离)'} · ${short(t.trigger_id)}`));
    }

    ebHost.append(h('section',{class:'epistemic-bar-card','data-testid':'epistemic-breakdown-bar'},
      h('div',{class:'row spread',style:'margin-bottom:8px'},
        h('strong',{style:'font-size:13px'},'实证反馈与科学验证状态'),
        h('span',{class:'muted small'},`认识论标签: ${total}`)
      ),
      total>0?bar:null,
      total>0?legend:null,
      badges.childNodes.length?badges:null
    ));
  }
  renderEpistemicAlert();

  // 4. Main Document Header + 4 Collapsible Stage Cards
  const cardsHost=h('div',{class:'stage-cards-flow','data-testid':'stage-cards-flow'});
  host.append(cardsHost);

  function renderFallbackStageBody(item){
    const body=h('div',{class:'stage-body-stack'});
    for(const sec of (item.sections||[])){
      body.append(h('div',{class:'stage-subblock'},
        h('h4',{class:'reader-subhead'},sec.heading),
        renderFormattedBody(sec.body)
      ));
    }
    if(item.evidence_ids?.length){
      body.append(h('div',{class:'stage-subblock'},
        h('h4',{class:'reader-subhead'},`绑定文献溯源（${item.evidence_ids.length} 条）`),
        h('div',{class:'citation-grid'},...item.evidence_ids.map(eid=>{
          const ev=evMap[eid];
          return button(
            h('span',{},ev?ev.paper_title.slice(0,56):short(eid)),
            ()=>openInstantCitation(eid,evMap),
            {class:'citation-chip','data-testid':'reader-citation-chip'}
          );
        }))
      ));
    }
    return body;
  }

  function renderStageCardShell(def, stageItem, bodyNode, previewText=''){
    const rev=stageReviews[def.id]||null;
    const badge=stageReviewBadgeSpec(rev,stageItem);
    const badgeBtn=badge?button(
      badge.text,
      event=>{
        event.preventDefault();
        event.stopPropagation();
        openStageReviewDrawer(def,rev,stageItem);
      },
      {
        class:'review-badge-btn tone-'+badge.tone,
        'data-testid':'stage-review-badge-'+def.id,
        title:'点击查看该阶段独立同行评审意见',
      }
    ):null;

    const detailsEl=h('details',{
      class:'stage-card',
      id:`stage-card-${def.id}`,
      'data-testid':`stage-card-${def.id}`,
      'data-disclosure-key':`stage-card-${def.id}`,
      open:def.defaultOpen,
    },
      h('summary',{class:'stage-card-head'},
        h('div',{class:'stage-card-head-left'},
          h('span',{class:'stage-num-badge'},def.num),
          h('div',{class:'stage-card-titles'},
            h('div',{class:'stage-card-title-row'},
              h('h3',{},def.title),
              h('span',{class:'stage-en-tag'},def.enTag)
            ),
            previewText?h('p',{class:'stage-card-preview'},previewText):null
          )
        ),
        h('div',{class:'stage-card-head-right'},
          badgeBtn,
          h('span',{class:'stage-caret','aria-hidden':'true'},'▾')
        )
      ),
      h('div',{class:'stage-card-body'},bodyNode)
    );
    return detailsEl;
  }

  function renderStageCards(){
    replace(cardsHost);
    if(!hasAnyStage){
      if(bundle.legacy_proposal){
        cardsHost.append(h('article',{class:'stage-card-static','data-testid':'reader-article'},
          h('div',{class:'eyebrow'},'历史研究提案'),
          h('h2',{class:'reader-title'},bundle.legacy_proposal.title||'研究提案'),
          renderFormattedBody(JSON.stringify(bundle.legacy_proposal.content,null,2))
        ));
      }else{
        cardsHost.append(empty(
          runningExec?'正在生成首个候选研究方案…':'当前课题尚未生成研究方案',
          runningExec?'智能体完成文献核验与候选构思后，将自动呈现分阶段研究方案卡片。':'启动研究后，构思、方法、提案与实验计划将按阶段清晰呈现。',
          !runningExec?button('查看过程与树分支',()=>navigate('process'),{class:'button primary'}):null
        ));
      }
      return;
    }

    const blocksBySec=new Map();
    const blocksById=new Map();
    for(const blk of (dossier?.blocks||[])){
      if(!blocksBySec.has(blk.section_id))blocksBySec.set(blk.section_id,[]);
      blocksBySec.get(blk.section_id).push(blk);
      blocksById.set(blk.block_id,blk);
    }
    const refByNum=new Map();
    for(const ref of (dossier?.references||[]))refByNum.set(ref.num,ref);

    const hasZh=Boolean(dossier?.translation?.available&&dossier?.title_zh);
    const mode=(langMode==='en'||!hasZh)?'en':langMode;

    // Clean report hero title
    const hero=h('header',{class:'dossier-hero','data-testid':'reader-article'});
    if(mode==='bilingual'&&hasZh){
      hero.append(
        h('h2',{class:'reader-title'},dossier.title_zh),
        h('p',{class:'reader-title-sub'},dossier.title_en)
      );
    }else if(mode==='zh'&&hasZh){
      hero.append(h('h2',{class:'reader-title'},dossier.title_zh));
    }else{
      hero.append(h('h2',{class:'reader-title'},dossier?.title_en||chain.experiment_plan?.title||chain.proposal?.title||chain.method?.title||chain.idea?.title||bundle.topic_title));
    }

    const paperCnt=delivery.paper_count??runMeta.counts?.papers??0;
    const evCnt=delivery.evidence_count??runMeta.counts?.evidence??0;
    const costVal=bundle.budget?.settled_cost_microusd??runMeta.cost_microusd;
    const createdStr=formatLocalDateTime(runMeta.created_at);
    const updatedStr=formatLocalDateTime(runMeta.updated_at);
    hero.append(h('div',{class:'dossier-hero-meta'},
      h('span',{},`${paperCnt} 篇核验文献`),
      h('span',{class:'meta-sep'},'·'),
      h('span',{},`${evCnt} 条原文证据`),
      costVal!=null?h('span',{class:'meta-sep'},'·'):null,
      costVal!=null?h('span',{},`累计费用 ${money(costVal)}`):null,
      createdStr?h('span',{class:'meta-sep'},'·'):null,
      createdStr?h('span',{title:updatedStr&&updatedStr!==createdStr?`更新于 ${updatedStr}`:''},`创建于 ${createdStr}`):null
    ));
    cardsHost.append(hero);

    // CARD 1: Idea (s1_contract + s2_problem_gap + s3_hypothesis)
    if(chain.idea){
      const s1Blocks=blocksBySec.get('s1_contract')||[];
      const s2Blocks=blocksBySec.get('s2_problem_gap')||[];
      const s3Blocks=blocksBySec.get('s3_hypothesis')||[];
      const ideaBody=h('div',{class:'stage-body-stack'});

      if(s1Blocks.length||s2Blocks.length||s3Blocks.length){
        const rqBlocks=s1Blocks.filter(b=>b.kind==='rq');
        const constraintBlocks=s1Blocks.filter(b=>b.kind==='constraint');
        const exclBlocks=s1Blocks.filter(b=>b.kind==='exclusion');
        if(rqBlocks.length){
          let rqIdx=0;
          for(const blk of rqBlocks){
            rqIdx++;
            ideaBody.append(h('div',{class:'dossier-card-item'},
              h('div',{class:'eyebrow'},`核心研究问题 ${rqIdx}`),
              renderBilingualBlock(blk,mode,refByNum,evMap)
            ));
          }
        }
        if(constraintBlocks.length||exclBlocks.length){
          const chips=[];
          for(const cb of constraintBlocks){
            const txt=(mode!=='en'&&cb.zh_text)?cb.zh_text:cb.en_text;
            chips.push(h('span',{class:'scope-chip'},`约束：${txt}`));
          }
          for(const ex of exclBlocks){
            const txt=(mode!=='en'&&ex.zh_text)?ex.zh_text:ex.en_text;
            chips.push(h('span',{class:'scope-chip excl'},`排除：${txt}`));
          }
          ideaBody.append(h('div',{class:'scope-chips'},...chips));
        }
        for(const blk of [...s2Blocks,...s3Blocks]){
          if(blk.label_zh||blk.label_en){
            ideaBody.append(h('h4',{class:'reader-subhead'},mode==='en'?blk.label_en:(mode==='zh'?blk.label_zh:`${blk.label_zh} · ${blk.label_en}`)));
          }
          ideaBody.append(renderBilingualBlock(blk,mode,refByNum,evMap));
        }
      }else{
        ideaBody.append(renderFallbackStageBody(chain.idea));
      }
      cardsHost.append(renderStageCardShell(STAGE_DEFS[0],chain.idea,ideaBody,chain.idea.title));
    }

    // CARD 2: Method (s4_methodology)
    if(chain.method){
      const s4Blocks=blocksBySec.get('s4_methodology')||[];
      const methodBody=h('div',{class:'stage-body-stack'});
      if(s4Blocks.length){
        for(const blk of s4Blocks){
          if(blk.kind==='method_step'){
            methodBody.append(h('div',{class:'dossier-card-item'},
              h('h4',{class:'reader-subhead',style:'margin-top:0'},`${blk.meta?.step_index||''}. ${blk.meta?.step_heading||blk.label_en}`),
              renderBilingualBlock(blk,mode,refByNum,evMap)
            ));
          }else if(blk.kind==='claim'){
            methodBody.append(h('div',{class:'dossier-card-item'},
              h('div',{class:'eyebrow'},blk.label_en||'核心论断'),
              renderBilingualBlock(blk,mode,refByNum,evMap)
            ));
          }else{
            if(blk.label_zh||blk.label_en){
              methodBody.append(h('h4',{class:'reader-subhead'},mode==='en'?blk.label_en:(mode==='zh'?blk.label_zh:`${blk.label_zh} · ${blk.label_en}`)));
            }
            methodBody.append(renderBilingualBlock(blk,mode,refByNum,evMap));
          }
        }
      }else{
        methodBody.append(renderFallbackStageBody(chain.method));
      }
      cardsHost.append(renderStageCardShell(STAGE_DEFS[1],chain.method,methodBody,chain.method.title));
    }

    // CARD 3: Proposal (default collapsed with summary preview + limits/risks from s7_resources)
    if(chain.proposal){
      const s7Blocks=blocksBySec.get('s7_resources')||[];
      const limitKinds=[
        ['carried_limit','评审保留前提','Carried Prerequisites'],
        ['limitation','已知边界条件','Limitations'],
        ['risk','潜在风险','Risks'],
        ['unknown','待核验未知项','Open Unknowns'],
      ];
      const limitCount=s7Blocks.filter(b=>['carried_limit','limitation','risk','unknown'].includes(b.kind)).length;
      const propBody=h('div',{class:'stage-body-stack'});
      propBody.append(renderFallbackStageBody(chain.proposal));

      for(const [kk,hz,he] of limitKinds){
        const sub=s7Blocks.filter(b=>b.kind===kk);
        if(sub.length){
          propBody.append(h('h4',{class:'reader-subhead'},mode==='en'?he:hz));
          propBody.append(h('ul',{class:'reader-list'},...sub.map(item=>h('li',{},renderBilingualBlock(item,mode,refByNum,evMap)))));
        }
      }
      const preview=`包含完整研究提案结构${limitCount?` · ${limitCount} 条边界条件与评审保留前提`:''}（点击展开）`;
      cardsHost.append(renderStageCardShell(STAGE_DEFS[2],chain.proposal,propBody,preview));
    }

    // CARD 4: Experiment Plan (s5_experiments + s6_analysis + s7_resources table + collapsed appendix)
    if(chain.experiment_plan){
      const s5Blocks=blocksBySec.get('s5_experiments')||[];
      const s6Blocks=blocksBySec.get('s6_analysis')||[];
      const resRows=dossier?.resource_rows||[];
      const appendix=dossier?.protocol_appendix||[];
      const planBody=h('div',{class:'stage-body-stack'});

      if(s5Blocks.length||s6Blocks.length||resRows.length){
        const arms=s5Blocks.filter(b=>b.kind==='condition');
        const confounds=s5Blocks.filter(b=>b.kind==='confound');
        const others5=s5Blocks.filter(b=>b.kind!=='condition'&&b.kind!=='confound');

        if(arms.length){
          planBody.append(h('h4',{class:'reader-subhead'},mode==='en'?'Experimental Arms':'实验对照臂与消融设计'));
          planBody.append(h('div',{class:'table-wrap'},h('table',{class:'dossier-tbl'},
            h('thead',{},h('tr',{},h('th',{style:'width:42px'},'#'),h('th',{style:'width:185px'},'实验臂'),h('th',{},'操作定义与设定'))),
            h('tbody',{},...arms.map((arm,idx)=>h('tr',{},
              h('td',{},String(idx+1)),
              h('td',{},h('strong',{},arm.meta?.arm_name||arm.label_en||`Arm ${idx+1}`)),
              h('td',{},renderBilingualBlock(arm,mode,refByNum,evMap))
            )))
          )));
        }
        if(confounds.length){
          planBody.append(h('h4',{class:'reader-subhead'},mode==='en'?'Alternative Explanations & Controls':'竞争性混淆解释与排除控制'));
          planBody.append(h('div',{class:'table-wrap'},h('table',{class:'dossier-tbl'},
            h('thead',{},h('tr',{},h('th',{style:'width:42px'},'#'),h('th',{},'竞争解释与判别实验设计'))),
            h('tbody',{},...confounds.map((cf,idx)=>h('tr',{},
              h('td',{},String(idx+1)),
              h('td',{},renderBilingualBlock(cf,mode,refByNum,evMap))
            )))
          )));
        }
        for(const b of others5)planBody.append(renderBilingualBlock(b,mode,refByNum,evMap));

        for(const b of s6Blocks.filter(x=>x.kind==='falsifier')){
          planBody.append(h('div',{class:'dossier-callout'},
            h('h4',{},mode==='en'?'Popperian Falsification Criterion':'波普尔可证伪判据（什么结果会直接推翻本假说）'),
            renderBilingualBlock(b,mode,refByNum,evMap)
          ));
        }
        const params=s6Blocks.filter(x=>x.kind==='analysis_param');
        if(params.length){
          planBody.append(h('h4',{class:'reader-subhead'},mode==='en'?'Statistical Analysis Specification':'预注册统计分析规范'));
          planBody.append(h('div',{class:'table-wrap'},h('table',{class:'dossier-tbl'},
            h('thead',{},h('tr',{},h('th',{style:'width:180px'},'分析维度'),h('th',{},'具体方法与阈值'))),
            h('tbody',{},...params.map(p=>h('tr',{},
              h('td',{},h('strong',{},mode==='en'?p.label_en:p.label_zh)),
              h('td',{},renderBilingualBlock(p,mode,refByNum,evMap))
            )))
          )));
        }
        for(const d of s6Blocks.filter(x=>x.kind==='design_detail')){
          planBody.append(h('h4',{class:'reader-subhead'},mode==='en'?d.label_en:d.label_zh),renderBilingualBlock(d,mode,refByNum,evMap));
        }
        const rules=s6Blocks.filter(x=>x.kind==='decision_rule');
        if(rules.length){
          planBody.append(h('h4',{class:'reader-subhead'},mode==='en'?'Decision Rules':'预注册决策规则'));
          planBody.append(h('ol',{class:'reader-list'},...rules.map(r=>h('li',{},renderBilingualBlock(r,mode,refByNum,evMap)))));
        }
        const stops=s6Blocks.filter(x=>x.kind==='stop_condition');
        if(stops.length){
          planBody.append(h('h4',{class:'reader-subhead'},mode==='en'?'Stop Conditions':'硬性中止条件'));
          planBody.append(h('ul',{class:'reader-list'},...stops.map(st=>h('li',{},renderBilingualBlock(st,mode,refByNum,evMap)))));
        }
        if(resRows.length){
          planBody.append(h('h4',{class:'reader-subhead'},mode==='en'?'Resource Requirements':'算力与资源清单'));
          planBody.append(h('div',{class:'table-wrap'},h('table',{class:'dossier-tbl'},
            h('thead',{},h('tr',{},h('th',{},'类别'),h('th',{},'项目'),h('th',{},'规格要求'),h('th',{},'用途说明'))),
            h('tbody',{},...resRows.map(rr=>{
              const blk=blocksById.get(rr.block_id||'');
              return h('tr',{},
                h('td',{},h('code',{},rr.category||'')),
                h('td',{},h('code',{},rr.need_id||'')),
                h('td',{},h('code',{},rr.spec||'')),
                h('td',{},blk?renderBilingualBlock(blk,mode,refByNum,evMap):'')
              );
            }))
          )));
        }
        if(appendix.length){
          planBody.append(h('details',{class:'disclosure',style:'margin-top:14px'},
            h('summary',{},`技术附录：下游机器执行节点摘要（${appendix.length} 个节点，完整协议见「导出 / 交接」）`),
            h('div',{class:'table-wrap',style:'margin-top:10px'},h('table',{class:'dossier-tbl'},
              h('thead',{},h('tr',{},h('th',{},'节点 ID'),h('th',{},'类型'),h('th',{},'前置依赖'),h('th',{},'说明'))),
              h('tbody',{},...appendix.map(n=>h('tr',{},
                h('td',{},h('code',{},n.node_id)),
                h('td',{},h('code',{},n.kind)),
                h('td',{},h('code',{},(n.dependencies||[]).join(', ')||'—')),
                h('td',{},n.purpose)
              )))
            ))
          ));
        }
      }else{
        planBody.append(renderFallbackStageBody(chain.experiment_plan));
      }
      cardsHost.append(renderStageCardShell(STAGE_DEFS[3],chain.experiment_plan,planBody,chain.experiment_plan.title));
    }
  }

  renderStageCards();

  // Silent guarded background auto-translation when backend reports translation_configured: true
  const shouldAutoTranslate=Boolean(
    state.capabilities?.translation_configured===true
    && dossier
    && (dossier.blocks||[]).length>0
    && hasAnyStage
    && !dossier.translation?.available
    && !state.autoTranslatedRuns.has(ctx.run)
    && !state.translatingRuns.has(ctx.run)
  );
  if(shouldAutoTranslate){
    state.autoTranslatedRuns.add(ctx.run);
    // Fire without awaiting so the reader renders instantaneously in English and upgrades seamlessly
    void runTranslation({force:false,silent:true});
  }

  return host;
}

export async function openQuickStartWizard(onLaunched, prefill=null){
  const host=h('div',{},h('p',{class:'loading'},'正在检查模型通道与工作区状态…'));
  openDrawer(prefill?'重新运行研究课题':'新建研究',host);
  try{
    const info=await request('/api/quick-setup/presets');
    if(!info.can_create_topic){
      replace(host,notice('当前工作台处于只读演示模式，无法新建课题。请使用 `--data-root` 启动工作台以创建新研究。','warning'));
      return;
    }
    let readyProfiles=(info.existing_execution_profiles||[]).filter(p=>p.ready||p.mode==='fake');
    const statusBox=h('div');

    // Core human-readable inputs
    const topicInput=h('textarea',{'aria-label':'研究课题描述','data-testid':'quickstart-topic-input',rows:3,placeholder:'用自然语言描述你想研究的问题，例如：面向长上下文大模型推理的自适应 KV-Cache 压缩机制与分布外鲁棒性验证'});
    if(prefill?.topic)topicInput.value=prefill.topic;
    const filesInput=h('input',{type:'file',accept:'.pdf',multiple:true,'aria-label':'可选种子论文 PDF'});

    // Visual 3-card Mode Picker (synced with select for compatibility)
    const MODE_DEFS=[
      {id:'linear_fast',icon:'⚡',title:'快速出方案',desc:'推荐默认 · 约 15–20 分钟 · ~$0.25–$0.35'},
      {id:'tree_research',icon:'🌳',title:'深度多分支探索',desc:'支持多路线对比、失败回溯与分叉'},
      {id:'rsi_closed_loop',icon:'🔄',title:'闭环演进',badge:'待开发',disabled:true,desc:'面向长周期多轮自我迭代演进（待接入下游实验执行器）'},
    ];
    let selectedMode=(prefill?.execution_profile==='linear_fast'||prefill?.execution_profile==='tree_research')?prefill.execution_profile:'linear_fast';
    const execProfileSelect=h('select',{'aria-label':'研究执行策略','data-testid':'quickstart-execution-profile',hidden:true},
      ...MODE_DEFS.map(m=>h('option',{value:m.id,disabled:Boolean(m.disabled)},m.badge?`${m.title}（${m.badge}）`:m.title))
    );
    execProfileSelect.value=selectedMode;

    const modeCardsWrap=h('div',{class:'mode-cards-grid','data-testid':'quickstart-mode-cards'});
    function renderModeCards(){
      replace(modeCardsWrap,...MODE_DEFS.map(m=>h('button',{
        type:'button',
        class:'mode-pick-card'+(selectedMode===m.id?' active':'')+(m.disabled?' disabled':''),
        disabled:Boolean(m.disabled),
        'aria-disabled':m.disabled?'true':'false',
        'data-testid':'mode-card-'+m.id,
        'aria-pressed':selectedMode===m.id?'true':'false',
        title:m.disabled?'该模式正在开发中，当前版本请使用「快速出方案」或「深度多分支探索」':'',
        onclick:()=>{
          if(m.disabled)return;
          selectedMode=m.id;
          execProfileSelect.value=m.id;
          renderModeCards();
        }
      },
        h('div',{class:'mode-pick-top'},
          h('span',{class:'mode-pick-icon'},m.icon),
          h('strong',{},m.title),
          m.badge?h('span',{class:'pill subtle-pill mode-pick-badge'},m.badge):null
        ),
        h('small',{class:'muted'},m.desc)
      )));
    }
    renderModeCards();

    // Intuitive USD budget slider + live readout
    const budgetValDisplay=h('strong',{class:'budget-slider-val'},'$2.50');
    const budgetSlider=h('input',{type:'range',min:'0.5',max:'10',step:'0.25',value:'2.5','aria-label':'研究预算滑块',class:'budget-slider'});
    const budgetInput=h('input',{type:'number',value:'2.50',min:'0.10',step:'0.25','aria-label':'研究预算上限（美元）',style:'width:96px'});
    budgetSlider.addEventListener('input',()=>{
      const v=Number(budgetSlider.value)||2.5;
      budgetInput.value=v.toFixed(2);
      budgetValDisplay.textContent=`$${v.toFixed(2)}`;
    });
    budgetInput.addEventListener('input',()=>{
      const v=Number(budgetInput.value)||2.5;
      budgetValDisplay.textContent=`$${v.toFixed(2)}`;
      if(v>=0.5&&v<=10)budgetSlider.value=String(v);
    });

    // Advanced options (constraints, exclusions, model channel setup, manual contract) — collapsed by default
    const constraintsInput=h('textarea',{'aria-label':'明确约束（可选）','data-testid':'quickstart-constraints-input',rows:2,placeholder:'每行一条，例如：\n总算力预算 <= 200 GPU-hours\n使用公开可复现基准数据集'});
    if(prefill?.constraints)constraintsInput.value=prefill.constraints;
    const exclusionsInput=h('textarea',{'aria-label':'排除范围（可选）','data-testid':'quickstart-exclusions-input',rows:2,placeholder:'每行一条，例如：\n仅产出实验方案设计，不执行真实 GPU 训练'});
    if(prefill?.exclusions)exclusionsInput.value=prefill.exclusions;
    const autoStartCheck=h('input',{type:'checkbox',checked:true});
    const profileSelect=h('select',{'aria-label':'用于本次研究的执行配置'});

    const presetSelect=h('select',{'aria-label':'选择模型预设模板','data-testid':'quickstart-preset-select'},
      ...(info.presets||[]).map(p=>{
        const envReady=!p.credential_env||info.env_configured?.[p.credential_env];
        const hint=p.credential_env&&info.secret_hints?.[p.credential_env]?` ${info.secret_hints[p.credential_env]}`:'';
        return h('option',{value:p.preset_id},`${p.title}${p.credential_env?(envReady?` [已就绪${hint} ✓]`:' [需填密钥]'):''}`);
      })
    );
    const primaryModelSelect=h('select',{'aria-label':'主模型选择','data-testid':'primary-model-select'},
      h('option',{value:''},'DeepSeek-v4.1-flash（自动搭配 GLM + Qwen + MiniMax 独立评审）'),
      h('option',{value:'qwen'},'Qwen3.8-flash（自动搭配 GLM + DeepSeek + MiniMax 独立评审）'),
      h('option',{value:'glm'},'GLM-5.3-flash（自动搭配 Qwen + DeepSeek + MiniMax 独立评审）')
    );
    const primaryFieldWrap=field('主写作模型',primaryModelSelect);
    const syncPrimaryVisibility=()=>{
      const pid=presetSelect.value;
      primaryFieldWrap.hidden=!(pid==='hybrid_3family'||pid==='dashscope_hybrid');
    };
    presetSelect.addEventListener('change',syncPrimaryVisibility);
    syncPrimaryVisibility();

    const customUrl=h('input',{placeholder:'留空使用模板默认地址','aria-label':'自定义 Base URL'});
    const customModel=h('input',{placeholder:'留空使用模板推荐主模型','aria-label':'自定义主模型名称'});
    const sessionKey=h('input',{
      type:'password',
      placeholder:info.beta_auth?'若已在「我的 API 密钥」加密保存可留空；填入将加密保存至您的专属金库':'若环境变量已配置可留空；仅存内存不落盘',
      'aria-label':'当前会话临时 API Key',
      'data-testid':'quickstart-api-key',
    });

    const refreshProfileSelect=(selectedVersion=null)=>{
      replace(profileSelect,...(readyProfiles.length
        ?readyProfiles.map(p=>h('option',{value:p.version_id},`${p.profile_id}（${p.mode==='live'?'真实模型':'离线演示'}）`))
        :[h('option',{value:''},'请先在下方生成模型配置')]));
      if(selectedVersion)profileSelect.value=selectedVersion;
    };
    refreshProfileSelect(readyProfiles[0]?.version_id);

    const applyPresetBtn=button('生成并验证模型配置',async event=>{
      const btn=event.currentTarget;btn.disabled=true;
      try{
        const chosen=(info.presets||[]).find(p=>p.preset_id===presetSelect.value);
        const primaryChoice=(!primaryFieldWrap.hidden&&primaryModelSelect.value)?primaryModelSelect.value:null;
        const suffix=primaryChoice?`-${primaryChoice}`:'';
        const res=await post('/api/quick-setup/apply',{
          preset_id:presetSelect.value,
          profile_name:`preset-${presetSelect.value}${suffix}`,
          primary_model_choice:primaryChoice,
          custom_base_url:customUrl.value.trim()||null,
          custom_primary_model:customModel.value.trim()||null,
          credential_env:chosen?.credential_env||null,
          session_api_key:sessionKey.value.trim()||null,
          execution_profile:execProfileSelect.value,
          completion_target:'plan_delivered',
          idempotency_key:uid()
        });
        const ep=res.execution_profile;
        readyProfiles=[{profile_id:ep.profile_id,version_id:ep.version_id,mode:res.mode,ready:true},...readyProfiles.filter(x=>x.version_id!==ep.version_id)];
        refreshProfileSelect(ep.version_id);
        sessionKey.value='';
        state.refreshCapabilities?.().catch(()=>{});
        toast(info.beta_auth?'个人 API 密钥已加密保存，三评委配置就绪！':'模型与三评委配置已就绪！');
      }catch(err){
        replace(statusBox,notice(err.message,'error'));
      }finally{btn.disabled=false;}
    },{class:'button primary','data-testid':'apply-quick-preset'});

    const betaRoleBanner=info.beta_auth
      ? h('div',{class:'card compact role-qs-banner '+(readyProfiles.length?'ok':'pending'),'data-testid':'quickstart-role-banner'},
          h('div',{class:'row spread',style:'gap:10px;align-items:center'},
            h('div',{},
              h('strong',{},readyProfiles.length?'✓ 角色模型与 API 密钥已就绪':'⚠ 尚未配置系统角色的模型与 API 密钥'),
              h('div',{class:'muted small'},readyProfiles.length
                ? `当前生效配置：${readyProfiles[0].profile_id}（可在左侧「🔑 模型与 API 配置」随时修改单个角色）`
                : '请先在统一入口中为 7 个系统角色配置模型与 API Key（支持单 Key 一键填充或分角色自定义）。')
            ),
            button(readyProfiles.length?'修改角色配置':'去配置角色与密钥 →',()=>{
              state.openRoleConfig?.({onSaved:()=>openQuickStartWizard(onLaunched)});
            },{class:readyProfiles.length?'button small':'button primary small','data-testid':'quickstart-open-role-config-btn'})
          )
        )
      : null;

    const advancedDetails=h('details',{class:'card compact','data-testid':'quickstart-advanced',open:!info.beta_auth&&!readyProfiles.length},
      h('summary',{style:'font-weight:600;cursor:pointer;font-size:13.5px','data-testid':'quickstart-advanced-summary'},
        info.beta_auth?'高级选项（约束、排除范围与高级表单）':(readyProfiles.length?'高级选项（约束、模型通道与高级表单）':'高级选项 · 请先配置模型通道')),
      h('div',{class:'stack',style:'margin-top:14px'},
        field('硬性约束（可选，真实生效）',constraintsInput,'例如算力上限会被后端确定性门控强制校验。'),
        field('排除范围 / 不做什么（可选）',exclusionsInput),
        info.beta_auth?null:field('使用模型配置',profileSelect),
        h('label',{class:'check'},autoStartCheck,'创建后立即在后台自动推进完整研究闭环'),
        info.beta_auth?null:h('details',{class:'disclosure','data-testid':'quick-preset-section',open:!readyProfiles.length},
          h('summary',{},'配置或切换模型通道预设'),
          h('div',{style:'margin-top:10px'},
            field('模型通道预设',presetSelect),
            primaryFieldWrap,
            field('临时会话 API Key（可选，不落盘）',sessionKey),
            h('details',{class:'disclosure'},h('summary',{},'自定义网关地址或模型名'),field('API Base URL',customUrl),field('主模型名称',customModel)),
            applyPresetBtn
          )
        ),
        h('div',{class:'row spread',style:'padding-top:8px;border-top:1px solid var(--border)'},
          h('span',{class:'muted small'},'需要手写精确 RQ ID 矩阵？'),
          button('切换到手动契约表单',()=>{state.openManualContract?.();},{class:'button','data-testid':'open-manual-contract-btn'})
        )
      )
    );

    const launchBtn=button('开始自动研究',async event=>{
      const btn=event.currentTarget;
      if(topicInput.value.trim().length<3){topicInput.focus();toast('请输入至少 3 个字符的研究课题');return;}
      if(!profileSelect.value){
        if(info.beta_auth){
          toast('请先在「🔑 模型与 API 配置」完成角色与密钥配置');
          state.openRoleConfig?.({onSaved:()=>openQuickStartWizard(onLaunched)});
          return;
        }
        advancedDetails.open=true;
        toast('请先在高级选项中生成或选择一个模型配置');
        return;
      }
      btn.disabled=true;
      replace(statusBox,notice('正在初始化工作区、自动拆解研究问题并启动探索…'));
      try{
        const form=new FormData();
        form.set('topic',topicInput.value.trim());
        form.set('execution_profile_version',profileSelect.value);
        form.set('execution_profile',execProfileSelect.value);
        form.set('budget_usd',String(Number(budgetInput.value)||2.5));
        form.set('constraints',constraintsInput.value);
        form.set('exclusions',exclusionsInput.value);
        form.set('auto_start',autoStartCheck.checked?'true':'false');
        form.set('idempotency_key',uid());
        if(prefill?.reuse_inputs_from_run_id&&!filesInput.files.length){
          form.set('reuse_inputs_from_run_id',prefill.reuse_inputs_from_run_id);
        }
        for(const f of filesInput.files)form.append('files',f);
        const res=await post('/api/quick-start-topic',form);
        closeDrawer();
        toast(prefill?'已基于同题创建新的独立重跑！':'新研究已创建！');
        if(onLaunched)await onLaunched(res.run_id);
      }catch(err){
        replace(statusBox,notice(err.message,'error'));
        btn.disabled=false;
      }
    },{class:'button primary',style:'width:100%;padding:11px;font-size:14.5px','data-testid':'quickstart-launch-btn'});

    const reusePdfHint=(prefill?.reuse_inputs_from_run_id&&(prefill.reuse_pdf_count||0)>0)
      ? `已自动关联原课题上传的 ${prefill.reuse_pdf_count} 篇参考 PDF，直接启动即可复用；如需更换也可重新选择文件。`
      : '';
    replace(host,h('div',{class:'stack'},
      betaRoleBanner,
      prefill?notice('将创建一条全新的独立研究记录，原课题历史与已通过的文献/草稿仍完整保留。','info'):null,
      h('div',{class:'card compact'},
        field('你想研究什么问题？',topicInput,'系统会自动检索文献、拆解核心研究问题并完成多家族独立评审。'),
        field('参考论文 PDF（可选）',filesInput,reusePdfHint),
        field('选择研究模式',h('div',{},modeCardsWrap,execProfileSelect)),
        h('div',{class:'field'},
          h('div',{class:'row spread',style:'margin-bottom:6px'},
            h('span',{class:'field-label',style:'margin:0'},'预算上限 (USD)'),
            budgetValDisplay
          ),
          h('div',{class:'row',style:'gap:12px'},budgetSlider,budgetInput)
        ),
        launchBtn
      ),
      advancedDetails,
      statusBox
    ));
  }catch(error){
    replace(host,notice('无法加载新建研究配置：'+error.message,'error'));
  }
}
