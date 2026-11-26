import {h,card,field,notice,button,details,replace,openDrawer,closeDrawer,toast,short,money} from './dom.js';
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
