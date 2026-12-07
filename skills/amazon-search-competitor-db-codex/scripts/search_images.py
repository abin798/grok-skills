"""Verified local-image attachment with a paced Amazon media-CDN cache.

No Amazon search/product/seller pages are fetched. New media downloads are real
Amazon CDN requests, not provider API requests. Explicit US input snapshots may
seed exact URLs; another size is reusable only for the same ASIN/resource ID.
Seed snapshots/files are read-only and retain their original observation times.
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import datetime as dt
import fcntl
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import ssl
import stat
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import warnings

MAX_BYTES = 15_000_000
CDN_HOSTS = {'m.media-amazon.com', 'images-na.ssl-images-amazon.com',
             'images-eu.ssl-images-amazon.com'}
STOP_FILE = 'MEDIA_NETWORK_STOP'
INTERIM_IMAGE_NOTE = '图片URL不是已嵌入主图；须下载真实图片并完成原生单元格图片渲染及WPS验收。'


class AssetsError(ValueError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _sha(payload):
    return hashlib.sha256(payload).hexdigest()


def _media_url(value):
    if not isinstance(value, str) or any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise AssetsError('missing_or_untrusted_media_url')
    try:
        parsed = urlsplit(value)
        match = re.fullmatch(r'/images/I/([A-Za-z0-9+-]+)(?:\._[A-Za-z0-9_,.-]+)?\.(jpg|jpeg|png)', parsed.path)
        if (parsed.scheme != 'https' or parsed.netloc not in CDN_HOSTS
                or parsed.query or parsed.fragment or not match):
            raise ValueError
    except ValueError:
        raise AssetsError('missing_or_untrusted_media_url') from None
    return value, match[1]


def _inspect(payload, mime=None):
    try:
        from PIL import Image
    except ImportError:
        raise AssetsError('Pillow运行时不可用；未取得可核验图片。') from None
    if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_BYTES:
        raise AssetsError('image_size_invalid')
    if payload.startswith(b'\x89PNG\r\n\x1a\n'):
        expected, ext, media_type = 'PNG', '.png', 'image/png'
    elif payload.startswith(b'\xff\xd8\xff'):
        expected, ext, media_type = 'JPEG', '.jpg', 'image/jpeg'
    else:
        raise AssetsError('image_magic_invalid')
    if mime is not None and mime.split(';', 1)[0].strip().lower() != media_type:
        raise AssetsError('image_mime_magic_mismatch')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(BytesIO(payload)) as image:
                if (image.format != expected or getattr(image, 'n_frames', 1) != 1
                        or image.width < 1 or image.height < 1 or image.width * image.height > 40000000):
                    raise ValueError
                width, height = image.size
                image.verify()
            with Image.open(BytesIO(payload)) as image:
                image.load()
    except Exception:
        raise AssetsError('image_decode_or_dimensions_invalid') from None
    return {'extension': ext, 'mime': media_type, 'width': width, 'height': height,
            'content_sha256': _sha(payload), 'size_bytes': len(payload)}


def _safe_file(root, path):
    root = root.resolve()
    path = Path(path)
    if not path.is_absolute():
        if '..' in path.parts:
            raise AssetsError('image_path_outside_trusted_input')
        path = root / path
    try:
        relative = path.relative_to(root)
    except ValueError:
        raise AssetsError('image_path_outside_trusted_input') from None
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise AssetsError('image_symlink_rejected')
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(root)
        if not resolved.is_file():
            raise ValueError
    except (ValueError, OSError):
        raise AssetsError('image_path_missing_or_outside_trusted_input') from None
    return resolved


def _seed_roots(values):
    """External media directories are opt-in operator configuration only."""
    if not isinstance(values, (list, tuple)):
        raise AssetsError('seed_image_roots_must_be_explicit_paths')
    roots = []
    for value in values:
        if not isinstance(value, (str, os.PathLike)):
            raise AssetsError('seed_image_root_invalid')
        root = Path(value)
        if not root.is_absolute() or '..' in root.parts:
            raise AssetsError('seed_image_root_invalid')
        if any(parent.is_symlink() for parent in (root, *root.parents)):
            raise AssetsError('seed_image_root_symlink_rejected')
        if not root.is_dir():
            raise AssetsError('seed_image_root_invalid')
        root = root.resolve()
        if root not in roots:
            roots.append(root)
    return tuple(roots)


def _seed_file(input_directory, value, approved_roots):
    """Relative images keep the original input-folder boundary."""
    path = Path(value)
    if '..' in path.parts:
        raise AssetsError('image_path_outside_trusted_input')
    if not path.is_absolute():
        return _safe_file(input_directory, path)
    for root in (input_directory, *approved_roots):
        if path.is_relative_to(root):
            return _safe_file(root, path)
    raise AssetsError('image_path_outside_trusted_input')


def _read(path, limit=MAX_BYTES):
    descriptor = None
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError
        with os.fdopen(descriptor, 'rb') as source:
            descriptor = None
            value = source.read(limit + 1)
        if len(value) > limit:
            raise ValueError
        return value
    except (OSError, ValueError):
        raise AssetsError('image_file_missing_unsafe_or_oversize') from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _atomic(path, payload):
    if path.is_symlink() or path.parent.is_symlink():
        raise AssetsError('cache_symlink_rejected')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.' + path.name, delete=False) as target:
            temporary = Path(target.name)
            os.fchmod(target.fileno(), 0o600)
            target.write(payload); target.flush(); os.fsync(target.fileno())
        os.replace(temporary, path)
    except OSError:
        if temporary is not None: temporary.unlink(missing_ok=True)
        raise AssetsError('image_cache_write_failed') from None


def _write_json(path, value):
    _atomic(path, (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode())


@contextmanager
def _lock(root):
    if root.is_symlink():
        raise AssetsError('cache_symlink_rejected')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    objects = root / 'objects'
    if objects.is_symlink():
        raise AssetsError('cache_symlink_rejected')
    objects.mkdir(exist_ok=True, mode=0o700)
    if (root / '.lock').is_symlink():
        raise AssetsError('cache_symlink_rejected')
    with (root / '.lock').open('a+b') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise AssetsError('image_cache_already_in_use') from None
        yield


class ImageCache:
    def __init__(self, cache_dir, *, opener=None, sleep=None, epoch=None, clock=None,
                 min_interval=1.0, timeout=25, progress=None, seed_image_roots=()):
        root = Path(cache_dir).absolute()
        if root.is_symlink(): raise AssetsError('cache_symlink_rejected')
        self.root = root.resolve()
        if (type(min_interval) not in (int, float) or not math.isfinite(min_interval) or not 1 <= min_interval <= 60
                or type(timeout) not in (int, float) or not 0 < timeout <= 25):
            raise AssetsError('media_timeout_or_pacing_invalid')
        self.opener = opener
        self.sleep, self.epoch, self.clock = sleep or time.sleep, epoch or time.time, clock or _now
        self.min_interval, self.timeout, self.progress = min_interval, timeout, progress
        self.seed_image_roots = _seed_roots(seed_image_roots)
        self.index = None
        self.stop = None
        self.network_requests = 0
        self.seed_issues = []

    def _save(self):
        _write_json(self.root / 'images.json', self.index)

    def _load(self):
        path = self.root / 'images.json'
        self.index = {'version': 1, 'images': {}, 'last_network_started_epoch': None}
        if path.exists() or path.is_symlink():
            try:
                path = _safe_file(self.root, path)
                index = json.loads(_read(path, 20 * 1024 * 1024))
                last = index.get('last_network_started_epoch')
                if (index.get('version') != 1 or not isinstance(index.get('images'), dict)
                        or (last is not None and (type(last) not in (int, float)
                            or not math.isfinite(last) or last < 0))):
                    raise ValueError
                self.index = index
            except (ValueError, TypeError):
                raise AssetsError('image_cache_index_invalid') from None
        stop = self.root / STOP_FILE
        self.stop = None
        if stop.exists() or stop.is_symlink():
            # Existence alone stops requests even when a damaged marker cannot
            # be parsed; a cache edit must never silently restore network access.
            self.stop = {'reason': 'existing_media_network_stop'}
            try:
                content = json.loads(_read(_safe_file(self.root, stop), 65536))
                if isinstance(content, dict):
                    self.stop = {k: content[k] for k in ('reason', 'at', 'http_status') if k in content}
            except (AssetsError, ValueError, TypeError):
                pass

    def _stop(self, reason, status=None):
        self.stop = {'reason': reason, 'at': self.clock()}
        if status is not None: self.stop['http_status'] = status
        _write_json(self.root / STOP_FILE, self.stop)

    def _entry(self, url):
        digest = _sha(url.encode())
        entry = self.index['images'].get(digest)
        if entry is None: return None
        try:
            if not isinstance(entry, dict) or entry.get('source_url') != url:
                raise ValueError
            _media_url(entry['source_url'])
            expected = f"objects/{digest}{entry['extension']}"
            if entry['extension'] not in ('.jpg', '.png') or entry['path'] != expected:
                raise ValueError
            path = _safe_file(self.root, entry['path'])
            payload = _read(path)
            details = _inspect(payload, entry['mime'])
            if any(details[k] != entry[k] for k in ('content_sha256', 'size_bytes', 'width', 'height')):
                raise ValueError
            return entry
        except (AssetsError, ValueError, KeyError, TypeError):
            raise AssetsError('cached_image_hash_path_or_content_invalid') from None

    def _store(self, url, payload, provenance, asins):
        details = _inspect(payload)
        digest = _sha(url.encode())
        relative = f"objects/{digest}{details['extension']}"
        entry = dict(details, source_url=url, path=relative, resource_id=_media_url(url)[1],
                     asins=sorted(set(asins)), cached_at=self.clock(), provenance=provenance)
        _atomic(self.root / relative, payload)
        self.index['images'][digest] = entry
        self._save()
        return entry

    def _seed(self, seed_inputs, target_asins):
        for seed in seed_inputs:
            try:
                source = Path(seed)
                if (not source.is_absolute() or source.suffix.lower() != '.json'
                        or source.is_symlink() or not source.is_file()):
                    raise AssetsError('seed_input_path_invalid')
                source = source.resolve()
                raw = _read(source, 30 * 1024 * 1024)
                data = json.loads(raw)
                if (not isinstance(data, dict) or data.get('marketplace', 'US') != 'US'
                        or not isinstance(data.get('records'), list) or not data['records']):
                    raise AssetsError('seed_input_not_US_records')
                for record in data['records']:
                    if not isinstance(record, dict) or not re.fullmatch(r'[A-Z0-9]{10}', str(record.get('ASIN', ''))):
                        raise AssetsError('seed_record_identity_invalid')
                for record in data['records']:
                    # A registered batch can contain thousands of unrelated
                    # rows. Do not read/copy their image files into this cache.
                    if record['ASIN'] not in target_asins:
                        continue
                    try:
                        url = record.get('_image_url') or (record.get('_sources') or {}).get('主图')
                        url, resource = _media_url(url)
                        if not isinstance(record.get('_image'), str) or not record['_image']:
                            raise AssetsError('seed_image_path_missing')
                        local = _seed_file(source.parent, record['_image'], self.seed_image_roots)
                        payload = _read(local)
                        details = _inspect(payload)
                        expected = record.get('_image_sha256')
                        if expected is not None and expected != details['content_sha256']:
                            raise AssetsError('seed_image_hash_mismatch')
                        existing = self._entry(url)
                        if existing is not None and existing['width'] * existing['height'] >= details['width'] * details['height']:
                            if record['ASIN'] not in existing['asins']:
                                existing['asins'].append(record['ASIN']); existing['asins'].sort(); self._save()
                            continue
                        provenance = {'kind': 'seed_input', 'seed_input': str(source),
                                      'seed_input_sha256': _sha(raw), 'seed_image': str(local),
                                      'seed_image_url': url,
                                      'source_captured_at': data.get('captured_at'),
                                      'fetched_at': (record.get('_image_provenance') or {}).get('fetched_at'),
                                      'source_image_sha256': details['content_sha256']}
                        asins = [record['ASIN']]
                        if existing is not None:
                            asins.extend(existing['asins'])
                            provenance['replaced_smaller_cache'] = {
                                key: copy.deepcopy(existing[key]) for key in
                                ('source_url', 'content_sha256', 'width', 'height', 'provenance')}
                        self._store(url, payload, provenance, asins)
                    except (AssetsError, ValueError, TypeError, KeyError, AttributeError) as error:
                        self.seed_issues.append({'seed_input': str(source), 'asin': record.get('ASIN'),
                                                 'reason': str(error) if isinstance(error, AssetsError) else 'seed_image_invalid'})
            except (AssetsError, ValueError, TypeError, OSError) as error:
                self.seed_issues.append({'seed_input': str(seed),
                                         'reason': str(error) if isinstance(error, AssetsError) else 'seed_input_invalid'})

    def _network(self, url):
        _media_url(url)
        if self.stop is not None: raise AssetsError('media_network_stopped')
        # Validate the runtime before making any media request.
        try:
            import PIL.Image
        except ImportError:
            raise AssetsError('Pillow运行时不可用；未请求媒体网络。') from None
        last = self.index.get('last_network_started_epoch')
        if last is not None:
            delay = self.min_interval - (self.epoch() - last)
            if delay > 60:
                raise AssetsError('media_clock_requires_review')
            if delay > 0: self.sleep(delay)
        self.index['last_network_started_epoch'] = self.epoch()
        self._save()
        if self.opener is None:
            self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(),
                urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        self.network_requests += 1
        try:
            request = urllib.request.Request(url, headers={'User-Agent': 'amazon-competitor-bot/1.0',
                                                          'Accept': 'image/jpeg, image/png'})
            with self.opener.open(request, timeout=self.timeout) as response:
                status = response.getcode()
                if response.geturl() != url:
                    self._stop('redirect_refused')
                    raise AssetsError('media_redirect_refused')
                if status != 200:
                    self._stop('http_error', status)
                    raise AssetsError('media_http_error')
                payload = response.read(MAX_BYTES + 1)
                mime = response.headers.get('Content-Type', '')
            if not isinstance(payload, bytes): raise AssetsError('image_response_invalid')
            if re.search(br'(robot\s*check|captcha|enter the characters|access denied|request blocked)', payload[:200000], re.I):
                self._stop('robot_challenge')
                raise AssetsError('media_robot_challenge')
            _inspect(payload, mime)
            return payload
        except urllib.error.HTTPError as error:
            self._stop('http_error', error.code)
            raise AssetsError('media_http_error') from None
        except AssetsError:
            raise
        except Exception:
            self._stop('transport_error')
            raise AssetsError('media_transport_error') from None

    def attach_images(self, data, seed_inputs=()):
        if (not isinstance(data, dict) or data.get('marketplace', 'US') != 'US'
                or not isinstance(data.get('records'), list)
                or any(not isinstance(r, dict) or not re.fullmatch(r'[A-Z0-9]{10}', str(r.get('ASIN', '')))
                       for r in data['records'])):
            raise AssetsError('image_input_not_US_records')
        if not isinstance(seed_inputs, (list, tuple)):
            raise AssetsError('seed_inputs_must_be_explicit_paths')
        result = copy.deepcopy(data)
        with _lock(self.root):
            self._load()
            self.network_requests = 0; self.seed_issues = []
            self._seed(seed_inputs, {record['ASIN'] for record in result['records']})
            gaps = []; reused = 0; failed_urls = {}
            for index, record in enumerate(result['records'], 1):
                provider_url = record.get('_provider_image_url') or record.get('_image_url')
                record['_image'] = None
                record.pop('_image_missing_reason', None)
                try:
                    url, resource = _media_url(provider_url)
                    chosen = url
                    entry = self._entry(url)
                    match_kind = 'exact_url_cache'
                    candidates = [v for v in self.index['images'].values()
                                  if isinstance(v, dict) and v.get('resource_id') == resource
                                  and record['ASIN'] in v.get('asins', [])]
                    candidates.sort(key=lambda v: v.get('width', 0) * v.get('height', 0), reverse=True)
                    if candidates:
                        best = candidates[0]
                        if entry is None or best['width'] * best['height'] > entry['width'] * entry['height']:
                            chosen = candidates[0]['source_url']
                            entry = self._entry(chosen)
                            match_kind = 'same_asin_same_amazon_resource_cache'
                    if entry is None:
                        if url in failed_urls: raise AssetsError(failed_urls[url])
                        payload = self._network(url)
                        entry = self._store(url, payload, {'kind': 'network', 'fetched_at': self.clock()}, [record['ASIN']])
                        match_kind = 'network'
                    else:
                        reused += 1
                        if record['ASIN'] not in entry['asins']:
                            entry['asins'].append(record['ASIN']); entry['asins'].sort(); self._save()
                    if chosen != url:
                        record['_provider_image_url'] = url
                    record['_image_url'] = chosen
                    record.setdefault('_sources', {})['主图'] = chosen
                    record['_image'] = str(_safe_file(self.root, entry['path']))
                    record['_image_sha256'] = entry['content_sha256']
                    record['_image_resource_id'] = resource
                    missing_reasons = record.get('_missing_reasons')
                    if isinstance(missing_reasons, dict):
                        missing_reasons.pop('主图', None)
                    record['_image_provenance'] = {'match': match_kind, 'used_at': self.clock(),
                        'source_url': chosen, 'provider_image_url': url, 'cached_at': entry['cached_at'],
                        'original': copy.deepcopy(entry['provenance']), 'content_sha256': entry['content_sha256']}
                except (AssetsError, KeyError, TypeError, ValueError) as error:
                    reason = str(error) if isinstance(error, AssetsError) else 'image_cache_or_record_invalid'
                    record['_image_missing_reason'] = reason
                    if isinstance(provider_url, str): failed_urls[provider_url] = reason
                    gaps.append({'asin': record['ASIN'], 'reason': reason})
                if self.progress is not None:
                    self.progress({'completed': index, 'total': len(result['records']),
                                   'asin': record['ASIN'], 'attached': bool(record['_image']),
                                   'network_requests': self.network_requests,
                                   'network_stopped': self.stop is not None})
            result['images_complete'] = bool(result['records']) and not gaps
            result['image_gaps'] = gaps
            enrichment = result.get('_enrichment')
            if isinstance(enrichment, dict) and isinstance(enrichment.get('missing_counts'), dict):
                enrichment['missing_counts']['主图'] = len(gaps)
            # Only the now-obsolete URL/missing-image statement is removed.
            # Attaching verified local bytes never asserts rendering or WPS QA.
            if result['images_complete'] and isinstance(result.get('notes'), list):
                result['notes'] = [note for note in result['notes'] if note != INTERIM_IMAGE_NOTE]
            result['media_evidence'] = {'checked_at': self.clock(), 'network_requests': self.network_requests,
                'cache_reuses': reused, 'missing_images': len(gaps), 'seed_issues': self.seed_issues,
                'network_stopped': self.stop is not None, 'stop': copy.deepcopy(self.stop),
                'cache_index': str(self.root / 'images.json'),
                'network_scope': 'Amazon media CDN images only; no Amazon pages'}
            return result


def attach_images(data, cache_dir, seed_inputs=(), *, opener=None, sleep=None, epoch=None,
                  clock=None, min_interval=1.0, timeout=25, progress=None, seed_image_roots=()):
    """Return an attached copy; missing images remain explicit and block completeness."""
    return ImageCache(cache_dir, opener=opener, sleep=sleep, epoch=epoch, clock=clock,
                      min_interval=min_interval, timeout=timeout, progress=progress,
                      seed_image_roots=seed_image_roots).attach_images(data, seed_inputs)
