"""Lossless, readable tables and exact text references for complete JSON inputs."""
from collections import Counter
from functools import lru_cache
import json
import re
from .contracts import canonical_json_bytes
from .store_v2 import StateStoreError

FORMAT = 'edara.context-structured/v1'
WIRE_ENCODING = 'utf8-structured/v1'
INSTRUCTION = ('Restore complete JSON before using it. In text_parts, concatenate strings literally and '
    'replace integer parts with phrases[index]. Then replace string_ref with strings[index]. '
    'For each table_rows row, make an object using table_columns in order; the table represents a list. '
    'literal_text_parts and literal_table_object restore literal objects from key/value pairs. '
    'Every original field and complete text is retained exactly; these references are not summaries.')


def _bytes(value):
    return canonical_json_bytes(value).strip()


def _strings(value):
    if isinstance(value,str):
        yield value
    elif isinstance(value,dict):
        for child in value.values():yield from _strings(child)
    elif isinstance(value,list):
        for child in value:yield from _strings(child)


def _tables(body):
    counts=Counter(_strings(body))
    strings=sorted(text for text,n in counts.items() if n>1 and
        (len(text.encode('utf-8'))+2)*(n-1)>18*n+12)
    indices={text:index for index,text in enumerate(strings)}
    def encode(value):
        if isinstance(value,str) and value in indices:return {'string_ref':indices[value]}
        if isinstance(value,list):
            rows=[encode(child) for child in value]
            if len(value)>1 and all(isinstance(child,dict) and set(child)==set(value[0]) for child in value):
                columns=sorted(value[0])
                table=dict(table_columns=columns,table_rows=[[encode(row[key]) for key in columns] for row in value])
                if len(_bytes(table))<len(_bytes(rows)):return table
            return rows
        if isinstance(value,dict):
            if set(value) in ({'string_ref'},{'table_columns','table_rows'},{'literal_table_object'}):
                return {'literal_table_object':[[key,encode(child)] for key,child in value.items()]}
            return {key:encode(child) for key,child in value.items()}
        return value
    return dict(strings=strings,body=encode(body))


def _phrases(material):
    fragments=list(_strings(material));phrases=[]
    for _ in range(64):
        counts=Counter()
        for text in fragments:
            tokens=list(re.finditer(r'\S+\s*',text))
            for length in (2,4,8,16,32,64,128):
                for first in range(len(tokens)-length+1):
                    phrase=text[tokens[first].start():tokens[first+length-1].end()]
                    if len(phrase)>=20:counts[phrase]+=1
        candidates=sorted(((len(phrase.encode('utf-8'))*(count-1)-4*count-32,phrase)
            for phrase,count in counts.items() if count>=2),reverse=True)
        selected=None
        for gain,phrase in candidates:
            if gain<=0:break
            count=sum(text.count(phrase) for text in fragments)
            if count>=2 and len(phrase.encode('utf-8'))*(count-1)-4*count-32>0:
                selected=phrase;break
        if selected is None:break
        phrases.append(selected)
        fragments=[part for text in fragments for part in text.split(selected) if part]
    def encode_text(text):
        parts=[text]
        for index,phrase in enumerate(phrases):
            result=[]
            for part in parts:
                if type(part)is int:result.append(part);continue
                for offset,piece in enumerate(part.split(phrase)):
                    if offset:result.append(index)
                    if piece:result.append(piece)
            parts=result
        return text if parts==[text] else {'text_parts':parts}
    def encode(value):
        if isinstance(value,str):return encode_text(value)
        if isinstance(value,list):return [encode(child) for child in value]
        if isinstance(value,dict):
            if set(value) in ({'text_parts'},{'literal_text_parts'}):
                return {'literal_text_parts':[[key,encode(child)] for key,child in value.items()]}
            return {key:encode(child) for key,child in value.items()}
        return value
    return phrases,encode(material)


@lru_cache(maxsize=1024)
def _render(raw):
    body=json.loads(raw)
    material=_tables(body)
    # Even with no selected phrases, literal text markers need their exact escape.
    phrases,encoded=_phrases(material)
    packed=dict(format=FORMAT,instruction=INSTRUCTION,phrases=phrases,**encoded)
    return _bytes(packed).decode()


def render(body):
    return _render(_bytes(body))


def expand(value):
    if (not isinstance(value,dict) or set(value)!={'format','instruction','phrases','strings','body'}
            or value['format']!=FORMAT or value['instruction']!=INSTRUCTION
            or not isinstance(value['phrases'],list) or any(not isinstance(p,str) or not p for p in value['phrases'])):
        raise StateStoreError('Structured context envelope differs.')
    phrases=value['phrases']
    def pairs(rows,decode):
        if (not isinstance(rows,list) or any(not isinstance(row,list) or len(row)!=2 or not isinstance(row[0],str) for row in rows)
                or len({row[0] for row in rows})!=len(rows)):
            raise StateStoreError('Structured context literal object differs.')
        return {key:decode(child) for key,child in rows}
    def text(value):
        if isinstance(value,dict):
            if set(value)=={'text_parts'}:
                parts=value['text_parts']
                if not isinstance(parts,list) or any(not isinstance(p,str) and not(type(p)is int and 0<=p<len(phrases)) for p in parts):
                    raise StateStoreError('Structured context phrase index differs.')
                return ''.join(phrases[p] if type(p)is int else p for p in parts)
            if set(value)=={'literal_text_parts'}:return pairs(value['literal_text_parts'],text)
            return {key:text(child) for key,child in value.items()}
        if isinstance(value,list):return [text(child) for child in value]
        return value
    strings=text(value['strings'])
    if not isinstance(strings,list) or any(not isinstance(s,str) for s in strings):
        raise StateStoreError('Structured context string table differs.')
    def tables(value):
        if isinstance(value,dict):
            if set(value)=={'string_ref'}:
                index=value['string_ref']
                if type(index)is not int or not 0<=index<len(strings):
                    raise StateStoreError('Structured context string index differs.')
                return strings[index]
            if set(value)=={'table_columns','table_rows'}:
                columns,rows=value['table_columns'],value['table_rows']
                if (not isinstance(columns,list) or any(not isinstance(k,str) for k in columns)
                        or len(set(columns))!=len(columns) or not isinstance(rows,list)
                        or any(not isinstance(row,list) or len(row)!=len(columns) for row in rows)):
                    raise StateStoreError('Structured context table columns or rows differ.')
                return [dict(zip(columns,map(tables,row))) for row in rows]
            if set(value)=={'literal_table_object'}:return pairs(value['literal_table_object'],tables)
            return {key:tables(child) for key,child in value.items()}
        if isinstance(value,list):return [tables(child) for child in value]
        return value
    body=tables(text(value['body']))
    if render(body)!=_bytes(value).decode():
        raise StateStoreError('Structured context is not the canonical lossless encoding.')
    return body
