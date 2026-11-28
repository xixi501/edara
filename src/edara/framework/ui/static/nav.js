import {state,rememberScroll} from './state.js';
export const primaryPages=[
  ['reader','研究方案','📖'],
  ['process','过程与树分支','🧭'],
];
export const settingsPages=[
  ['profiles','模型配置','⚙','profiles-nav'],
  ['batches','批量任务','🗂','pnav-batches'],
  ['resources','资源清单','🧰','pnav-resources'],
];
export const LEGACY_REDIRECTS={
  overview:'timeline',
  candidates:'evidence',
  design:'design',
  reviews:'reviews',
  runtime:'runtime',
};
export function parseRoute(){
  const [path,query='']=location.hash.replace(/^#/,'').split('?');
  const params=new URLSearchParams(query);
  const rawPage=path.replace(/^\//,'')||'reader';
  const redirected=Object.hasOwn(LEGACY_REDIRECTS,rawPage);
  const page=redirected?'process':rawPage;
  const tab=params.get('tab')||(redirected?LEGACY_REDIRECTS[rawPage]:null);
  return {
    page,
    rawPage,
    redirected,
    run:params.get('run'),
    round_id:params.get('round_id'),
    version:params.get('version'),
    citation:params.get('citation'),
    execution:params.get('execution'),
    tab,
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
