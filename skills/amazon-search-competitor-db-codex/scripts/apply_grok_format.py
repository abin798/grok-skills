#!/usr/bin/env python3
"""Apply the user-approved Grok workbook's reusable formatting via ZIP/XML.

The assets contain styles and layout only, not the reference workbook's product
data. Cell contents, formulas, hyperlinks and native-image parts are preserved.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from patch_link_styles import S, R, P, Q, find_sheet, resolve, text_value, xml_dump

ASSETS = Path(__file__).resolve().parents[1] / 'assets' / 'grok-format'
CT = 'http://schemas.openxmlformats.org/package/2006/content-types'
BUILTIN_FORMATS = {0: 'General', 1: '0', 2: '0.00', 3: '#,##0', 4: '#,##0.00',
                   9: '0%', 10: '0.00%', 11: '0.00E+00', 12: '# ?/?', 13: '# ??/??',
                   14: 'mm-dd-yy', 15: 'd-mmm-yy', 16: 'd-mmm', 17: 'mmm-yy',
                   18: 'h:mm AM/PM', 19: 'h:mm:ss AM/PM', 20: 'h:mm', 21: 'h:mm:ss',
                   22: 'm/d/yy h:mm', 45: 'mm:ss', 46: '[h]:mm:ss', 47: 'mmss.0',
                   48: '##0.0E+0', 49: '@'}


def _column_number(reference):
    letters = re.match(r'[A-Z]+', reference)
    if letters is None:
        raise ValueError(f'Invalid cell reference: {reference!r}')
    number = 0
    for char in letters.group():
        number = number * 26 + ord(char) - 64
    return number


def _style_formats(styles):
    result = dict(BUILTIN_FORMATS)
    custom = styles.find(Q(S, 'numFmts'))
    if custom is not None:
        result.update({int(item.get('numFmtId')): item.get('formatCode') for item in custom})
    return result


def _cell_signature(sheet):
    # Styles and layout may change; values, types, metadata references and formulas may not.
    result = {}
    for cell in sheet.iter(Q(S, 'c')):
        snapshot = copy.deepcopy(cell)
        snapshot.attrib.pop('s', None)
        result[cell.get('r')] = ET.tostring(snapshot, encoding='utf-8')
    return result


def _hyperlink_signature(sheet):
    links = sheet.find(Q(S, 'hyperlinks'))
    return ET.tostring(links, encoding='utf-8') if links is not None else None


def _replace_element(sheet, name, raw, before_names):
    old = sheet.find(Q(S, name))
    position = list(sheet).index(old) if old is not None else None
    if old is not None:
        sheet.remove(old)
    if raw is None:
        return
    replacement = ET.fromstring(raw)
    if position is None:
        position = next((i for i, item in enumerate(sheet)
                         if item.tag.split('}')[-1] in before_names), len(sheet))
    sheet.insert(position, replacement)


def validate_grok_format(files):
    """Validate the reusable layout/styles in a ZIP-parts dict or XLSX path.

    This is a structural format check, not a native WPS click/sort test.
    """
    if not isinstance(files, dict):
        with zipfile.ZipFile(files) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
    contract = json.loads((ASSETS / 'format.json').read_text(encoding='utf-8'))
    styles = ET.fromstring(files['xl/styles.xml'])
    baseline = ET.fromstring((ASSETS / contract['styles_asset']).read_bytes())
    for table_name in ('fonts','fills','borders','cellStyleXfs','cellStyles'):
        actual_table=styles.find(Q(S,table_name))
        baseline_table=baseline.find(Q(S,table_name))
        if actual_table is None or len(actual_table)<len(baseline_table):
            raise ValueError(f'Grok {table_name} definitions are missing')
        for index,item in enumerate(baseline_table):
            if ET.tostring(actual_table[index])!=ET.tostring(item):
                raise ValueError(f'Grok {table_name} definition changed at {index}')
    actual_formats=_style_formats(styles)
    for number_id,code in _style_formats(baseline).items():
        if actual_formats.get(number_id)!=code: raise ValueError(f'Grok number format changed: {number_id}')
    if contract.get('theme_asset'):
        rels=ET.fromstring(files['xl/_rels/workbook.xml.rels'])
        themes=[rel for rel in rels if rel.get('Type')==R+'/theme']
        expected_theme=(ASSETS/contract['theme_asset']).read_bytes()
        if not themes or any(files[resolve('xl/workbook.xml',rel.get('Target'))]!=expected_theme for rel in themes):
            raise ValueError('Grok workbook theme changed')
    xfs = list(styles.find(Q(S, 'cellXfs')))
    base_xfs = list(baseline.find(Q(S, 'cellXfs')))
    fills = list(styles.find(Q(S, 'fills')))
    strings = []
    if 'xl/sharedStrings.xml' in files:
        strings = [''.join(t.text or '' for t in item.iter(Q(S, 't')))
                   for item in ET.fromstring(files['xl/sharedStrings.xml'])]
    reports = []
    for name, spec in contract['sheets'].items():
        sheet = ET.fromstring(files[find_sheet(files, name)])
        rows = sheet.find(Q(S, 'sheetData'))
        if rows is None or not len(rows):
            raise ValueError(f'{name}: missing header row')
        if [text_value(cell, strings) for cell in rows[0]] != spec['headers']:
            raise ValueError(f'{name}: unexpected headers')
        widths = {}
        columns = sheet.find(Q(S, 'cols'))
        for column in columns if columns is not None else []:
            for index in range(int(column.get('min')), int(column.get('max')) + 1):
                widths[index] = float(column.get('width'))
        if [widths.get(i) for i in range(1, len(spec['headers']) + 1)] != spec['widths']:
            raise ValueError(f'{name}: unexpected column widths')
        format_pr = sheet.find(Q(S, 'sheetFormatPr'))
        if format_pr is None or float(format_pr.get('defaultRowHeight', 0)) != spec['default_row_height']:
            raise ValueError(f'{name}: unexpected default row height')
        actual_views = sheet.find(Q(S, 'sheetViews'))
        expected_views = ET.fromstring(spec['sheet_views_xml'])
        actual_pane = actual_views.find('.//' + Q(S, 'pane')) if actual_views is not None else None
        expected_pane = expected_views.find('.//' + Q(S, 'pane'))
        if (dict(actual_pane.attrib) if actual_pane is not None else None) != (dict(expected_pane.attrib) if expected_pane is not None else None):
            raise ValueError(f'{name}: unexpected frozen panes')
        for view in actual_views if actual_views is not None else []:
            if view.get('showGridLines', '1') != '1':
                raise ValueError(f'{name}: grid lines differ from the Grok reference')
        if sheet.find('./' + Q(S, 'sheetPr') + '/' + Q(S, 'tabColor')) is not None:
            raise ValueError(f'{name}: unexpected tab color')
        for row in rows:
            row_num = int(row.get('r'))
            expected_height = spec.get('header_height' if row_num == 1 else 'body_height')
            if name != '说明' or row_num == 1:
                if expected_height is not None and float(row.get('ht', 0)) != expected_height:
                    raise ValueError(f'{name}: unexpected height at row{row_num}')
                if expected_height is None and 'ht' in row.attrib:
                    raise ValueError(f'{name}: explicit height differs from reference at row{row_num}')
            for cell in row:
                index = _column_number(cell.get('r')) - 1
                actual = copy.deepcopy(xfs[int(cell.get('s', '0'))])
                fill = fills[int(actual.get('fillId', '0'))].find('.//' + Q(S, 'fgColor'))
                color = fill.get('rgb', '')[-6:].upper() if fill is not None else ''
                base_id = spec['header_style'] if row_num == 1 else spec['body_styles'][index]
                if name == '竞品明细' and row_num > 1 and index == 8 and color == 'FCE4D6':
                    base_id = spec['estimated_sales_style_id']
                expected = copy.deepcopy(base_xfs[base_id])
                if row_num > 1 and color == 'FFF2CC':
                    for xf in (actual, expected):
                        xf.attrib.pop('fillId', None)
                        xf.attrib.pop('applyFill', None)
                if name != '竞品明细' and row_num > 1 and cell.get('t') in (None, 'n'):
                    for xf in (actual, expected):
                        xf.attrib.pop('numFmtId', None)
                        xf.attrib.pop('applyNumberFormat', None)
                if ET.tostring(actual) != ET.tostring(expected):
                    raise ValueError(f'{name}: style differs at {cell.get("r")}')
        reports.append({'name': name, 'rows': len(rows), 'columns': len(spec['headers']), 'format_matches_reference': True})
    return {'sheets': reports, 'reference_sha256': contract['reference_sha256'], 'native_wps_tested': False}


def apply_grok_format(source, destination):
    """Return a report after applying the bundled, data-free Grok format assets."""
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve():
        raise ValueError('Source and destination must differ')
    contract = json.loads((ASSETS / 'format.json').read_text(encoding='utf-8'))
    with zipfile.ZipFile(source) as archive:
        infos = archive.infolist()
        files = {info.filename: archive.read(info.filename) for info in infos}
    protected = {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()
                 if name.startswith(('xl/richData/', 'xl/media/')) or name == 'xl/metadata.xml'}
    strings = []
    if 'xl/sharedStrings.xml' in files:
        strings = [''.join(t.text or '' for t in item.iter(Q(S, 't')))
                   for item in ET.fromstring(files['xl/sharedStrings.xml'])]
    original_styles = ET.fromstring(files['xl/styles.xml'])
    original_xfs = list(original_styles.find(Q(S, 'cellXfs')))
    original_fills = list(original_styles.find(Q(S, 'fills')))
    original_formats = _style_formats(original_styles)
    styles_raw = (ASSETS / contract['styles_asset']).read_bytes()
    styles = ET.fromstring(styles_raw)
    xfs = styles.find(Q(S, 'cellXfs'))
    fills = styles.find(Q(S, 'fills'))
    formats = _style_formats(styles)
    custom_formats = styles.find(Q(S, 'numFmts'))
    if custom_formats is None:
        custom_formats = ET.Element(Q(S, 'numFmts'), {'count': '0'})
        styles.insert(0, custom_formats)
    format_ids = {value: key for key, value in formats.items()}
    style_cache = {}
    yellow_fill_id = None

    def source_fill(style_id):
        xf = original_xfs[style_id]
        pattern = original_fills[int(xf.get('fillId', '0'))].find(Q(S, 'patternFill'))
        color = pattern.find(Q(S, 'fgColor')) if pattern is not None else None
        return color.get('rgb', '')[-6:].upper() if color is not None else ''

    def append_style(base_id, number_format=None, yellow=False):
        nonlocal yellow_fill_id
        key = (base_id, number_format, yellow)
        if key in style_cache:
            return style_cache[key]
        xf = copy.deepcopy(xfs[base_id])
        if number_format is not None:
            number_id = format_ids.get(number_format)
            if number_id is None:
                number_id = max(163, *formats.keys()) + 1
                ET.SubElement(custom_formats, Q(S, 'numFmt'),
                              {'numFmtId': str(number_id), 'formatCode': number_format})
                formats[number_id] = number_format
                format_ids[number_format] = number_id
            xf.set('numFmtId', str(number_id))
            xf.set('applyNumberFormat', '1')
        if yellow:
            if yellow_fill_id is None:
                yellow_fill_id = len(fills)
                fill = ET.SubElement(fills, Q(S, 'fill'))
                pattern = ET.SubElement(fill, Q(S, 'patternFill'), {'patternType': 'solid'})
                ET.SubElement(pattern, Q(S, 'fgColor'), {'rgb': 'FFFFF2CC'})
                ET.SubElement(pattern, Q(S, 'bgColor'), {'indexed': '64'})
            xf.set('fillId', str(yellow_fill_id))
            xf.set('applyFill', '1')
        # Reuse equivalent styles, including the unmodified baseline style.
        signature = ET.tostring(xf)
        for index, existing in enumerate(xfs):
            if ET.tostring(existing) == signature:
                style_cache[key] = index
                return index
        style_cache[key] = len(xfs)
        xfs.append(xf)
        return style_cache[key]

    sheet_reports = []
    yellow_count = 0
    for name, spec in contract['sheets'].items():
        part = find_sheet(files, name)
        original = files[part]
        sheet = ET.fromstring(original)
        contents_before = _cell_signature(sheet)
        links_before = _hyperlink_signature(sheet)
        rows = sheet.find(Q(S, 'sheetData'))
        if rows is None or not len(rows):
            raise ValueError(f'{name}: missing header row')
        actual_headers = [text_value(cell, strings) for cell in rows[0]]
        if actual_headers != spec['headers']:
            raise ValueError(f'{name}: headers differ from the Grok format contract: {actual_headers!r}')
        _replace_element(sheet, 'cols', spec['cols_xml'], {'sheetData'})
        _replace_element(sheet, 'sheetFormatPr', spec['sheet_format_pr_xml'], {'cols', 'sheetData'})
        _replace_element(sheet, 'sheetViews', spec['sheet_views_xml'], {'sheetFormatPr', 'cols', 'sheetData'})
        _replace_element(sheet, 'pageMargins', spec.get('page_margins_xml'),
                         {'pageSetup', 'headerFooter', 'drawing', 'legacyDrawing', 'extLst'})
        for selection in sheet.iter(Q(S, 'selection')):
            if selection.get('activeCell') is not None:
                selection.set('activeCell', 'A1')
            if selection.get('sqref') is not None:
                selection.set('sqref', 'A1')
        sheet_pr = sheet.find(Q(S, 'sheetPr'))
        if sheet_pr is not None:
            for tab_color in list(sheet_pr.findall(Q(S, 'tabColor'))):
                sheet_pr.remove(tab_color)
        for row in rows:
            row_num = int(row.get('r'))
            height = spec.get('header_height' if row_num == 1 else 'body_height')
            # The reference notes wrap at widths28/100; their height depends on
            # the new contents. The builder computes multiples of default13.
            preserve_notes_height = name == '说明' and row_num > 1
            if preserve_notes_height:
                pass
            elif height is None:
                row.attrib.pop('ht', None)
                row.attrib.pop('customHeight', None)
            else:
                row.set('ht', str(height))
                row.set('customHeight', '1')
            for cell in row:
                column = _column_number(cell.get('r'))
                if column > len(spec['headers']):
                    raise ValueError(f'{name}: cell outside contracted columns: {cell.get("r")}')
                old_style = int(cell.get('s', '0'))
                if row_num == 1:
                    base_id = spec['header_style_id']
                elif 'body_style_ids' in spec:
                    base_id = spec['body_style_ids'][column - 1]
                else:
                    base_id = spec['body_style_id']
                fill = source_fill(old_style)
                if name == '竞品明细' and row_num > 1 and column == 9 and fill == 'FCE4D6':
                    base_id = spec['estimated_sales_style_id']
                number_format = None
                # Auxiliary typed numeric dates/formatted values retain their meaning.
                if name != '竞品明细' and row_num > 1 and cell.get('t') in (None, 'n'):
                    original_number_id = int(original_xfs[old_style].get('numFmtId', '0'))
                    if original_number_id != 0:
                        number_format = original_formats.get(original_number_id)
                        if number_format is None:
                            # Unknown built-in IDs keep the original numeric format ID.
                            clone = copy.deepcopy(xfs[base_id])
                            clone.set('numFmtId', str(original_number_id))
                            clone.set('applyNumberFormat', '1')
                            base_id = len(xfs)
                            xfs.append(clone)
                yellow = row_num > 1 and fill == 'FFF2CC'
                if yellow:
                    yellow_count += 1
                style_id = append_style(base_id, number_format, yellow)
                cell.set('s', str(style_id))
        if _cell_signature(sheet) != contents_before or _hyperlink_signature(sheet) != links_before:
            raise ValueError(f'{name}: formatting unexpectedly changed cell contents or hyperlinks')
        files[part] = xml_dump(sheet, original)
        sheet_reports.append({'name': name, 'rows': len(rows), 'columns': len(spec['headers']),
                              'contents_formulas_hyperlinks_unchanged': True})
    xfs.set('count', str(len(xfs)))
    fills.set('count', str(len(fills)))
    custom_formats.set('count', str(len(custom_formats)))
    files['xl/styles.xml'] = xml_dump(styles, styles_raw)
    theme_asset = contract.get('theme_asset')
    if theme_asset:
        relationships = ET.fromstring(files['xl/_rels/workbook.xml.rels'])
        themes = [rel for rel in relationships if rel.get('Type') == R + '/theme']
        if not themes:
            ids = {rel.get('Id') for rel in relationships}
            n = 1
            while f'rId{n}' in ids:
                n += 1
            theme_rel = ET.SubElement(relationships, Q(P, 'Relationship'),
                                      {'Id': f'rId{n}', 'Type': R + '/theme', 'Target': 'theme/theme1.xml'})
            themes = [theme_rel]
            files['xl/_rels/workbook.xml.rels'] = xml_dump(relationships)
        for theme_rel in themes:
            theme_part = resolve('xl/workbook.xml', theme_rel.get('Target'))
            files[theme_part] = (ASSETS / theme_asset).read_bytes()
            content_types = ET.fromstring(files['[Content_Types].xml'])
            if not any(item.get('PartName') == '/' + theme_part for item in content_types):
                ET.SubElement(content_types, Q(CT, 'Override'),
                              {'PartName': '/' + theme_part,
                               'ContentType': 'application/vnd.openxmlformats-officedocument.theme+xml'})
                files['[Content_Types].xml'] = xml_dump(content_types, files['[Content_Types].xml'])
    for name, digest in protected.items():
        if hashlib.sha256(files[name]).hexdigest() != digest:
            raise ValueError(f'Native image part changed: {name}')
    validation = validate_grok_format(files)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, pending_name = tempfile.mkstemp(prefix='.grok-formatted-', suffix='.xlsx', dir=destination.parent)
    os.close(descriptor)
    try:
        with zipfile.ZipFile(pending_name, 'w', zipfile.ZIP_DEFLATED) as archive:
            original_names = set()
            for info in infos:
                archive.writestr(info, files[info.filename])
                original_names.add(info.filename)
            for name, raw in files.items():
                if name not in original_names:
                    archive.writestr(name, raw)
        with zipfile.ZipFile(pending_name) as archive:
            if archive.testzip() is not None:
                raise ValueError('ZIP CRC failure')
            for name in archive.namelist():
                if name.endswith(('.xml', '.rels')):
                    ET.fromstring(archive.read(name))
        os.replace(pending_name, destination)
    finally:
        if os.path.exists(pending_name):
            os.unlink(pending_name)
    return {'reference_sha256': contract['reference_sha256'], 'sheets': sheet_reports,
            'protected_image_parts_unchanged': len(protected),
            'third_party_yellow_cells_preserved': yellow_count,
            'style_count': len(xfs), 'validation': validation, 'native_wps_tested': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    print(json.dumps(apply_grok_format(args.source, args.destination), ensure_ascii=False))
