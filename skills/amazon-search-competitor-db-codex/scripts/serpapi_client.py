"""Checkpointed SerpApi Amazon searches with same-result HTML archives."""
from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile
from typing import Callable
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urlsplit, urlunsplit
import urllib.error
import urllib.request

from serpapi_pages import (
    ApiKey, ProviderEvidenceError, SERPAPI_ENDPOINT, SerpApiCapturedPage,
    _amazon_search_url, normalize_serpapi_pages, serpapi_search_request_parameters,
)

ACCOUNT_ENDPOINT = 'https://serpapi.com/account.json'
KEYCHAIN_SERVICE = 'amazon-competitor-bot.serpapi'
HASH_SCOPE = 'sha256_of_sanitized_stored_json_bytes'
_ACCOUNT_TEXT = {'account_status', 'plan_id', 'plan_name', 'plan_renewal_date'}
_ACCOUNT_NUMBERS = {'plan_monthly_price', 'searches_per_month', 'plan_searches_left',
                    'extra_credits', 'total_searches_left', 'this_month_usage',
                    'this_hour_searches', 'last_hour_searches', 'account_rate_limit_per_hour'}
_SECRET_FIELDS = {'api_key', 'apikey', 'access_token', 'authorization'}
_HELD = {'search_pending', 'search_held', 'evidence_held'}
_STATES = _HELD | {'ready', 'search_received', 'html_pending', 'html_held', 'complete'}
_ARCHIVE_ATTEMPTS = 2


class SerpApiClientError(ProviderEvidenceError):
    """Fixed, secret-free errors only; never attach provider exception text."""


class ArchiveTransientError(SerpApiClientError):
    """A safe retry of the already identified, read-only result archive."""


def _archive_attempts(entry):
    value = entry.get('archive_attempts', int('html_requested_at' in entry))
    if type(value) is not int or not 0 <= value <= _ARCHIVE_ATTEMPTS:
        raise SerpApiClientError('网页归档请求次数检查点无效。')
    return value


def _transient_archive_error(error):
    if isinstance(error, urllib.error.HTTPError):
        return error.code in (500, 502, 503, 504)
    if isinstance(error, urllib.error.URLError):
        error = error.reason
    return isinstance(error, (TimeoutError, ConnectionError))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _keychain_key():
    if os.environ.get('SERPAPI_API_KEY'):
        return os.environ['SERPAPI_API_KEY']
    if sys.platform == 'darwin':
        result = subprocess.run(['/usr/bin/security', 'find-generic-password', '-s', KEYCHAIN_SERVICE,
                                 '-a', 'api', '-w'], capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            return result.stdout.strip()
    return None


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')


def _redact(value, secret):
    """Remove named credentials and literal/URL-encoded echoes recursively."""
    if isinstance(value, dict):
        return {_redact(str(k), secret): ('[REDACTED]' if str(k).lower() in _SECRET_FIELDS
                                        else _redact(v, secret)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v, secret) for v in value]
    if not isinstance(value, str):
        return value
    for variant in sorted({secret, quote(secret, safe=''), quote_plus(secret)}, key=len, reverse=True):
        value = value.replace(variant, '[REDACTED]')
    # Provider pagination/metadata may echo authenticated query URLs. Keep the
    # source URL without credential parameters rather than saving secret URLs.
    if value.startswith(('https://', 'http://')):
        try:
            parsed = urlsplit(value)
            query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                     if k.lower() not in _SECRET_FIELDS]
            value = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))
        except ValueError:
            return '[REDACTED INVALID URL]'
    return value


def _archive_url(data):
    metadata = data.get('search_metadata')
    if not isinstance(metadata, dict):
        raise SerpApiClientError('SerpApi缺少可核实的结果元数据。')
    ident, url = metadata.get('id'), metadata.get('raw_html_file')
    if not isinstance(ident, str) or not re.fullmatch(r'[a-f0-9]{24}', ident) or not isinstance(url, str):
        raise SerpApiClientError('SerpApi缺少可核实的结果ID或HTML归档链接。')
    try:
        u = urlsplit(url)
        valid = (u.scheme == 'https' and u.netloc == 'serpapi.com' and not u.query and not u.fragment
                 and re.fullmatch(r'/searches/[A-Za-z0-9_-]{1,128}/' + re.escape(ident) + r'\.html', u.path))
    except ValueError:
        valid = False
    if not valid:
        raise SerpApiClientError('HTML必须是该结果ID在serpapi.com的同次官方归档。')
    return url


def _validate_identity(keyword, page, zipcode, data):
    """Fail closed before archive retrieval; the adapter still validates all evidence."""
    metadata = data.get('search_metadata', {})
    params = data.get('search_parameters', {})
    info = data.get('search_information', {})
    if (not isinstance(metadata, dict) or not isinstance(params, dict) or not isinstance(info, dict)
            or metadata.get('status') != 'Success' or data.get('error')):
        raise SerpApiClientError('SerpApi未返回成功的搜索响应；保留证据并停止。')
    if (params.get('engine') != 'amazon' or params.get('amazon_domain') != 'amazon.com'
            or params.get('k') != keyword or str(params.get('page', 1)) != str(page)
            or type(info.get('page')) is not int or info['page'] != page
            or info.get('query_displayed') != keyword):
        raise SerpApiClientError('SerpApi站点、搜索词或Amazon物理页码证据不匹配；未猜测页码。')
    known = {'engine', 'amazon_domain', 'k', 'page', 'language', 'device',
             'delivery_zip', 'no_cache', 'output', 'api_key'}
    if (set(params) - known or params.get('language', 'en_US') != 'en_US'
            or params.get('device', 'desktop') != 'desktop'
            or (zipcode is not None and params.get('delivery_zip') != zipcode)):
        raise SerpApiClientError('SerpApi回显查询口径含未核实字段或与请求不符。')
    _amazon_search_url(metadata.get('amazon_url'), keyword, page)
    return _archive_url(data)


def _atomic_write(path, payload):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.' + path.name + '.', delete=False) as file:
            tmp = Path(file.name)
            if hasattr(os, "fchmod"):
                os.fchmod(file.fileno(), 0o600)
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
        if os.name == "nt":
            return
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        raise SerpApiClientError('无法持久保存SerpApi检查点或证据；停止发送请求。') from None


@contextmanager
def _locked(directory):
    try:
        import fcntl
    except ImportError:
        raise SerpApiClientError("实时搜索需要支持文件锁的 macOS 或 Linux 环境。") from None
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = (directory / '.lock').open('a+b')
    except OSError:
        raise SerpApiClientError('无法打开SerpApi工作目录。') from None
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SerpApiClientError('该SerpApi工作目录已有运行中的请求。') from None
        yield
    finally:
        lock.close()


class SerpApiClient:
    def __init__(self, *, key_getter: Callable[[], str | ApiKey | None] | None = None,
                 opener=None, clock: Callable[[], str] | None = None, timeout=90):
        self._key_getter = key_getter or _keychain_key
        self._opener = opener
        self._clock = clock or _now
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 90:
            raise SerpApiClientError('SerpApi请求超时必须介于0和90秒之间。')
        self._timeout = timeout

    def _key(self):
        try:
            value = self._key_getter()
        except Exception:
            raise SerpApiClientError('无法读取专用SerpApi凭据。') from None
        if isinstance(value, ApiKey):
            value = value.value
        if (not isinstance(value, str) or not 16 <= len(value) <= 4096
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)):
            raise SerpApiClientError('尚未配置有效的专用SerpApi凭据。')
        return ApiKey(value)

    def _get(self, url, *, limit):
        # Only these two exact API endpoints or a validated archive can reach
        # urllib. No Amazon URL or provider redirect is ever followed.
        base = urlsplit(url)
        if not (base.scheme == 'https' and base.netloc == 'serpapi.com' and not base.fragment
                and (base.path in ('/account.json', '/search.json')
                     or (not base.query and re.fullmatch(r'/searches/[A-Za-z0-9_-]{1,128}/[a-f0-9]{24}\.html', base.path)))):
            raise SerpApiClientError('拒绝访问未允许的SerpApi端点。')
        if self._opener is None:
            self._opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}), _NoRedirect(),
                urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        try:
            request = urllib.request.Request(url, headers={'User-Agent': 'amazon-competitor-bot/1.0',
                                                         'Accept': 'application/json, text/html'})
            with self._opener.open(request, timeout=self._timeout) as response:
                if response.getcode() != 200 or response.geturl() != url:
                    raise SerpApiClientError('SerpApi状态码异常或出现重定向；未重试。')
                payload = response.read(limit + 1)
                if not isinstance(payload, bytes) or len(payload) > limit:
                    raise SerpApiClientError('SerpApi响应格式异常或超过证据大小上限；未重试。')
                return payload
        except Exception as error:
            # urllib errors commonly contain the authenticated URL. Never
            # rethrow them, interpolate them, log them or retain their cause.
            if base.path.startswith('/searches/') and _transient_archive_error(error):
                raise ArchiveTransientError('同一次搜索的网页归档暂时不可用。') from None
            raise SerpApiClientError('SerpApi请求失败或结果不确定；未自动重试。') from None

    def _json(self, payload):
        try:
            data = json.loads(payload)
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (ValueError, UnicodeError, TypeError):
            raise SerpApiClientError('SerpApi响应不是可核实的JSON对象；未重试。') from None

    def _account(self, key):
        data = self._json(self._get(ACCOUNT_ENDPOINT + '?' + urlencode({'api_key': key.value}), limit=1024 * 1024))
        if data.get('error'):
            raise SerpApiClientError('SerpApi账户检查失败；未保存账户原始响应。')
        result = {}
        for name in _ACCOUNT_TEXT:
            value = data.get(name)
            if value is None and name == 'plan_renewal_date':
                result[name] = None
            elif isinstance(value, str) and len(value) <= 120:
                result[name] = _redact(value, key.value)
        for name in _ACCOUNT_NUMBERS:
            value = data.get(name)
            if type(value) in (int, float) and math.isfinite(value) and value >= 0:
                result[name] = value
        result.update({'checked_at': self._clock(), 'source_url': ACCOUNT_ENDPOINT})
        return result

    def account_summary(self):
        """Free account query; return only quota/plan/status fields, never raw data."""
        return self._account(self._key())

    def _checkpoint(self, directory, keyword, zipcode):
        path = directory / 'checkpoint.json'
        if not path.exists():
            checkpoint = {'schema_version': 1, 'provider': 'serpapi', 'keyword': keyword,
                          'zipcode': zipcode, 'requested_pages': [1, 2, 3],
                          'search_endpoint': SERPAPI_ENDPOINT, 'response_hash_scope': HASH_SCOPE,
                          'wire_response_persisted': False,
                          'pages': {str(p): {'state': 'ready'} for p in (1, 2, 3)}}
            _atomic_write(path, _json_bytes(checkpoint))
            return checkpoint
        try:
            checkpoint = json.loads(path.read_bytes())
            if (checkpoint['schema_version'] != 1 or checkpoint['provider'] != 'serpapi'
                    or checkpoint['keyword'] != keyword or checkpoint['zipcode'] != zipcode
                    or checkpoint['requested_pages'] != [1, 2, 3]
                    or checkpoint['response_hash_scope'] != HASH_SCOPE
                    or set(checkpoint['pages']) != {'1', '2', '3'}
                    or any(v['state'] not in _STATES for v in checkpoint['pages'].values())):
                raise ValueError
            return checkpoint
        except (OSError, ValueError, KeyError, TypeError):
            raise SerpApiClientError('SerpApi检查点无效或与本次关键词/邮编不匹配；不会发送请求。') from None

    def _stored_json(self, directory, page, entry):
        try:
            payload = (directory / f'page-{page}.response.json').read_bytes()
            if _sha(payload) != entry['raw_response_sha256']:
                raise ValueError
            return payload, self._json(payload)
        except (OSError, ValueError, KeyError):
            raise SerpApiClientError('SerpApi已保存JSON缺失或哈希不匹配；不会重新搜索。') from None

    def _capture(self, directory, page, entry):
        raw, data = self._stored_json(directory, page, entry)
        try:
            html = (directory / f'page-{page}.html').read_bytes()
            if _sha(html) != entry['raw_html_sha256'] or _archive_url(data) != entry['raw_html_source_url']:
                raise ValueError
            return SerpApiCapturedPage(page, raw, entry['received_at'], html,
                                      entry['raw_html_source_url'], entry['raw_html_sha256'],
                                      entry['html_received_at'])
        except (OSError, ValueError, KeyError):
            raise SerpApiClientError('SerpApi已保存HTML缺失或哈希不匹配；不会重新搜索。') from None

    def fetch_three_pages(self, keyword, work_dir, zipcode=None):
        """Request pages 1, 2, 3 serially once; resume archives, never blind-retry search.

        Use a fresh work directory for an explicitly authorized new pilot. A
        pending/failed chargeable search is held indefinitely for reconciliation.
        Same-result HTML archives can be retried on a subsequent explicit call.
        """
        serpapi_search_request_parameters(keyword, 1, zipcode)
        directory = Path(work_dir).resolve() / 'serpapi'
        with _locked(directory):
            checkpoint = self._checkpoint(directory, keyword, zipcode)
            save = lambda: _atomic_write(directory / 'checkpoint.json', _json_bytes(checkpoint))
            captures = []
            key = None
            account = None
            for page in (1, 2, 3):
                entry = checkpoint['pages'][str(page)]
                if entry['state'] in _HELD:
                    break
                if entry['state'] == 'complete':
                    capture = self._capture(directory, page, entry)
                    candidate = normalize_serpapi_pages(keyword, captures + [capture], zipcode)
                    if len(candidate['pages_collected']) != len(captures) + 1:
                        entry.update({'state': 'evidence_held', 'hold_reason': 'adapter_evidence_validation_failed'})
                        save()
                        break
                    captures.append(capture)
                    continue
                if entry['state'] == 'ready':
                    if any((directory / name).exists() or (directory / name).is_symlink()
                           for name in (f'page-{page}.response.json', f'page-{page}.html')):
                        entry.update({'state': 'evidence_held', 'hold_reason': 'unbound_existing_page'})
                        save()
                        break
                    if account is None:
                        key = self._key()
                        account = self._account(key)
                        needed = sum(v['state'] == 'ready' for v in checkpoint['pages'].values())
                        if (account.get('account_status') != 'Active' or account.get('plan_monthly_price') != 0
                                or account.get('plan_id') != 'free'
                                or account.get('total_searches_left', -1) < needed):
                            raise SerpApiClientError('未核实有效免费计划或免费额度不足；未发送搜索请求。')
                        checkpoint['account_before'] = account
                        save()
                    params = serpapi_search_request_parameters(keyword, page, zipcode)
                    entry.update({'state': 'search_pending', 'request_parameters': params,
                                  'search_requested_at': self._clock()})
                    save()  # Durable before any potentially chargeable operation.
                    try:
                        wire = self._get(SERPAPI_ENDPOINT + '?' + urlencode(dict(params, api_key=key.value)),
                                         limit=10 * 1024 * 1024)
                        received = self._clock()
                        data = self._json(wire)
                        try:
                            _validate_identity(keyword, page, zipcode, data)
                            identity_verified = True
                        except ProviderEvidenceError:
                            identity_verified = False
                        raw = _json_bytes(_redact(data, key.value))
                        del wire, data
                        _atomic_write(directory / f'page-{page}.response.json', raw)
                        entry.update({'state': 'search_received', 'received_at': received,
                                      'raw_response_path': f'page-{page}.response.json',
                                      'raw_response_sha256': _sha(raw), 'response_hash_scope': HASH_SCOPE,
                                      'original_identity_verified': identity_verified})
                        save()
                    except Exception:
                        entry.update({'state': 'search_held', 'hold_reason': 'search_outcome_uncertain_or_invalid'})
                        save()
                        break
                try:
                    raw, data = self._stored_json(directory, page, entry)
                    if entry.get('original_identity_verified') is not True:
                        raise SerpApiClientError('原响应归档链接或页码尚未核实。')
                    archive = _validate_identity(keyword, page, zipcode, data)
                except ProviderEvidenceError:
                    entry.update({'state': 'evidence_held', 'hold_reason': 'search_schema_or_physical_page_unverified'})
                    save()
                    break
                html_path = directory / f'page-{page}.html'
                if html_path.exists() or html_path.is_symlink():
                    entry.update({'state': 'evidence_held', 'hold_reason': 'unbound_existing_page'})
                    save()
                    break
                while (not entry.get('archive_failure_final')
                       and _archive_attempts(entry) < _ARCHIVE_ATTEMPTS):
                    entry.update({'state': 'html_pending', 'raw_html_source_url': archive,
                                  'html_requested_at': self._clock(),
                                  'archive_attempts': _archive_attempts(entry) + 1})
                    save()
                    try:
                        html = self._get(archive, limit=50 * 1024 * 1024)
                        if key is None:
                            key = self._key()
                        if any(v.encode() in html for v in {key.value, quote(key.value, safe=''), quote_plus(key.value)}):
                            raise SerpApiClientError('SerpApi HTML含凭据回显；未持久保存。')
                        html_received = self._clock()
                        _atomic_write(directory / f'page-{page}.html', html)
                    except Exception as error:
                        entry.update({'state': 'html_held', 'hold_reason': 'same_result_html_unavailable',
                                      'archive_failure_final': not isinstance(error, ArchiveTransientError)})
                        save()
                        continue
                    entry.update({'state': 'complete', 'raw_html_path': f'page-{page}.html',
                                  'raw_html_sha256': _sha(html), 'html_received_at': html_received})
                    entry.pop('hold_reason', None)
                    save()
                    break
                if entry['state'] != 'complete':
                    break
                capture = self._capture(directory, page, entry)
                candidate = normalize_serpapi_pages(keyword, captures + [capture], zipcode)
                if len(candidate['pages_collected']) != len(captures) + 1:
                    entry.update({'state': 'evidence_held', 'hold_reason': 'adapter_evidence_validation_failed'})
                    save()
                    break
                captures.append(capture)
            result = normalize_serpapi_pages(keyword, captures, zipcode)
            held = next((p for p in (1, 2, 3) if checkpoint['pages'][str(p)]['state'] != 'complete'), None)
            result['transport'] = {'state': 'complete' if result['search_coverage_complete'] else 'held',
                                   'checkpoint_path': str(directory / 'checkpoint.json'),
                                   'evidence_directory': str(directory), 'held_page': held,
                                   'response_hash_scope': HASH_SCOPE,
                                   'wire_response_persisted': False}
            if held is not None:
                entry = checkpoint['pages'][str(held)]
                result['transport']['page_state'] = entry['state']
                result['transport']['hold_reason'] = entry.get('hold_reason', 'prior_search_outcome_uncertain')
            return result
