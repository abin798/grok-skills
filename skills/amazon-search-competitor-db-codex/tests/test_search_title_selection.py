#!/usr/bin/env python3
"""Generic offline regression cases for search-card title selection.

Optionally pass --original /path/to/unpatched/collect_amazon.py to demonstrate
the old brand-first failure and compare the unchanged offline collection flow.
All products, ASINs, text and image bytes below are synthetic test fixtures.
"""
import argparse
import base64
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result

COLLECTOR = module(Path(__file__).resolve().parents[1] / 'scripts' / 'collect_amazon.py', 'patched_collector')
ORIGINAL = None

def card(asin, content, extra=''):
    return f'<div data-component-type="s-search-result" data-asin="{asin}" {extra}>{content}</div>'

def rows(html, collector=COLLECTOR):
    return collector.extract_results(collector.parse_html(html), 1, 'https://www.amazon.com/s?k=generic+fixture&page=1')

class TitleSelection(unittest.TestCase):
    def test_brand_heading_before_explicit_product_title(self):
        html = card('TEST000001', '<h2>ExampleBrand</h2>'
                    '<a href="/dp/TEST000002"><h2 aria-label="Unrelated product">Unrelated</h2></a>'
                    '<a href="/example/dp/TEST000001/ref=test"><h2 aria-label="Example winter ornament, set of four">Example winter ornament</h2></a>')
        self.assertEqual(rows(html)[0]['标题'], 'Example winter ornament, set of four')
        if ORIGINAL:
            self.assertEqual(rows(html, ORIGINAL)[0]['标题'], 'ExampleBrand')

    def test_ordinary_legacy_layout(self):
        html = card('TEST000001', '<h2><a href="/dp/TEST000001">Example cloth towel</a></h2>')
        self.assertEqual(rows(html)[0]['标题'], 'Example cloth towel')
        if ORIGINAL:
            self.assertEqual(rows(html), rows(html, ORIGINAL))

    def test_ordinary_modern_layout(self):
        html = card('TEST000001', '<a href="https://www.amazon.com/dp/TEST000001"><h2 aria-label="Example candle holder">Example candle holder</h2></a>')
        self.assertEqual(rows(html)[0]['标题'], 'Example candle holder')
        if ORIGINAL:
            self.assertEqual(rows(html), rows(html, ORIGINAL))

    def test_wrong_asin_and_foreign_links_do_not_supply_a_title(self):
        html = card('TEST000001', '<h2>Legacy fallback</h2>'
                    '<a href="/dp/TEST000002"><h2 aria-label="Wrong ASIN title">Wrong</h2></a>'
                    '<a href="https://www.amazon.com.example.invalid/dp/TEST000001"><h2 aria-label="Foreign link title">Foreign</h2></a>')
        self.assertEqual(rows(html)[0]['标题'], 'Legacy fallback')

    def test_nested_card_does_not_supply_outer_title(self):
        html = card('TEST000001', '<h2>Outer legacy fallback</h2>' +
                    card('TEST000002', '<a href="/dp/TEST000001"><h2 aria-label="Nested card title">Nested</h2></a>'))
        self.assertEqual(rows(html)[0]['标题'], 'Outer legacy fallback')

    def test_explicit_product_class_without_aria_label(self):
        html = card('TEST000001', '<h2>ExampleBrand</h2><a href="/gp/product/TEST000001"><h2 class="a-text-normal">Example seasonal ribbon</h2></a>')
        self.assertEqual(rows(html)[0]['标题'], 'Example seasonal ribbon')

    def test_unlinked_legacy_heading_stays_supported(self):
        self.assertEqual(rows(card('TEST000001', '<h2>Ordinary unlinked legacy title</h2>'))[0]['标题'], 'Ordinary unlinked legacy title')

    def test_sponsored_card_is_excluded(self):
        sponsored = card('TEST000002', '<span>Sponsored</span><h2>Advertising title</h2>')
        organic = card('TEST000001', '<h2>Organic title</h2>')
        self.assertEqual([r['ASIN'] for r in rows(sponsored + organic)], ['TEST000001'])
        if ORIGINAL:
            self.assertEqual(rows(sponsored + organic), rows(sponsored + organic, ORIGINAL))

    def test_three_page_ads_dedup_positions_and_images_are_unchanged(self):
        image = '<img class="s-image" src="https://m.media-amazon.com/images/I/generic-fixture.png">'
        def product(asin, title):
            return card(asin, f'<h2><a href="/dp/{asin}">{title}</a></h2>' + image)
        ad = card('TEST000099', '<span>Sponsored</span><h2>Example advertisement</h2>' + image)
        pages = [product('TEST000001', 'First example') + ad + product('TEST000002', 'Second example'),
                 product('TEST000002', 'Later duplicate is ignored') + product('TEST000003', 'Third example'),
                 product('TEST000004', 'Fourth example') + product('TEST000001', 'Later first duplicate') + '<div class="AdHolder">' + product('TEST000098', 'Brand advertisement') + '</div>']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = root / 'fixtures'
            (fixture / 'images').mkdir(parents=True)
            # Valid generic 1x1 PNG; no product image or network access.
            (fixture / 'images' / 'generic-fixture.png').write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/cXcAAAAASUVORK5CYII='))
            for page, html in enumerate(pages, 1):
                canonical = f'<link rel="canonical" href="https://www.amazon.com/s?k=generic+fixture&page={page}">'
                (fixture / f'page{page}.html').write_text(canonical + '<div id="glow-ingress-line2">90001</div>' + html)
            outputs = []
            for label, collector in [('patched', COLLECTOR)] + ([('original', ORIGINAL)] if ORIGINAL else []):
                work = root / label
                args = SimpleNamespace(work_dir=work, keyword='generic fixture', pages=3,
                                       postcode=None, offline_html_dir=fixture, details=False, max_details=200)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(collector.collect(args), 0)
                data = json.loads((work / 'competitors.json').read_text())
                self.assertTrue(data['search_coverage_complete'])
                self.assertTrue(data['images_complete'])
                self.assertEqual(data['delivery_postcode'], '90001')
                self.assertEqual([r['ASIN'] for r in data['records']], ['TEST000001', 'TEST000002', 'TEST000003', 'TEST000004'])
                self.assertEqual([r['自然排名'] for r in data['records']], [1, 2, 3, 4])
                self.assertEqual([(r['页码'], r['页内位置']) for r in data['records']], [(1, 1), (1, 2), (2, 2), (3, 1)])
                self.assertEqual(data['records'][1]['标题'], 'Second example')
                outputs.append(data['records'])
            if ORIGINAL:
                self.assertEqual(outputs[0], outputs[1])

if __name__ == '__main__':
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--original', type=Path)
    args, remaining = parser.parse_known_args()
    if args.original:
        ORIGINAL = module(args.original, 'original_collector')
    unittest.main(argv=[__file__, *remaining])
