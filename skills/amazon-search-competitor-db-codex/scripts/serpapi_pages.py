"""Validate SerpApi Amazon search pages and normalize verified organic cards."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from collect_amazon import parse_html, extract_results
import datetime as dt
import hashlib
from html.parser import HTMLParser
import json
import math
import re
from urllib.parse import parse_qs, urlsplit


HEADERS = ('自然排名', '页码', '页内位置', 'ASIN', '主图', '标题', '品牌', '价格',
           '近一月销量', '变体数量', '上架时间', 'FBA配送费', '包装尺寸(cm)', '包装重量(g)',
           '评分', '评论数', '大类BSR排名', '大类', '小类BSR排名', '小类名称', '父ASIN',
           '库存状态', '卖家', '配送方式', '主体所在国家/地区', '公司地址',
           '卖家精灵数据更新时间', '卖家ID', '店铺名称', '公司主体', '卖家ASIN数量',
           '卖家最佳自然排名', '卖家主页')


class ProviderEvidenceError(ValueError):
    pass


@dataclass(frozen=True)
class ApiKey:
    value: str = field(repr=False)


def _keyword(keyword):
    if (not isinstance(keyword, str) or not keyword.strip() or keyword != keyword.strip()
            or len(keyword) > 200 or any(ord(c) < 32 for c in keyword)):
        raise ProviderEvidenceError('搜索词须为原始、非空的单行文本。')


def _date(value):
    if not isinstance(value, str):
        raise ProviderEvidenceError('提供方或接收时间缺失。')
    try:
        parsed = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        raise ProviderEvidenceError('提供方或接收时间无法解析。') from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ProviderEvidenceError('提供方和接收时间必须包含时区。')
    return parsed


class _DeliveryLocation(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth = 0; self.values = []
    def handle_starttag(self, tag, attrs):
        if tag in ('area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'):
            return
        if self.depth:
            self.depth += 1
        elif dict(attrs).get('id') == 'glow-ingress-line2':
            self.depth = 1
    def handle_endtag(self, tag):
        if self.depth:
            self.depth -= 1
    def handle_data(self, data):
        if self.depth:
            self.values.append(data)


def _observed_zipcode(html):
    parser = _DeliveryLocation(); parser.feed(html)
    matches = set(re.findall(r'(?<!\d)(\d{5})(?:-\d{4})?(?!\d)', ' '.join(parser.values)))
    return next(iter(matches)) if len(matches) == 1 else None


def _number(value, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return int(value) if integer and value == int(value) else (None if integer else value)


def _amazon_search_url(value, keyword, page):
    if not isinstance(value, str):
        raise ProviderEvidenceError('提供方缺少Amazon来源URL。')
    u = urlsplit(value)
    if (u.scheme != 'https' or u.hostname not in ('amazon.com', 'www.amazon.com')
            or u.username or u.password or u.path.rstrip('/') != '/s'):
        raise ProviderEvidenceError('提供方返回的不是美国站Amazon搜索页URL。')
    q = parse_qs(u.query)
    if q.get('k') != [keyword] or q.get('page', ['1']) != [str(page)]:
        raise ProviderEvidenceError('Amazon来源URL的搜索词或实际页码不匹配。')
    if any(name in q for name in ('s', 'node', 'rh')):
        raise ProviderEvidenceError('来源URL附加排序/类目过滤，与原始默认关键词搜索不同。')
    return value


def _image_url(value):
    if not isinstance(value, str):
        return None
    u = urlsplit(value)
    if (u.scheme != 'https' or u.username or u.password
            or u.hostname not in ('m.media-amazon.com', 'images-na.ssl-images-amazon.com',
                                  'images-eu.ssl-images-amazon.com')):
        return None
    return value


SERPAPI_ENDPOINT = 'https://serpapi.com/search.json'


def serpapi_search_request_parameters(keyword: str, page: int, zipcode: str | None = None) -> dict:
    """Secret-free query description, not an HTTP request or permission to send."""
    _keyword(keyword)
    if type(page) is not int or page not in (1, 2, 3):
        raise ProviderEvidenceError('只允许独立取得Amazon第1、2、3页。')
    if zipcode is not None and (not isinstance(zipcode, str) or not re.fullmatch(r'\d{5}', zipcode)):
        raise ProviderEvidenceError('美国邮编必须是五位数字。')
    parameters = {'engine': 'amazon', 'amazon_domain': 'amazon.com', 'k': keyword,
                  'page': page, 'language': 'en_US', 'device': 'desktop'}
    if zipcode is not None:
        parameters['delivery_zip'] = zipcode
    return parameters


@dataclass(frozen=True)
class SerpApiCapturedPage:
    requested_page: int
    raw_json: bytes = field(repr=False)
    received_at: str
    raw_html: bytes = field(repr=False)
    raw_html_source_url: str
    raw_html_sha256: str
    html_received_at: str


def _serpapi_date(value):
    # This exact UTC text format is in the provider's Amazon response examples.
    if isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC', value):
        try:
            return dt.datetime.strptime(value, '%Y-%m-%d %H:%M:%S UTC').replace(tzinfo=dt.timezone.utc)
        except ValueError:
            raise ProviderEvidenceError('SerpApi时间日期无效。') from None
    return _date(value)


def _serpapi_page(keyword, capture, zipcode):
    page = capture.requested_page
    if type(page) is not int or page not in (1, 2, 3) or not isinstance(capture.raw_json, bytes):
        raise ProviderEvidenceError('SerpApi捕获页码或原始JSON字节无效。')
    try:
        data = json.loads(capture.raw_json)
    except (ValueError, UnicodeDecodeError):
        raise ProviderEvidenceError('SerpApi响应不是有效JSON。') from None
    if not isinstance(data, dict):
        raise ProviderEvidenceError('SerpApi响应不是对象。')
    metadata = data.get('search_metadata', {})
    if metadata.get('status') != 'Success' or data.get('error'):
        raise ProviderEvidenceError('SerpApi响应未成功，不能作为搜索页证据。')
    parameters = data.get('search_parameters', {})
    if (parameters.get('engine') != 'amazon' or parameters.get('amazon_domain') != 'amazon.com'
            or parameters.get('k') != keyword or str(parameters.get('page', 1)) != str(page)):
        raise ProviderEvidenceError('SerpApi回显站点、关键词或请求页码不匹配。')
    # These parameters are documented for the ordinary desktop keyword query.
    # Unknown result-affecting filters are not silently interpreted as defaults.
    known = {'engine', 'amazon_domain', 'k', 'page', 'language', 'device',
             'delivery_zip', 'no_cache', 'output', 'api_key'}
    if set(parameters) - known:
        raise ProviderEvidenceError('SerpApi响应含未核实的排序、类目或其他查询参数，不能冒充默认搜索。')
    if parameters.get('device', 'desktop') != 'desktop' or parameters.get('language', 'en_US') != 'en_US':
        raise ProviderEvidenceError('SerpApi响应不是本适配器的英文桌面搜索口径。')
    if parameters.get('delivery_zip') != zipcode:
        raise ProviderEvidenceError('SerpApi回显邮编与请求邮编不匹配。')
    information = data.get('search_information', {})
    if type(information.get('page')) is not int or information['page'] != page:
        raise ProviderEvidenceError('SerpApi缺少匹配的Amazon物理页码，不能只凭API查询page声明覆盖。')
    if information.get('query_displayed') != keyword:
        raise ProviderEvidenceError('SerpApi页面展示搜索词缺失或不匹配，无法排除纠词或改写。')
    created = _serpapi_date(metadata.get('created_at'))
    processed = _serpapi_date(metadata.get('processed_at'))
    received = _date(capture.received_at); html_received = _date(capture.html_received_at)
    # SerpApi's UTC strings have second-level precision and use a different
    # clock from local receipts. Keep each clock's own sequence strict.
    provider_clock_ahead = processed - received
    if (processed < created or html_received < received
            or provider_clock_ahead > dt.timedelta(seconds=10)):
        raise ProviderEvidenceError('SerpApi提供方时间、JSON接收时间或HTML接收时间顺序无效。')
    amazon_url = _amazon_search_url(metadata.get('amazon_url'), keyword, page)
    result_id = metadata.get('id')
    raw_url = metadata.get('raw_html_file')
    if not isinstance(result_id, str) or not result_id or not isinstance(raw_url, str):
        raise ProviderEvidenceError('SerpApi缺少结果ID或同次结果的raw_html_file。')
    u = urlsplit(raw_url)
    if (u.scheme != 'https' or u.hostname != 'serpapi.com' or u.username or u.password
            or u.query or u.fragment or not u.path.startswith('/searches/')
            or u.path.rsplit('/', 1)[-1] != result_id + '.html'):
        raise ProviderEvidenceError('SerpApi原始HTML链接不属于该结果ID的官方结果归档。')
    if capture.raw_html_source_url != raw_url:
        raise ProviderEvidenceError('提供的HTML不是从同一结果raw_html_file取得；适配器不会自动访问该URL。')
    if (not isinstance(capture.raw_html, bytes) or not capture.raw_html
            or not isinstance(capture.raw_html_sha256, str)
            or not re.fullmatch(r'[a-f0-9]{64}', capture.raw_html_sha256)
            or hashlib.sha256(capture.raw_html).hexdigest() != capture.raw_html_sha256):
        raise ProviderEvidenceError('SerpApi原始HTML字节缺失或SHA256不匹配。')
    try:
        html = capture.raw_html.decode('utf-8')
    except UnicodeDecodeError:
        raise ProviderEvidenceError('SerpApi原始HTML编码无法核实，需传输层核对。') from None
    if not html.strip() or re.search(r'(id=["\']captchacharacters|<title>\s*(?:Amazon\s+)?(?:Robot Check|CAPTCHA)|Enter the characters you see below)', html, re.I):
        raise ProviderEvidenceError('SerpApi HTML为空或为验证码/机器人检查，不能作为搜索页证据。')
    observed_zip = _observed_zipcode(html)
    if zipcode is not None and observed_zip != zipcode:
        raise ProviderEvidenceError('SerpApi HTML未核实请求邮编，或实际邮编不一致。')
    raw_rows = data.get('organic_results')
    if not isinstance(raw_rows, list):
        raise ProviderEvidenceError('SerpApi缺少organic_results主商品数组。')
    rows = []; previous = 0; ads = 0
    for response_index, row in enumerate(raw_rows, 1):
        if not isinstance(row, dict):
            raise ProviderEvidenceError('SerpApi自然结果条目格式无效。')
        sponsored = row.get('sponsored', False)
        if type(sponsored) is not bool:
            raise ProviderEvidenceError('SerpApi Sponsored标记类型不明，不能默认为自然商品。')
        original_link = row.get('link', '')
        if sponsored or (isinstance(original_link, str) and '/sspa/' in original_link):
            ads += 1; continue
        position = row.get('position')
        if type(position) is not int or position <= previous:
            raise ProviderEvidenceError('SerpApi商品源位置缺失、重复或乱序。')
        previous = position
        asin = row.get('asin'); title = row.get('title')
        if (not isinstance(asin, str) or not re.fullmatch(r'[A-Z0-9]{10}', asin)
                or not isinstance(title, str) or not title.strip()):
            raise ProviderEvidenceError('SerpApi主自然商品的ASIN或标题无效；未知组件未作商品排名。')
        link = row.get('link_clean') or original_link
        if not isinstance(link, str):
            raise ProviderEvidenceError('SerpApi商品链接缺失。')
        parsed = urlsplit(link)
        linked_asin = re.search(r'/(?:dp|gp/product)/([A-Z0-9]{10})(?:[/?]|$)', parsed.path)
        if (parsed.scheme != 'https' or parsed.hostname not in ('amazon.com', 'www.amazon.com')
                or not linked_asin or linked_asin[1] != asin):
            raise ProviderEvidenceError('SerpApi商品链接与ASIN身份不一致。')
        rows.append((response_index, len(rows) + 1, row))
    if not rows:
        raise ProviderEvidenceError('SerpApi该页没有可核实的主自然商品，三页覆盖仍不足。')
    if (not re.search(r'<(?:html\b|!doctype\s+html)', html, re.I)
            or any(item['asin'] not in html for _, _, item in rows)):
        raise ProviderEvidenceError('SerpApi原始HTML不是完整页面，或缺少所返回自然商品ASIN的字面证据。')
    cards = extract_results(parse_html(html), page, amazon_url)
    if [card['ASIN'] for card in cards] != [item['asin'] for _, _, item in rows]:
        raise ProviderEvidenceError('同次HTML的自然商品顺序与SerpApi结果不一致。')
    currency_usd = re.search(r'"currencyInfo"\s*:\s*\{\s*"code"\s*:\s*"USD"', html) is not None
    for (_, _, item), card in zip(rows, cards):
        price = _number(item.get('extracted_price'))
        if currency_usd and price is not None and card.get('价格') == price:
            item['_verified_usd'] = price
    evidence = {'page': page, 'api_requested_page': page, 'provider_current_page': information['page'],
                'provider_result_id': result_id, 'provider_created_at': metadata['created_at'],
                'provider_processed_at': metadata['processed_at'], 'received_at': capture.received_at,
                'html_received_at': capture.html_received_at, 'url': amazon_url, 'html_asin_order_verified': True,
                'raw_html_source_url': raw_url, 'raw_html_sha256': capture.raw_html_sha256,
                'raw_response_sha256': hashlib.sha256(capture.raw_json).hexdigest(),
                'requested_zipcode': zipcode, 'observed_zipcode': observed_zip,
                'organic_items_before_dedup': len(rows), 'excluded_sponsored': ads}
    if provider_clock_ahead > dt.timedelta(0):
        evidence['provider_clock_ahead_seconds'] = provider_clock_ahead.total_seconds()
    return rows, evidence, created, processed, received


def _serpapi_sales_lower_bound(value):
    """Map only Amazon's explicit monthly ``N[KM]+`` lower-bound wording."""
    if not isinstance(value, str) or len(value) > 100:
        return None
    match = re.fullmatch(r'((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*([KM])?\+\s+bought in past month',
                         value.strip(), re.I)
    if match is None:
        return None
    try:
        count = Decimal(match[1].replace(',', '')) * {'K': 1000, 'M': 1000000, '': 1}[(match[2] or '').upper()]
        return int(count) if count.is_finite() and count >= 0 and count == count.to_integral_value() else None
    except (InvalidOperation, ValueError):
        return None


def normalize_serpapi_pages(keyword: str, captures: list[SerpApiCapturedPage],
                            requested_zipcode: str | None = None) -> dict:
    """Normalize supplied JSON and same-result HTML bytes without HTTP access.

    Incomplete or ambiguous evidence remains incomplete; images are source URLs,
    not downloaded files. Prices are kept as raw evidence until currency is
    explicitly verified by an enrichment source, rather than inferring USD.
    """
    serpapi_search_request_parameters(keyword, 1, requested_zipcode)
    result = {'keyword': keyword, 'marketplace': 'US', 'requested_pages': 3,
              'status': 'incomplete', 'search_coverage_complete': False,
              'fetch_backend': 'serpapi-amazon-search', 'records': [], 'variants': [],
              'pages_collected': [], 'source_gaps': [], 'images_complete': False,
              'enrichment_complete': False, 'captured_at': None, 'search_finished_at': None,
              'delivery_postcode': None, 'requested_postcode': requested_zipcode,
              'notes': ['自然排名依据SerpApi的Amazon三页快照及同结果HTML证据，不使用数据库销量排序。',
                        'organic_results也可能含Sponsored；仅保留该主商品数组中排除广告后的ASIN首现顺序。',
                        '提供方源position与过滤后的页内位置分开保存；其他广告/品牌/视频数组不并入。',
                        '近一月销量仅映射明确的N[KM]+ bought in past month原文；加号表示下限，不是确切月销量或第三方估算。',
                        '缩略图URL和价格原文仅作来源证据，未伪称本地图或高清图；未确认币种时主表价格留空。']}
    seen_pages = set(); seen_ids = set(); seen_asins = set(); signatures = set()
    created_times = []; processed_times = []; received_times = []
    for capture in sorted(captures, key=lambda value: value.requested_page):
        try:
            if capture.requested_page in seen_pages:
                raise ProviderEvidenceError('同一页有多份SerpApi响应，不能混用不同轮结果。')
            if capture.requested_page != len(result['pages_collected']) + 1:
                raise ProviderEvidenceError('前序物理页未核实，后续页无法确定自然排名。')
            seen_pages.add(capture.requested_page)
            rows, evidence, created, processed, received = _serpapi_page(keyword, capture, requested_zipcode)
            signature = tuple(item['asin'] for _, _, item in rows)
            if signature in signatures or evidence['provider_result_id'] in seen_ids:
                raise ProviderEvidenceError('SerpApi不同页重复了ASIN序列或结果ID，无法证明三页独立分页。')
            signatures.add(signature); seen_ids.add(evidence['provider_result_id'])
            result['pages_collected'].append(evidence)
            created_times.append(created); processed_times.append(processed); received_times.append(received)
            for response_index, organic_position, item in rows:
                asin = item['asin']
                if asin in seen_asins:
                    continue
                seen_asins.add(asin)
                row = dict.fromkeys(HEADERS)
                row.update({'自然排名': len(result['records']) + 1, '页码': capture.requested_page,
                            '页内位置': organic_position, 'ASIN': asin, '标题': item['title'].strip(),
                            '品牌': item.get('brand') if isinstance(item.get('brand'), str) else None,
                            '评分': _number(item.get('rating')), '评论数': _number(item.get('reviews'), integer=True)})
                if item.get('no_featured_offers_available') is True:
                    row['库存状态'] = '无购买框'
                image = _image_url(item.get('thumbnail'))
                row.update({'_image_url': image, '_provider': 'serpapi',
                            '_provider_result_id': evidence['provider_result_id'],
                            '_provider_position': item['position'], '_provider_response_index': response_index,
                            '_provider_created_at': evidence['provider_created_at'],
                            '_provider_processed_at': evidence['provider_processed_at'],
                            '_received_at': capture.received_at,
                            '_raw_response_sha256': evidence['raw_response_sha256'],
                            '_raw_html_sha256': evidence['raw_html_sha256'],
                            '_raw_html_source_url': evidence['raw_html_source_url'],
                            '_price_display': item.get('price') if isinstance(item.get('price'), str) else None,
                            '_provider_extracted_price': _number(item.get('extracted_price')),
                            '_sales_display': item.get('bought_last_month') if isinstance(item.get('bought_last_month'), str) else None,
                            '_sources': {name: evidence['url'] for name in ('自然排名', '页码', '页内位置', 'ASIN', '标题', '评分', '评论数')}})
                if row.get('库存状态'):
                    row['_sources']['库存状态'] = evidence['url']
                elif '_verified_usd' in item:
                    row['价格'] = item['_verified_usd']
                    row['_sources']['价格'] = evidence['url'] + ' · 同次HTML核对美元价格'
                    if 'Exclusive Prime price' in (item.get('offers') or []):
                        row['_sources']['价格'] += ' · Prime专享展示价'
                if image:
                    row['_sources']['主图'] = image
                sales = _serpapi_sales_lower_bound(row['_sales_display'])
                if sales is not None:
                    row['近一月销量'] = sales
                    row['_sales_lower_bound'] = True
                    row['_sales_estimated'] = False
                    row['_sources']['近一月销量'] = evidence['url']
                result['records'].append(row)
        except (ProviderEvidenceError, AttributeError, TypeError, KeyError, ValueError) as error:
            result['source_gaps'].append({'page': getattr(capture, 'requested_page', None),
                                          'reason': str(error) if isinstance(error, ProviderEvidenceError) else 'SerpApi响应结构无法识别，未猜测字段。'})
            break
    pages = {page['page'] for page in result['pages_collected']}
    missing = sorted({1, 2, 3} - pages)
    if missing:
        result['source_gaps'].append({'reason': '缺少可核验的Amazon物理搜索页。', 'pages': missing})
    if created_times:
        result['captured_at'] = min(created_times).isoformat()
        result['search_finished_at'] = max(processed_times).isoformat()
        result['provider_responses_received_at'] = max(received_times).isoformat()
        postcodes = [page['observed_zipcode'] for page in result['pages_collected']]
        if postcodes[0] is not None and len(set(postcodes)) == 1:
            result['delivery_postcode'] = postcodes[0]
    complete = pages == {1, 2, 3} and not result['source_gaps']
    result['search_coverage_complete'] = complete
    result['status'] = 'search_complete' if complete else 'incomplete'
    result['image_urls_complete'] = bool(result['records']) and all(row['_image_url'] for row in result['records'])
    return result
