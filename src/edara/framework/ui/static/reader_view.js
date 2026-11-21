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

export async function readerView(ctx){
  const bundle=await ctx.get('/reader-bundle');
  const host=h('div',{'data-testid':'reader-view'});

  // 1. 5-Stage Visual Progress Track
  const stageIcons={done:'✓',active:'●',reviewing:'◐',pending:'○'};
  const track=h('section',{class:'stage-track','data-testid':'stage-progress-track'},
    ...(bundle.stages||[]).map(s=>h('button',{
      type:'button',
      class:'stage-step state-'+s.state,
      onclick:()=>{if(s.id==='evidence')navigate('candidates');else if(s.version_id){selectedStage=s.id;renderStageCard();}},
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

  // Export toolbar
  const chain=bundle.chain||{};
  const availableStages=['experiment_plan','proposal','method','idea'].filter(k=>chain[k]);
  let selectedStage=availableStages[0]||null;

  const toolbar=h('div',{class:'reader-toolbar card compact'},
    h('div',{class:'row'},
      h('span',{class:'eyebrow',style:'margin:0 6px 0 0'},'成果导出与下游联调'),
      button('⬇ 下载 Markdown 报告',()=>{
        const slug=(bundle.topic_title||'edara-report').replace(/[^a-z0-9\u4e00-\u9fa5_-]+/gi,'_').slice(0,50);
        downloadText(`${slug}.md`,bundle.markdown_report);
        toast('已下载完整 Markdown 研究报告');
      },{class:'button primary','data-testid':'download-markdown-report'}),
      button('📋 复制全文',async()=>{
        try{await navigator.clipboard.writeText(bundle.markdown_report);toast('已复制 Markdown 报告到剪贴板');}
        catch{toast('当前浏览器环境不支持自动复制，请使用下载按钮');}
      },{class:'button'}),
      button('⬇ 导出下游实验 JSON 契约',()=>{
        downloadText(`edara-handoff-${bundle.run_id}.json`,JSON.stringify(bundle.downstream_contract,null,2),'application/json;charset=utf-8');
        toast('已导出下游实验系统联调 JSON 契约');
      },{class:'button','data-testid':'download-downstream-json'}),
      h('a',{class:'button quiet',href:root(ctx.run)+'/research-delivery?format=html'+(state.round_id?'&round_id='+encodeURIComponent(state.round_id):''),target:'_blank',rel:'noopener'},'HTML 归档视图 ↗')
    )
  );
  host.append(toolbar);

  // Topic Contract Summary Card
  const contractPayload=bundle.topic_contract?.payload;
  if(contractPayload){
    const rqs=contractPayload.questions||(contractPayload.rq_ids||[]).map((id,i)=>({rq_id:id,question:(contractPayload.research_questions||[])[i]||''}));
    host.append(h('section',{class:'card reader-contract'},
      h('div',{class:'eyebrow'},'研究问题与边界契约 (Topic Contract)'),
      h('h2',{style:'margin-bottom:10px'},bundle.topic_title),
      rqs.length?h('ul',{class:'reader-list'},...rqs.map(q=>h('li',{},h('code',{},q.rq_id),' ',q.question))):null,
      (contractPayload.user_constraints?.length||contractPayload.out_of_scope?.length)?h('div',{class:'row muted small',style:'margin-top:8px'},
        contractPayload.user_constraints?.length?h('span',{},'约束：'+contractPayload.user_constraints.join('；')):null,
        contractPayload.out_of_scope?.length?h('span',{},'排除：'+contractPayload.out_of_scope.join('；')):null
      ):null
    ));
  }

  const stageHost=h('div');
  host.append(stageHost);

  function renderStageCard(){
    replace(stageHost);
    if(!selectedStage){
      if(bundle.legacy_proposal){
        stageHost.append(h('article',{class:'reader-article card'},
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

    const tabs=h('div',{class:'subnav'},
      ...availableStages.map(k=>button(
        chain[k].label,
        ()=>{selectedStage=k;renderStageCard();},
        {class:selectedStage===k?'active':'','data-testid':'reader-tab-'+k}
      ))
    );
    const item=chain[selectedStage];
    const evMap=bundle.evidence_map||{};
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

  renderStageCard();

  // Evidence quick gallery if evidence exists
  const evEntries=Object.values(bundle.evidence_map||{}).slice(0,12);
  if(evEntries.length){
    host.append(h('details',{class:'disclosure'},
      h('summary',{},`已入库核验证据速览 (${evEntries.length} 条)`),
      h('div',{class:'grid-two',style:'margin-top:12px'},...evEntries.map(ev=>card(
        h('div',{class:'row spread'},h('strong',{class:'small'},ev.paper_title),h('code',{},short(ev.evidence_id))),
        h('p',{class:'small'},ev.claim),
        button('查看原文高亮摘录',()=>openInstantCitation(ev.evidence_id,bundle.evidence_map),{class:'evidence-link'})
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
        const res=await post('/api/quick-setup/apply',{
          preset_id:presetSelect.value,
          profile_name:`preset-${presetSelect.value}`,
          custom_base_url:customUrl.value.trim()||null,
          custom_primary_model:customModel.value.trim()||null,
          credential_env:chosen?.credential_env||null,
          session_api_key:sessionKey.value.trim()||null,
          completion_target:'plan_reviewed',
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
