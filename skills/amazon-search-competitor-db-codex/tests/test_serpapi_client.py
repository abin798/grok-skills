"""Synthetic transport tests: no network, accounts, environment keys or Keychain."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlsplit
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import serpapi_client as client
import serpapi_pages as adapter

KEY = 'SYNTHETIC_ONLY_SECRET_ABC123'
KEYWORD = 'synthetic wreath'
NOW = '2026-11-17T11:00:00+00:00'
ACCOUNT = {'account_status': 'Active', 'plan_id': 'free', 'plan_name': 'Free Plan',
           'plan_monthly_price': 0, 'total_searches_left': 250, 'searches_per_month': 250,
           'this_month_usage': 0, 'account_rate_limit_per_hour': 100,
           'api_key': KEY, 'account_email': 'synthetic@example.invalid',
           'account_id': 'private-synthetic-account'}


def data(page):
    ident = f'{page:024x}'
    asin = f'B0TEST{page:04d}'
    return {'search_metadata': {'id': ident, 'status': 'Success',
             'created_at': '2026-11-17 10:00:00 UTC', 'processed_at': '2026-11-17 10:00:01 UTC',
             'amazon_url': f'https://www.amazon.com/s?k=synthetic+wreath&page={page}',
             'raw_html_file': f'https://serpapi.com/searches/synthetic-owner/{ident}.html'},
            'search_parameters': dict(adapter.serpapi_search_request_parameters(KEYWORD, page), api_key=KEY),
            'search_information': {'page': page, 'query_displayed': KEYWORD},
            'organic_results': [{'position': 2, 'asin': asin, 'title': f'Synthetic {page}',
                                 'link': f'https://www.amazon.com/dp/{asin}',
                                 'thumbnail': 'https://m.media-amazon.com/images/I/synthetic.jpg'}]}


def html(page):
    return (f'<html><span id="glow-ingress-line2">Synthetic city 90001</span>'
            f'<div data-component-type="s-search-result" data-asin="B0TEST{page:04d}"></div></html>').encode()


class Reply:
    def __init__(self, url, body, code=200, actual_url=None):
        self.url, self.body, self.code = actual_url or url, body, code
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def getcode(self): return self.code
    def geturl(self): return self.url
    def read(self, size): return self.body[:size]


class FakeOpener:
    def __init__(self, *, account=None, pages=None, callback=None):
        self.account = copy.deepcopy(ACCOUNT if account is None else account)
        self.pages = {p: data(p) for p in (1, 2, 3)} if pages is None else pages
        self.calls = []
        self.callback = callback
    def open(self, request, timeout):
        u = urlsplit(request.full_url)
        q = parse_qs(u.query)
        page = int(q['page'][0]) if 'page' in q else None
        self.calls.append((u.hostname, u.path, page, timeout))
        if self.callback:
            result = self.callback(request, timeout)
            if result is not None: return result
        if u.path == '/account.json':
            body = json.dumps(self.account).encode()
        elif u.path == '/search.json':
            body = json.dumps(self.pages[page]).encode()
        else:
            page = int(Path(u.path).stem, 16)
            body = html(page)
        return Reply(request.full_url, body)
    @property
    def search_pages(self): return [p for _, path, p, _ in self.calls if path == '/search.json']


def make(opener, **kwargs):
    return client.SerpApiClient(key_getter=lambda: KEY, opener=opener, clock=lambda: NOW, **kwargs)


class SerpApiTransportOffline(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        # A mistaken fallback must fail locally, never touch a network/Keychain.
        self.network = mock.patch('urllib.request.build_opener', side_effect=AssertionError('network forbidden'))
        self.network.start(); self.addCleanup(self.network.stop)
        self.keychain = mock.patch('serpapi_client._keychain_key', side_effect=AssertionError('Keychain forbidden'))
        self.keychain.start(); self.addCleanup(self.keychain.stop)
    def checkpoint(self):
        return json.loads((self.root / 'serpapi/checkpoint.json').read_bytes())
    def fetch(self, opener, **kwargs):
        return make(opener).fetch_three_pages(KEYWORD, self.root, **kwargs)

    def test_three_serial_pages_exact_archive_only_and_durable_pending(self):
        def check_pending(request, timeout):
            u = urlsplit(request.full_url)
            if u.path == '/search.json':
                p = parse_qs(u.query)['page'][0]
                self.assertEqual(self.checkpoint()['pages'][p]['state'], 'search_pending')
                self.assertEqual(parse_qs(u.query)['engine'], ['amazon'])
                self.assertEqual(parse_qs(u.query)['k'], [KEYWORD])
        opener = FakeOpener(callback=check_pending)
        result = self.fetch(opener)
        self.assertTrue(result['search_coverage_complete'])
        self.assertEqual(opener.search_pages, [1, 2, 3])
        self.assertEqual([p[1] for p in opener.calls], ['/account.json', '/search.json',
             '/searches/synthetic-owner/000000000000000000000001.html', '/search.json',
             '/searches/synthetic-owner/000000000000000000000002.html', '/search.json',
             '/searches/synthetic-owner/000000000000000000000003.html'])
        self.assertTrue(all(host == 'serpapi.com' and timeout == 90 for host, _, _, timeout in opener.calls))
        self.assertEqual([r['页码'] for r in result['records']], [1, 2, 3])
        self.assertEqual(self.checkpoint()['account_before']['account_rate_limit_per_hour'], 100)

    def test_sanitized_json_hash_matches_saved_bytes_no_credentials_or_account_identity(self):
        pages = {p: data(p) for p in (1, 2, 3)}
        pages[1]['other'] = {'api_key': 'A_DIFFERENT_ECHO', 'note': 'prefix ' + KEY,
                              'url': 'https://serpapi.com/search.json?' + urlencode({'api_key': KEY, 'page': 2})}
        result = self.fetch(FakeOpener(pages=pages))
        text = ''.join(p.read_text() for p in (self.root / 'serpapi').iterdir() if p.is_file())
        for forbidden in (KEY, 'A_DIFFERENT_ECHO', 'synthetic@example.invalid', 'private-synthetic-account'):
            self.assertNotIn(forbidden, text)
            self.assertNotIn(forbidden, json.dumps(result))
        for page in result['pages_collected']:
            raw = (self.root / f"serpapi/page-{page['page']}.response.json").read_bytes()
            self.assertEqual(page['raw_response_sha256'], hashlib.sha256(raw).hexdigest())
            self.assertEqual(self.checkpoint()['response_hash_scope'], client.HASH_SCOPE)
            self.assertEqual(json.loads(raw)['search_parameters']['api_key'], '[REDACTED]')
        saved = json.loads((self.root / 'serpapi/page-1.response.json').read_bytes())
        self.assertNotIn('api_key=', saved['other']['url'])

    def test_account_summary_allowlist_no_storage(self):
        summary = make(FakeOpener()).account_summary()
        self.assertEqual(summary['total_searches_left'], 250)
        self.assertEqual(summary['source_url'], client.ACCOUNT_ENDPOINT)
        self.assertFalse({'account_id', 'account_email', 'api_key'} & set(summary))
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertNotIn(KEY, repr(summary))

    def test_completed_checkpoint_reuses_without_network_or_key_read(self):
        self.fetch(FakeOpener())
        opener = FakeOpener(callback=lambda *_: self.fail('unexpected request'))
        fetcher = client.SerpApiClient(key_getter=lambda: self.fail('unexpected key read'), opener=opener)
        self.assertTrue(fetcher.fetch_three_pages(KEYWORD, self.root)['search_coverage_complete'])
        self.assertEqual(opener.calls, [])

    def test_uncertain_search_is_held_and_never_retried_or_advanced(self):
        def uncertain(request, timeout):
            if '/search.json?' in request.full_url and parse_qs(urlsplit(request.full_url).query)['page'] == ['2']:
                raise urllib.error.URLError('sensitive url ' + request.full_url)
        opener = FakeOpener(callback=uncertain)
        result = self.fetch(opener)
        self.assertEqual(opener.search_pages, [1, 2])
        self.assertEqual(result['transport']['page_state'], 'search_held')
        self.assertEqual([p['page'] for p in result['pages_collected']], [1])
        second = FakeOpener(callback=lambda *_: self.fail('must not retry'))
        resumed = self.fetch(second)
        self.assertFalse(resumed['search_coverage_complete'])
        self.assertEqual(second.calls, [])
        self.assertNotIn(KEY, json.dumps(self.checkpoint()))

    def test_process_interrupt_leaves_pending_and_resume_holds(self):
        def interrupt(request, timeout):
            if urlsplit(request.full_url).path == '/search.json': raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt): self.fetch(FakeOpener(callback=interrupt))
        self.assertEqual(self.checkpoint()['pages']['1']['state'], 'search_pending')
        opener = FakeOpener()
        result = self.fetch(opener)
        self.assertEqual(result['transport']['page_state'], 'search_pending')
        self.assertEqual(opener.calls, [])

    def test_verified_prefix_resumes_only_unrequested_pages(self):
        self.fetch(FakeOpener())
        source = self.root / 'serpapi'
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / 'serpapi'; target.mkdir()
            saved = self.checkpoint()
            saved['pages'].update({'2': {'state': 'ready'}, '3': {'state': 'ready'}})
            (target / 'checkpoint.json').write_text(json.dumps(saved))
            for name in ('page-1.response.json', 'page-1.html'):
                (target / name).write_bytes((source / name).read_bytes())
            opener = FakeOpener()
            self.assertTrue(make(opener).fetch_three_pages(KEYWORD, target.parent)['search_coverage_complete'])
            self.assertEqual(opener.search_pages, [2, 3])
            self.assertFalse(any(call[1].endswith('1.html') for call in opener.calls))

    def test_ready_page_with_orphan_evidence_is_held_without_search(self):
        source = self.root / 'serpapi'
        source.mkdir()
        html_path = source / 'page-1.html'
        html_path.write_bytes(b'unbound synthetic artifact')
        opener = FakeOpener()
        result = self.fetch(opener)
        self.assertEqual(result['transport']['hold_reason'], 'unbound_existing_page')
        self.assertEqual(opener.calls, [])
        self.assertEqual(html_path.read_bytes(), b'unbound synthetic artifact')

    def test_html_failure_resumes_same_archive_without_searching_page_again(self):
        attempts = 0
        def fail_archive(request, timeout):
            nonlocal attempts
            if urlsplit(request.full_url).path.endswith('1.html'):
                attempts += 1
                if attempts == 1:
                    raise TimeoutError(KEY)
        first = FakeOpener(callback=fail_archive)
        self.assertTrue(self.fetch(first)['search_coverage_complete'])
        self.assertEqual(attempts, 2)
        self.assertEqual(first.search_pages, [1, 2, 3])
        self.assertEqual(self.checkpoint()['pages']['1']['archive_attempts'], 2)

    def test_exhausted_archive_retry_does_not_repeat_after_resume(self):
        def fail_archive(request, timeout):
            if urlsplit(request.full_url).path.endswith('1.html'):
                raise TimeoutError(KEY)
        first = FakeOpener(callback=fail_archive)
        self.assertEqual(self.fetch(first)['transport']['page_state'], 'html_held')
        self.assertEqual(self.checkpoint()['pages']['1']['archive_attempts'], 2)
        second = FakeOpener()
        self.assertFalse(self.fetch(second)['search_coverage_complete'])
        self.assertEqual(second.calls, [])

    def test_original_archive_must_match_official_host_id_path_no_query_or_redirect(self):
        invalid = ['https://www.amazon.com/s?k=synthetic+wreath',
                   'https://serpapi.com.evil.invalid/searches/owner/000000000000000000000001.html',
                   'https://serpapi.com:443/searches/owner/000000000000000000000001.html',
                   'https://serpapi.com/searches/owner/000000000000000000000002.html',
                   'https://serpapi.com/searches/../owner/000000000000000000000001.html',
                   'https://serpapi.com/searches/owner/000000000000000000000001.html?api_key=' + KEY]
        for i, url in enumerate(invalid):
            with self.subTest(url_index=i), tempfile.TemporaryDirectory() as directory:
                pages = {p: data(p) for p in (1, 2, 3)}
                pages[1]['search_metadata']['raw_html_file'] = url
                opener = FakeOpener(pages=pages)
                result = make(opener).fetch_three_pages(KEYWORD, directory)
                self.assertFalse(result['search_coverage_complete'])
                self.assertEqual(opener.search_pages, [1])
                self.assertEqual(len(opener.calls), 2)
                self.assertEqual(result['transport']['page_state'], 'evidence_held')

    def test_schema_or_physical_page_ambiguity_stops_before_archive_and_next_page(self):
        mutations = [lambda d: d['search_information'].pop('page'),
                     lambda d: d['search_information'].update(page=2),
                     lambda d: d['search_information'].update(query_displayed='corrected'),
                     lambda d: d['search_parameters'].update(s='price-asc-rank'),
                     lambda d: d['search_metadata'].update(amazon_url='https://www.amazon.com/s?k=synthetic+wreath&page=2'),
                     lambda d: d['search_metadata'].update(status='Processing')]
        for i, mutate in enumerate(mutations):
            with self.subTest(mutation=i), tempfile.TemporaryDirectory() as directory:
                pages = {p: data(p) for p in (1, 2, 3)}; mutate(pages[1])
                opener = FakeOpener(pages=pages)
                result = make(opener).fetch_three_pages(KEYWORD, directory)
                self.assertEqual(result['transport']['page_state'], 'evidence_held')
                self.assertEqual(len(opener.calls), 2)

    def test_adapter_html_validation_failure_stops_further_searches(self):
        def challenge(request, timeout):
            if urlsplit(request.full_url).path.endswith('.html'):
                return Reply(request.full_url, b'<html><title>Amazon Robot Check</title></html>')
        opener = FakeOpener(callback=challenge)
        result = self.fetch(opener)
        self.assertFalse(result['search_coverage_complete'])
        self.assertEqual(opener.search_pages, [1])
        self.assertEqual(result['transport']['page_state'], 'evidence_held')

    def test_nonfree_inactive_or_insufficient_account_never_searches(self):
        for mutation in ({'plan_monthly_price': 10}, {'plan_id': 'paid'},
                         {'account_status': 'Inactive'}, {'total_searches_left': 2},
                         {'plan_monthly_price': True}):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                account = dict(ACCOUNT, **mutation); opener = FakeOpener(account=account)
                with self.assertRaises(client.SerpApiClientError):
                    make(opener).fetch_three_pages(KEYWORD, directory)
                self.assertEqual(opener.search_pages, [])

    def test_transport_errors_hide_authenticated_urls(self):
        def fail(request, timeout): raise urllib.error.URLError(request.full_url)
        with self.assertRaises(client.SerpApiClientError) as caught:
            make(FakeOpener(callback=fail)).account_summary()
        self.assertNotIn(KEY, str(caught.exception))
        self.assertNotIn('api_key', str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)

    def test_default_redirect_handler_refuses_redirect_and_final_url_is_checked(self):
        handler = client._NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, '', {}, 'https://example.invalid'))
        def redirect(request, timeout):
            return Reply(request.full_url, b'{}', actual_url='https://example.invalid/')
        with self.assertRaises(client.SerpApiClientError): make(FakeOpener(callback=redirect)).account_summary()

    def test_bad_checkpoint_identity_and_tampered_artifacts_never_refetch(self):
        self.fetch(FakeOpener())
        opener = FakeOpener()
        with self.assertRaises(client.SerpApiClientError):
            make(opener).fetch_three_pages('another keyword', self.root)
        self.assertEqual(opener.calls, [])
        (self.root / 'serpapi/page-1.response.json').write_bytes(b'{}')
        with self.assertRaises(client.SerpApiClientError): self.fetch(opener)
        self.assertEqual(opener.calls, [])

    def test_zipcode_request_and_html_must_agree(self):
        pages = {p: data(p) for p in (1, 2, 3)}
        for p in pages.values(): p['search_parameters']['delivery_zip'] = '90001'
        result = self.fetch(FakeOpener(pages=pages), zipcode='90001')
        self.assertTrue(result['search_coverage_complete'])
        self.assertEqual(result['delivery_postcode'], '90001')

    def test_raw_html_key_echo_is_not_persisted(self):
        def echo(request, timeout):
            if urlsplit(request.full_url).path.endswith('.html'):
                return Reply(request.full_url, html(1) + KEY.encode())
        result = self.fetch(FakeOpener(callback=echo))
        self.assertEqual(result['transport']['page_state'], 'html_held')
        self.assertFalse((self.root / 'serpapi/page-1.html').exists())

    def test_invalid_json_is_held_without_persisting_wire_bytes(self):
        def invalid(request, timeout):
            if urlsplit(request.full_url).path == '/search.json': return Reply(request.full_url, KEY.encode())
        opener = FakeOpener(callback=invalid)
        result = self.fetch(opener)
        self.assertEqual(result['transport']['page_state'], 'search_held')
        self.assertFalse((self.root / 'serpapi/page-1.response.json').exists())
        self.assertEqual(opener.search_pages, [1])

    def test_input_and_timeout_validation_happen_before_network(self):
        for keyword, zipcode in [('', None), (KEYWORD, 'bad'), (KEYWORD + '\n', None)]:
            opener = FakeOpener()
            with self.assertRaises(client.ProviderEvidenceError):
                make(opener).fetch_three_pages(keyword, self.root, zipcode)
            self.assertEqual(opener.calls, [])
        for timeout in (0, 91, float('nan'), True):
            with self.assertRaises(client.SerpApiClientError): make(FakeOpener(), timeout=timeout)

    def test_concurrent_directory_lock_prevents_second_search(self):
        with client._locked(self.root / 'serpapi'):
            opener = FakeOpener()
            with self.assertRaises(client.SerpApiClientError): self.fetch(opener)
            self.assertEqual(opener.calls, [])


if __name__ == '__main__': unittest.main()
