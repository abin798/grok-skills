#!/usr/bin/env python3
"""Network-mode regressions. All fetchers are mocked; no external requests."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    'collector', Path(__file__).resolve().parents[1] / 'scripts/collect_amazon.py')
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


def args(work, **extra):
    values = dict(work_dir=work, keyword='synthetic fixture', pages=3, postcode=None,
                  offline_html_dir=None, details=False, max_details=200, live_search=False)
    values.update(extra)
    return SimpleNamespace(**values)


class NetworkPolicy(unittest.TestCase):
    def test_default_and_online_details_reject_before_fetcher_or_output(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp) / 'work'
            with patch.object(collector, 'Fetcher') as fetcher:
                for extra in ({}, {'live_search': True, 'details': True}):
                    with self.assertRaises(collector.FetchFailure):
                        collector.collect(args(work, **extra))
                fetcher.assert_not_called()
                self.assertFalse(work.exists())

    def test_parent_stop_marker_blocks_live_but_allows_offline_parsing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'STOP_DIRECT_AMAZON').write_text('User stopped direct access')
            work = root / 'work'
            with patch.object(collector, 'Fetcher') as fetcher:
                with self.assertRaises(collector.FetchFailure):
                    collector.collect(args(work, live_search=True))
                fetcher.assert_not_called()
            fixture = root / 'fixture'; fixture.mkdir()
            (fixture / 'sources.json').write_text(json.dumps({'1': 'https://www.amazon.com/s?k=synthetic+fixture'}))
            (fixture / 'page1.html').write_text('<html>No results for synthetic fixture</html>')
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(collector.collect(args(work, offline_html_dir=fixture)), 0)
            self.assertTrue(json.loads((work / 'competitors.json').read_text())['search_coverage_complete'])

    def test_live_failure_creates_persistent_stop_and_never_requests_page_two(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp) / 'work'
            with patch.object(collector, 'Fetcher') as cls:
                cls.return_value.backend = 'mock'
                cls.return_value.get.side_effect = collector.FetchFailure('HTTP 429')
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(collector.collect(args(work, live_search=True)), 2)
                self.assertEqual(cls.return_value.get.call_count, 1)
            self.assertTrue((work / 'STOP_DIRECT_AMAZON').exists())
            with patch.object(collector, 'Fetcher') as cls:
                with self.assertRaises(collector.FetchFailure):
                    collector.collect(args(work, live_search=True))
                cls.assert_not_called()


if __name__ == '__main__':
    unittest.main()
