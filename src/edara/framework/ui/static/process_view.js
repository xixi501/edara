import {h,replace,button,card,notice,empty,pill,money,short,label} from './dom.js';
import {state} from './state.js';
import {navigate} from './nav.js';
import * as views from './views.js';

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

export async function processView(ctx){
  const bundle=await ctx.get('/reader-bundle');
  const delivery=bundle.delivery_summary||{};
  const host=h('div',{class:'stack','data-testid':'process-view'});

  // Summary strip tailored for humans
  const budget=ctx.data?.budget||{};
  const runMeta=state.runs.find(r=>r.run_id===ctx.run)||{};
  const statusTone=delivery.status==='delivered'?'good':delivery.status==='running'?'blue':delivery.status==='paused'?'warn':'blue';
  host.append(card(
    h('div',{class:'row spread',style:'margin-bottom:10px'},
      h('div',{class:'row'},
        pill(delivery.label||label(delivery.status||'draft'),statusTone),
        delivery.primary_model?h('span',{class:'pill'},`主模型：${delivery.primary_model}`):null,
        runMeta.run_tag?h('span',{class:'pill'},runMeta.run_tag):null
      ),
      h('div',{class:'row'},
        button('📖 返回研究报告',()=>navigate('reader'),{class:'button primary'}),
        button('⚙ 底层运行控制',()=>navigate('runtime'),{class:'button quiet'})
      )
    ),
    h('p',{style:'margin:0 0 12px;font-size:14.5px'},delivery.note||'查看当前课题的检索证据、候选演变、多家族评审意见与运行进度。'),
    h('div',{class:'grid-three'},
      h('div',{class:'dossier-card-item',style:'margin:0'},
        h('div',{class:'eyebrow'},'文献与原子证据'),
        h('strong',{style:'font-size:20px;font-family:var(--font-serif)'},`${delivery.paper_count??runMeta.counts?.papers??0} 篇 / ${delivery.evidence_count??runMeta.counts?.evidence??0} 条`)
      ),
      h('div',{class:'dossier-card-item',style:'margin:0'},
        h('div',{class:'eyebrow'},'执行步数'),
        h('strong',{style:'font-size:20px;font-family:var(--font-serif)'},`${delivery.step_count??runMeta.step_count??0} 步`)
      ),
      h('div',{class:'dossier-card-item',style:'margin:0'},
        h('div',{class:'eyebrow'},'累计模型费用'),
        h('strong',{style:'font-size:20px;font-family:var(--font-serif)'},money(budget.settled_cost_microusd??runMeta.cost_microusd??0))
      )
    )
  ));

  // Sub-tabs: 进度轨迹 / 候选与文献 / 独立评审 / 运行与暂停控制
  let activeTab=state.processTab||'timeline';
  const bodyHost=h('div');
  const tabDefs=[
    ['timeline','研究进度与时间线'],
    ['evidence','候选方向与文献证据'],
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
        const activities=bundle.recent_activity||[];
        const stageIcons={done:'✓',active:'●',reviewing:'◐',pending:'○'};
        const track=h('section',{class:'stage-track'},
          ...(bundle.stages||[]).map(s=>h('button',{
            type:'button',
            class:'stage-step state-'+s.state,
            onclick:()=>{if(s.id==='evidence'){activeTab='evidence';state.processTab='evidence';renderTab();}else navigate('reader');}
          },
            h('span',{class:'stage-dot'},stageIcons[s.state]||'○'),
            h('strong',{},s.label),
            h('small',{},s.qualification||'')
          ))
        );
        const timeline=activities.length
          ? card(
              h('h3',{},'最近推进轨迹（最新 12 步）'),
              h('div',{class:'stack'},...activities.map(act=>h('div',{class:'review-item'},
                h('div',{class:'row spread'},
                  h('div',{class:'row'},
                    h('strong',{},friendlyAction(act.action)),
                    pill(act.status)
                  ),
                  h('span',{class:'muted small'},act.created_at?new Date(act.created_at).toLocaleString():'')
                ),
                act.error?h('p',{class:'small',style:'color:var(--bad);margin:6px 0 0'},act.error):null
              )))
            )
          : empty('尚无推进轨迹','启动研究后，智能体的文献检索、起草与评审步骤将按时间顺序展示在这里。');
        replace(bodyHost,h('div',{class:'stack'},track,timeline));
      }else if(activeTab==='evidence'){
        const node=await views.candidates(ctx);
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
