"""Offline regressions for reusing retired 35-column payloads."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / 'scripts'))

from validate_workbook import remove_legacy_export_data
from variant_layout import normalized_variants


class LegacyFieldCleanupTests(unittest.TestCase):
    def test_price_and_discount_are_removed_from_records_sources_and_notes(self):
        data = {
            'records': [{
                'ASIN': 'B0TEST0001', '价格': 12.5, '原价/参考价': 25, '折扣': 0.5,
                '_sources': {'价格': 'KEPT_PRICE_SOURCE',
                             '原价/参考价': 'STALE_LIST_PRICE_SOURCE', '折扣': 'STALE_DISCOUNT_SOURCE'},
                '_field_provenance': {
                    '价格': {'source_type': 'amazon_direct', 'source': 'KEPT_PRICE_SOURCE'},
                    '原价/参考价': {'source_type': 'amazon_direct', 'source': 'STALE_LIST_PRICE_PROVENANCE'},
                    '折扣': {'source_type': 'amazon_direct', 'source': 'STALE_DISCOUNT_PROVENANCE'}},
                '_highlight_fields': ['价格', '原价/参考价', '折扣'],
                '_highlight_fields_resolved': {'价格': True, '原价/参考价': True, '折扣': True},
            }],
            'variants': [{'ASIN': 'B0TEST0001', '原价/参考价': 25, '折扣': 0.5,
                          '_sources': {'原价/参考价': 'STALE_VARIANT_PRICE', '详情页': 'KEPT_VARIANT_SOURCE'}}],
            'notes': ['KEPT_NOTE', '原价/参考价：STALE_PRICE_NOTE', '折扣：STALE_DISCOUNT_NOTE'],
        }
        remove_legacy_export_data(data)
        row = data['records'][0]
        self.assertNotIn('原价/参考价', row)
        self.assertNotIn('折扣', row)
        self.assertEqual(row['价格'], 12.5)
        self.assertEqual(row['_sources'], {'价格': 'KEPT_PRICE_SOURCE'})
        self.assertEqual(row['_field_provenance'], {
            '价格': {'source_type': 'amazon_direct', 'source': 'KEPT_PRICE_SOURCE'}})
        self.assertEqual(row['_highlight_fields'], ['价格'])
        self.assertEqual(row['_highlight_fields_resolved'], {'价格': True})
        self.assertNotIn('原价/参考价', data['variants'][0])
        self.assertNotIn('折扣', data['variants'][0])
        self.assertEqual(data['variants'][0]['_sources'], {'详情页': 'KEPT_VARIANT_SOURCE'})
        self.assertEqual(data['notes'], ['KEPT_NOTE'])

    def test_nested_supplemental_fields_keep_observations_and_remove_retired_data(self):
        data = {'records': [{'ASIN': 'B0TEST0001'}], 'variants': [{
            'ASIN': 'B0TEST0001',
            '_extra_fields': {
                '包装数量': 0, '可售': False,
                '详情': {'说明': 'KEPT_DETAIL', '商标信息': 'STALE_NESTED_TRADEMARK',
                         '价格': 12.5, '原价/参考价': 25},
                '观察': [{'颜色': '蓝色', '折扣': 0.5},
                         {'层级': [{'商标持有人': 'STALE_DEEP_HOLDER', '数量': 0}]}],
            },
        }]}
        remove_legacy_export_data(data)
        data['variants'] = normalized_variants(data)
        self.assertEqual(data['variants'][0]['_extra_fields'], {
            '包装数量': 0, '可售': False,
            '详情': {'说明': 'KEPT_DETAIL', '价格': 12.5},
            '观察': [{'颜色': '蓝色'}, {'层级': [{'数量': 0}]}],
        })

    def test_brand_company_and_ordinary_sources_are_not_keyword_filtered(self):
        company = 'Synthetic Trademark Discount Company'
        source = 'Trademark Discount Company official company disclosure'
        provenance = {'source_type': 'third_party_database', 'source': source,
                      'verified_on_amazon': False}
        row = {'ASIN': 'B0TEST0001', '品牌': 'Trademark Discount Brand',
               '公司主体': company, '公司地址': '1 Discount Street',
               '_sources': {'公司主体': source, '公司地址': 'KEPT_ADDRESS_SOURCE'},
               '_field_provenance': {'公司主体': provenance},
               '_extra_fields': {'公司主体': company, '包装数量': 0}}
        data = {'records': [deepcopy(row)]}
        remove_legacy_export_data(data)
        self.assertEqual(data['records'][0], row)

    def test_cleanup_is_idempotent_for_normalized_variants(self):
        data = {'records': [{'ASIN': 'B0TEST0001'}], 'variants': [{
            '子ASIN': 'B0TEST0001', '搜索结果ASIN': 'B0TEST0001',
            '_extra_fields': {'包装数量': 0, '层级': [{'折扣': 0.3, '公司主体': 'KEPT_COMPANY'}]},
            '_sources': {'详情页': 'KEPT_SOURCE', '商标信息': 'STALE_SOURCE'},
        }], 'notes': ['KEPT_NOTE', '商标：STALE_NOTE']}
        remove_legacy_export_data(data)
        data['variants'] = normalized_variants(data)
        once = deepcopy(data)
        remove_legacy_export_data(data)
        data['variants'] = normalized_variants(data)
        self.assertEqual(data, once)
        self.assertEqual(data['variants'][0]['_extra_fields'], {
            '包装数量': 0, '层级': [{'公司主体': 'KEPT_COMPANY'}]})


if __name__ == '__main__':
    unittest.main()
