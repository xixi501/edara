export const state={
  runs:[],
  run:null,
  round_id:null,
  page:'reader',
  version:null,
  citation:null,
  data:null,
  editor:null,
  compare:new Set(),
  pendingControls:new Map(),
  viewEpoch:0,
  refresh:null,
  refreshRuns:null,
  stale:false,
  lastLoadedAt:null,
  inflightCommands:new Set(),
  capabilities:{},
  readOnly:false,
  autoTranslatedRuns:new Set(),
  translatingRuns:new Set(),
  topicQuery:'',
  topicFilter:'all',
};
let dbPromise;
function database(){
  if(!dbPromise) dbPromise=new Promise((resolve,reject)=>{const req=indexedDB.open('edara-workbench',2);req.onupgradeneeded=()=>{for(const name of ['drafts','commands'])if(!req.result.objectStoreNames.contains(name))req.result.createObjectStore(name,{keyPath:'key'});};req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);});
  return dbPromise;
}
async function transaction(mode,operation,name='drafts'){const db=await database();return new Promise((resolve,reject)=>{const tx=db.transaction(name,mode);const req=operation(tx.objectStore(name));let result;req.onsuccess=()=>result=req.result;tx.oncomplete=()=>resolve(result);tx.onerror=()=>reject(tx.error);tx.onabort=()=>reject(tx.error||new Error('本地持久记录保存中断'));});}
export const drafts={get:key=>transaction('readonly',s=>s.get(key)),put:value=>transaction('readwrite',s=>s.put({...value,updatedAt:new Date().toISOString()})),delete:key=>transaction('readwrite',s=>s.delete(key)),all:()=>transaction('readonly',s=>s.getAll())};
async function claimCommand(command){const db=await database();return new Promise((resolve,reject)=>{const tx=db.transaction('commands','readwrite'),store=tx.objectStore('commands'),get=store.get(command.key);let result,error;get.onsuccess=()=>{const old=get.result;if(old&&(old.path!==command.path||JSON.stringify(old.body)!==JSON.stringify(command.body))){error=Object.assign(new Error('此资源仍有待确认命令；请重放原命令，不能换请求再次提交。'),{status:409,code:'pending_command'});tx.abort();return;}result=old||command;if(!old)store.put(command);};tx.oncomplete=()=>resolve(result);tx.onabort=()=>reject(error||tx.error);tx.onerror=()=>reject(error||tx.error);});}
export const commands={get:key=>transaction('readonly',s=>s.get(key),'commands'),claim:claimCommand,delete:key=>transaction('readwrite',s=>s.delete(key),'commands'),all:()=>transaction('readonly',s=>s.getAll(),'commands')};
export const readScopeKey=run=>{const identity=state.data?.round_id||state.round_id;return run+(identity&&identity!=='legacy'?':'+identity:'');};
export const draftKey=(run,artifact)=>readScopeKey(run)+':'+artifact;
export function isEditing(){return !!state.editor?.dirty;}
export function readPosition(run){try{return JSON.parse(localStorage.getItem('edara:reading:'+readScopeKey(run))||'null');}catch{return null;}}
export function rememberReading(run,page,version){if(!run||!version?.version_id)return;state.readingVersion={version_id:version.version_id,title:version.payload?.title||version.kind,kind:version.kind,revision_number:version.revision_number};try{localStorage.setItem('edara:reading:'+readScopeKey(run),JSON.stringify({page,version:version.version_id,title:state.readingVersion.title,scroll:window.scrollY}));}catch{/* Reading positions do not control scientific writes. */}}
export function rememberScroll(){try{const key=readScopeKey(state.run)+':'+state.page;sessionStorage.setItem('scroll:'+key,String(window.scrollY));if(state.readingVersion&&['design','reviews'].includes(state.page))rememberReading(state.run,state.page,{...state.readingVersion,payload:{title:state.readingVersion.title}});}catch{/* Optional reading position storage may be unavailable. */}}
export function restoreScroll(){window.scrollTo(0,Number(sessionStorage.getItem('scroll:'+readScopeKey(state.run)+':'+state.page)||0));}
