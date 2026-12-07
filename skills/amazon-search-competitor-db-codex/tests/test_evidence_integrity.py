"""Offline regressions for search provenance, ranking continuity and variant membership."""
from dataclasses import replace
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import collect_amazon
import merge_variant_evidence as variants
import search_serpapi
from test_serpapi_client import FakeOpener, KEYWORD, make

A, B, X = 'B0TEST0001', 'B0TEST0002', 'B0TEST0003'
P, Q = 'B0PARN0001', 'B0PARN0002'


class EvidenceIntegrity(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def offline_url(self, href, page=1):
        html = '<html></html>' if href is None else f'<link rel="canonical" href="{href}">'
        return collect_amazon.offline_search_source(self.root, collect_amazon.parse_html(html), 'fixture', page)

    def test_plain_archive_needs_origin_keyword_and_page(self):
        url = 'https://www.amazon.com/s?k=fixture&page=2'
        self.assertEqual(self.offline_url(url, 2), url)
        for href in [None, '/s?k=fixture&page=2', url.replace('.com', '.de'),
                     url.replace('fixture', 'other'), url.replace('page=2', 'page=15'),
                     url + '&s=price-desc-rank']:
            with self.subTest(href=href), self.assertRaises(collect_amazon.FetchFailure):
                self.offline_url(href, 2)

    def test_plain_archive_capture_url_and_canonical_must_agree(self):
        url = 'https://www.amazon.com/s?k=fixture&page=2'
        (self.root / 'sources.json').write_text(json.dumps({'2': url}))
        for href in (None, '/s?k=fixture', url):
            self.assertEqual(self.offline_url(href, 2), url)
        for href in [url.replace('.com', '.de'), url.replace('fixture', 'wrong'), url + '5']:
            with self.subTest(href=href), self.assertRaises(collect_amazon.FetchFailure):
                self.offline_url(href, 2)

    def captures(self):
        client = make(FakeOpener())
        client.fetch_three_pages(KEYWORD, self.root)
        archive = self.root / 'serpapi'
        saved = client._checkpoint(archive, KEYWORD, None)
        return [client._capture(archive, i, saved['pages'][str(i)]) for i in (1, 2, 3)]

    def test_physical_page_gap_stops_contiguous_ranks(self):
        pages = self.captures()
        raw = json.loads(pages[1].raw_json)
        raw['search_information']['page'] = 15
        pages[1] = replace(pages[1], raw_json=json.dumps(raw).encode())
        result = search_serpapi.normalize_serpapi_pages(KEYWORD, pages)
        self.assertFalse(result['search_coverage_complete'])
        self.assertEqual([r['ASIN'] for r in result['records']], [A])
        self.assertTrue(result['source_gaps'])

    def test_missing_html_replaces_prior_complete_replay(self):
        self.captures()
        cmd = ['search_serpapi.py', '--keyword', KEYWORD, '--work-dir', str(self.root)]
        with patch.object(sys, 'argv', cmd):
            self.assertEqual(search_serpapi.main(), 0)
            (self.root / 'serpapi/page-2.html').unlink()
            self.assertEqual(search_serpapi.main(), 2)
        result = json.loads((self.root / 'search.json').read_bytes())
        self.assertFalse(result['search_coverage_complete'])
        self.assertEqual([r['ASIN'] for r in result['records']], [A])

    def test_provider_clock_tolerance_preserves_receipt_order(self):
        pages = self.captures()
        for received, expected in [('09:59:56', True), ('09:59:50', False)]:
            changed = replace(pages[0], received_at=f'2026-11-17T{received}+00:00')
            data = search_serpapi.normalize_serpapi_pages(KEYWORD, [changed] + pages[1:])
            self.assertEqual(data['search_coverage_complete'], expected)
        changed = replace(pages[0], html_received_at='2026-11-17T10:59:59+00:00')
        self.assertFalse(search_serpapi.normalize_serpapi_pages(KEYWORD, [changed] + pages[1:])['search_coverage_complete'])

    def fallback(self, asin, parent, members, provider):
        result = {'data': {'marketplace': 'US', 'asin': asin, 'parent': parent, 'variations': len(members),
                           'variationList': [{'asin': child, 'attribute': 'Color:Red'} for child in members]}}
        if provider:
            result = {'provider': provider, 'result': result}
        path = self.root / f'{asin}.detail.json'
        path.write_text(json.dumps(result))
        return path

    def merge(self):
        data = {'marketplace': 'US', 'records': [
            {'ASIN': A, '父ASIN': P, '自然排名': 1}, {'ASIN': B, '父ASIN': Q, '自然排名': 2}]}
        return variants.merge(data, variants.SorftimePages(None, self.root), self.root)

    def test_distinct_parents_cannot_claim_same_child(self):
        self.fallback(A, P, [A, X], 'SellerDex')
        self.fallback(B, Q, [B, X], 'SellerSprite')
        data = self.merge()
        self.assertEqual(set(data['variant_gaps']), {A, B})
        self.assertEqual(data['variants'], [])

    def test_confirmed_main_parent_overrules_contradictory_member(self):
        self.fallback(A, P, [A, B], 'SellerDex')
        self.fallback(B, Q, [B], 'SellerSprite')
        data = self.merge()
        self.assertEqual(set(data['variant_gaps']), {A})
        self.assertEqual([row['子ASIN'] for row in data['variants']], [B])

    def test_named_and_legacy_fallbacks_retain_source(self):
        for provider, expected in [('SellerDex', 'SellerDex'), ('SellerSprite', '卖家精灵'), (None, '提供方未标记')]:
            path = self.fallback(A, P, [A, X], provider)
            members, source = variants.fallback_members(path, A, P)
            self.assertEqual([child for child, _ in members], [A, X])
            self.assertIn(expected, source)

    def test_both_sorftime_schemas_require_continuous_pagination(self):
        for keys in [('asin', 'property', 'item_index', 'item_total'), ('Asin', 'Property', 'ItemIndex', 'ItemTotal')]:
            rows = [dict(zip(keys, (f'B0TEST{i:04d}', 'Color:Green', i, 21))) for i in range(1, 22)]
            def page(asin, n):
                return rows[(n-1)*20:n*20], str(n)
            self.assertEqual(len(variants.sorftime_members(A, page)[0]), 21)
            rows[-1][keys[2]] = 20
            with self.assertRaises(variants.FamilyGap):
                variants.sorftime_members(A, page)
