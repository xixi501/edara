import {commands,state} from './state.js';
export class APIError extends Error {
  constructor(status, data) {const detail=data?.detail ?? data;super(typeof detail==='string'?detail:detail?.message||JSON.stringify(detail));this.status=status;this.code=detail?.code;this.data=data;}
}
export async function request(path, {method='GET',body,signal,...options}={}) {
  const headers = body instanceof FormData ? {} : {'Content-Type':'application/json'};
  if(['GET','HEAD'].includes(method)&&state.round_id&&state.run&&path.startsWith(root(state.run)+'/')){
    const scoped=new URL(path,location.origin);if(!scoped.searchParams.has('round_id'))scoped.searchParams.set('round_id',state.round_id);path=scoped.pathname+scoped.search;
  }
  const response=await fetch(path,{method,headers,signal,cache:'no-store',...options,...(body===undefined?{}:{body:body instanceof FormData?body:JSON.stringify(body)})});
  let data;try{data=await response.json();}catch{throw new APIError(response.status,{message:'服务器没有返回有效 JSON；原页面和草稿已保留。'});}
  if(!response.ok) throw new APIError(response.status,data);
  return data;
}
export async function post(path,body,options={}){
  if(!body?.idempotency_key||path.split('?')[0].endsWith('/preview'))return request(path,{...options,method:'POST',body});
  const key='command:'+path.split('?')[0];
  if(state.inflightCommands.has(key))throw new APIError(409,{code:'command_inflight',message:'原命令仍在等待响应，请勿重复提交。'});
  state.inflightCommands.add(key);
  try{const command=await commands.claim({key,path,body:structuredClone(body),createdAt:new Date().toISOString()});window.dispatchEvent(new CustomEvent('edara:commands'));
    try{const result=await request(path,{...options,method:'POST',body:command.body});await commands.delete(key);return result;}
    catch(error){if(error.status>=400&&error.status<500){await commands.delete(key);throw error;}throw new APIError(0,{code:'command_pending',message:'请求结果尚未确认，原命令已保存。请重放同一命令取回回执。'+(error.message?' '+error.message:'')});}
  }finally{state.inflightCommands.delete(key);window.dispatchEvent(new CustomEvent('edara:commands'));}
}
export const uid = () => 'ui-'+crypto.randomUUID();
export const human = () => ({source:'human',actor:'user',...(state.data?.round_id?{round_id:state.data.round_id}:{})});
export const root = run => '/api/runs/'+encodeURIComponent(run);
export const confirmReopenTrigger = (runId, triggerId, body) =>
  post(root(runId)+'/reopen-triggers/'+encodeURIComponent(triggerId)+'/confirm', body);
export const getDownstreamHandoff = (runId, targetVersion=null) => {
  const qs=targetVersion?'?target_version='+encodeURIComponent(targetVersion):'';
  return request(root(runId)+'/downstream-handoff'+qs);
};
export const postDownstreamFeedback = (runId, body) =>
  post(root(runId)+'/downstream-feedback', body);
export function sameData(left,right){
  if(left===right)return true;
  if(!left||!right||typeof left!=='object'||typeof right!=='object'||Array.isArray(left)!==Array.isArray(right))return false;
  const keys=Object.keys(left);
  return keys.length===Object.keys(right).length&&keys.every(key=>Object.hasOwn(right,key)&&sameData(left[key],right[key]));
}

// A refresh deduplicates its own reads, never reuses a previous authorization.
// Event handlers retained with the DOM keep fresh, route-cancellable reads.
export class PageReads {
  constructor(run,signal,routeSignal,current){this.run=run;this.signal=signal;this.routeSignal=routeSignal;this.current=current;this.cache=new Map();this.values=new Map();this.collecting=true;this.failed=false;}
  get(path,{watch=false,signal}={}){
    const collect=this.collecting;
    if(collect&&this.cache.has(path))return this.cache.get(path);
    const pending=request(root(this.run)+path,{signal:signal||(collect?this.signal:this.routeSignal)}).then(value=>{
      if(this.current()&&(collect||watch))this.values.set(path.split('?')[0],{path,value});
      return value;
    }).catch(error=>{if(collect)this.failed=true;throw error;});
    if(collect)this.cache.set(path,pending);
    return pending;
  }
  async preload(previous){await Promise.allSettled([...previous.values.values()].map(item=>this.get(item.path)));}
  same(previous){return !this.failed&&!previous.failed&&this.values.size===previous.values.size&&[...this.values].every(([key,item])=>sameData(item,previous.values.get(key)));}
  finish(){this.collecting=false;}
}
export class RequestScope {
  constructor(){this.generation=0;this.controller=new AbortController();}
  next(){this.controller.abort();this.controller=new AbortController();this.generation++;return {signal:this.controller.signal,generation:this.generation};}
  current(generation){return generation===this.generation && !this.controller.signal.aborted;}
  stop(){this.controller.abort();this.generation++;}
}
