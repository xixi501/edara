import {state,rememberScroll} from './state.js';
export const primaryPages=[
  ['reader','研究报告','📖'],
  ['process','研究过程与证据','🧭'],
  ['profiles','模型配置','⚙'],
];
export const pages=[
  ['overview','概览'],
  ['reader','成果阅读'],
  ['candidates','候选与证据'],
  ['design','方案'],
  ['reviews','审核'],
  ['runtime','运行'],
  ['batches','批次'],
];
export const AUDIT_PAGES=new Set(['overview','candidates','design','reviews','runtime','batches','resources']);
export function parseRoute(){
  const [path,query='']=location.hash.replace(/^#/,'').split('?');
  const params=new URLSearchParams(query);
  const rawPage=path.replace(/^\//,'');
  return {
    page:rawPage||'reader',
    run:params.get('run'),
    round_id:params.get('round_id'),
    version:params.get('version'),
    citation:params.get('citation'),
    execution:params.get('execution'),
    tab:params.get('tab'),
    scroll:params.has('scroll')?Math.max(0,Number(params.get('scroll'))||0):null,
  };
}
export function navigate(page,extras={},replace=false){
  rememberScroll();
  const params=new URLSearchParams();
  const values={run:state.run,round_id:state.round_id,...extras};
  if(extras.run&&extras.run!==state.run&&!Object.hasOwn(extras,'round_id'))values.round_id=null;
  for(const [key,value]of Object.entries(values)){
    if(value!==null&&value!==undefined&&value!=='')params.set(key,value);
  }
  const hash='#/'+page+(params.size?'?'+params:'');
  if(replace){
    history.replaceState(null,'',hash);
    window.dispatchEvent(new HashChangeEvent('hashchange'));
  }else if(location.hash===hash){
    window.dispatchEvent(new HashChangeEvent('hashchange'));
  }else{
    location.hash=hash;
  }
}
