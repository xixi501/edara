"""Public GitHub/HF discovery; candidates are evidence, never execution authority."""
import base64
import hashlib
import re
from pathlib import PurePosixPath
from urllib.parse import quote, urlencode

from .resource_fetch import ResourceUnavailable
from .store_v2 import StateStoreError


def repo_id(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)?',value):
        raise StateStoreError('Invalid public repository identity.')
    return value


def revision(value):
    if not isinstance(value,str) or not re.fullmatch(r'[0-9a-f]{40,64}',value):
        raise ResourceUnavailable('Source did not provide an immutable full revision.')
    return value


def file_path(value):
    from .container_execution import relative_file
    relative_file(value)
    return value


def search(fetch,queries):
    candidates=[];failures=[]
    if not isinstance(queries,list) or not 1<=len(queries)<=4:
        raise StateStoreError('Discovery requires one to four explicit queries.')
    for query in queries:
        if set(query)!={'source','query'} or not isinstance(query['query'],str) or not 1<=len(query['query'])<=256:
            raise StateStoreError('Invalid resource search query.')
        source=query['source'];limit=fetch.config['max_search_results']
        try:
            if source=='github':
                body,_=fetch.json(source,'https://api.github.com/search/repositories?'+urlencode(
                    {'q':query['query'],'per_page':limit}))
                rows=body['items']
                for item in rows:
                    rid=repo_id(item['full_name'])
                    candidates.append(dict(candidate_id=source+':'+rid,source=source,repo=rid,
                        description=item.get('description') or '',license=item.get('license'),
                        default_branch=item['default_branch'],query=query['query']))
                if body.get('incomplete_results'):failures.append(dict(query=query,error='incomplete_search_results'))
            elif source=='huggingface':
                body,_=fetch.json(source,'https://huggingface.co/api/datasets?'+urlencode(
                    {'search':query['query'],'limit':limit,'full':'true'}))
                for item in body:
                    rid=repo_id(item['id'])
                    candidates.append(dict(candidate_id=source+':'+rid,source=source,repo=rid,
                        description=item.get('description') or '',license=(item.get('cardData') or {}).get('license'),
                        default_branch='main',query=query['query'],gated=item.get('gated',False),
                        private=item.get('private',False)))
            else:raise StateStoreError('Unregistered dataset source.')
        except ResourceUnavailable as error:
            failures.append(dict(query=query,error=str(error),evidence=error.evidence.get('sha256')))
    unique={c['candidate_id']:c for c in candidates}
    return dict(candidates=list(unique.values()),failures=failures)


def _document(raw,path):
    # Full bytes are retained by ResourceFetch. The visible excerpt identifies
    # its exact range; it never pretends to be the whole document.
    text=raw.decode('utf-8',errors='replace')
    return dict(path=path,sha256=hashlib.sha256(raw).hexdigest(),size_bytes=len(raw),
                text=text[:24000],characters=len(text),excerpt_end=min(len(text),24000))


def eligible(inspection):
    """A readable repository is not necessarily a selectable data source."""
    return bool(inspection['files'] and inspection['documents'] and inspection['usage_conditions'])


def inspect(fetch,candidate):
    source=candidate['source'];rid=repo_id(candidate['repo']);docs=[];notes=[];card=None
    if source=='github':
        base='https://api.github.com/repos/'+rid
        commit,_=fetch.json(source,base+'/commits/'+quote(candidate['default_branch'],safe=''))
        rev=revision(commit['sha'])
        tree,_=fetch.json(source,base+'/git/trees/'+rev+'?recursive=1')
        if tree.get('truncated'):raise ResourceUnavailable('GitHub file tree was truncated; no complete candidate manifest.')
        rows=[i for i in tree['tree'] if i['type']=='blob']
        for doc in ('README.md','LICENSE','LICENSE.md'):
            matches=[i for i in rows if i['path'].lower()==doc.lower()]
            if not matches:continue
            name=matches[0]['path']
            raw,_=fetch.get(source,'https://raw.githubusercontent.com/'+rid+'/'+rev+'/'+quote(name,safe='/'),
                            accept='text/plain')
            docs.append(_document(raw,name))
        files=[dict(path=file_path(i['path']),size_bytes=i.get('size'),blob_id=i['sha'],sha256=None)
               for i in rows if PurePosixPath(i['path']).suffix.lower().lstrip('.') in fetch.config['formats']]
    elif source=='huggingface':
        base='https://huggingface.co/api/datasets/'+rid
        info,_=fetch.json(source,base)
        if info.get('private') or info.get('gated'):
            raise ResourceUnavailable('Dataset requires authentication or gated access.')
        rev=revision(info['sha'])
        card=info.get('cardData') or {}
        tree,record=fetch.json(source,base+'/tree/'+rev+'?'+urlencode({'recursive':'true','expand':'true','limit':100}))
        # A bounded tree is an explicit view; omitted files cannot be selected.
        if len(tree)>=100:notes.append('file_listing_bounded_to_first_100_entries')
        rows=[i for i in tree if i['type']=='file']
        for name in ('README.md','LICENSE','LICENSE.md'):
            if not any(i['path']==name for i in rows):continue
            raw,_=fetch.get(source,'https://huggingface.co/datasets/'+rid+'/resolve/'+rev+'/'+name,accept='text/plain')
            docs.append(_document(raw,name))
        files=[dict(path=file_path(i['path']),size_bytes=i.get('size'),blob_id=i.get('oid'),
                    sha256=(i.get('lfs') or {}).get('oid'))
               for i in rows if PurePosixPath(i['path']).suffix.lower().lstrip('.') in fetch.config['formats']]
    else:raise StateStoreError('Unknown dataset inspection adapter.')
    files=[f for f in files if f['size_bytes'] is None or f['size_bytes']<=fetch.config['max_file_bytes']]
    return dict(candidate=candidate,revision=rev,documents=docs,files=files,notes=notes,card_data=card,
                usable=bool(files),usage_conditions=(card or {}).get('license') or candidate.get('license'))


def download_url(inspection,path):
    path=file_path(path);candidate=inspection['candidate'];rid=repo_id(candidate['repo'])
    rev=revision(inspection['revision'])
    if not any(f['path']==path for f in inspection['files']):
        raise StateStoreError('Selected file is outside its inspected immutable manifest.')
    if candidate['source']=='github':return 'https://raw.githubusercontent.com/'+rid+'/'+rev+'/'+quote(path,safe='/')
    return 'https://huggingface.co/datasets/'+rid+'/resolve/'+rev+'/'+quote(path,safe='/')
