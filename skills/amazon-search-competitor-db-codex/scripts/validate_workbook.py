#!/usr/bin/env python3
"""Validate schema, dates, native images, D/seller links and unlinked E images."""
from __future__ import annotations
import argparse
import copy
from datetime import date,datetime,timedelta,timezone
import json
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile
from in_cell_images import MAIN,REL,RD,Q,sheet_part,rel_path,resolve_part

XDR='http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing'
DRAW='http://schemas.openxmlformats.org/drawingml/2006/main'
BEIJING=timezone(timedelta(hours=8))
EPOCH=date(1899,12,30)
HOTSPOT_PREFIX='CodexASINHotspot_'
COMPANY_FIELDS={'公司主体','公司地址','主体所在国家/地区'}

def removed_legacy_field(value):
    if not isinstance(value,str): return False
    return ('商标' in value or 'trademark' in value.casefold() or
            any(field in value for field in ('原价','参考价','折扣')) or
            re.fullmatch(r'\$?(?:AG|AH|AI)\$?\d*',value.strip(),re.I) is not None)

def legacy_note(value):
    text=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False)
    return re.search(r'商标|trademark|\bUSPTO\b|\bTSDR\b|原价|参考价|折扣',text,re.I) is not None

_REMOVED=object()

def _clean_legacy_value(value):
    """Strip retired structured fields recursively without filtering ordinary facts."""
    if isinstance(value,dict):
        if value.get('source_type')=='third_party_trademark_candidates': return _REMOVED
        result={}
        for key,item in value.items():
            if removed_legacy_field(key): continue
            if key=='notes' and isinstance(item,list):
                item=[note for note in item if not legacy_note(note)]
            elif key in ('_highlight_fields','_highlight_fields_resolved'):
                if isinstance(item,list): item=[field for field in item if not removed_legacy_field(field)]
                elif removed_legacy_field(item): continue
            cleaned=_clean_legacy_value(item)
            if cleaned is not _REMOVED: result[key]=cleaned
        return result
    if isinstance(value,list):
        result=[]
        for item in value:
            cleaned=_clean_legacy_value(item)
            if cleaned is not _REMOVED: result.append(cleaned)
        return result
    # Brand/company names and their source strings can legitimately contain
    # words such as Trademark or Discount; only notes use text filtering.
    return value

def remove_legacy_export_data(data):
    """Discard retired result fields/caches; ordinary brand/company facts stay."""
    cleaned=_clean_legacy_value(data)
    data.clear()
    data.update(cleaned)
    return data

def validate_notes_legacy_fields(note_rows):
    """Reject retired exports independently of whether source JSON is supplied."""
    blocks=[]
    latest={}
    for label,text in note_rows:
        base=re.sub(r'\s*（续\d+）$','',label)
        if base!=label:
            if base not in latest: raise ValueError('Notes continuation is missing its initial row')
            blocks[latest[base]][1]+=text
        else:
            latest[label]=len(blocks)
            blocks.append([label,text])
    for label,text in blocks:
        if label=='说明' and legacy_note(text):
            raise ValueError('Notes still contain retired list-price, discount, or trademark data')
        match=re.fullmatch(r'(?:[A-Z0-9]{10}(?: / [A-Z0-9]{10})?|变体) (.+)',label)
        if not match: continue
        field=match.group(1)
        if removed_legacy_field(field):
            raise ValueError(f'Notes still contain a retired field: {field}')
        # Supplemental data and structured sources may be split across rows.
        try: structured=json.loads(text)
        except (ValueError,TypeError):
            if field=='变体补充资料': raise ValueError('Invalid variant supplemental data in notes')
            continue
        if isinstance(structured,(dict,list)) and _clean_legacy_value(structured)!=structured:
            raise ValueError('Notes still contain nested retired fields')

def excel_date_serial(value):
    """Calendar date: YYYY-MM-DD, aware ISO, or Unix milliseconds -> integer."""
    if value is None or value=='': return None
    if isinstance(value,bool): raise ValueError('A Boolean is not a calendar date')
    if isinstance(value,(int,float)):
        day=datetime.fromtimestamp(value/1000,tz=timezone.utc).astimezone(BEIJING).date()
    elif re.fullmatch(r'\d{4}-\d{2}-\d{2}',str(value)):
        day=date.fromisoformat(value)
    else:
        dt=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        if dt.tzinfo is None: raise ValueError('Listing date ISO datetime must include a timezone')
        day=dt.astimezone(BEIJING).date()
    serial=(day-EPOCH).days
    if serial<=0: raise ValueError(f'Date outside supported Excel range: {value}')
    return serial

def excel_datetime_serial(value):
    """Unix ms / aware ISO / legacy Beijing YYYY-MM-DD HH:MM -> wall-clock serial."""
    if value is None or value=='': return None
    if isinstance(value,bool): raise ValueError('A Boolean is not an update timestamp')
    if isinstance(value,(int,float)) or re.fullmatch(r'-?\d{12,16}',str(value)):
        milliseconds=float(value)
        if not math.isfinite(milliseconds): raise ValueError('Non-finite update timestamp')
        dt=datetime.fromtimestamp(milliseconds/1000,tz=timezone.utc)
    elif re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?',str(value)):
        dt=datetime.fromisoformat(str(value)).replace(tzinfo=BEIJING)
    else:
        dt=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        if dt.tzinfo is None: raise ValueError('Update ISO datetime needs a timezone; legacy space-separated timestamps are Beijing time')
    local=dt.astimezone(BEIJING)
    fraction=(local.hour*3600+local.minute*60+local.second+local.microsecond/1e6)/86400
    return (local.date()-EPOCH).days+fraction

def excel_beijing_date_serial(value):
    """Beijing calendar date as an Excel integer. The time of day is discarded."""
    # Reusing a confirmed workbook preserves its already stored calendar date;
    # it must not invent a time of day or a raw UTC updatedTime millisecond value.
    if isinstance(value,str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}',value): return excel_date_serial(value)
    serial=excel_datetime_serial(value)
    if serial is None: return None
    return int(math.floor(serial+1e-9))

def _finite_nonnegative(value):
    if value is None or value=='' or isinstance(value,bool): return None
    try: number=float(value)
    except (TypeError,ValueError): return None
    if not math.isfinite(number) or number<0: return None
    return number

def normalize_fba_fee(value):
    """Sorftime fba_fee in USD, unchanged. Missing or invalid stays null."""
    return _finite_nonnegative(value)

def normalize_package_weight(value):
    """Sorftime grams, integer part only. Missing or invalid stays null."""
    number=_finite_nonnegative(value)
    return None if number is None else int(number)

def normalize_package_size(value):
    """Verified package dimensions in centimeters as 「长 × 宽 × 高」. Input units must already be normalized."""
    if value is None or value=='': return None
    if isinstance(value,(list,tuple)):
        parts=[]
        for item in value:
            if item is None or str(item).strip()=='': return None
            parts.append(str(item).strip())
        return ' × '.join(parts) if parts else None
    text=str(value).strip()
    if not text: return None
    if '×' in text: return re.sub(r'\s*×\s*',' × ',text)
    pieces=re.split(r'\s*[xX*]\s*|,\s*',text)
    if len(pieces)>=2 and all(re.fullmatch(r'\d+(?:\.\d+)?',piece) for piece in pieces):
        return ' × '.join(pieces)
    return text

def expected_date_values(record):
    updated=record.get('_sellersprite_updated_at_ms')
    if updated is None or updated=='': updated=record.get('卖家精灵数据更新时间')
    return {'上架时间':excel_date_serial(record.get('上架时间')),'卖家精灵数据更新时间':excel_beijing_date_serial(updated)}

def highlighted_fields(record,headers):
    result=set()
    for field,provenance in (record.get('_field_provenance') or {}).items():
        if not isinstance(provenance,dict): continue
        third=provenance.get('source_type')=='third_party_database'
        if field in headers and third and provenance.get('verified_on_amazon') is not True and field in COMPANY_FIELDS: result.add(field)
    old=record.get('_highlight_fields') or []
    if isinstance(old,dict): old=[key for key,value in old.items() if value is not False and value is not None]
    if isinstance(old,str): old=[old]
    for field in old:
        if field in headers: result.add(field); continue
        match=re.fullmatch(r'([A-Z]+)\d*',str(field))
        if match:
            number=0
            for letter in match.group(1): number=number*26+ord(letter)-64
            if 1<=number<=len(headers): result.add(headers[number-1])
    if record.get('_sales_estimated'): result.discard('近一月销量')
    return result

def cell_text(cell,shared):
    if cell is None: return None
    if cell.get('t')=='inlineStr': return ''.join(t.text or '' for t in cell.iter(Q(MAIN,'t')))
    value=cell.findtext(Q(MAIN,'v'))
    return shared[int(value)] if cell.get('t')=='s' else value

def column_letter(number):
    result=''
    while number: number,rem=divmod(number-1,26); result=chr(65+rem)+result
    return result

def validate_workbook(path,data=None,schema=None,require_click_layer=False,require_asin_text_links=True):
    if require_click_layer: raise ValueError('E-column images must be unlinked; click layers are not supported')
    if data is not None: data=remove_legacy_export_data(copy.deepcopy(data))
    if schema is None: schema=json.loads((Path(__file__).resolve().parent.parent/'references/schema.json').read_text(encoding='utf-8'))
    if len(schema['headers'])!=33: raise ValueError('Schema must contain exactly 33 columns')
    with zipfile.ZipFile(path) as archive:
        if archive.testzip(): raise ValueError('ZIP CRC check failed')
        files={name:archive.read(name) for name in archive.namelist()}
    for name,raw in files.items():
        if name.endswith(('.xml','.rels')): ET.fromstring(raw)
    for name in ['竞品明细','变体明细','说明']: sheet_part(files,name)
    shared=[]
    if 'xl/sharedStrings.xml' in files: shared=[''.join(t.text or '' for t in si.iter(Q(MAIN,'t'))) for si in ET.fromstring(files['xl/sharedStrings.xml'])]
    part=sheet_part(files,'竞品明细')
    sheet=ET.fromstring(files[part])
    cells={c.get('r'):c for row in sheet.find(Q(MAIN,'sheetData')) for c in row}
    banned={'原价/参考价','折扣','商标持有人','商标持有人国家/地区','商标信息'}
    if banned.intersection(schema['headers']): raise ValueError('Schema still contains list-price, discount, or trademark columns')
    headers=[cell_text(cells.get(column_letter(i)+'1'),shared) for i in range(1,34)]
    if headers!=schema['headers']: raise ValueError('33-column header/order mismatch')
    if banned.intersection(headers): raise ValueError('Main worksheet still contains list-price, discount, or trademark columns')
    last_column=column_letter(len(headers))
    for ref in cells:
        letters=re.match(r'[A-Z]+',ref).group(); number=0
        for letter in letters: number=number*26+ord(letter)-64
        if number>33: raise ValueError('Main worksheet contains columns after AG')
    pane=sheet.find('./'+Q(MAIN,'sheetViews')+'/'+Q(MAIN,'sheetView')+'/'+Q(MAIN,'pane'))
    if pane is None or pane.get('topLeftCell')!='F2' or pane.get('xSplit')!='5' or pane.get('ySplit')!='1': raise ValueError('Freeze pane must be F2')
    if sheet.find(Q(MAIN,'autoFilter')) is None: raise ValueError('Worksheet autoFilter missing')
    rels=ET.fromstring(files[rel_path(part)]) if rel_path(part) in files else []
    lookup={r.get('Id'):r for r in rels}
    hyperlinks=list(sheet.find(Q(MAIN,'hyperlinks'))) if sheet.find(Q(MAIN,'hyperlinks')) is not None else []
    if len({h.get('ref') for h in hyperlinks})!=len(hyperlinks): raise ValueError('Duplicate cell hyperlinks')
    def touches_e(reference):
        bounds=reference.split(':')
        letters=[re.match(r'\$?([A-Z]+)',bound) for bound in bounds]
        if any(item is None for item in letters): raise ValueError('Invalid hyperlink reference')
        numbers=[]
        for item in letters:
            value=0
            for char in item.group(1): value=value*26+ord(char)-64
            numbers.append(value)
        return min(numbers)<=5<=max(numbers)
    if any(touches_e(h.get('ref','')) for h in hyperlinks): raise ValueError('E-column hyperlinks are not allowed')
    linkmap={}
    for h in hyperlinks:
        relation=lookup[h.get(Q(REL,'id'))]
        if relation.get('Type')!=REL+'/hyperlink' or relation.get('TargetMode')!='External': raise ValueError('Invalid hyperlink relationship')
        linkmap[h.get('ref')]=relation.get('Target')
    asins={int(ref[1:]):cell_text(cell,shared) for ref,cell in cells.items() if re.fullmatch(r'D\d+',ref) and int(ref[1:])>=2 and cell_text(cell,shared)}
    if sheet.find(Q(MAIN,'autoFilter')).get('ref')!=f'A1:{last_column}{max(1,len(asins)+1)}': raise ValueError('Main autofilter must end at AG and the actual data row')
    if any(not re.fullmatch(r'[A-Z0-9]{10}',str(a)) for a in asins.values()): raise ValueError('Invalid main ASIN value')
    image_cells={ref:c for ref,c in cells.items() if c.get('vm')}
    for ref,c in cells.items():
        if c.get('t')=='e' and not c.get('vm'): raise ValueError(f'Unexpected Excel error at {ref}')
    styles=ET.fromstring(files['xl/styles.xml']); xfs=styles.find(Q(MAIN,'cellXfs')); fills=styles.find(Q(MAIN,'fills'))
    formats={int(x.get('numFmtId')):x.get('formatCode') for x in styles.find(Q(MAIN,'numFmts'))} if styles.find(Q(MAIN,'numFmts')) is not None else {}
    builtin_formats={1:'0',2:'0.00',3:'#,##0',4:'#,##0.00',9:'0%',10:'0.00%',49:'@'}
    def format_code(cell):
        fmt_id=int(xfs[int(cell.get('s','0'))].get('numFmtId','0'))
        return (formats.get(fmt_id) or builtin_formats.get(fmt_id) or '').replace('"','').replace('\\','').split(';')[0]
    header_row=next(row for row in sheet.find(Q(MAIN,'sheetData')) if row.get('r')=='1')
    if abs(float(header_row.get('ht','0'))-40)>0.05: raise ValueError('Header row height must be 40')
    header_alignment=xfs[int(cells['A1'].get('s','0'))].find(Q(MAIN,'alignment'))
    if header_alignment is None or header_alignment.get('wrapText') not in {'1','true'}: raise ValueError('Header row must wrap text')
    def column_width(index):
        cols=sheet.find(Q(MAIN,'cols'))
        if cols is None: return None
        for col in cols:
            if int(col.get('min'))<=index<=int(col.get('max')): return float(col.get('width'))
        return None
    for name in ('上架时间','卖家精灵数据更新时间'):
        if abs((column_width(headers.index(name)+1) or 0)-12)>0.05: raise ValueError(f'{name} column width must be 12')
    def fill_color(cell):
        fill=fills[int(xfs[int(cell.get('s','0'))].get('fillId','0'))]
        color=fill.find('.//'+Q(MAIN,'fgColor'))
        return color.get('rgb','')[-6:].upper() if color is not None else ''
    def check_date_cell(ref,expected,date_only=False,cell_map=None):
        cell=(cells if cell_map is None else cell_map).get(ref); actual=cell.findtext(Q(MAIN,'v')) if cell is not None else None
        if expected is None:
            if actual is not None and actual!='': raise ValueError(f'Unexpected substituted date/time at {ref}')
            return
        if cell is None or cell.get('t') not in {None,'n'}: raise ValueError(f'{ref} must be numeric Excel date/time (t=n)')
        actual=float(actual)
        if abs(actual-expected)>1e-8 or (date_only and not actual.is_integer()): raise ValueError(f'Date/time mismatch at {ref}')
        expected_format='yyyy-mm-dd' if date_only else 'yyyy-mm-dd hh:mm'
        if format_code(cell)!=expected_format: raise ValueError(f'Wrong date/time format at {ref}: {format_code(cell)}')
    date_columns={column_letter(headers.index(name)+1) for name in ('上架时间','卖家精灵数据更新时间')}
    # Even without source JSON, reject ISO-string dates and any time component.
    for row in asins:
        for column in date_columns:
            ref=f'{column}{row}'; cell=cells.get(ref)
            raw=cell.findtext(Q(MAIN,'v')) if cell is not None else None
            if raw is not None and raw!='':
                if cell.get('t') not in {None,'n'}: raise ValueError(f'{ref} must be a numeric Excel date, not a text/ISO date')
                check_date_cell(ref,float(raw),True)
    sales_column=column_letter(headers.index('近一月销量')+1)
    for ref,cell in cells.items():
        if fill_color(cell)=='FCE4D6' and re.match(r'[A-Z]+',ref).group()!=sales_column:
            raise ValueError(f'FCE4D6 fill is only allowed on 近一月销量, found {ref}')
    def require_format(ref,expected):
        cell=cells.get(ref)
        if cell is None: return
        raw=cell.findtext(Q(MAIN,'v'))
        if raw is None or raw=='': return
        if format_code(cell)!=expected: raise ValueError(f'Wrong number format at {ref}: {format_code(cell)!r}')
    integer_columns=[column_letter(headers.index(name)+1) for name in schema['integer_columns']]
    money_columns=[column_letter(headers.index(name)+1) for name in schema['price_columns']]
    size_column=column_letter(headers.index('包装尺寸(cm)')+1)
    for row in asins:
        for column in integer_columns: require_format(f'{column}{row}','#,##0')
        for column in money_columns: require_format(f'{column}{row}','$#,##0.00')
        size_cell=cells.get(f'{size_column}{row}')
        if size_cell is not None and cell_text(size_cell,shared) not in (None,''):
            if size_cell.get('t') not in {'s','inlineStr','str'}: raise ValueError(f'包装尺寸 must stay text at {size_column}{row}')
    verified_image_bytes=0
    if image_cells:
        rv=ET.fromstring(files['xl/richData/rdrichvalue.xml']); md=ET.fromstring(files['xl/metadata.xml']); rr=ET.fromstring(files['xl/richData/richValueRel.xml'])
        image_relations={r.get('Id'):r for r in ET.fromstring(files['xl/richData/_rels/richValueRel.xml.rels'])}
        value=md.find(Q(MAIN,'valueMetadata')); future=next((f for f in md.findall(Q(MAIN,'futureMetadata')) if f.get('name')=='XLRICHVALUE'),None)
        structures=ET.fromstring(files['xl/richData/rdrichvaluestructure.xml'])
        for root in [rv,value,future]:
            if root is None or int(root.get('count'))!=len(root): raise ValueError('Rich-data/metadata declared count mismatch')
        for ref,cell in image_cells.items():
            if not re.fullmatch(r'E\d+',ref): raise ValueError('Unexpected native image column')
            if cell.get('t')!='e' or cell.findtext(Q(MAIN,'v'))!='#VALUE!': raise ValueError('Wrong native image cell representation')
            vm=int(cell.get('vm'))-1
            if not 0<=vm<len(value): raise ValueError('Native image metadata index outside range')
            fi=int(value[vm][0].get('v'))
            if not 0<=fi<len(future): raise ValueError('Native image future-metadata index outside range')
            rvb=future[fi].find('.//'+Q(RD,'rvb')); rvi=int(rvb.get('i'))
            if not 0<=rvi<len(rv): raise ValueError('Native rich-value index outside range')
            record=rv[rvi]; structure=structures[int(record.get('s'))]
            if structure.get('t')!='_localImage': raise ValueError('Wrong rich-value structure')
            keys=[k.get('n') for k in structure]; image_index=int(record[keys.index('_rvRel:LocalImageIdentifier')].text)
            if not 0<=image_index<len(rr): raise ValueError('Native image relationship index outside range')
            relation=image_relations[rr[image_index].get(Q(REL,'id'))]
            if relation.get('Type')!=REL+'/image': raise ValueError('Invalid image relationship')
            raw=files[resolve_part('xl/richData/richValueRel.xml',relation.get('Target'))]
            if not (raw.startswith(b'\x89PNG\r\n\x1a\n') or raw.startswith(b'\xff\xd8\xff')): raise ValueError('Invalid embedded image')
            if data is not None:
                source=data['records'][int(ref[1:])-2].get('_image')
                if not source or raw!=Path(source).read_bytes(): raise ValueError(f'Image/source byte mismatch at {ref}')
                verified_image_bytes+=1
    for name,raw in files.items():
        if not name.endswith('.rels'): continue
        if name=='_rels/.rels': owner=''
        else:
            parent,base=name.rsplit('/_rels/',1); owner=parent+'/'+base[:-5]
        root=ET.fromstring(raw)
        if len({r.get('Id') for r in root})!=len(root): raise ValueError(f'Duplicate relationship IDs: {name}')
        for relation in root:
            if relation.get('TargetMode')!='External' and resolve_part(owner,relation.get('Target','')) not in files: raise ValueError(f'Broken relationship: {name}')
    overlays={}
    for name,raw in files.items():
        if not (name.startswith('xl/drawings/') and name.endswith('.xml')): continue
        drawing=ET.fromstring(raw)
        if any((node.get('name') or '').startswith(HOTSPOT_PREFIX) for node in drawing.iter(Q(XDR,'cNvPr'))):
            raise ValueError('E-column image click overlays are not allowed')
    notes_sheet=ET.fromstring(files[sheet_part(files,'说明')])
    notes_headers=[cell_text(c,shared) for c in notes_sheet.find(Q(MAIN,'sheetData'))[0]]
    if notes_headers!=['项目','说明']: raise ValueError('Notes must use the Grok two-column format')
    note_rows=[]
    for note_row in list(notes_sheet.find(Q(MAIN,'sheetData')))[1:]:
        mapped={re.match(r'[A-Z]+',c.get('r')).group():cell_text(c,shared) for c in note_row}
        note_rows.append((str(mapped.get('A') or ''),str(mapped.get('B') or '')))
    validate_notes_legacy_fields(note_rows)
    records=data.get('records',[]) if data is not None else None
    expected_count=len(records) if records is not None else len(asins)
    if len(asins)!=expected_count: raise ValueError('Product row count mismatch')
    for row,asin in asins.items():
        expected=f'https://www.amazon.com/dp/{asin}'
        if require_asin_text_links and linkmap.get(f'D{row}')!=expected: raise ValueError(f'Missing D{row} ASIN text hyperlink')
    if records is not None:
        if len(image_cells)!=sum(bool(r.get('_image')) for r in records): raise ValueError('Native image count mismatch')
        for row,record in enumerate(records,2):
            if asins.get(row)!=record['ASIN']: raise ValueError(f'ASIN mismatch at D{row}')
            if cells[f'D{row}'].get('t') not in {'s','inlineStr','str'}: raise ValueError('ASIN must remain text')
            dates=expected_date_values(record)
            check_date_cell(f'{column_letter(headers.index("上架时间")+1)}{row}',dates['上架时间'],True)
            check_date_cell(f'{column_letter(headers.index("卖家精灵数据更新时间")+1)}{row}',dates['卖家精灵数据更新时间'],True)
            if record.get('库存状态')=='无购买框':
                price_ref=f'{column_letter(headers.index("价格")+1)}{row}'
                price_cell=cells.get(price_ref)
                price_text=cell_text(price_cell,shared) if price_cell is not None else None
                if price_text not in (None,''): raise ValueError(f'无购买框 row must have an empty price at {price_ref}')
            for field in ['标题','公司主体','公司地址']:
                original=record.get(field)
                if original is not None and isinstance(original,str):
                    actual=cell_text(cells.get(f'{column_letter(headers.index(field)+1)}{row}'),shared)
                    expected="'"+original if re.match(r'^[=+@]',original) else original
                    if actual!=expected: raise ValueError(f'Text changed/truncated at {field}, row {row}')
            for field in highlighted_fields(record,headers):
                if fill_color(cells[f'{column_letter(headers.index(field)+1)}{row}'])!='FFF2CC': raise ValueError(f'Missing third-party yellow marker: {field}, row {row}')
            sales_ref=f'{sales_column}{row}'
            if record.get('_sales_estimated') and fill_color(cells[sales_ref])!='FCE4D6': raise ValueError('Estimated sales orange marker missing')
            seller_ref=f'{column_letter(headers.index("卖家主页")+1)}{row}'
            if record.get('卖家主页') and linkmap.get(seller_ref)!=record['卖家主页']: raise ValueError('Seller hyperlink mismatch')
        expected_links=expected_count*(1 if require_asin_text_links else 0)+sum(bool(r.get('卖家主页')) for r in records)
        if len(hyperlinks)!=expected_links: raise ValueError('Cell hyperlink count mismatch')
        variant_sheet=ET.fromstring(files[sheet_part(files,'变体明细')])
        variant_cells={c.get('r'):c for c in variant_sheet.iter(Q(MAIN,'c'))}
        from variant_layout import VARIANT_HEADERS,normalized_variants
        variants=normalized_variants(data)
        variant_headers=VARIANT_HEADERS
        variant_data_rows=[r for r in variant_sheet.find(Q(MAIN,'sheetData')) if int(r.get('r'))>=2]
        if len(variant_data_rows)!=len(variants): raise ValueError('Variant row count mismatch')
        actual_variant_headers=[cell_text(variant_cells.get(f'{column_letter(i)}1'),shared) for i in range(1,8)]
        if actual_variant_headers!=variant_headers: raise ValueError('Variant columns must match the Grok seven-column format')
        variant_relationships={r.get('Id'):r.get('Target') for r in ET.fromstring(files[rel_path(sheet_part(files,'变体明细'))])} if rel_path(sheet_part(files,'变体明细')) in files else {}
        variant_links={link.get('ref'):variant_relationships[link.get(Q(REL,'id'))] for link in variant_sheet.findall('./'+Q(MAIN,'hyperlinks')+'/'+Q(MAIN,'hyperlink'))}
        for row,record in enumerate(variants,2):
            for index,field in enumerate(variant_headers,1):
                ref=f'{column_letter(index)}{row}'
                if isinstance(record.get(field),str):
                    expected=record[field]
                    if re.match(r'^[=+@]',expected): expected="'"+expected
                    if cell_text(variant_cells.get(ref),shared)!=expected: raise ValueError(f'Variant text changed/truncated at {ref}')
                elif record.get(field) is None:
                    if cell_text(variant_cells.get(ref),shared) not in (None,''): raise ValueError(f'Unexpected variant value at {ref}')
                elif isinstance(record.get(field),bool):
                    cell=variant_cells.get(ref)
                    if cell is None or cell.get('t')!='b' or cell.findtext(Q(MAIN,'v'))!=str(int(record[field])): raise ValueError(f'Variant boolean mismatch at {ref}')
                elif isinstance(record.get(field),(int,float)):
                    cell=variant_cells.get(ref)
                    if cell is None or cell.get('t') not in (None,'n') or float(cell.findtext(Q(MAIN,'v')))!=record[field]: raise ValueError(f'Variant number mismatch at {ref}')
            if record.get('子ASIN') and variant_links.get(f'D{row}')!=f'https://www.amazon.com/dp/{record["子ASIN"]}': raise ValueError('Variant child-ASIN hyperlink mismatch')
        for record in variants:
            identity=' / '.join(str(record[key]) for key in ('搜索结果ASIN','子ASIN') if record.get(key)) or '变体'
            def note_value(label):
                prefix=identity+' '+label
                return ''.join(value for item,value in note_rows if item==prefix or item.startswith(prefix+'（续'))
            extras=record.get('_extra_fields')
            if extras:
                try: actual_extras=json.loads(note_value('变体补充资料'))
                except (ValueError,TypeError): raise ValueError(f'Variant supplemental fields missing for {identity}')
                if actual_extras!=extras: raise ValueError(f'Variant supplemental fields changed for {identity}')
            for field,value in (record.get('_sources') or {}).items():
                actual=note_value('变体'+field+'来源')
                if isinstance(value,str):
                    expected="'"+value if re.match(r'^[=+@]',value) else value
                    if actual!=expected: raise ValueError(f'Variant source lost its ASIN association: {identity}, {field}')
                elif json.loads(actual)!=value: raise ValueError(f'Variant source changed: {identity}, {field}')
    from apply_grok_format import validate_grok_format
    grok_format=validate_grok_format(files)
    return {'passed':True,'columns':33,'image_cells':len(image_cells),'click_overlays':len(overlays),'hyperlinks':len(hyperlinks),'source_image_bytes_verified':verified_image_bytes,'xml_parts':sum(n.endswith(('.xml','.rels')) for n in files),'grok_format':grok_format,'native_application_visual_check':False,'native_sort_filter_check':False}

def main():
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('workbook',type=Path); parser.add_argument('--input',type=Path)
    parser.add_argument('--no-wps-click-layer',action='store_true'); parser.add_argument('--no-asin-text-links',action='store_true'); args=parser.parse_args()
    data=json.loads(args.input.read_text(encoding='utf-8')) if args.input else None
    if data is not None:
        for record in data.get('records',[]):
            if record.get('_image'):
                image=Path(record['_image'])
                if not image.is_absolute(): record['_image']=str(args.input.resolve().parent/image)
    print(json.dumps(validate_workbook(args.workbook,data,require_asin_text_links=not args.no_asin_text_links),ensure_ascii=False))

if __name__=='__main__': main()
