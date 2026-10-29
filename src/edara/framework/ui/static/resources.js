import {h,button,notice,details,table,short} from './dom.js';
import {request} from './api.js';
import {editModel,profileForm} from './profiles.js';
import {experimentProfileFields} from './experiment_profiles.js';

function editResourceConfiguration(record,models,writable,onSaved){
  const payload=record?structuredClone(record.payload):{mode:'live',roles:{},settings:{}};
  profileForm('资源登记 · 不启动任务','/api/execution-profiles',record,payload,
    change=>[notice('只登记可用模型、计算环境和材料来源。无需先创建课题，也无需配置实验 Agent。保存不会连接主机、下载材料或启动任务。'),...experimentProfileFields(payload,change,models)],writable,onSaved);
}

export async function resourcesView(ctx){
  const [catalog,models,profiles]=await Promise.all([
    request('/api/resource-inventory',{signal:ctx.signal}),request('/api/model-profiles',{signal:ctx.signal}),
    request('/api/execution-profiles',{signal:ctx.signal})]);
  const panel=h('div',{'data-testid':'global-resources-page'},notice('先登记你已有的 API、GPU／计算环境和材料。系统在获得阶段授权后读取清单；资源不足会提出具体申请。'));
  panel.append(h('div',{class:'section-head'},h('h2',{},'初始资源'),
    button('添加模型 API',()=>editModel(null,models.writable,ctx.refresh),{class:'button primary',disabled:!models.writable,'data-testid':'register-resource-model'}),
    button('登记计算与材料',()=>editResourceConfiguration(null,models.profiles||[],profiles.writable,ctx.refresh),{disabled:!profiles.writable,'data-testid':'register-resource-configuration'})));
  const kinds={model:'模型 API',compute:'计算环境',material:'数据 / 源码',environment:'已构建环境'};
  if(catalog.entries?.length)panel.append(table(['名称','资源类别','准备状态'],catalog.entries.map(item=>[
    h('span',{},item.label||item.model||short(item.id),h('small',{class:'muted'},' '+short(item.id))),kinds[item.kind]||item.kind,
    item.status==='registered_source'?'已登记，尚未获取':item.verification==='verified'?'已验证':item.available?'已配置，尚未验证连接':'待配置或不可用'
  ])));
  else panel.append(notice('尚未登记资源；可以先添加一个模型 API，或登记已有 GPU 主机和数据来源。'));
  panel.append(h('h3',{},'模型资源'));
  for(const model of (models.profiles||[]).filter(item=>item.current))panel.append(h('section',{class:'card compact'},
    h('strong',{},model.profile_id+' · '+model.payload.model),h('p',{class:'muted'},'凭据：'+model.payload.credential_env+'（仅引用）'),
    button('编辑模型资源',()=>editModel(model,models.writable,ctx.refresh),{disabled:!models.writable}),
    details('能力与价格声明',{能力:{context_window:model.payload.context_window,max_output_tokens:model.payload.max_output_tokens},价格:model.payload.pricing,校验:model.validation})));
  panel.append(h('h3',{},'计算与材料配置'));
  for(const profile of (profiles.profiles||[]).filter(item=>item.current))panel.append(h('section',{class:'card compact'},
    h('strong',{},profile.profile_id),h('p',{class:'muted'},short(profile.version_id)),
    button('编辑资源配置',()=>editResourceConfiguration(profile,models.profiles||[],profiles.writable,ctx.refresh),{disabled:!profiles.writable}),
    details('资源登记摘要',{计算连接:profile.payload.experiment?.endpoint||'未配置',GPU:profile.payload.experiment?.gpu_devices||[],
      模型版本:profile.payload.experiment_model_profiles||[],公开来源:profile.payload.preparation_sources||[],
      准备额度:profile.payload.preparation||'未配置'})));
  return panel;
}
