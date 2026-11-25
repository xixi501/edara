import {h,replace,button,card,field,notice,empty,details,pill,money,short,openDrawer,closeDrawer,toast} from './dom.js';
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
    h('div',{class:'row spread'},pill(item.status||'admitted'),h('code',{},short(eid))),
    h('h3',{},item.paper_title||item.paper_id||'已核验文献来源'),
    item.claim?h('div',{class:'provenance-claim'},h('span',{class:'eyebrow'},'提炼原子论断 (Admitted Claim)'),h('p',{},item.claim)):null,
    item.quote?h('div',{},h('span',{class:'eyebrow'},'原文核验摘录 (Verbatim Quote)'),h('blockquote',{class:'quote'},h('mark',{'data-testid':'located-quote'},item.quote))):null,
    h('div',{class:'row',style:'margin-top:14px'},
      button('定位完整章节上下文',()=>showEvidence(eid),{class:'button'}),
      item.content_url?h('a',{class:'button',href:item.content_url,target:'_blank',rel:'noopener'},'打开原始文献文件 ↗'):null
    )
  );
  openDrawer('证据溯源 · '+short(eid),body);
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
  const host=h('div',{'data-testid':'reader-view'});

  // Build unified evidence lookup merging bundle + dossier references
  const evMap={...(bundle.evidence_map||{})};
  for(const ref of (dossier?.references||[])){
    if(ref.evidence_id&&!evMap[ref.evidence_id]){
      evMap[ref.evidence_id]=ref;
    }
  }

  // 1. 5-Stage Visual Progress Track
  const stageIcons={done:'✓',active:'●',reviewing:'◐',pending:'○'};
  const track=h('section',{class:'stage-track','data-testid':'stage-progress-track'},
    ...(bundle.stages||[]).map(s=>h('button',{
      type:'button',
      class:'stage-step state-'+s.state,
      onclick:()=>{if(s.id==='evidence')navigate('candidates');else if(s.version_id){selectedTab=s.id;renderViewBody();}},
      title:s.title||s.qualification
    },
      h('span',{class:'stage-dot'},stageIcons[s.state]||'○'),
      h('strong',{},s.label),
      h('small',{},s.qualification||'')
    ))
  );
  host.append(track);

  // Live activity banner if running
  const runningExec=(bundle.runtime?.executions||[]).find(e=>['running','queued','draining'].includes(e.status));
  if(runningExec){
    const latestStep=(bundle.recent_activity||[])[0];
    host.append(h('div',{class:'live-banner','data-testid':'live-run-banner'},
      h('span',{class:'pulse-dot'}),
      h('div',{},
        h('strong',{},'研究智能体正在后台推进中'),
        h('p',{class:'muted small',style:'margin:2px 0 0'},latestStep?`最近动作：${latestStep.action} (${latestStep.status})`:'正在初始化开题与文献检索，页面将自动实时更新…')
      ),
      button('查看运行控制',()=>navigate('runtime'),{class:'button'})
    ));
  }

  const chain=bundle.chain||{};
  const availableStages=['experiment_plan','proposal','method','idea'].filter(k=>chain[k]);
  let selectedTab=(dossier&&availableStages.length)?'dossier':(availableStages[0]||null);
  let langMode=(dossier?.translation?.available)?'bilingual':'en';

  const roundQuery=state.round_id?'&round_id='+encodeURIComponent(state.round_id):'';
  const fileSlug=()=>(dossier?.title_en||bundle.topic_title||'edara-dossier').replace(/[^a-z0-9\u4e00-\u9fa5_-]+/gi,'_').slice(0,56);

  // Export & Bilingual Toolbar
  const toolbar=h('div',{class:'reader-toolbar card compact'});
  function renderToolbar(){
    const hasZh=Boolean(dossier?.translation?.available);
    const audit=dossier?.alignment_audit||{};
    const effectiveLang=hasZh?langMode:'en';
    const htmlExportUrl=root(ctx.run)+`/human-dossier?lang=${encodeURIComponent(effectiveLang)}&format=html${roundQuery}`;
    const mdExportUrl=root(ctx.run)+`/human-dossier?lang=${encodeURIComponent(effectiveLang)}&format=markdown${roundQuery}`;

    const modeGroup=h('div',{class:'mode-switch','data-testid':'dossier-lang-switch'},
      ...[['bilingual','中英对照'],['zh','纯中文版'],['en','英文审定原稿']].map(([m,lbl])=>button(
        lbl,
        ()=>{langMode=m;renderToolbar();renderViewBody();},
        {
          class:'mode-btn'+(effectiveLang===m?' active':''),
          disabled:m!=='en'&&!hasZh,
          title:m!=='en'&&!hasZh?'点击右侧「生成 1:1 忠实中文对照」后即可切换':''
        }
      ))
    );

    const translateBtn=button(
      hasZh?'↻ 重新校验中文对照':'✨ 生成 1:1 忠实中文对照',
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
          langMode='bilingual';
          renderToolbar();
          renderViewBody();
          const ok=dossier?.alignment_audit?.passed;
          toast(ok?'1:1 中文对照已生成，引文与定量锚点全部通过校验！':'中文对照已生成，请查看顶部对齐核验徽章');
        }catch(err){
          toast('生成中文对照失败：'+err.message);
          btn.disabled=false;
          btn.textContent=orig;
        }
      },
      {class:hasZh?'button quiet':'button primary','data-testid':'translate-dossier-btn'}
    );

    const auditPill=hasZh
      ? pill(
          audit.passed
            ? `✓ 零偏移 1:1 对齐 · 引文 ${audit.citation_anchors_matched}/${audit.citation_anchors_expected} · 数值 ${audit.numeric_anchors_matched}/${audit.numeric_anchors_expected}`
            : `⚠ 对齐复核 (${audit.translated_blocks}/${audit.total_blocks})`,
          audit.passed?'good':'warn'
        )
      : pill('✓ 确定性审定原稿 · 零大模型改写','blue');

    replace(toolbar,
      h('div',{class:'row spread',style:'gap:10px'},
        h('div',{class:'row',style:'gap:8px'},modeGroup,auditPill),
        h('div',{class:'row',style:'gap:8px'},
          translateBtn,
          h('a',{class:'button primary',href:htmlExportUrl,target:'_blank',rel:'noopener','data-testid':'open-print-html'},'🖨 打印级 HTML (可存 PDF) ↗'),
          button('⬇ 下载 Markdown',async()=>{
            try{
              const resp=await fetch(mdExportUrl);
              const text=resp.ok?await resp.text():bundle.markdown_report;
              downloadText(`${fileSlug()}-${effectiveLang}.md`,text);
              toast('已下载人类可读 Markdown 方案书');
            }catch{
              downloadText(`${fileSlug()}.md`,bundle.markdown_report);
              toast('已下载 Markdown 研究报告');
            }
          },{class:'button','data-testid':'download-markdown-report'}),
          button('⬇ 下游实验 JSON',()=>{
            downloadText(`edara-handoff-${bundle.run_id}.json`,JSON.stringify(bundle.downstream_contract,null,2),'application/json;charset=utf-8');
            toast('已导出下游实验系统联调 JSON 契约');
          },{class:'button','data-testid':'download-downstream-json'})
        )
      )
    );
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
    const highestStage=['experiment_plan','proposal','method','idea'].find(k=>chain[k]);
    const highestItem=highestStage?chain[highestStage]:null;

    const article=h('article',{class:'reader-article card dossier-article','data-testid':'reader-article'});
    article.append(
      h('div',{class:'row spread',style:'margin-bottom:10px'},
        h('div',{class:'row'},
          ...Object.entries(dossier.stages||{}).map(([k,st])=>pill(`${k}: ${st.qualification}`,st.qualification==='eligible'?'good':'blue'))
        ),
        highestItem?h('div',{class:'row'},
          button('在工程编辑器中查看',()=>navigate('design',{version:highestItem.version_id}),{class:'button quiet'}),
          button('查看独立评审票',()=>navigate('reviews',{version:highestItem.version_id}),{class:'button quiet'})
        ):null
      )
    );

    if(mode==='bilingual'&&hasZh){
      article.append(h('h2',{class:'reader-title',style:'margin-bottom:6px;padding-bottom:6px;border:0'},dossier.title_zh));
      article.append(h('p',{class:'muted',style:'margin-bottom:18px;padding-bottom:14px;border-bottom:1px solid var(--line);font-size:15px'},dossier.title_en));
    }else if(mode==='zh'&&hasZh){
      article.append(h('h2',{class:'reader-title'},dossier.title_zh));
    }else{
      article.append(h('h2',{class:'reader-title'},dossier.title_en||bundle.topic_title));
    }

    for(const sec of (dossier.sections||[])){
      const sBlocks=blocksBySec.get(sec.id)||[];
      if(sec.id==='s8_references'){
        const refs=dossier.references||[];
        if(!refs.length)continue;
        const secEl=h('section',{class:'reader-section dossier-sec'});
        secEl.append(h('h3',{},`${sec.num} ${mode==='en'?sec.en:(mode==='zh'?sec.zh:`${sec.zh} (${sec.en})`)}`));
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
              h('code',{class:'muted'},short(ref.evidence_id))
            ),
            cBlk?renderBilingualBlock(cBlk,mode,refByNum,evMap):null,
            ref.quote?h('details',{class:'disclosure',style:'padding:6px 0 0;margin-top:6px'},
              h('summary',{},'展开原文逐字摘录 (Verbatim Quote)'),
              h('blockquote',{class:'quote',style:'margin:8px 0 0'},ref.quote)
            ):null
          ));
        }
        secEl.append(listEl);
        article.append(secEl);
        continue;
      }

      if(!sBlocks.length&&!(sec.id==='s7_resources'&&(dossier.resource_rows||[]).length))continue;
      const secEl=h('section',{class:'reader-section dossier-sec'});
      secEl.append(h('h3',{},`${sec.num} ${mode==='en'?sec.en:(mode==='zh'?sec.zh:`${sec.zh} (${sec.en})`)}`));

      if(sec.id==='s5_experiments'){
        const arms=sBlocks.filter(b=>b.kind==='condition');
        const confounds=sBlocks.filter(b=>b.kind==='confound');
        const others=sBlocks.filter(b=>b.kind!=='condition'&&b.kind!=='confound');
        if(arms.length){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?'Experimental Arms':'实验对照臂与消融矩阵'));
          secEl.append(h('div',{class:'table-wrap'},h('table',{class:'dossier-tbl'},
            h('thead',{},h('tr',{},h('th',{style:'width:38px'},'#'),h('th',{style:'width:190px'},'实验臂 / Arm'),h('th',{},'操作定义 / Specification'))),
            h('tbody',{},...arms.map((arm,idx)=>h('tr',{},
              h('td',{},String(idx+1)),
              h('td',{},h('strong',{},arm.meta?.arm_name||arm.label_en||`Arm ${idx+1}`)),
              h('td',{},renderBilingualBlock(arm,mode,refByNum,evMap))
            )))
          )));
        }
        if(confounds.length){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?'Alternative Explanations & Controls':'竞争性混淆解释与判别控制'));
          secEl.append(h('div',{class:'table-wrap'},h('table',{class:'dossier-tbl'},
            h('thead',{},h('tr',{},h('th',{style:'width:38px'},'#'),h('th',{},'混淆解释与判别机制'))),
            h('tbody',{},...confounds.map((cf,idx)=>h('tr',{},
              h('td',{},String(idx+1)),
              h('td',{},renderBilingualBlock(cf,mode,refByNum,evMap))
            )))
          )));
        }
        for(const b of others)secEl.append(renderBilingualBlock(b,mode,refByNum,evMap));
      }else if(sec.id==='s6_analysis'){
        for(const b of sBlocks.filter(x=>x.kind==='falsifier')){
          secEl.append(h('div',{class:'dossier-callout'},
            h('h4',{class:'reader-subhead',style:'margin-top:0;color:#8a4f0a'},mode==='en'?'Popperian Falsification':'波普尔可证伪判据 (Popperian Falsification)'),
            renderBilingualBlock(b,mode,refByNum,evMap)
          ));
        }
        const params=sBlocks.filter(x=>x.kind==='analysis_param');
        if(params.length){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?'Statistical Analysis Specification':'预注册统计分析参数'));
          secEl.append(h('div',{class:'table-wrap'},h('table',{class:'dossier-tbl'},
            h('thead',{},h('tr',{},h('th',{style:'width:185px'},'分析维度'),h('th',{},'精确规范'))),
            h('tbody',{},...params.map(p=>h('tr',{},
              h('td',{},h('strong',{},mode==='en'?p.label_en:p.label_zh),mode==='bilingual'?h('small',{class:'muted'},p.label_en):null),
              h('td',{},renderBilingualBlock(p,mode,refByNum,evMap))
            )))
          )));
        }
        for(const d of sBlocks.filter(x=>x.kind==='design_detail')){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?d.label_en:(mode==='zh'?d.label_zh:`${d.label_zh} (${d.label_en})`)),renderBilingualBlock(d,mode,refByNum,evMap));
        }
        const rules=sBlocks.filter(x=>x.kind==='decision_rule');
        if(rules.length){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?'Decision Rules':'预注册决策规则'));
          secEl.append(h('ol',{class:'reader-list'},...rules.map(r=>h('li',{},renderBilingualBlock(r,mode,refByNum,evMap)))));
        }
        const stops=sBlocks.filter(x=>x.kind==='stop_condition');
        if(stops.length){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?'Stop Conditions':'硬性中止条件'));
          secEl.append(h('ul',{class:'reader-list'},...stops.map(st=>h('li',{},renderBilingualBlock(st,mode,refByNum,evMap)))));
        }
      }else if(sec.id==='s7_resources'){
        const resRows=dossier.resource_rows||[];
        if(resRows.length){
          secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?'Resource Requirements':'算力与资源账本'));
          secEl.append(h('div',{class:'table-wrap'},h('table',{class:'dossier-tbl'},
            h('thead',{},h('tr',{},h('th',{},'类别'),h('th',{},'标识'),h('th',{},'最低规格'),h('th',{},'说明'))),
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
        for(const [kk,hz,he] of [['carried_limit','独立评审保留前提','Carried Prerequisites'],['limitation','已知边界条件','Limitations'],['risk','潜在风险','Risks'],['unknown','待核验未知项','Open Unknowns']]){
          const sub=sBlocks.filter(b=>b.kind===kk);
          if(sub.length){
            secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?he:hz));
            secEl.append(h('ul',{class:'reader-list'},...sub.map(item=>h('li',{},renderBilingualBlock(item,mode,refByNum,evMap)))));
          }
        }
      }else{
        for(const blk of sBlocks){
          if(blk.kind==='rq'){
            secEl.append(h('div',{class:'dossier-card-item'},h('span',{class:'pill blue',style:'margin-bottom:6px'},blk.meta?.rq_id||blk.label_en),renderBilingualBlock(blk,mode,refByNum,evMap)));
          }else if(blk.kind==='method_step'){
            secEl.append(h('div',{class:'dossier-card-item'},h('h4',{class:'reader-subhead',style:'margin-top:0'},`${blk.meta?.step_index||''}. ${blk.meta?.step_heading||blk.label_en}`),renderBilingualBlock(blk,mode,refByNum,evMap)));
          }else if(blk.kind==='claim'){
            secEl.append(h('div',{class:'dossier-card-item'},h('div',{class:'eyebrow',style:'color:var(--blue);margin-bottom:4px'},blk.label_en),renderBilingualBlock(blk,mode,refByNum,evMap)));
          }else{
            if(blk.label_zh||blk.label_en){
              secEl.append(h('h4',{class:'reader-subhead'},mode==='en'?blk.label_en:(mode==='zh'?blk.label_zh:`${blk.label_zh} (${blk.label_en})`)));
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
      article.append(h('details',{class:'disclosure',style:'margin-top:16px'},
        h('summary',{},`技术附录：已剥离的下游机器执行 DAG 节点摘要 (${appendix.length} 个节点 · 系统提示词保留在下游 JSON 契约)`),
        h('div',{class:'table-wrap',style:'margin-top:10px'},h('table',{class:'dossier-tbl'},
          h('thead',{},h('tr',{},h('th',{},'Node ID'),h('th',{},'Kind'),h('th',{},'Dependencies'),h('th',{},'Purpose'),h('th',{},'Stripped Spec'))),
          h('tbody',{},...appendix.map(n=>h('tr',{},
            h('td',{},h('code',{},n.node_id)),
            h('td',{},h('code',{},n.kind)),
            h('td',{},h('code',{},(n.dependencies||[]).join(', ')||'—')),
            h('td',{},n.purpose),
            h('td',{},h('code',{},`${n.prompt_chars_stripped} chars`))
          )))
        ))
      ));
    }
    return article;
  }

  function renderViewBody(){
    replace(stageHost);
    if(!selectedTab){
      if(bundle.legacy_proposal){
        stageHost.append(h('article',{class:'reader-article card','data-testid':'reader-article'},
          h('div',{class:'eyebrow'},'历史研究提案'),
          h('h2',{},bundle.legacy_proposal.title||'研究提案'),
          renderFormattedBody(JSON.stringify(bundle.legacy_proposal.content,null,2))
        ));
      }else{
        stageHost.append(empty(
          runningExec?'正在生成首个候选研究方案…':'当前课题尚未生成研究方案',
          runningExec?'请稍候，智能体完成文献核验与候选构思后将在此处自动呈现人类可读方案。':'可点击左上角「🚀 快速启动研究」或前往「运行」页一键启动闭环探索。',
          !runningExec?button('前往启动研究',()=>navigate('overview'),{class:'button primary'}):null
        ));
      }
      return;
    }

    const tabButtons=[];
    if(dossier){
      tabButtons.push(button(
        '📖 人类可读完整方案书',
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
    const article=h('article',{class:'reader-article card','data-testid':'reader-article'},
      h('div',{class:'row spread',style:'margin-bottom:10px'},
        h('div',{class:'row'},pill(item.qualification),h('span',{class:'muted small'},`Rev ${item.revision_number} · ${short(item.version_id)}`)),
        h('div',{class:'row'},
          button('在工程编辑器中查看',()=>navigate('design',{version:item.version_id}),{class:'button quiet'}),
          button('查看独立评审票',()=>navigate('reviews',{version:item.version_id}),{class:'button quiet'})
        )
      ),
      h('h2',{class:'reader-title'},item.title),
      ...(item.sections||[]).map(sec=>h('section',{class:'reader-section'},
        h('h3',{},sec.heading),
        renderFormattedBody(sec.body)
      )),
      item.evidence_ids?.length?h('section',{class:'reader-section'},
        h('h3',{},`绑定文献证据溯源 (${item.evidence_ids.length} 条 · 点击即时查看原文引文)`),
        h('div',{class:'citation-grid'},...item.evidence_ids.map(eid=>{
          const ev=evMap[eid];
          return button(
            h('span',{},h('strong',{},short(eid)),ev?` · ${ev.paper_title.slice(0,48)}`:''),
            ()=>openInstantCitation(eid,evMap),
            {class:'citation-chip','data-testid':'reader-citation-chip'}
          );
        }))
      ):null,
      item.carried_limits?.length?h('section',{class:'reader-section'},
        h('h3',{},'保留的边界条件与待验证义务'),
        h('ul',{class:'reader-list'},...item.carried_limits.map(lim=>h('li',{},typeof lim==='string'?lim:lim.text||JSON.stringify(lim))))
      ):null
    );
    stageHost.append(tabs,article);
  }

  renderViewBody();

  // Evidence quick gallery if evidence exists
  const evEntries=Object.values(bundle.evidence_map||{}).slice(0,12);
  if(evEntries.length){
    host.append(h('details',{class:'disclosure'},
      h('summary',{},`已入库核验证据速览 (${evEntries.length} 条)`),
      h('div',{class:'grid-two',style:'margin-top:12px'},...evEntries.map(ev=>card(
        h('div',{class:'row spread'},h('strong',{class:'small'},ev.paper_title),h('code',{},short(ev.evidence_id))),
        h('p',{class:'small'},ev.claim),
        button('查看原文高亮摘录',()=>openInstantCitation(ev.evidence_id,evMap),{class:'evidence-link'})
      )))
    ));
  }
  return host;
}

export async function openQuickStartWizard(onLaunched){
  const host=h('div',{},h('p',{class:'loading'},'正在检查模型通道与工作区状态…'));
  openDrawer('🚀 一键配置并启动新研究',host);
  try{
    const info=await request('/api/quick-setup/presets');
    if(!info.can_create_topic){
      replace(host,notice('当前工作台以只读单工作区模式启动。请直接运行无参数 `edara-ui` 或指定 `--data-root` 以启用新建课题向导。','warning'));
      return;
    }
    let readyProfiles=(info.existing_execution_profiles||[]).filter(p=>p.ready||p.mode==='fake');
    const statusBox=h('div');

    // Step 1: Model Setup Card (auto-collapsed if a ready profile already exists!)
    const presetSelect=h('select',{'aria-label':'选择模型预设模板'},
      ...(info.presets||[]).map(p=>{
        const envReady=!p.credential_env||info.env_configured?.[p.credential_env];
        return h('option',{value:p.preset_id},`${p.title}${p.credential_env?(envReady?' [环境变量已就绪 ✓]':' [需配置密钥]'):''}`);
      })
    );
    const primaryModelSelect=h('select',{'aria-label':'主模型选择','data-testid':'primary-model-select'},
      h('option',{value:''},'默认（DeepSeek-v4.1-flash 主写 · 自动独立三评委）'),
      h('option',{value:'qwen'},'Qwen3.8-flash 主写（自动轮换 GLM + DeepSeek + MiniMax 评委）'),
      h('option',{value:'glm'},'GLM-5.3-flash 主写（自动轮换 Qwen + DeepSeek + MiniMax 评委）')
    );
    const primaryFieldWrap=field('主模型（Policy / Author / Plan，自动轮换异构评审团）',primaryModelSelect);
    const syncPrimaryVisibility=()=>{
      const pid=presetSelect.value;
      primaryFieldWrap.hidden=!(pid==='hybrid_3family'||pid==='dashscope_hybrid');
    };
    presetSelect.addEventListener('change',syncPrimaryVisibility);
    syncPrimaryVisibility();

    const customUrl=h('input',{placeholder:'留空使用模板默认地址','aria-label':'自定义 Base URL'});
    const customModel=h('input',{placeholder:'留空使用模板推荐主模型','aria-label':'自定义主模型名称'});
    const sessionKey=h('input',{type:'password',placeholder:'如服务器已设环境变量可留空；填写则仅驻留当前进程内存，绝不落盘','aria-label':'当前会话临时 API Key'});
    const profileSelect=h('select',{'aria-label':'用于本次研究的执行配置'});

    const refreshProfileSelect=(selectedVersion=null)=>{
      replace(profileSelect,...(readyProfiles.length
        ?readyProfiles.map(p=>h('option',{value:p.version_id},`${p.profile_id} (${p.mode==='live'?'真实模型 Live':'离线演示 Fake'})`))
        :[h('option',{value:''},'请先在上方点击「一键生成模型配置」')]));
      if(selectedVersion)profileSelect.value=selectedVersion;
    };
    refreshProfileSelect(readyProfiles[0]?.version_id);

    const applyPresetBtn=button('⚡ 一键生成并验证模型配置',async event=>{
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
    },{class:'button','data-testid':'apply-quick-preset'});

    const setupDetails=h('details',{class:'card compact','data-testid':'quick-preset-section'},
      h('summary',{style:'font-weight:650;cursor:pointer'},readyProfiles.length?'步骤 1：模型通道已就绪（点击可切换或新增通道）':'步骤 1：一键装配模型通道'),
      h('div',{style:'margin-top:12px'},
        field('模型通道模板',presetSelect),
        primaryFieldWrap,
        field('临时会话 API Key（可选，不写入磁盘）',sessionKey),
        h('details',{class:'disclosure'},h('summary',{},'自定义网关地址或模型名（可选）'),field('API Base URL',customUrl),field('主模型名称',customModel)),
        applyPresetBtn
      )
    );
    if(!readyProfiles.length)setupDetails.open=true;

    // Step 2: Topic & 1-Click Launch
    const topicInput=h('textarea',{'aria-label':'研究课题描述','data-testid':'quickstart-topic-input',rows:3,placeholder:'例如：面向长上下文大模型推理的自适应 KV-Cache 压缩机制与分布外鲁棒性验证'});
    const constraintsInput=h('textarea',{'aria-label':'明确约束（可选）',rows:2,placeholder:'例如：单卡 24GB 显存内可验证；使用公开基准数据集'});
    const budgetInput=h('input',{type:'number',value:'1.50',min:'0.10',step:'0.25','aria-label':'研究预算上限（美元）'});
    const filesInput=h('input',{type:'file',accept:'.pdf',multiple:true,'aria-label':'可选种子论文 PDF'});
    const autoStartCheck=h('input',{type:'checkbox',checked:true});

    const launchBtn=button('🚀 一键创建并启动全流程研究',async event=>{
      const btn=event.currentTarget;
      if(topicInput.value.trim().length<3){topicInput.focus();toast('请输入至少 3 个字符的研究课题');return;}
      if(!profileSelect.value){setupDetails.open=true;toast('请先生成或选择一个执行配置');return;}
      btn.disabled=true;
      replace(statusBox,notice('正在初始化工作区、生成研究契约并启动首轮探索…'));
      try{
        const form=new FormData();
        form.set('topic',topicInput.value.trim());
        form.set('execution_profile_version',profileSelect.value);
        form.set('budget_usd',String(Number(budgetInput.value)||1.5));
        form.set('constraints',constraintsInput.value);
        form.set('auto_start',autoStartCheck.checked?'true':'false');
        form.set('idempotency_key',uid());
        for(const f of filesInput.files)form.append('files',f);
        const res=await post('/api/quick-start-topic',form);
        closeDrawer();
        toast('课题已启动！正在实时追踪研究进度');
        if(onLaunched)await onLaunched(res.run_id);
      }catch(err){
        replace(statusBox,notice(err.message,'error'));
        btn.disabled=false;
      }
    },{class:'button primary',style:'width:100%;padding:11px;font-size:14px','data-testid':'quickstart-launch-btn'});

    replace(host,h('div',{class:'stack'},
      notice('自动完成「工作区创建 → 开题契约与独立审计 → 首轮范围初始化 → 候选想法至实验计划闭环生成」，全程保留 R1/R2 审计回执。'),
      setupDetails,
      h('div',{class:'card compact'},
        h('h3',{},'步骤 2：填写研究方向并启动'),
        field('执行配置',profileSelect),
        field('研究主题 / 核心科学问题',topicInput),
        field('实验与资源约束（每行一条，可选）',constraintsInput),
        h('div',{class:'grid-two'},field('预算上限 (USD)',budgetInput),field('种子论文 PDF（可选）',filesInput)),
        h('label',{class:'check',style:'margin-bottom:14px'},autoStartCheck,'创建后立即在后台自动推进 Idea → Method → Proposal → Plan'),
        launchBtn
      ),
      statusBox
    ));
  }catch(error){
    replace(host,notice('无法加载快速启动配置：'+error.message,'error'));
  }
}
