"""Merge verified US variant families into a competitor workbook input, entirely offline."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

from variant_layout import normalized_variants

ASIN = re.compile(r'[A-Z0-9]{10}')


class FamilyGap(ValueError):
    """A family was requested but the source did not prove a complete list."""


def payload(raw):
    if isinstance(raw, dict) and (raw.get('isError') or raw.get('error') or raw.get('code', 'OK') not in ('OK', 0, 200)):
        raise FamilyGap('来源返回错误')
    if isinstance(raw, dict) and 'content' in raw:
        blocks = [b for b in raw['content'] if b.get('type') == 'text']
        for block in blocks:
            try:
                parsed = json.loads(block['text'])
            except ValueError:
                continue
            if isinstance(parsed, dict) and 'data' in parsed:
                return payload(parsed)
        raise FamilyGap('响应中没有可核对的数据')
    return raw.get('data', raw) if isinstance(raw, dict) else raw


def positive(value):
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit() and int(value) > 0:
        return int(value)
    raise FamilyGap('成员数量或序号缺失')


def attributes(raw):
    if not raw:
        return None, None
    if not isinstance(raw, str):
        raise FamilyGap('无法识别变体属性')
    dimensions, values = [], []
    for part in re.split(r'\s+\|\s+|,(?=\s*[^,:|]+:)', raw):
        label, separator, value = part.partition(':')
        if separator:
            dimensions.append(label.strip())
        values.append((value if separator else label).strip())
    return ' | '.join(dimensions) or None, ' | '.join(values) or None


class SorftimePages:
    def __init__(self, cache_file, responses):
        self.responses = responses
        self.cache_dir = cache_file.parent if cache_file else None
        self.entries = json.loads(cache_file.read_text())['_mcp_entries'] if cache_file else {}

    def get(self, asin, page):
        args = {'amz_site': 'US', 'asin': asin, 'page': page}
        entry = self.entries.get(f'US|product_variations|{asin}|{page}')
        path = self.responses / f'{asin}.page-{page}.json' if self.responses else None
        if path and path.is_file():
            envelope = json.loads(path.read_bytes())
            if envelope.get('args') != args or envelope.get('tool') != 'product_variations':
                raise FamilyGap('变体页与美国站、搜索ASIN或请求页不一致')
            data = payload(envelope['result'])
        elif entry:
            if (entry.get('marketplace') != 'US' or entry.get('tool') != 'product_variations'
                    or (entry.get('identity'), entry.get('page'), entry.get('arguments')) != (asin, page, args)):
                raise FamilyGap('缓存的请求身份不一致')
            if entry.get('status') != 'success':
                raise FamilyGap('来源没有可核对的变体数据')
            path = (self.cache_dir / entry['raw_path']).resolve()
            if path.parent != (self.cache_dir / 'api').resolve():
                raise FamilyGap('缓存证据路径无效')
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != entry.get('raw_sha256'):
                raise FamilyGap('缓存证据校验失败')
            data = payload(json.loads(raw))
        else:
            raise FamilyGap(f'缺少第{page}页')
        if not isinstance(data, list) or not data:
            raise FamilyGap('来源没有提供成员名单')
        return data, path.name


def sorftime_members(asin, read_page):
    rows, source = read_page(asin, 1)
    total = positive(rows[0].get('item_total', rows[0].get('ItemTotal')))
    members, sources = [], []
    for page in range(1, (total + 19) // 20 + 1):
        if page > 1:
            rows, source = read_page(asin, page)
        if len(rows) != min(20, total - len(members)):
            raise FamilyGap('成员页长度与总数不一致')
        sources.append(source)
        for row in rows:
            if (positive(row.get('item_total', row.get('ItemTotal'))) != total or
                    positive(row.get('item_index', row.get('ItemIndex'))) != len(members) + 1):
                raise FamilyGap('成员总数或分页序号不一致')
            members.append((row.get('asin', row.get('Asin')), row.get('property', row.get('Property'))))
    return members, 'Sorftime product_variations · ' + ', '.join(sources)


def fallback_members(path, asin, parent):
    raw = json.loads(path.read_bytes())
    provider = {'sellerdex': 'SellerDex', 'sellersprite': '卖家精灵', '卖家精灵': '卖家精灵'}
    label = '提供方未标记'
    if isinstance(raw, dict) and 'provider' in raw:
        label = provider.get(str(raw['provider']).strip().lower())
        if not label:
            raise FamilyGap('备用详情的提供方无法识别')
    data = payload(raw['result'] if isinstance(raw, dict) and 'result' in raw else raw)
    if not isinstance(data, dict) or (data.get('marketplace'), data.get('asin'), data.get('parent')) != ('US', asin, parent):
        raise FamilyGap('备用详情与目标站点、搜索ASIN或父体不一致')
    rows = data.get('variationList')
    if not isinstance(rows, list) or len(rows) != positive(data.get('variations')):
        raise FamilyGap('备用详情的名单与变体总数不一致')
    return [(row.get('asin'), row.get('attribute')) for row in rows], f'{label} 美国站 asin_detail · {path.name}'


def family_rows(record, members, source, known_parents):
    asin, parent = record['ASIN'], record.get('父ASIN')
    children = [child for child, _ in members]
    if (not ASIN.fullmatch(parent or '') or any(not ASIN.fullmatch(child or '') for child in children)
            or len(set(children)) != len(children) or asin not in children):
        raise FamilyGap('缺少父ASIN、目标子体或唯一的有效成员名单')
    if any(known_parents.get(child, parent) != parent for child in children):
        raise FamilyGap('成员与主表中已确认的父ASIN冲突')
    result = []
    for child, raw in members:
        dimension, value = attributes(raw)
        result.append({'自然排名': record['自然排名'], '搜索结果ASIN': asin, '父ASIN': parent, '子ASIN': child,
                       '变体维度': dimension, '变体值': value, '是否搜索结果本身': '是' if child == asin else None,
                       '_sources': {'子ASIN': source, '变体值': source}})
    return result


def merge(data, pages, responses):
    if data.get('marketplace') != 'US':
        raise ValueError('本程序只处理美国站输入。')
    groups = defaultdict(list)
    for row in normalized_variants(data):
        groups[row.get('搜索结果ASIN')].append(row)
    gaps = {}
    candidates = {}
    known_parents = {r['ASIN']: r['父ASIN'] for r in data['records'] if r.get('父ASIN')}
    for record in data['records']:
        asin = record['ASIN']
        if not isinstance(asin, str) or not ASIN.fullmatch(asin):
            raise ValueError('搜索结果ASIN无效。')
        fallback = responses / f'{asin}.detail.json' if responses else None
        has_page = (f'US|product_variations|{asin}|1' in pages.entries or
                    bool(responses and (responses / f'{asin}.page-1.json').is_file()))
        if not has_page and not (fallback and fallback.is_file()):
            if (record.get('变体数量') or 0) > 1 or record.get('父ASIN') not in (None, '', asin):
                gaps[asin] = '本次未提供该家族的成员证据'
            continue
        try:
            members, source = sorftime_members(asin, pages.get)
            verified = family_rows(record, members, source, known_parents)
        except (FamilyGap, KeyError, AttributeError, TypeError, ValueError, OSError) as first_error:
            if not fallback or not fallback.is_file():
                gaps[asin] = str(first_error)
                continue
            try:
                members, source = fallback_members(fallback, asin, record.get('父ASIN'))
                verified = family_rows(record, members, source, known_parents)
            except (ValueError, KeyError, AttributeError, TypeError, OSError) as error:
                gaps[asin] = f'{first_error}；备用详情：{error}'
                continue
        candidates[asin] = (record, verified, source)

    # A non-search child can occur in two proposed families. Compare every claim
    # before applying changes so the outcome does not depend on processing order.
    claims = defaultdict(set)
    for asin, prior in groups.items():
        if asin not in candidates:
            for row in prior:
                if row.get('父ASIN'):
                    claims[row['子ASIN']].add(row['父ASIN'])
    for _, verified, _ in candidates.values():
        for row in verified:
            claims[row['子ASIN']].add(row['父ASIN'])
    for asin, (record, verified, source) in candidates.items():
        if any(len(claims[row['子ASIN']]) != 1 for row in verified):
            gaps[asin] = '成员被不同父体同时认领，名单待核实'
            continue
        groups[asin] = verified
        record['变体数量'] = len(verified)
        record.setdefault('_sources', {})['变体数量'] = source + ' · 完整成员数（含目标ASIN）'
    order = {r['ASIN']: n for n, r in enumerate(data['records'])}
    data['variants'] = [row for asin in sorted(groups, key=lambda k: order.get(k, len(order))) for row in groups[asin]]
    data['variant_gaps'] = gaps
    old_notes = data.get('notes', [])
    data['notes'] = [n for n in old_notes if not str(n).startswith('变体名单核对：')]
    data['notes'].append(f"变体名单核对：副表共{len(data['variants'])}行，{len(gaps)}个搜索结果本轮未从所给证据核实完整名单。")
    data['notes'].extend(f'变体名单核对：{asin} · {reason}' for asin, reason in gaps.items())
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--sorftime-cache', type=Path, help='带 _mcp_entries 和原始响应的 sorftime_cache.json')
    parser.add_argument('--responses', type=Path, help='已保存的逐页响应或备用详情目录')
    args = parser.parse_args()
    if not args.sorftime_cache and not args.responses:
        parser.error('请提供 --sorftime-cache 或 --responses。')
    if args.responses and not args.responses.is_dir():
        parser.error('变体响应目录不存在。')
    data = merge(json.loads(args.input.read_bytes()), SorftimePages(args.sorftime_cache, args.responses), args.responses)
    if args.output.resolve().parent != args.input.resolve().parent:
        for row in data['records']:
            if row.get('_image') and not Path(row['_image']).is_absolute():
                row['_image'] = str((args.input.resolve().parent / row['_image']).resolve())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=args.output.parent, delete=False) as f:
        pending = Path(f.name)
    try:
        pending.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        pending.replace(args.output)
    finally:
        pending.unlink(missing_ok=True)
    print(json.dumps({'variant_rows': len(data['variants']), 'gaps': len(data['variant_gaps'])}))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError) as error:
        sys.exit(str(error))
