export const $ = (selector, root = document) => root.querySelector(selector);
export function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === 'value' || key === 'checked' || key === 'disabled' || key === 'hidden') node[key] = value;
    else if(key==='href'){try{const url=new URL(String(value),window.location.href);if(['http:','https:'].includes(url.protocol))node.setAttribute(key,String(value));}catch{/* Invalid or active URLs are never rendered. */}}
    else node.setAttribute(key, value === true ? '' : String(value));
  }
  for (const child of children.flat(Infinity)) if (child !== null && child !== undefined && child !== false) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  return node;
}
export const replace = (node, ...children) => node.replaceChildren(...children.flat().filter(Boolean));
export const text = value => typeof value === 'string' ? value : JSON.stringify(value ?? '', null, 2);
export const short = value => String(value || '—').length > 24 ? String(value).slice(0, 12) + '…' + String(value).slice(-7) : value || '—';
export const money = value => value === undefined || value === null ? '未提供' : '$' + (Number(value) / 1e6).toFixed(4);
export const labels = {output_blocked:'等待输出契约处理',output_waiting:'原输出待处理',decision_blocked:'决策输出待处理',audit_blocked:'审计输出待处理',action_blocked:'动作输出待处理',eligible:'可进入下一阶段',ineligible:'未满足阶段要求',undetermined:'待独立审核',stale:'版本已失效',legacy_unbound:'历史未绑定',pass:'通过',partial:'部分满足',insufficient:'证据不足',misaligned:'不符合',unavailable:'技术未决',pending:'待完成',complete:'已完成',completed:'已完成',running:'运行中',queued:'已排队',paused:'已暂停',waiting:'等待处理',stopped:'已停止',failed:'失败',draining:'等待在途请求收尾',unknown:'结果未知',outcome_unknown:'结果未知',billing_unknown:'费用待确认',settled:'已结算',response_captured:'响应已保存',dispatching:'调用在途',needs_user_decision:'等待你的决定',needs_resources:'等待资源',preparation_ready:'实验准备已完成，等待执行授权',needs_plan_revision:'等待计划修订',plan_delivered:'完整实验计划已交付',plan_reviewed:'实验计划评审已完成',proposal_reviewed:'方案评审流程已完成',design_ready:'设计已满足交接条件',inconclusive:'尚无结论',direction_abandoned:'方向已放弃',idea:'Idea',method:'Method',proposal:'Proposal',pause:'暂停',resume:'继续',stop:'停止'};
Object.assign(labels,{experiment_plan:'实验计划',result_assessment:'结果评估',study_synthesis:'研究综合',ready:'技术准备就绪',verified:'已独立复算',mismatch:'复算不一致',not_reviewed:'尚未独立评估',succeeded:'执行已完成',cancelled:'执行已取消',irrecoverable:'原执行不可恢复',writing_ready:'材料可交接写作',accepted:'来源审核接受',accepted_with_limits:'来源接受（有限制）',admitted:'已准入',rejected:'已拒绝',supports:'支持',contradicts:'反驳',mixed:'混合关系',candidate_ineligible:'候选尚未满足阶段要求',already_selected:'此版本已经选中',review_configuration_required:'请先配置完整独立审核模型',review_existing_binding_or_revise:'已有审核绑定；请查看原审核或修订内容',historical_version_requires_restore:'历史版本只读，可先预览恢复',source_is_current:'这已经是当前版本',selection_missing:'尚无可撤销的选择',control_not_available:'当前运行状态不允许此操作',cli_resume_required:'此执行需要通过匹配的命令行恢复',inspect:'检查材料',seek_evidence:'检索证据',admit_evidence:'来源准入',assess_evidence:'评估证据',author_artifact:'修订科学版本',review_version:'独立版本审核',select_candidate:'选择候选',request_user_input:'请求用户决定',conclude:'记录结论',delivered:'已交付',in_progress:'进行中',draft:'待启动',waiting_reconciliation:'等待核对',compare_candidates:'候选对比选优',done:'已完成',isolated:'已隔离暂停'});
export const label = value => labels[value] || value || '未提供';
export function pill(value, explicitTone = null) {
  const tone = explicitTone || (
    ['eligible','pass','completed','complete','done','settled','delivered','plan_delivered','plan_reviewed'].includes(value) ? 'good'
    : ['failed','misaligned','ineligible','stopped','isolated'].includes(value) ? 'bad'
    : ['partial','insufficient','unknown','outcome_unknown','billing_unknown','stale','unavailable','paused','waiting','waiting_reconciliation','draining'].includes(value) ? 'warn'
    : 'blue'
  );
  return h('span',{class:'pill ' + tone}, explicitTone ? String(value || '') : label(value));
}
export const button = (name, action, attrs = {}) => h('button',{type:'button',class:'button',...attrs,onclick:event=>{try{Promise.resolve(action(event)).catch(error=>toast(error.message||String(error)));}catch(error){toast(error.message||String(error));}}},name);
export const card = (...children) => h('section',{class:'card'},...children);
export const empty = (title, detail, action = null) => h('div',{class:'empty'},h('div',{class:'empty-icon','aria-hidden':'true'},'◇'),h('h3',{},title),h('p',{},detail),action);
export const notice = (message, kind = '') => h('div',{class:'notice '+kind,role:kind==='error'?'alert':'status'},message);
export function details(title, data) {
  const identity=data&&typeof data==='object'?(data.branch_id||data.version_id||data.attempt_id||data.job_id||data.operation_id||''):'';
  const node=h('details',{class:'disclosure','data-disclosure-key':title+':'+identity},h('summary',{},title));
  let loaded=false;
  node.addEventListener('toggle',()=>{if(node.open&&!loaded){loaded=true;node.append(h('pre',{class:'json-detail'},text(data)));}});
  return node;
}
export function field(title, input, hint = '') { return h('label',{class:'field'},h('span',{class:'field-label'},title),input,hint?h('span',{class:'field-hint'},hint):null); }
export function table(headings, rows) { return h('div',{class:'table-wrap'},h('table',{},h('thead',{},h('tr',{},headings.map(x=>h('th',{scope:'col'},x)))),h('tbody',{},rows.map(row=>h('tr',{},row.map(x=>h('td',{},x))))))); }
let toastTimer;
export function toast(message) { const node=$('#toast');node.textContent=message;node.hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>node.hidden=true,5000); }
let drawerReturn = null;
export function openDrawer(title, content) { drawerReturn=document.activeElement;$('#drawer-title').textContent=title;replace($('#drawer-content'),content);$('#drawer').hidden=false;$('#drawer-backdrop').hidden=false;document.body.classList.add('drawer-open');$('#drawer-close').focus(); }
export function closeDrawer() {$('#drawer').hidden=true;$('#drawer-backdrop').hidden=true;document.body.classList.remove('drawer-open');drawerReturn?.focus?.();}
export function errorView(error, retry) {return notice(h('div',{},h('strong',{},'未能读取最新状态'),h('p',{},error.message || String(error)),retry?button('重试读取',retry):null),'error');}
export function permission(actions, name, identity) { return (actions||[]).find(a=>a.action===name && (!identity || Object.values(a.refs||{}).includes(identity))) || {enabled:false,reason:'此状态没有可用权限',refs:{}}; }
export function actionButton(name, capability, action, attrs={}) { return h('span',{},button(name,action,{disabled:!capability.enabled,title:capability.reason||name,'data-write':'true',...attrs}),!capability.enabled&&capability.reason?h('small',{class:'muted'},' '+(labels[capability.reason]||'暂不可用，请查看详情')):null); }
