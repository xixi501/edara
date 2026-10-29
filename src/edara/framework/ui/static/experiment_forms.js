import {h,replace,button,field,notice,details} from './dom.js';

const copy=value=>structuredClone(value);
const section=(title,...children)=>h('section',{class:'structured-field'},h('h3',{},title),...children);
function scalar(title,value,change,{type='text',options=null,...attrs}={}){
  const control=options?h('select',{'aria-label':title,...attrs},...options.map(item=>h('option',{value:item.value??item},item.label??item))):h(type==='text'?'textarea':'input',{type,value:value??'','aria-label':title,...attrs});
  if(options)control.value=value??'';
  control.addEventListener(options?'change':'input',()=>change(type==='number'?(control.value===''?null:Number(control.value)):control.value));
  return field(title,control);
}
function toggle(title,value,change){const control=h('input',{type:'checkbox',checked:!!value,'aria-label':title});control.onchange=()=>change(control.checked);return h('label',{class:'check'},control,title);}
function records(title,values,create,renderItem,change,testid){const items=copy(values||[]),host=section(title),body=h('div');const publish=()=>change(copy(items));const render=()=>replace(body,...items.map((item,index)=>h('div',{class:'card compact','data-testid':testid+'-row'},...renderItem(item,index,publish,next=>{items[index]=next;publish();}),h('div',{class:'row'},button('上移',()=>{[items[index-1],items[index]]=[items[index],items[index-1]];publish();render();},{disabled:index===0}),button('移除',()=>{items.splice(index,1);publish();render();})))));host.append(body,button('添加'+title,()=>{items.push(create());publish();render();},{'data-testid':'add-'+testid}));render();return host;}

export function structuredObject(title,value,change,depth=0){
  const body=copy(value||{}),host=section(title),rows=h('div');
  const render=()=>replace(rows,...Object.keys(body).map(key=>{
    const item=body[key];let input;
    if(item!==null&&typeof item==='object'&&!Array.isArray(item)&&depth<4)input=structuredObject(key,item,next=>{body[key]=next;change(copy(body));},depth+1);
    else if(Array.isArray(item)&&depth<4)input=records(key,item,()=>'',(entry,index,publish,set)=>[typeof entry==='object'&&entry!==null?structuredObject('条目 '+(index+1),entry,next=>set(next)):scalar('条目 '+(index+1),entry,next=>set(next),{type:typeof entry==='number'?'number':'text'})],next=>{body[key]=next;change(copy(body));},'structured-list');
    else if(typeof item==='boolean')input=toggle(key,item,next=>{body[key]=next;change(copy(body));});
    else if(item!==null&&typeof item==='object')input=notice('此深层结构保留原内容，需由专用工具修订。');
    else input=scalar(key,item,next=>{body[key]=next;change(copy(body));},{type:typeof item==='number'?'number':'text'});
    return h('div',{class:'card compact'},input,button('移除此字段',()=>{delete body[key];change(copy(body));render();}));
  }));
  const name=h('input',{'aria-label':title+' 新字段名',placeholder:'字段名'}),type=h('select',{'aria-label':title+' 新字段类型'},...['文字','数值','开关','列表','结构'].map(x=>h('option',{value:x},x)));
  host.append(rows,h('div',{class:'row'},name,type,button('添加字段',()=>{const key=name.value.trim();if(!key||Object.hasOwn(body,key)||['__proto__','prototype','constructor'].includes(key))return;body[key]=({'文字':'','数值':0,'开关':false,'列表':[],'结构':{}})[type.value];name.value='';change(copy(body));render();})));render();return host;
}

function resultClaims(payload,change,options){const questions=options.questions.map(q=>({value:q.rq_id,label:q.rq_id+' · '+q.question}));const results=(options.experiment.results||[]).map(r=>({value:r.id,label:r.id+' · '+(r.execution_status||'')}));return records('结果论断',payload.claims,()=>({claim_id:'',rq_ids:[],text:'',relation:'not_assessable',result_ids:[],limitations:[]}),
  (claim,index,publish)=>[
    scalar('论断标识 '+(index+1),claim.claim_id,x=>{claim.claim_id=x;publish();}),
    scalar('论断文字 '+(index+1),claim.text,x=>{claim.text=x;publish();}),
    scalar('与研究问题的关系',claim.relation,x=>{claim.relation=x;publish();},{options:[{value:'supports',label:'支持'},{value:'contradicts',label:'反驳'},{value:'bounds',label:'限定边界'},{value:'inconclusive',label:'尚无结论'},{value:'not_assessable',label:'无法评估'}]}),
    options.choices('涉及的研究问题',claim.rq_ids,questions,x=>{claim.rq_ids=x;publish();}),
    options.choices('原始结果引用',claim.result_ids,results,x=>{claim.result_ids=x;publish();}),
    options.lines('论断限制',claim.limitations,x=>{claim.limitations=x;publish();})
  ],x=>change('claims',x),'result-claim');}

export function experimentFields(payload,change,{choices,lines,questions=[],experiment={},models=[],artifacts=[]}={}){
  const patch=key=>value=>change(key,value),rqs=questions.map(q=>({value:q.rq_id,label:q.rq_id+' · '+q.question}));
  const common=section('精确研究绑定',details('冻结的父版本与授权',{proposal_version_id:payload.proposal_version_id,plan_version_id:payload.plan_version_id,mandate_version:payload.mandate_version}),choices('必答研究问题',payload.rq_ids,rqs,patch('rq_ids'),{'data-testid':'edit-rq_ids'}));
  if(Object.hasOwn(payload,'analysis')&&Object.hasOwn(payload,'protocol')){
    const analysis=copy(payload.analysis),updateAnalysis=(key,value)=>{analysis[key]=value;change('analysis',copy(analysis));};
    const modelOptions=[{value:'',label:'选择已保存的模型版本'},...models.map(m=>({value:m.version_id,label:m.profile_id+' · '+m.payload.model}))];
    const available=(experiment.resources||[]).map(r=>({value:r.resource_id,label:r.resource_id+' · '+r.media_type}));
    return [common,
      section('目的与假说',scalar('实验用途',payload.purpose,patch('purpose'),{options:[{value:'feasibility',label:'可行性'},{value:'exploratory',label:'探索性'},{value:'confirmatory',label:'验证性'}],'data-testid':'edit-purpose'}),
        scalar('研究目标',payload.objective,patch('objective'),{'data-testid':'edit-objective'}),scalar('待检验假说',payload.hypothesis,patch('hypothesis'),{'data-testid':'edit-hypothesis'}),lines('其他可能解释',payload.alternative_explanations,patch('alternative_explanations')),scalar('反证条件',payload.falsification,patch('falsification'))),
      section('取样、条件与随机化',lines('实验条件',payload.conditions,patch('conditions')),scalar('独立分析单位',payload.independent_unit,patch('independent_unit')),scalar('取样方案',payload.sampling_plan,patch('sampling_plan')),scalar('样本量依据',payload.sample_size_rationale,patch('sample_size_rationale')),lines('预先声明的单位',payload.units,patch('units')),scalar('随机化方法',payload.randomization,patch('randomization')),
        records('随机种子',payload.seeds,()=>0,(item,index,publish,set)=>[scalar('种子 '+(index+1),item,set,{type:'number'})],patch('seeds'),'seed')),
      records('实验协议节点',payload.protocol,()=>({node_id:'',kind:'compute',purpose:'',profile_version:null,max_calls:0}),
        (node,index,publish)=>[scalar('节点标识 '+(index+1),node.node_id,x=>{node.node_id=x;publish();}),scalar('节点类型',node.kind,x=>{node.kind=x;publish();},{options:[{value:'compute',label:'计算'},{value:'model',label:'模型调用'}]}),scalar('节点目的',node.purpose,x=>{node.purpose=x;publish();}),scalar('精确模型版本',node.profile_version,x=>{node.profile_version=x||null;publish();},{options:[...modelOptions,...(node.profile_version&&!modelOptions.some(x=>x.value===node.profile_version)?[{value:node.profile_version,label:node.profile_version}]:[])]}),scalar('最多调用次数',node.max_calls,x=>{node.max_calls=x;publish();},{type:'number',min:0})],patch('protocol'),'protocol-node'),
      records('数据资源',payload.data,()=>({resource_id:'',content_hash:'',consumer:'executor',purpose:''}),
        (resource,index,publish)=>[scalar('资源 '+(index+1),resource.resource_id,id=>{resource.resource_id=id;const selected=experiment.resources?.find(x=>x.resource_id===id);if(selected)resource.content_hash=selected.sha256;publish();},{options:[{value:'',label:'选择已准备的资源'},...available,...(resource.resource_id&&!available.some(x=>x.value===resource.resource_id)?[{value:resource.resource_id,label:resource.resource_id}]:[])]}),h('p',{class:'mono'},resource.content_hash),scalar('可见消费者',resource.consumer,x=>{resource.consumer=x;publish();},{options:['executor','subject','evaluator']}),scalar('资源用途',resource.purpose,x=>{resource.purpose=x;publish();})],patch('data'),'plan-resource'),
      section('预先声明的分析',scalar('估计对象',analysis.estimand,x=>updateAnalysis('estimand',x)),lines('指标',analysis.metrics,x=>updateAnalysis('metrics',x)),scalar('分析独立单位',analysis.independent_unit,x=>updateAnalysis('independent_unit',x)),scalar('聚合规则',analysis.aggregation,x=>updateAnalysis('aggregation',x)),scalar('缺失值规则',analysis.missing_rule,x=>updateAnalysis('missing_rule',x),{options:['error','exclude_unit','report']}),lines('排除规则',analysis.exclusion_rules,x=>updateAnalysis('exclusion_rules',x)),scalar('不确定性方法',analysis.uncertainty_method,x=>updateAnalysis('uncertainty_method',x)),lines('解释规则',analysis.interpretation_rules,x=>updateAnalysis('interpretation_rules',x)),scalar('复算容差',analysis.tolerance,x=>updateAnalysis('tolerance',x),{type:'number',min:0,max:0.01,step:'any'}),toggle('分析已受结果启发',analysis.result_informed,x=>updateAnalysis('result_informed',x)),choices('分析已接触的结果',analysis.exposed_result_ids,(experiment.results||[]).map(r=>({value:r.id,label:r.id})),x=>updateAnalysis('exposed_result_ids',x))),
      structuredObject('资源需求（声明，不授予权限）',payload.resource_requirements,patch('resource_requirements')),
      section('停止与解释边界',lines('停止条件',payload.stop_conditions,patch('stop_conditions')),lines('决策规则',payload.decision_rules,patch('decision_rules')),lines('限制',payload.limitations,patch('limitations')),toggle('设计已受结果启发',payload.result_informed,patch('result_informed')),choices('设计已接触的结果',payload.exposed_result_ids,(experiment.results||[]).map(r=>({value:r.id,label:r.id})),patch('exposed_result_ids')),notice('探索性与结果知情设计不会因编辑标签变成预注册验证。'))
    ];
  }
  const resultOptions=(experiment.results||[]).map(r=>({value:r.id,label:r.id})),analysisOptions=(experiment.analyses||[]).map(a=>({value:a.id,label:a.id+' · '+(a.verification_status||'')}));
  const output=[common,resultClaims(payload,change,{choices,lines,questions,experiment})];
  if(Object.hasOwn(payload,'analysis_ids'))output.push(choices('结果引用',payload.result_ids,resultOptions,patch('result_ids')),choices('分析与独立复算引用',payload.analysis_ids,analysisOptions,patch('analysis_ids')),lines('偏离计划之处',payload.deviations,patch('deviations')),scalar('建议的下一步',payload.recommended_action,patch('recommended_action'),{options:['revise_plan','revise_method','revise_proposal','seek_evidence','switch_candidate','conclude','synthesize_study']}));
  if(Object.hasOwn(payload,'assessment_version_ids'))output.push(choices('精确结果评估版本',payload.assessment_version_ids,artifacts.filter(a=>a.kind==='result_assessment').map(a=>({value:a.version_id,label:a.version_id})),patch('assessment_version_ids')),choices('实验记录',payload.experiment_ids,(experiment.experiments||[]).map(e=>({value:e.id,label:e.id})),patch('experiment_ids')),
    records('披露事项',payload.disclosures,()=>({}), (item,index,publish)=>[structuredObject('披露 '+(index+1),item,next=>{Object.keys(item).forEach(k=>delete item[k]);Object.assign(item,next);publish();})],patch('disclosures'),'disclosure'),
    records('图表声明',payload.figures,()=>({}), (item,index,publish)=>[structuredObject('图表 '+(index+1),item,next=>{Object.keys(item).forEach(k=>delete item[k]);Object.assign(item,next);publish();})],patch('figures'),'figure'),scalar('可复现性说明',payload.reproducibility,patch('reproducibility')));
  output.push(lines('限制',payload.limitations,patch('limitations')),lines('仍未解决',payload.unresolved,patch('unresolved')));return output;
}
