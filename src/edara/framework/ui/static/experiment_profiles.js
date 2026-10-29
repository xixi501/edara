import {h,replace,button,field,notice} from './dom.js';

function inputs(value,fields,change){return fields.map(([key,title,type='text'])=>{const input=h('input',{type,value:value[key]??'','aria-label':title});input.oninput=()=>{value[key]=type==='number'?(input.value===''?null:Number(input.value)):['image_id','dependency_environment_id','expires_at','passphrase_env'].includes(key)?input.value||null:input.value;change();};return field(title,input);});}
function listInput(value,key,title,change){const input=h('input',{value:(value[key]||[]).join(', '),'aria-label':title});input.oninput=()=>{value[key]=input.value.split(',').map(v=>v.trim()).filter(Boolean);change();};return field(title,input);}
export function experimentProfileFields(payload,change,models=[]){
  const route=h('select',{'aria-label':'研究推进范围'},
    h('option',{value:''},'按当前任务配置，不扩展研究范围'),
    h('option',{value:'preparation'},'准备当前已授权的 Plan'),
    h('option',{value:'research_plan'},'Topic → 实验计划独立评审通过即停'),
    h('option',{value:'research_preparation'},'Topic → 首条准备完成即停'));
  route.value=payload.authorization_scope==='research_plan'?'research_plan':payload.research_tree?'research_preparation':payload.authorization_scope==='preparation'||payload.preparation?'preparation':'';
  const workflow=h('section',{class:'structured-field','data-testid':'research-completion-scope'},h('h3',{},'研究停止目标'),field('研究推进范围',route),
    notice('到实验计划评审只需要前置研究、计划作者和独立 Reviewer，不要求 Docker 或实现角色。完整链路需配置3个Reviewer槽位，Plan阶段使用其中1个。切换到此范围会清空当前编辑稿的准备与执行授权，已保存版本保留。'));
  const preparation=h('section',{class:'structured-field'},h('h3',{},'自主准备范围'));
  const prepareEnabled=h('input',{type:'checkbox',checked:!!payload.preparation,'aria-label':'配置自主准备范围'}),prepareBody=h('div');
  const renderPreparation=()=>{replace(prepareBody);if(!payload.preparation)return;const value=payload.preparation;
    const publicSources=h('input',{type:'checkbox',checked:value.public_sources!==false,'aria-label':'允许公开来源获取'});publicSources.onchange=()=>{value.public_sources=publicSources.checked;change();};
    prepareBody.append(h('label',{class:'check'},publicSources,'允许公开来源获取'),...inputs(value,[['max_download_bytes','累计下载额度（字节）','number'],['max_storage_bytes','材料存储额度（字节）','number'],['max_item_bytes','单项材料额度（字节）','number'],['timeout_seconds','单次获取时限（秒）','number'],['max_attempts','确认失败后的最多尝试次数','number'],['max_corrections','同一技术问题最多纠正次数','number']],change),listInput(value,'source_hosts','可选来源域名限制（逗号分隔，留空为公开来源）',change));};
  const newPreparation=()=>({schema_version:'experiment-preparation/v1',responsibility_policy:'system-preparation/v1',public_sources:true,max_download_bytes:null,max_storage_bytes:null,max_item_bytes:null,timeout_seconds:60,max_attempts:3,max_corrections:2});
  const preparationScope=()=>{payload.authorization_scope=route.value;if(route.value==='research_preparation')payload.research_tree={protocol:'priority-dfs/v1',completion_target:'preparation_ready'};else delete payload.research_tree;};
  prepareEnabled.onchange=()=>{if(prepareEnabled.checked){if(!route.value)route.value='preparation';payload.preparation=newPreparation();preparationScope();}else{delete payload.preparation;delete payload.research_tree;if(['preparation','research_preparation'].includes(payload.authorization_scope))delete payload.authorization_scope;route.value='';}change();renderPreparation();};
  preparation.append(h('label',{class:'check'},prepareEnabled,'配置自主准备范围'),notice('你提供 API、算力和访问权限；系统细化计划、获取或生成材料、构建环境并完成合成验证。保存配置不启动任务，准备完成后仍等待实验授权。'),prepareBody);renderPreparation();
  const backend=h('section',{class:'structured-field'},h('h3',{},'实验执行环境'));
  const enable=h('input',{type:'checkbox',checked:!!payload.experiment,'aria-label':'配置实验执行环境'}),body=h('div');
  const renderBackend=()=>{replace(body);if(!payload.experiment)return;const config=payload.experiment;config.limits||={};
    body.append(...inputs(config,[['endpoint','Docker 连接地址（本机 socket / pipe 或 ssh://user@host:port）'],['image_id','冻结镜像摘要（准备前可留空）'],['environment_id','环境标识'],['dependency_environment_id','已冻结依赖环境 ID'],['dependency_bytes_limit','依赖容量上限（字节）','number'],['api_version','Docker API 版本'],['timeout_seconds','连接超时（秒）','number'],['cost_per_hour_microusd','整个计算分配每小时费用（microUSD，自有资源填0）','number']],change));
    const ssh=h('input',{type:'checkbox',checked:!!config.ssh,'aria-label':'配置 SSH 连接'});ssh.onchange=()=>{if(ssh.checked)config.ssh={key_file_env:'',host_key:'',remote_root:''};else delete config.ssh;change();renderBackend();};body.append(h('label',{class:'check'},ssh,'配置 SSH 连接'));
    if(config.ssh)body.append(...inputs(config.ssh,[['key_file_env','SSH 私钥文件路径的环境变量名称'],['host_key','已确认的 SSH 主机公钥'],['remote_root','授权远程工作目录'],['passphrase_env','可选私钥口令环境变量名称']],change));
    body.append(listInput(config,'gpu_devices','授权 GPU UUID 或索引（逗号分隔）',change),h('h3',{},'执行容量上限'),...inputs(config.limits,[['cpus','CPU 数量','number'],['memory_bytes','内存上限（字节）','number'],['pids','进程数上限','number'],['timeout_seconds','单次执行时限（秒）','number'],['output_bytes','输出上限（字节）','number']],change));};
  enable.onchange=()=>{payload.experiment=enable.checked?{endpoint:'',image_id:null,environment_id:'unprepared',api_version:'1.56',timeout_seconds:15,cost_per_hour_microusd:null,gpu_devices:[],limits:{cpus:1,memory_bytes:536870912,pids:64,timeout_seconds:120,output_bytes:4194304}}:null;change();renderBackend();};
  backend.append(h('label',{class:'check'},enable,'配置实验执行环境'),notice('这里只做静态校验，不连接主机、不拉取镜像、不执行代码。'),body);renderBackend();
  const grants=h('section',{class:'structured-field'},h('h3',{},'精确资源授权'),notice('此处登记明确的路径或 URL 及内容 hash；保存不读取文件。应用到已授权任务后才能获取，任务不能扩大范围。')),rows=h('div');
  payload.resource_grants||=[];
  const renderGrants=()=>replace(rows,...payload.resource_grants.map((grant,index)=>{const kind=h('select',{'aria-label':'资源类型 '+(index+1)},h('option',{value:'local'},'已登记本地文件'),h('option',{value:'public_http'},'公开 HTTPS 来源'));kind.value=grant.kind;kind.onchange=()=>{grant.kind=kind.value;grant.path=kind.value==='local'?'':null;grant.url=kind.value==='public_http'?'':null;change();renderGrants();};return h('div',{class:'card compact','data-testid':'resource-grant-row'},field('来源类型',kind),...inputs(grant,[[grant.kind==='local'?'path':'url',grant.kind==='local'?'授权本地绝对路径':'授权公开 URL'],['sha256','精确内容 SHA-256'],['max_bytes','最大读取字节','number'],['media_type','媒体类型'],['license_basis','许可依据（公开下载必填）'],['expires_at','到期时间（含时区，可留空）']],change),h('fieldset',{class:'choice-list'},h('legend',{},'允许可见角色'),...['worker','executor','subject','evaluator'].map(role=>{const checked=h('input',{type:'checkbox',checked:(grant.visibility||[]).includes(role),'aria-label':'可见角色 '+role});checked.onchange=()=>{const values=new Set(grant.visibility||[]);checked.checked?values.add(role):values.delete(role);grant.visibility=[...values];change();};return h('label',{class:'check'},checked,role);})),button('移除此资源授权',()=>{payload.resource_grants.splice(index,1);change();renderGrants();}));}));
  grants.append(rows,button('添加资源授权',()=>{payload.resource_grants.push({kind:'local',path:'',url:null,sha256:'',visibility:['executor'],max_bytes:67108864,media_type:'application/octet-stream',gated:false,license_basis:'',expires_at:null});change();renderGrants();},{'data-testid':'add-resource-grant'}));renderGrants();
  const sources=h('section',{class:'structured-field'},h('h3',{},'公开材料与仓库'),notice('可以先登记来源，内容 hash 可留空。登记不下载；准备 Agent 获取后才冻结版本和实际内容。')),sourceRows=h('div');payload.preparation_sources||=[];
  const renderSources=()=>replace(sourceRows,...payload.preparation_sources.map((source,index)=>{const kind=h('select',{'aria-label':'材料来源类型 '+(index+1)},h('option',{value:'public_http'},'公开文件 / 数据集'),h('option',{value:'git'},'Git 源码仓库'));kind.value=source.kind;kind.onchange=()=>{source.kind=kind.value;source.reference=null;change();renderSources();};const reference=h('input',{value:source.reference||'','aria-label':'仓库 ref '+(index+1)});reference.oninput=()=>{source.reference=reference.value||null;change();};const checksum=h('input',{value:source.sha256||'','aria-label':'可选已知 SHA-256 '+(index+1)});checksum.oninput=()=>{source.sha256=checksum.value||null;change();};return h('div',{class:'card compact'},field('来源类型',kind),...inputs(source,[['source_id','材料名称 '+(index+1)],['locator','公开 HTTPS 地址 '+(index+1)],['purpose','材料用途 '+(index+1)]],change),source.kind==='git'?field('仓库 ref（首次获取后固定 commit）',reference):null,field('可选已知 SHA-256',checksum),h('fieldset',{class:'choice-list'},h('legend',{},'材料用途可见角色'),...['worker','executor','subject','evaluator'].map(role=>{const checked=h('input',{type:'checkbox',checked:(source.visibility||[]).includes(role)});checked.onchange=()=>{const values=new Set(source.visibility||[]);checked.checked?values.add(role):values.delete(role);source.visibility=[...values];change();};return h('label',{class:'check'},checked,role);})),button('移除来源',()=>{payload.preparation_sources.splice(index,1);change();renderSources();}));}));sources.append(sourceRows,button('登记公开来源',()=>{payload.preparation_sources.push({source_id:'',kind:'public_http',locator:'',reference:null,sha256:null,purpose:'',visibility:['worker']});change();renderSources();},{'data-testid':'add-preparation-source'}));renderSources();
  const modelNodes=h('fieldset',{class:'choice-list','data-testid':'experiment-model-allowlist'},h('legend',{},'实验协议引用的精确模型版本'),notice('规划阶段只引用模型元信息；实际调用仍需执行授权。服务器从已保存版本解析配置，浏览器不能伪造对应关系。'));
  for(const model of models){const input=h('input',{type:'checkbox',checked:(payload.experiment_model_profiles||[]).includes(model.version_id),'aria-label':'协议模型 '+model.profile_id+' '+model.version_id});input.onchange=()=>{const ids=new Set(payload.experiment_model_profiles||[]);input.checked?ids.add(model.version_id):ids.delete(model.version_id);payload.experiment_model_profiles=[...ids];change();};modelNodes.append(h('label',{class:'check'},input,model.profile_id+' · '+model.version_id));}
  const renderScope=()=>{const planOnly=route.value==='research_plan';prepareEnabled.disabled=planOnly;
    for(const section of [preparation,backend,sources,grants])section.hidden=planOnly;};
  route.onchange=()=>{
    if(route.value==='research_plan'){
      payload.authorization_scope='research_plan';payload.research_tree={protocol:'priority-dfs/v1',completion_target:'plan_reviewed'};
      for(const key of ['preparation','experiment','preparation_sources','preparation_resources'])delete payload[key];
      payload.resource_grants=[];prepareEnabled.checked=false;enable.checked=false;
    }else{
      if(payload.authorization_scope==='research_plan'){delete payload.authorization_scope;delete payload.research_tree;}
      if(route.value){payload.preparation||=newPreparation();prepareEnabled.checked=true;preparationScope();}
      else{delete payload.preparation;delete payload.research_tree;prepareEnabled.checked=false;if(['preparation','research_preparation'].includes(payload.authorization_scope))delete payload.authorization_scope;}
    }
    renderPreparation();renderBackend();renderGrants();payload.preparation_sources||=[];renderSources();renderScope();change();
  };
  renderScope();
  return [workflow,preparation,backend,modelNodes,sources,grants];
}
