"""Collect first-three-page Amazon US organic results or replay a SerpApi checkpoint."""
import argparse
import json
from pathlib import Path
import sys

from serpapi_client import SerpApiClient, SerpApiClientError, _atomic_write, _json_bytes
from serpapi_pages import normalize_serpapi_pages


def replay(client, keyword, work_dir, zipcode):
    directory = work_dir / 'serpapi'
    if not (directory / 'checkpoint.json').is_file():
        raise SerpApiClientError('未找到已保存的 SerpApi 搜索页。')
    saved = client._checkpoint(directory, keyword, zipcode)
    captures = []
    issue = None
    for page in (1, 2, 3):
        entry = saved['pages'][str(page)]
        if entry['state'] != 'complete':
            break
        try:
            captures.append(client._capture(directory, page, entry))
        except (ValueError, OSError) as error:
            issue = {'page': page, 'reason': str(error)}
            break
    data = normalize_serpapi_pages(keyword, captures, zipcode)
    if issue:
        data['source_gaps'].append(issue)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--keyword', required=True)
    parser.add_argument('--work-dir', type=Path, required=True, help='保存或读取该关键词的独立目录')
    parser.add_argument('--postcode', help='可选的五位美国邮编，须与已有检查点相同')
    parser.add_argument('--live', action='store_true', help='使用已配置的 SerpApi 免费搜索额度')
    parser.add_argument('--download-images', action='store_true', help='在实时模式下另从图片 CDN 获取主图')
    parser.add_argument('--output', type=Path, help='默认输出工作目录下的 search.json')
    args = parser.parse_args()
    if args.download_images and not args.live:
        parser.error('--download-images 需要 --live。默认回放全程离线。')
    work = args.work_dir.resolve()
    output = (args.output or work / 'search.json').resolve()
    if work / 'serpapi' in (output, *output.parents):
        parser.error('结果 JSON 须与原始搜索页归档分开。')
    client = SerpApiClient()
    if args.live:
        data = client.fetch_three_pages(args.keyword, work, args.postcode)
    else:
        data = replay(client, args.keyword, work, args.postcode)
    if args.download_images and data['search_coverage_complete']:
        from search_images import attach_images
        data = attach_images(data, work / 'images')
    output.parent.mkdir(exist_ok=True, parents=True)
    _atomic_write(output, _json_bytes(data))
    complete = data['search_coverage_complete'] and (not args.download_images or data['images_complete'])
    print(json.dumps({'output': str(output), 'verified_pages': len(data['pages_collected']),
                      'products': len(data['records']), 'complete': complete}, ensure_ascii=False))
    return 0 if complete else 2


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError) as error:
        sys.exit(str(error))
