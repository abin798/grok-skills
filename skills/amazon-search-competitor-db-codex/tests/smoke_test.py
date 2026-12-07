#!/usr/bin/env python3
"""Offline installation regression test; generated fixtures contain no live data."""
from pathlib import Path
from datetime import datetime
import argparse
import copy
import json
import re
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
import zlib

SKILL=Path(__file__).resolve().parents[1]
S='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
XDR='http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing'
Q=lambda name:f'{{{S}}}{name}'

def png(rgb):
    def chunk(kind,data):
        return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data)&0xffffffff)
    pixels=b''.join(b'\0'+bytes(rgb)*8 for _ in range(8))
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',8,8,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(pixels))+chunk(b'IEND',b'')

def build(directory,count):
    records=[]
    for i in range(1,count+1):
        image=directory/f'image-{i}.png'
        image.write_bytes(png((i%256,(i*37)%256,(i*71)%256)))
        records.append({'自然排名':i,'页码':(i-1)//50+1,'页内位置':(i-1)%50+1,
            'ASIN':f'B0TEST{i:04d}','标题':f'合成测试商品 {i}','品牌':'合成测试品牌',
            '价格':19.99 if i==count else 10.25,'近一月销量':2000,'变体数量':3,'上架时间':'2024-01-02',
            'FBA配送费':4.5 if i%2 else None,'包装尺寸(cm)':[30,12.5,8] if i%2 else None,'包装重量(g)':250 if i%2 else -1,
            '评论数':1200,'大类BSR排名':3000,'小类BSR排名':40,'卖家ASIN数量':8,'卖家最佳自然排名':i,
            '库存状态':'无购买框' if i==count else '有货',
            '卖家ID':f'TESTSELLER{i}','卖家主页':f'https://www.amazon.com/sp?seller=TESTSELLER{i}',
            '公司主体':'合成公司','公司地址':'合成地址，仅用于离线测试',
            '商标持有人':'STALE_TRADEMARK_HOLDER','商标持有人国家/地区':'STALE_TRADEMARK_COUNTRY',
            '商标信息':'STALE_TRADEMARK_INFO','_trademark_details':'STALE_TRADEMARK_DETAILS',
            '原价/参考价':39.99,'折扣':0.5,
            '_sources':{'商标持有人':'STALE_TRADEMARK_SOURCE','AG':'STALE_TRADEMARK_ALIAS','公司主体':'保留的合成公司来源',
                        '原价/参考价':'STALE_LIST_PRICE_SOURCE','折扣':'STALE_DISCOUNT_SOURCE'},
            '_highlight_fields':['AG','AH2','AI99','商标信息','原价/参考价','折扣','公司地址'],
            '_highlight_fields_resolved':['商标持有人','原价/参考价','折扣','公司主体'],
            '_sellersprite_updated_at_ms':1704153600000,'_image':image.name,
            '_sales_display':'2K+ bought in past month','_sales_lower_bound':True,'_sales_estimated':True,
            '_field_provenance':{
              '公司主体':{'source_type':'third_party_database','source':'合成来源','verified_on_amazon':False},
              '公司地址':{'source_type':'third_party_database','source':'合成来源','verified_on_amazon':False},
              '原价/参考价':{'source_type':'amazon_direct','source':'STALE_LIST_PRICE_PROVENANCE'},
              '折扣':{'source_type':'amazon_direct','source':'STALE_DISCOUNT_PROVENANCE'},
              '商标持有人':{'source_type':'third_party_trademark_candidates','source':'STALE_TRADEMARK_PROVENANCE'},
              '商标持有人国家/地区':{'source_type':'third_party_trademark_candidates','source':'STALE_TRADEMARK_PROVENANCE'}}})
    payload={'keyword':'offline synthetic sample','marketplace':'US','captured_at':'2024-02-01T00:00:00+00:00',
             'records':records,'variants':[{'父ASIN':'B0TEST0001','ASIN':'B0TEST0001','说明':'保留的合成变体说明',
                '商标信息':'STALE_TRADEMARK_VARIANT','原价/参考价':39.99,'折扣':0.5,
                '_sources':{'商标信息':'STALE_TRADEMARK_VARIANT_SOURCE','原价/参考价':'STALE_VARIANT_LIST_PRICE_SOURCE',
                            '折扣':'STALE_VARIANT_DISCOUNT_SOURCE'},
                '_extra_fields':{'包装数量':0,'历史缓存':{'商标信息':'STALE_TRADEMARK_NESTED',
                    '原价/参考价':39.99,'子项':[{'折扣':0.5,'数量':0},{'商标持有人':'STALE_TRADEMARK_DEEP'}]}}}] if records else [],
             'notes':['合成数据，禁止作为真实竞品调研交付。','商标旧缓存：STALE_TRADEMARK_NOTE',
                      '原价/参考价：STALE_LIST_PRICE_NOTE','折扣：STALE_DISCOUNT_NOTE'],
             'trademark_research':{'mode':'full'},'_trademark_scope_note':'STALE_TRADEMARK_SCOPE','points_used':None}
    target=directory/'input.json'
    target.write_text(json.dumps(payload,ensure_ascii=False),encoding='utf-8')
    return target

def run(input_path,output,*options,success=True):
    p=subprocess.run([sys.executable,str(SKILL/'scripts/render_workbook.py'),str(input_path),'--output',str(output),*options],text=True,capture_output=True)
    if success and p.returncode: raise AssertionError(p.stdout+p.stderr)
    if not success and not p.returncode: raise AssertionError('Expected rejection, but workbook was created')
    return p

def shared_strings(archive):
    if 'xl/sharedStrings.xml' not in archive.namelist(): return []
    root=ET.fromstring(archive.read('xl/sharedStrings.xml'))
    return [''.join(node.text or '' for node in item.iter(Q('t'))) for item in root]

def cell_text(cell,shared):
    if cell is None: return None
    if cell.get('t')=='inlineStr': return ''.join(node.text or '' for node in cell.iter(Q('t')))
    value=cell.findtext(Q('v'))
    return shared[int(value)] if cell.get('t')=='s' else value

def verify(output,count):
    schema=json.loads((SKILL/'references/schema.json').read_text(encoding='utf-8'))
    assert schema['headers']==['自然排名','页码','页内位置','ASIN','主图','标题','品牌','价格','近一月销量','变体数量','上架时间','FBA配送费','包装尺寸(cm)','包装重量(g)','评分','评论数','大类BSR排名','大类','小类BSR排名','小类名称','父ASIN','库存状态','卖家','配送方式','主体所在国家/地区','公司地址','卖家精灵数据更新时间','卖家ID','店铺名称','公司主体','卖家ASIN数量','卖家最佳自然排名','卖家主页']
    assert '原价/参考价' not in schema['headers'] and '折扣' not in schema['headers']
    with zipfile.ZipFile(output) as z:
        assert z.testzip() is None
        sheet=ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
        styles=ET.fromstring(z.read('xl/styles.xml'))
        shared=shared_strings(z)
        cells={c.get('r'):c for c in sheet.iter(Q('c'))}
        header_row=next(row for row in sheet.find(Q('sheetData')) if row.get('r')=='1')
        assert len(list(header_row))==33
        assert abs(float(header_row.get('ht'))-40)<0.05
        assert [cell_text(cells[f'{chr(65+i) if i<26 else "A"+chr(65+i-26)}1'],shared) for i in range(33)]==schema['headers']
        assert sheet.find(Q('autoFilter')).get('ref')==f'A1:AG{max(1,count+1)}'
        xml=b'\n'.join(z.read(name) for name in z.namelist() if name.endswith('.xml'))
        assert b'STALE_TRADEMARK' not in xml
        assert b'STALE_LIST_PRICE' not in xml and b'STALE_DISCOUNT' not in xml
        assert b'STALE_VARIANT_LIST_PRICE' not in xml and b'STALE_VARIANT_DISCOUNT' not in xml
        assert '商标'.encode() not in xml
        assert '原价/参考价'.encode() not in xml
        assert '折扣'.encode() not in xml
        assert '合成公司'.encode() in xml if count else True
        assert '保留的合成变体说明'.encode() in xml if count else True
        images=[c for c in cells.values() if c.get('vm')]
        assert len(images)==count
        links=sheet.find(Q('hyperlinks'))
        assert (len(links) if links is not None else 0)==count*2
        refs={link.get('ref') for link in links} if links is not None else set()
        assert refs=={f'{column}{row}' for column in ('D','AG') for row in range(2,count+2)}
        relationships=ET.fromstring(z.read('xl/worksheets/_rels/sheet1.xml.rels')) if count else []
        targets={rel.get('Id'):rel.get('Target') for rel in relationships}
        relation_ns='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
        linkmap={link.get('ref'):targets[link.get(f'{{{relation_ns}}}id')] for link in links} if links is not None else {}
        for row in range(2,count+2):
            assert linkmap[f'D{row}']==f'https://www.amazon.com/dp/B0TEST{row-1:04d}'
            assert linkmap[f'AG{row}']==f'https://www.amazon.com/sp?seller=TESTSELLER{row-1}'
        xfs=styles.find(Q('cellXfs'))
        fills=styles.find(Q('fills'))
        formats={int(item.get('numFmtId')):item.get('formatCode') for item in styles.find(Q('numFmts'))} if styles.find(Q('numFmts')) is not None else {}
        builtin={3:'#,##0'}
        def format_code(cell):
            fmt=int(xfs[int(cell.get('s','0'))].get('numFmtId','0'))
            return (formats.get(fmt) or builtin.get(fmt) or '').replace('\\','').split(';')[0]
        def fill_color(cell):
            fill=fills[int(xfs[int(cell.get('s','0'))].get('fillId','0'))]
            color=fill.find('.//'+Q('fgColor'))
            return color.get('rgb','')[-6:].upper() if color is not None else ''
        widths={}
        for col in sheet.find(Q('cols')):
            for index in range(int(col.get('min')),int(col.get('max'))+1): widths[index]=float(col.get('width'))
        assert abs(widths[11]-12)<0.05 and abs(widths[27]-12)<0.05
        listed=(datetime(2024,1,2)-datetime(1899,12,30)).days
        for i in range(2,count+2):
            assert cells[f'K{i}'].get('t') in {None,'n'}
            assert float(cells[f'K{i}'].findtext(Q('v')))==listed
            assert format_code(cells[f'K{i}'])=='yyyy-mm-dd'
            assert cells[f'AA{i}'].get('t') in {None,'n'}
            assert float(cells[f'AA{i}'].findtext(Q('v')))==listed
            assert format_code(cells[f'AA{i}'])=='yyyy-mm-dd'
            assert cells[f'K{i}'].find(Q('f')) is None and cells[f'J{i}'].find(Q('f')) is None
            assert format_code(cells[f'I{i}'])=='#,##0'
            assert fill_color(cells[f'I{i}'])=='FCE4D6'
            record_number=i-1
            if record_number%2:
                assert format_code(cells[f'L{i}'])=='$#,##0.00'
                assert cell_text(cells[f'M{i}'],shared)=='30 × 12.5 × 8'
                assert format_code(cells[f'N{i}'])=='#,##0'
                assert float(cells[f'N{i}'].findtext(Q('v')))==250
            else:
                assert cells.get(f'L{i}') is None or not cells[f'L{i}'].findtext(Q('v'))
                assert cell_text(cells.get(f'M{i}'),shared) in (None,'')
                assert cells.get(f'N{i}') is None or not cells[f'N{i}'].findtext(Q('v'))
            assert fill_color(cells[f'N{i}'])!='FCE4D6' if cells.get(f'N{i}') is not None else True
            if record_number==count:
                assert cell_text(cells.get(f'H{i}'),shared) in (None,'')
            else:
                assert format_code(cells[f'H{i}'])=='$#,##0.00'
        for ref,cell in cells.items():
            if fill_color(cell)=='FCE4D6':
                assert ref.startswith('I') and ref[1:].isdigit()
        drawing_files=[n for n in z.namelist() if n.startswith('xl/drawings/') and n.endswith('.xml')]
        shapes=sum(len(list(ET.fromstring(z.read(n)).iter(f'{{{XDR}}}sp'))) for n in drawing_files)
        pictures=sum(len(list(ET.fromstring(z.read(n)).iter(f'{{{XDR}}}pic'))) for n in drawing_files)
        assert shapes==0 and pictures==0

def verify_company_source_retained():
    sys.path.insert(0,str(SKILL/'scripts'))
    from validate_workbook import remove_legacy_export_data,highlighted_fields,normalize_fba_fee,normalize_package_size,normalize_package_weight
    assert normalize_fba_fee(None) is None and normalize_fba_fee('') is None and normalize_fba_fee(-1) is None
    assert normalize_fba_fee('3.25')==3.25
    assert normalize_package_size(None) is None and normalize_package_size([30,None,8]) is None
    assert normalize_package_size([30,'12.5',8])=='30 × 12.5 × 8'
    assert normalize_package_size('10,5,3')=='10 × 5 × 3'
    assert normalize_package_weight(None) is None and normalize_package_weight(-1) is None and normalize_package_weight(250.9)==250
    source='合成 Trademark Company 资料页，仅作测试'
    provenance={'source_type':'third_party_database','source':source,'verified_on_amazon':False}
    data={'records':[{'品牌':'Synthetic Trademark Brand','公司主体':'合成 Trademark Company',
        '_sources':{'公司主体':source,'商标持有人':'STALE_TRADEMARK'},
        '_field_provenance':{'公司主体':provenance,'商标持有人':{'source_type':'third_party_trademark_candidates'}}}]}
    remove_legacy_export_data(data)
    row=data['records'][0]
    assert row['_sources']=={'公司主体':source} and row['_field_provenance']=={'公司主体':provenance}
    assert row['品牌']=='Synthetic Trademark Brand' and row['公司主体']=='合成 Trademark Company'
    assert highlighted_fields(row,['品牌','公司主体'])=={'公司主体'}

def verify_variant_rows_and_sources(output):
    """Check values and source identity independently of the production validator."""
    expected=[
        [1,'B0TEST0001','B0PARN0001','B0TEST0001',None,None,'是'],
        [2,'B0TEST0002',None,'B0VARY0002','Color','Synthetic blue',None],
    ]
    headers=['自然排名','搜索结果ASIN','父ASIN','子ASIN','变体维度','变体值','是否搜索结果本身']
    identities=['B0TEST0001 / B0TEST0001','B0TEST0002 / B0VARY0002']
    sources=['SYNTHETIC_VARIANT_SOURCE_ALPHA','SYNTHETIC_VARIANT_SOURCE_BETA']
    extras=[{'包装数量':0,'说明':'保留的合成变体说明一'},
            {'包装数量':2,'观察备注':'保留的合成变体说明二'}]
    relation_ns='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    with zipfile.ZipFile(output) as archive:
        shared=shared_strings(archive)
        variant=ET.fromstring(archive.read('xl/worksheets/sheet2.xml'))
        rows=list(variant.find(Q('sheetData')))
        assert [int(row.get('r')) for row in rows]==[1,2,3], 'Unexpected variant row count'
        cells={cell.get('r'):cell for row in rows for cell in row}
        assert [cell_text(cells.get(f'{chr(65+i)}1'),shared) for i in range(7)]==headers
        assert all(ref[0] in 'ABCDEFG' and ref[1:].isdigit() for ref in cells), 'Extra variant columns'
        for row_number,values in enumerate(expected,2):
            for index,value in enumerate(values):
                ref=f'{chr(65+index)}{row_number}'
                cell=cells.get(ref)
                actual=cell_text(cell,shared)
                if value is None:
                    assert actual in (None,''), f'Blank variant value changed at {ref}'
                elif isinstance(value,int):
                    assert cell is not None and cell.get('t') in (None,'n'), f'Variant rank is not numeric at {ref}'
                    assert float(actual)==value, f'Variant number changed at {ref}'
                else:
                    assert actual==value, f'Variant text changed at {ref}'
                assert cell is None or cell.find(Q('f')) is None, f'Unexpected variant formula at {ref}'
        relationships=ET.fromstring(archive.read('xl/worksheets/_rels/sheet2.xml.rels'))
        targets={rel.get('Id'):rel.get('Target') for rel in relationships}
        links={link.get('ref'):targets[link.get(f'{{{relation_ns}}}id')]
               for link in variant.find(Q('hyperlinks'))}
        assert links=={'D2':'https://www.amazon.com/dp/B0TEST0001',
                       'D3':'https://www.amazon.com/dp/B0VARY0002'}
        notes=ET.fromstring(archive.read('xl/worksheets/sheet3.xml'))
        notes_rows=[]
        for row in notes.find(Q('sheetData')):
            row_number=row.get('r')
            by_ref={cell.get('r'):cell for cell in row}
            notes_rows.append((cell_text(by_ref.get(f'A{row_number}'),shared),
                               cell_text(by_ref.get(f'B{row_number}'),shared)))
        assert notes_rows[0]==('项目','说明')
        for identity,source,extra in zip(identities,sources,extras):
            assert (f'{identity} 变体详情页来源',source) in notes_rows, 'Variant source lost its ASIN identity'
            extra_values=[value for label,value in notes_rows if label==f'{identity} 变体补充资料']
            assert len(extra_values)==1 and json.loads(extra_values[0])==extra, 'Variant extra fields changed or lost their ASIN identity'
            assert [(label,value) for label,value in notes_rows if value==source]==[(f'{identity} 变体详情页来源',source)], 'Variant source attached to another row'

def verify_e_links_and_overlays_rejected(output,directory):
    sys.path.insert(0,str(SKILL/'scripts'))
    from validate_workbook import validate_workbook
    from add_link_overlays import add_image_link_overlays
    with zipfile.ZipFile(output) as archive:
        parts={name:archive.read(name) for name in archive.namelist()}
    sheet=ET.fromstring(parts['xl/worksheets/sheet1.xml'])
    links=sheet.find(Q('hyperlinks'))
    bad_link=ET.fromstring(ET.tostring(next(link for link in links if link.get('ref')=='D2')))
    bad_link.set('ref','E2');links.append(bad_link)
    parts['xl/worksheets/sheet1.xml']=ET.tostring(sheet,encoding='utf-8',xml_declaration=True)
    linked=directory/'rejected-e-link.xlsx'
    with zipfile.ZipFile(linked,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,raw in parts.items(): archive.writestr(name,raw)
    def must_reject(path):
        try: validate_workbook(path)
        except ValueError: return
        raise AssertionError('Obsolete E-column link/click layer was accepted')
    must_reject(linked)
    overlaid=directory/'rejected-e-overlay.xlsx'
    add_image_link_overlays(output,overlaid)
    must_reject(overlaid)

def verify_retired_notes_rejected(output,input_path,directory):
    """A clean header must not hide retired fields in supplemental output."""
    sys.path.insert(0,str(SKILL/'scripts'))
    from validate_workbook import validate_workbook
    raw_data=json.loads(input_path.read_text(encoding='utf-8'))
    for record in raw_data['records']:
        if record.get('_image'): record['_image']=str(input_path.parent/record['_image'])
    with zipfile.ZipFile(output) as archive:
        original={name:archive.read(name) for name in archive.namelist()}
        shared=shared_strings(archive)
    split_payload={'padding':'','商标信息':'INJECTED_SPLIT_RETIRED_TRADEMARK'}
    split_payload['padding']='x'*(999-json.dumps(split_payload,ensure_ascii=False).index('商标'))
    split_text=json.dumps(split_payload,ensure_ascii=False)
    assert split_text.index('商标')==999
    for label,text,name in (
        ('说明','原价/参考价：INJECTED_RETIRED_PRICE','price-note'),
        ('B0TEST0001 折扣','INJECTED_RETIRED_DISCOUNT_SOURCE','discount-source'),
        ('B0TEST0001 / B0TEST0001 变体补充资料',
         json.dumps({'观察':[{'详情':{'商标信息':'INJECTED_RETIRED_TRADEMARK','数量':0}}]},ensure_ascii=False),
         'nested-trademark'),
        ('B0TEST0001 / B0TEST0001 变体补充资料',
         [split_text[:1000],split_text[1000:]],'split-nested-trademark'),
    ):
        parts=dict(original)
        notes=ET.fromstring(parts['xl/worksheets/sheet3.xml'])
        note_row=next(row for row in notes.find(Q('sheetData'))
                      if cell_text(next((cell for cell in row if cell.get('r','').startswith('A')),None),shared)=='说明')
        chunks=text if isinstance(text,list) else [text]
        note_rows=list(notes.find(Q('sheetData')))
        first_index=note_rows.index(note_row)
        for index,chunk in enumerate(chunks):
            # Real exported continuation rows are adjacent. Reuse the following
            # explanatory heading so styles, dimensions and row order stay valid.
            row=note_rows[first_index+index]
            row_number=row.get('r')
            for column,value in (('A',label if index==0 else f'{label}（续{index+1}）'),('B',chunk)):
                cell=next(cell for cell in row if cell.get('r','').startswith(column))
                cell.set('r',f'{column}{row_number}')
                for child in list(cell): cell.remove(child)
                cell.set('t','inlineStr')
                ET.SubElement(ET.SubElement(cell,Q('is')),Q('t')).text=value
        parts['xl/worksheets/sheet3.xml']=ET.tostring(notes,encoding='utf-8',xml_declaration=True)
        polluted=directory/f'rejected-{name}.xlsx'
        with zipfile.ZipFile(polluted,'w',zipfile.ZIP_DEFLATED) as archive:
            for part,raw in parts.items(): archive.writestr(part,raw)
        for data in (None,raw_data):
            try: validate_workbook(polluted,copy.deepcopy(data))
            except ValueError as error:
                assert re.search(r'legacy|retired|原价|折扣|商标',str(error),re.I), str(error)
            else: raise AssertionError(f'Retired supplemental data was accepted: {name}, with_input={data is not None}')

def verify_company_identity_workbook(root):
    """Words inside legitimate company and brand facts are not retired fields."""
    directory=root/'company-identity';directory.mkdir()
    input_path=build(directory,1);output=directory/'output.xlsx'
    data=json.loads(input_path.read_text(encoding='utf-8'))
    record=data['records'][0]
    record['品牌']='Synthetic Trademark Discount Brand'
    record['公司主体']='合成公司 Trademark Discount Company'
    record['_sources']['公司主体']='Trademark Discount Company official business disclosure'
    record['_field_provenance']['公司主体']['source']=record['_sources']['公司主体']
    input_path.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
    run(input_path,output);verify(output,1)
    with zipfile.ZipFile(output) as archive:
        xml=b'\n'.join(archive.read(name) for name in archive.namelist() if name.endswith('.xml'))
    for value in (record['品牌'],record['公司主体'],record['_sources']['公司主体']):
        assert value.encode() in xml, f'Legitimate identity/source was removed: {value}'

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work-dir',type=Path)
    args=parser.parse_args()
    verify_company_source_retained()
    if args.work_dir: args.work_dir.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='codex-skill-test-',dir=args.work_dir) as temp:
        root=Path(temp)
        results=[]
        for count in (1,150,0):
            directory=root/f'rows-{count}'; directory.mkdir()
            input_path=build(directory,count); output=directory/'output.xlsx'
            run(input_path,output); verify(output,count)
            results.append({'rows':count,'passed':True})
        directory=root/'no-click-layer'; directory.mkdir()
        input_path=build(directory,1); output=directory/'output.xlsx'
        run(input_path,output,'--no-wps-click-layer'); verify(output,1)
        verify_e_links_and_overlays_rejected(output,directory)
        verify_retired_notes_rejected(output,input_path,directory)
        results.append({'obsolete_e_links_and_overlays_rejected':True,'passed':True})
        results.append({'retired_notes_rejected_with_and_without_input':True,'passed':True})
        verify_company_identity_workbook(root)
        results.append({'legitimate_trademark_discount_company_identity_preserved':True,'passed':True})
        directory=root/'variant-source-identity'; directory.mkdir()
        input_path=build(directory,2); output=directory/'output.xlsx'
        data=json.loads(input_path.read_text(encoding='utf-8'))
        data['variants']=[
            {'自然排名':1,'搜索结果ASIN':'B0TEST0001','父ASIN':'B0PARN0001','ASIN':'B0TEST0001',
             '变体维度':None,'变体值':None,'是否搜索结果本身':'是',
             '_sources':{'详情页':'SYNTHETIC_VARIANT_SOURCE_ALPHA'},
             '包装数量':0,'说明':'保留的合成变体说明一'},
            {'自然排名':2,'搜索结果ASIN':'B0TEST0002','父ASIN':None,'子ASIN':'B0VARY0002',
             '变体维度':'Color','变体值':'Synthetic blue','是否搜索结果本身':None,
             '_sources':{'详情页':'SYNTHETIC_VARIANT_SOURCE_BETA'},
             '包装数量':2,'观察备注':'保留的合成变体说明二'},
        ]
        input_path.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
        run(input_path,output); verify(output,2); verify_variant_rows_and_sources(output)
        results.append({'variant_rows_numeric_blank_links_and_source_identity':True,'passed':True})
        directory=root/'missing-image'; directory.mkdir()
        input_path=build(directory,1)
        for image in directory.glob('*.png'): image.unlink()
        output=directory/'output.xlsx'
        run(input_path,output,success=False); assert not output.exists()
        run(input_path,output,'--allow-missing-images')
        results.extend([{'no_click_layer':True,'passed':True},{'missing_image_default_rejected':True,'explicit_partial_delivery':True}])
        print(json.dumps(results,ensure_ascii=False))

if __name__=='__main__': main()
