import {h,replace,button,card,field,notice,empty,pill,money,short,openDrawer,closeDrawer,toast} from './dom.js';
import {request,post,root,uid} from './api.js';
import {state} from './state.js';
import {navigate} from './nav.js';
import {showEvidence} from './views.js';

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

function openInstantCitation(eid, evMap){
  const item=evMap?.[eid];
  if(!item){showEvidence(eid);return;}
  const body=h('div',{class:'provenance-card'},
    h('div',{class:'row spread',style:'margin-bottom:10px'},pill(item.status||'admitted'),h('code',{},short(eid))),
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

export async function readerView(ctx){
  const [bundle, initialDossier]=await Promise.all([
    ctx.get('/reader-bundle'),
    ctx.get('/human-dossier?lang=bilingual&format=json').catch(()=>null)
  ]);
  let dossier=initialDossier;
  const delivery=bundle.delivery_summary||{};
  const runMeta=state.runs.find(r=>r.run_id===ctx.run)||{};
  const host=h('div',{class:'reader-shell','data-testid':'reader-view'});

  // Unified evidence lookup merging bundle + dossier references
  const evMap={...(bundle.evidence_map||{})};
  for(const ref of (dossier?.references||[])){
    if(ref.evidence_id&&!evMap[ref.evidence_id])evMap[ref.evidence_id]=ref;
  }

  // Live or Paused human-friendly status banner
  const runningExec=(bundle.runtime?.executions||[]).find(e=>['running','queued','draining'].includes(e.status));
  if(runningExec){
    const latestStep=(bundle.recent_activity||[])[0];
    host.append(h('div',{class:'live-banner','data-testid':'live-run-banner'},
      h('span',{class:'pulse-dot'}),
      h('div',{},
        h('strong',{},'研究智能体正在后台推进中'),
        h('p',{class:'muted small',style:'margin:2px 0 0'},latestStep?`最近动作：${latestStep.action} (${latestStep.status})`:'正在进行文献检索与方案设计，页面将自动实时更新…')
      ),
      button('查看进度',()=>navigate('process'),{class:'button'})
    ));
  }else if(delivery.status==='paused'){
    host.append(h('div',{class:'pause-banner','data-testid':'pause-summary-banner'},
      h('div',{},
        h('strong',{},`课题已暂停 · 当前展示已形成的最高阶段成果`),
        h('p',{},delivery.note||'研究已暂停，已保留此前全部入库文献、证据与评审通过的阶段版本。')
      ),
      button('查看过程与详情',()=>navigate('process'),{class:'button'})
    ));
  }

  // Compact 5-Stage Visual Progress Track
  const stageIcons={done:'✓',active:'●',reviewing:'◐',pending:'○'};
  const track=h('section',{class:'stage-track','data-testid':'stage-progress-track'},
    ...(bundle.stages||[]).map(s=>h('button',{
      type:'button',
      class:'stage-step state-'+s.state,
      onclick:()=>{
        if(s.id==='evidence'){state.processTab='evidence';navigate('process');}
        else if(s.version_id){selectedTab=s.id;renderViewBody();}
      },
      title:s.title||s.qualification
    },
      h('span',{class:'stage-dot'},stageIcons[s.state]||'○'),
      h('strong',{},s.label),
      h('small',{},s.qualification||'')
    ))
  );
  host.append(track);

  const chain=bundle.chain||{};
  const availableStages=['experiment_plan','proposal','method','idea'].filter(k=>chain[k]);
  let selectedTab=(dossier&&availableStages.length)?'dossier':(availableStages[0]||null);
  // Default to clean pure Chinese ('zh') when 1:1 verified Chinese translation exists; else English ('en')
  let langMode=(dossier?.translation?.available)?'zh':'en';

  const roundQuery=state.round_id?'&round_id='+encodeURIComponent(state.round_id):'';
  const fileSlug=()=>(dossier?.title_en||bundle.topic_title||'edara-dossier').replace(/[^a-z0-9\u4e00-\u9fa5_-]+/gi,'_').slice(0,56);

  // Clean Metadata & Reading Control Bar
  const toolbar=h('div',{class:'reader-meta-bar'});
  function renderToolbar(){
    const hasZh=Boolean(dossier?.translation?.available);
    const audit=dossier?.alignment_audit||{};
    const effectiveLang=hasZh?langMode:'en';
    const htmlExportUrl=root(ctx.run)+`/human-dossier?lang=${encodeURIComponent(effectiveLang)}&format=html${roundQuery}`;
    const mdExportUrl=root(ctx.run)+`/human-dossier?lang=${encodeURIComponent(effectiveLang)}&format=markdown${roundQuery}`;

    const modeGroup=h('div',{class:'mode-switch','data-testid':'dossier-lang-switch'},
      ...[['zh','纯中文'],['bilingual','中英对照'],['en','英文原稿']].map(([m,lbl])=>button(
        lbl,
        ()=>{langMode=m;renderToolbar();renderViewBody();},
        {
          class:'mode-btn'+(effectiveLang===m?' active':''),
          disabled:m!=='en'&&!hasZh,
          title:m!=='en'&&!hasZh?'点击右侧「生成 1:1 中文版」后即可切换':''
        }
      ))
    );

    const translateBtn=button(
      hasZh?'↻ 重新校验译文':'✨ 生成 1:1 忠实中文版',
      async event=>{
        const btn=event.currentTarget;btn.disabled=true;
        const orig=btn.textContent;
        btn.textContent='正在 1:1 直译并核验引文与数值…';
        try{
          const updated=await post(root(ctx.run)+'/human-dossier/translate',{force:hasZh});
          dossier=updated;
          for(const ref of (dossier?.references||[])){
            if(ref.evidence_id&&!evMap[ref.evidence_id])evMap[ref.evidence_id]=ref;
          }
          langMode='zh';
          renderToolbar();
          renderViewBody();
          toast(dossier?.alignment_audit?.passed?'1:1 中文版已生成，引文与定量锚点全部通过校验！':'中文版已生成，请查看对齐核验标识');
        }catch(err){
          toast('生成中文版失败：'+err.message);
          btn.disabled=false;
          btn.textContent=orig;
        }
      },
      {class:hasZh?'button quiet':'button primary','data-testid':'translate-dossier-btn'}
    );

    const statusTone=delivery.status==='delivered'?'good':delivery.status==='running'?'blue':delivery.status==='paused'?'warn':'blue';
    const statusBadge=delivery.label?pill(delivery.label,statusTone):null;
    const auditPill=hasZh
      ? pill(
          audit.passed
            ? `✓ 零偏移对齐 · ${audit.citation_anchors_matched}/${audit.citation_anchors_expected} 引文 · ${audit.numeric_anchors_matched}/${audit.numeric_anchors_expected} 数值`
            : `⚠ 对齐复核 (${audit.translated_blocks}/${audit.total_blocks})`,
          audit.passed?'good':'warn'
        )
      : pill('✓ 审定原稿 · 零改写','blue');

    const costVal=bundle.budget?.settled_cost_microusd??runMeta.cost_microusd;
    const stats=h('div',{class:'reader-meta-stats'},
      statusBadge,
      auditPill,
      delivery.paper_count!=null?h('span',{},`${delivery.paper_count} 篇文献 · ${delivery.evidence_count??0} 条证据`):null,
      costVal!=null?h('span',{},`费用 ${money(costVal)}`):null
    );

    const actions=h('div',{class:'row',style:'gap:7px'},
      modeGroup,
      translateBtn,
      h('a',{class:'button primary',href:htmlExportUrl,target:'_blank',rel:'noopener','data-testid':'open-print-html'},'打印 / 存 PDF ↗'),
      button('Markdown',async()=>{
        try{
          const resp=await fetch(mdExportUrl);
          const text=resp.ok?await resp.text():bundle.markdown_report;
          downloadText(`${fileSlug()}-${effectiveLang}.md`,text);
          toast('已下载人类可读 Markdown 研究方案');
        }catch{
          downloadText(`${fileSlug()}.md`,bundle.markdown_report);
          toast('已下载 Markdown 研究报告');
        }
      },{class:'button','data-testid':'download-markdown-report'}),
      button('下游 JSON',()=>{
        downloadText(`edara-handoff-${bundle.run_id}.json`,JSON.stringify(bundle.downstream_contract,null,2),'application/json;charset=utf-8');
        toast('已导出下游实验系统联调 JSON 契约');
      },{class:'button quiet','data-testid':'download-downstream-json'})
    );

    replace(toolbar,stats,actions);
  }
  renderToolbar();
  host.append(toolbar);

  const stageHost=h('div');
  host.append(stageHost);

  function renderDossierArticle(){
    const blocksBySec=new Map();
    const blocksById=new Map();
    for(const blk of (dossier.blocks||[])){
      if(!blocksBySec.has(blk.section_id))blocksBySec.set(blk.section_id,[]);
      blocksBySec.get(blk.section_id).push(blk);
      blocksById.set(blk.block_id,blk);
    }
    const refByNum=new Map();
    for(const ref of (dossier.references||[]))refByNum.set(ref.num,ref);

    const hasZh=Boolean(dossier?.translation?.available&&dossier?.title_zh);
    const mode=(langMode==='en'||!hasZh)?'en':langMode;

    const article=h('article',{class:'reader-article','data-testid':'reader-article'});

    // Title block
    if(mode==='bilingual'&&hasZh){
      article.append(
        h('h2',{class:'reader-title'},dossier.title_zh),
        h('p',{class:'reader-title-sub'},dossier.title_en)
      );
    }else if(mode==='zh'&&hasZh){
      article.append(h('h2',{class:'reader-title reader-title-divider'},dossier.title_zh));
    }else{
      article.append(h('h2',{class:'reader-title reader-title-divider'},dossier.title_en||bundle.topic_title));
    }

    // Clean opening Scope & Constraints box (replaces noisy right-side contract drawer!)
    const s1Blocks=blocksBySec.get('s1_contract')||[];
    const constraintsBlocks=s1Blocks.filter(b=>b.kind==='constraint');
    const exclBlocks=s1Blocks.filter(b=>b.kind==='exclusion');
    if(constraintsBlocks.length||exclBlocks.length){
      const chips=[];
      for(const cb of constraintsBlocks){
        const txt=(mode!=='en'&&cb.zh_text)?cb.zh_text:cb.en_text;
        chips.push(h('span',{class:'scope-chip'},`约束：${txt}`));
      }
      for(const eb of exclBlocks){
        const txt=(mode!=='en'&&eb.zh_text)?eb.zh_text:eb.en_text;
        chips.push(h('span',{class:'scope-chip excl'},`排除：${txt}`));
      }
      article.append(h('div',{class:'scope-summary-box'},
        h('h4',{},'本方案实际生效的研究约束与边界'),
        h('div',{class:'scope-chips'},...chips)
      ));
    }

    const tocEntries=[];

    for(const sec of (dossier.sections||[])){
      const sBlocks=blocksBySec.get(sec.id)||[];
      const secDomId=`sec-${sec.id}`;
      const secHeading=mode==='en'?sec.en:(mode==='zh'?sec.zh:`${sec.zh} · ${sec.en}`);
      const tocLabel=mode==='en'?`${sec.num} ${sec.en}`:`${sec.num} ${sec.zh}`;

      if(sec.id==='s8_references'){
        const refs=dossier.references||[];
        if(!refs.length)continue;
        tocEntries.push({id:secDomId,label:tocLabel});
        const secEl=h('section',{class:'reader-section',id:secDomId});
        secEl.append(h('h3',{},h('span',{class:'sec-num'},sec.num),secHeading));
        const listEl=h('div',{class:'stack'});
        for(const ref of refs){
          const cBlk=blocksById.get(ref.claim_block_id||'');
          listEl.append(h('div',{class:'dossier-ref-card'},
            h('div',{class:'row spread',style:'margin-bottom:6px'},
              button(
                h('span',{},h('strong',{},`[${ref.num}]`),` ${ref.paper_title}`),
                ()=>openInstantCitation(ref.evidence_id,evMap),
                {class:'citation-chip','data-testid':'reader-citation-chip'}
              ),
              ref.content_url?h('a',{class:'small',href:ref.content_url,target:'_blank',rel:'noopener'},'原文 PDF ↗'):null
            ),
            cBlk?renderBilingualBlock(cBlk,mode,refByNum,evMap):null,
            ref.quote?h('details',{class:'disclosure',style:'padding:6px 0 0;margin-top:6px'},
              h('summary',{},'展开原文逐字摘录'),
              h('blockquote',{class:'quote',style:'margin:8px 0 0'},ref.quote)
            ):null
          ));
        }
        secEl.append(listEl);
        article.append(secEl);
        continue;
      }

      // Skip constraints/exclusions already promoted into opening summary box when rendering s1
      const renderableBlocks=sec.id==='s1_contract'?sBlocks.filter(b=>b.kind!=='constraint'&&b.kind!=='exclusion'):sBlocks;
      if(!renderableBlocks.length&&!(sec.id==='s7_resources'&&(dossier.resource_rows||[]).length))continue;
      tocEntries.push({id:secDomId,label:tocLabel});

      const secEl=h('section',{class:'reader-section',id:secDomId});
      secEl.append(h('h3',{},h('span',{class:'sec-num'},sec.num),secHeading));

      if(sec.id==='s5_experiments'){
        const arms=renderableBlocks.filter(b=>b.kind==='condition');
        const confounds=renderableBlocks.filter(b=>b.kind==='confound');
        const others=renderableBlocks.filter(b=>b.kind!=='condition'&&b.kind!=='confound');
        if(arms.length){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?'Experimental Arms':'实验对照臂与消融设计'));
          secEl.append(h('div',{class:'table-wrap'},h('table',{class:'dossier-tbl'},
            h('thead',{},h('tr',{},h('th',{style:'width:42px'},'#'),h('th',{style:'width:185px'},'实验臂'),h('th',{},'操作定义与设定'))),
            h('tbody',{},...arms.map((arm,idx)=>h('tr',{},
              h('td',{},String(idx+1)),
              h('td',{},h('strong',{},arm.meta?.arm_name||arm.label_en||`Arm ${idx+1}`)),
              h('td',{},renderBilingualBlock(arm,mode,refByNum,evMap))
            )))
          )));
        }
        if(confounds.length){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?'Alternative Explanations & Controls':'竞争性混淆解释与排除控制'));
          secEl.append(h('div',{class:'table-wrap'},h('table',{class:'dossier-tbl'},
            h('thead',{},h('tr',{},h('th',{style:'width:42px'},'#'),h('th',{},'竞争解释与判别实验设计'))),
            h('tbody',{},...confounds.map((cf,idx)=>h('tr',{},
              h('td',{},String(idx+1)),
              h('td',{},renderBilingualBlock(cf,mode,refByNum,evMap))
            )))
          )));
        }
        for(const b of others)secEl.append(renderBilingualBlock(b,mode,refByNum,evMap));
      }else if(sec.id==='s6_analysis'){
        for(const b of renderableBlocks.filter(x=>x.kind==='falsifier')){
          secEl.append(h('div',{class:'dossier-callout'},
            h('h4',{},mode==='en'?'Popperian Falsification Criterion':'波普尔可证伪判据（什么结果会直接推翻本假说）'),
            renderBilingualBlock(b,mode,refByNum,evMap)
          ));
        }
        const params=renderableBlocks.filter(x=>x.kind==='analysis_param');
        if(params.length){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?'Statistical Analysis Specification':'预注册统计分析规范'));
          secEl.append(h('div',{class:'table-wrap'},h('table',{class:'dossier-tbl'},
            h('thead',{},h('tr',{},h('th',{style:'width:180px'},'分析维度'),h('th',{},'具体方法与阈值'))),
            h('tbody',{},...params.map(p=>h('tr',{},
              h('td',{},h('strong',{},mode==='en'?p.label_en:p.label_zh)),
              h('td',{},renderBilingualBlock(p,mode,refByNum,evMap))
            )))
          )));
        }
        for(const d of renderableBlocks.filter(x=>x.kind==='design_detail')){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?d.label_en:d.label_zh),renderBilingualBlock(d,mode,refByNum,evMap));
        }
        const rules=renderableBlocks.filter(x=>x.kind==='decision_rule');
        if(rules.length){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?'Decision Rules':'预注册决策规则'));
          secEl.append(h('ol',{class:'reader-list'},...rules.map(r=>h('li',{},renderBilingualBlock(r,mode,refByNum,evMap)))));
        }
        const stops=renderableBlocks.filter(x=>x.kind==='stop_condition');
        if(stops.length){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?'Stop Conditions':'硬性中止条件'));
          secEl.append(h('ul',{class:'reader-list'},...stops.map(st=>h('li',{},renderBilingualBlock(st,mode,refByNum,evMap)))));
        }
      }else if(sec.id==='s7_resources'){
        const resRows=dossier.resource_rows||[];
        if(resRows.length){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?'Resource Requirements':'算力与资源清单'));
          secEl.append(h('div',{class:'table-wrap'},h('table',{class:'dossier-tbl'},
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
        for(const [kk,hz,he] of [['carried_limit','评审保留前提','Carried Prerequisites'],['limitation','已知边界条件','Limitations'],['risk','潜在风险','Risks'],['unknown','待核验未知项','Open Unknowns']]){
          const sub=renderableBlocks.filter(b=>b.kind===kk);
          if(sub.length){
            secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?he:hz));
            secEl.append(h('ul',{class:'reader-list'},...sub.map(item=>h('li',{},renderBilingualBlock(item,mode,refByNum,evMap)))));
          }
        }
      }else{
        let rqIdx=0;
        for(const blk of renderableBlocks){
          if(blk.kind==='rq'){
            rqIdx++;
            secEl.append(h('div',{class:'dossier-card-item'},
              h('div',{class:'eyebrow',style:'color:var(--accent)'},`核心研究问题 ${rqIdx}`),
              renderBilingualBlock(blk,mode,refByNum,evMap)
            ));
          }else if(blk.kind==='method_step'){
            secEl.append(h('div',{class:'dossier-card-item'},
              h('h4',{class:'reader-subhead',style:'margin-top:0'},`${blk.meta?.step_index||''}. ${blk.meta?.step_heading||blk.label_en}`),
              renderBilingualBlock(blk,mode,refByNum,evMap)
            ));
          }else if(blk.kind==='claim'){
            secEl.append(h('div',{class:'dossier-card-item'},
              h('div',{class:'eyebrow',style:'color:var(--accent)'},blk.label_en),
              renderBilingualBlock(blk,mode,refByNum,evMap)
            ));
          }else{
            if(blk.label_zh||blk.label_en){
              secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?blk.label_en:(mode==='zh'?blk.label_zh:`${blk.label_zh} · ${blk.label_en}`)));
            }
            secEl.append(renderBilingualBlock(blk,mode,refByNum,evMap));
          }
        }
      }
      article.append(secEl);
    }

    // Collapsed technical appendix for stripped machine DAG nodes
    const appendix=dossier.protocol_appendix||[];
    if(appendix.length){
      tocEntries.push({id:'sec-appendix',label:'附录 · 执行节点'});
      article.append(h('details',{class:'disclosure',id:'sec-appendix',style:'margin-top:20px'},
        h('summary',{},`技术附录：下游机器执行节点摘要（${appendix.length} 个节点，完整提示词见下游 JSON 契约）`),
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

    // Sticky Table of Contents sidebar
    const tocList=h('div',{class:'dossier-toc-list'});
    const tocButtons=tocEntries.map((entry,idx)=>{
      const btn=button(entry.label,()=>{
        const target=article.querySelector('#'+entry.id);
        if(target)target.scrollIntoView({behavior:'smooth',block:'start'});
        tocButtons.forEach(b=>b.classList.remove('active'));
        btn.classList.add('active');
      },{class:'toc-link'+(idx===0?' active':'')});
      return btn;
    });
    tocList.append(...tocButtons);
    const toc=h('aside',{class:'dossier-toc','aria-label':'章节目录'},
      h('div',{class:'dossier-toc-title'},'目录导航'),
      tocList
    );

    return h('div',{class:'dossier-layout'},article,toc);
  }

  function renderViewBody(){
    replace(stageHost);
    if(!selectedTab){
      if(bundle.legacy_proposal){
        stageHost.append(h('article',{class:'reader-article','data-testid':'reader-article'},
          h('div',{class:'eyebrow'},'历史研究提案'),
          h('h2',{class:'reader-title'},bundle.legacy_proposal.title||'研究提案'),
          renderFormattedBody(JSON.stringify(bundle.legacy_proposal.content,null,2))
        ));
      }else{
        stageHost.append(empty(
          runningExec?'正在生成首个候选研究方案…':'当前课题尚未生成研究方案',
          runningExec?'智能体完成文献核验与候选构思后，将自动呈现人类可读研究报告。':'可点击左上角「＋ 新建研究」配置并一键启动研究。',
          !runningExec?button('查看研究过程',()=>navigate('process'),{class:'button primary'}):null
        ));
      }
      return;
    }

    const tabButtons=[];
    if(dossier){
      tabButtons.push(button(
        '完整研究方案书',
        ()=>{selectedTab='dossier';renderViewBody();},
        {class:selectedTab==='dossier'?'active':'','data-testid':'reader-tab-dossier'}
      ));
    }
    for(const k of availableStages){
      tabButtons.push(button(
        chain[k].label,
        ()=>{selectedTab=k;renderViewBody();},
        {class:selectedTab===k?'active':'','data-testid':'reader-tab-'+k}
      ));
    }
    const tabs=h('div',{class:'subnav'},...tabButtons);

    if(selectedTab==='dossier'&&dossier){
      stageHost.append(tabs,renderDossierArticle());
      return;
    }

    const item=chain[selectedTab];
    const article=h('article',{class:'reader-article','data-testid':'reader-article'},
      h('div',{class:'row spread',style:'margin-bottom:14px'},
        h('div',{class:'row'},
          pill(delivery.status==='delivered'&&selectedTab==='experiment_plan'?'已交付':item.qualification,delivery.status==='delivered'?'good':null),
          h('span',{class:'muted small'},`第 ${item.revision_number} 版`)
        ),
        h('div',{class:'row'},
          button('查看独立评审',()=>{state.processTab='reviews';navigate('process');},{class:'button quiet'})
        )
      ),
      h('h2',{class:'reader-title reader-title-divider'},item.title),
      ...(item.sections||[]).map(sec=>h('section',{class:'reader-section'},
        h('h3',{},sec.heading),
        renderFormattedBody(sec.body)
      )),
      item.evidence_ids?.length?h('section',{class:'reader-section'},
        h('h3',{},`绑定文献证据溯源（${item.evidence_ids.length} 条）`),
        h('div',{class:'citation-grid'},...item.evidence_ids.map(eid=>{
          const ev=evMap[eid];
          return button(
            h('span',{},ev?ev.paper_title.slice(0,56):short(eid)),
            ()=>openInstantCitation(eid,evMap),
            {class:'citation-chip','data-testid':'reader-citation-chip'}
          );
        }))
      ):null,
      item.carried_limits?.length?h('section',{class:'reader-section'},
        h('h3',{},'保留的边界条件与待验证前提'),
        h('ul',{class:'reader-list'},...item.carried_limits.map(lim=>h('li',{},typeof lim==='string'?lim:lim.text||JSON.stringify(lim))))
      ):null
    );
    stageHost.append(tabs,article);
  }

  renderViewBody();
  return host;
}

export async function openQuickStartWizard(onLaunched){
  const host=h('div',{},h('p',{class:'loading'},'正在检查模型通道与工作区状态…'));
  openDrawer('新建研究课题',host);
  try{
    const info=await request('/api/quick-setup/presets');
    if(!info.can_create_topic){
      replace(host,notice('当前工作台处于只读演示模式，无法新建课题。请使用 `--data-root` 启动工作台以创建新研究。','warning'));
      return;
    }
    let readyProfiles=(info.existing_execution_profiles||[]).filter(p=>p.ready||p.mode==='fake');
    const statusBox=h('div');

    // Collapsible Model Channel Setup
    const presetSelect=h('select',{'aria-label':'选择模型预设模板'},
      ...(info.presets||[]).map(p=>{
        const envReady=!p.credential_env||info.env_configured?.[p.credential_env];
        return h('option',{value:p.preset_id},`${p.title}${p.credential_env?(envReady?' [已就绪 ✓]':' [需填密钥]'):''}`);
      })
    );
    const primaryModelSelect=h('select',{'aria-label':'主模型选择','data-testid':'primary-model-select'},
      h('option',{value:''},'DeepSeek-v4.1-flash（自动搭配 GLM + Qwen + MiniMax 独立评审）'),
      h('option',{value:'qwen'},'Qwen3.8-flash（自动搭配 GLM + DeepSeek + MiniMax 独立评审）'),
      h('option',{value:'glm'},'GLM-5.3-flash（自动搭配 Qwen + DeepSeek + MiniMax 独立评审）')
    );
    const primaryFieldWrap=field('主写作模型（自动轮换独立异构三评委）',primaryModelSelect);
    const syncPrimaryVisibility=()=>{
      const pid=presetSelect.value;
      primaryFieldWrap.hidden=!(pid==='hybrid_3family'||pid==='dashscope_hybrid');
    };
    presetSelect.addEventListener('change',syncPrimaryVisibility);
    syncPrimaryVisibility();

    const customUrl=h('input',{placeholder:'留空使用模板默认地址','aria-label':'自定义 Base URL'});
    const customModel=h('input',{placeholder:'留空使用模板推荐主模型','aria-label':'自定义主模型名称'});
    const sessionKey=h('input',{type:'password',placeholder:'若环境变量已配置可留空；填写仅存当前进程内存，不写入磁盘','aria-label':'当前会话临时 API Key'});
    const profileSelect=h('select',{'aria-label':'用于本次研究的执行配置'});

    const refreshProfileSelect=(selectedVersion=null)=>{
      replace(profileSelect,...(readyProfiles.length
        ?readyProfiles.map(p=>h('option',{value:p.version_id},`${p.profile_id}（${p.mode==='live'?'真实模型':'离线演示'}）`))
        :[h('option',{value:''},'请先在上方生成模型配置')]));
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
          completion_target:'plan_delivered',
          idempotency_key:uid()
        });
        const ep=res.execution_profile;
        readyProfiles=[{profile_id:ep.profile_id,version_id:ep.version_id,mode:res.mode,ready:true},...readyProfiles.filter(x=>x.version_id!==ep.version_id)];
        refreshProfileSelect(ep.version_id);
        sessionKey.value='';
        setupDetails.open=false;
        toast('模型与三评委配置已就绪！');
      }catch(err){
        replace(statusBox,notice(err.message,'error'));
      }finally{btn.disabled=false;}
    },{class:'button primary','data-testid':'apply-quick-preset'});

    const setupDetails=h('details',{class:'card compact','data-testid':'quick-preset-section'},
      h('summary',{style:'font-weight:620;cursor:pointer;font-size:13.5px'},readyProfiles.length?'模型与评审通道已就绪（点击切换主模型或新增预设）':'第一步：选择模型预设通道'),
      h('div',{style:'margin-top:14px'},
        field('模型通道预设',presetSelect),
        primaryFieldWrap,
        field('临时会话 API Key（可选，绝不落盘）',sessionKey),
        h('details',{class:'disclosure'},h('summary',{},'自定义网关地址或模型名'),field('API Base URL',customUrl),field('主模型名称',customModel)),
        applyPresetBtn
      )
    );
    if(!readyProfiles.length)setupDetails.open=true;

    // Unified clean topic + real enforced constraints/exclusions form
    const topicInput=h('textarea',{'aria-label':'研究课题描述','data-testid':'quickstart-topic-input',rows:3,placeholder:'用自然语言描述你想研究的问题，例如：面向长上下文大模型推理的自适应 KV-Cache 压缩机制与分布外鲁棒性验证'});
    const constraintsInput=h('textarea',{'aria-label':'明确约束（可选）','data-testid':'quickstart-constraints-input',rows:2,placeholder:'每行一条，例如：\n总算力预算 <= 200 GPU-hours\n使用公开可复现基准数据集'});
    const exclusionsInput=h('textarea',{'aria-label':'排除范围（可选）','data-testid':'quickstart-exclusions-input',rows:2,placeholder:'每行一条，例如：\n仅产出实验方案设计，不执行真实 GPU 训练'});
    const budgetInput=h('input',{type:'number',value:'2.50',min:'0.10',step:'0.25','aria-label':'研究预算上限（美元）'});
    const filesInput=h('input',{type:'file',accept:'.pdf',multiple:true,'aria-label':'可选种子论文 PDF'});
    const autoStartCheck=h('input',{type:'checkbox',checked:true});

    const launchBtn=button('创建并开始自动研究',async event=>{
      const btn=event.currentTarget;
      if(topicInput.value.trim().length<3){topicInput.focus();toast('请输入至少 3 个字符的研究课题');return;}
      if(!profileSelect.value){setupDetails.open=true;toast('请先生成或选择一个模型配置');return;}
      btn.disabled=true;
      replace(statusBox,notice('正在初始化工作区、自动生成研究问题并启动探索…'));
      try{
        const form=new FormData();
        form.set('topic',topicInput.value.trim());
        form.set('execution_profile_version',profileSelect.value);
        form.set('budget_usd',String(Number(budgetInput.value)||2.5));
        form.set('constraints',constraintsInput.value);
        form.set('exclusions',exclusionsInput.value);
        form.set('auto_start',autoStartCheck.checked?'true':'false');
        form.set('idempotency_key',uid());
        for(const f of filesInput.files)form.append('files',f);
        const res=await post('/api/quick-start-topic',form);
        closeDrawer();
        toast('新研究已创建！');
        if(onLaunched)await onLaunched(res.run_id);
      }catch(err){
        replace(statusBox,notice(err.message,'error'));
        btn.disabled=false;
      }
    },{class:'button primary',style:'width:100%;padding:11px;font-size:14.5px','data-testid':'quickstart-launch-btn'});

    const advContractDetails=h('details',{class:'disclosure',style:'margin-top:6px'},
      h('summary',{},'高级研究契约（手动编排 RQ ID 与三阶段必答矩阵）'),
      h('p',{class:'muted small',style:'margin:8px 0'},'默认情况下系统会根据主题与约束自动拆分核心研究问题并经独立审计；仅当你需要手写精确 RQ ID 列表时才需使用手动契约表单。'),
      button('切换到手动契约表单',()=>{state.openManualContract?.();},{class:'button'})
    );

    replace(host,h('div',{class:'stack'},
      h('div',{class:'card compact'},
        field('研究主题与目标',topicInput,'系统会自动据此检索截止前文献、拆解核心研究问题并经历多家族独立评审。'),
        field('硬性约束（可选，真实生效）',constraintsInput,'例如算力上限（<= 200 GPU-hours）会被后端确定性门控强制校验，超标方案自动打回重写。'),
        field('排除范围 / 不做什么（可选，真实生效）',exclusionsInput,'明确排除的路线或范围会传入评审包，防止方案越界。'),
        h('div',{class:'grid-two'},
          field('预算上限 (USD)',budgetInput),
          field('参考论文 PDF（可选）',filesInput)
        ),
        field('使用模型配置',profileSelect),
        h('label',{class:'check',style:'margin-bottom:14px'},autoStartCheck,'创建后立即在后台自动推进完整研究闭环'),
        launchBtn
      ),
      setupDetails,
      advContractDetails,
      statusBox
    ));
  }catch(error){
    replace(host,notice('无法加载新建研究配置：'+error.message,'error'));
  }
}
