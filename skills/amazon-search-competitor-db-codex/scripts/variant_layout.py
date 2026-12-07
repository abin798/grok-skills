"""Canonical Grok variant columns; extra observed fields remain in notes."""
import json
import re

VARIANT_HEADERS=['自然排名','搜索结果ASIN','父ASIN','子ASIN','变体维度','变体值','是否搜索结果本身']

def normalized_variants(data):
    """Keep the Grok seven-column contract without discarding richer source data."""
    main={record['ASIN']:record for record in data.get('records',[])}
    output=[]
    for original in data.get('variants',[]):
        if not isinstance(original,dict): raise ValueError('Each variant must be an object')
        row={key:original.get(key) for key in VARIANT_HEADERS}
        child=original.get('子ASIN') or original.get('ASIN')
        search=original.get('搜索结果ASIN') or original.get('_search_result_asin')
        if not search and child in main: search=child
        row['子ASIN']=child
        row['搜索结果ASIN']=search
        record=main.get(search,{})
        if row['自然排名'] is None: row['自然排名']=record.get('自然排名')
        if row['父ASIN'] is None: row['父ASIN']=record.get('父ASIN')
        if row['变体维度'] is None: row['变体维度']=original.get('维度')
        if row['变体值'] is None: row['变体值']=original.get('值')
        if '是否搜索结果本身' not in original and search and child:
            row['是否搜索结果本身']='是' if child==search else None
        for key in ('搜索结果ASIN','父ASIN','子ASIN'):
            if row[key] and not re.fullmatch(r'[A-Z0-9]{10}',str(row[key])): raise ValueError(f'Invalid variant {key}: {row[key]}')
        for key in ('变体维度','变体值'):
            if isinstance(row[key],(dict,list)): row[key]=json.dumps(row[key],ensure_ascii=False)
        extra={key:value for key,value in original.items() if key not in VARIANT_HEADERS and key not in {'ASIN','维度','值'} and not key.startswith('_')}
        row.update({key:value for key,value in original.items() if key.startswith('_')})
        if extra: row['_extra_fields']={**(row.get('_extra_fields') or {}),**extra}
        output.append(row)
    return output
