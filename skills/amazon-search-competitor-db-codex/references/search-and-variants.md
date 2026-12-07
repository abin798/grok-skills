# 核对美国站搜索页和变体

在 Skill 根目录运行以下命令，或把脚本路径改为当前安装目录。每个关键词使用单独的工作目录。生成 Excel 时使用已配置的 Spreadsheets 运行时和经过补齐的输入 JSON。

## 前三页自然结果

有该词的 SerpApi 归档时，默认离线。工作目录应含 `serpapi/checkpoint.json` 及该次搜索的 `page-N.response.json` 和 `page-N.html`。回放会检查归档哈希、关键词、站点、物理页号、结果 ID 与自然卡片的完整 ASIN 顺序。跨页按首现去重。提供方时间及本机接收时间分别保留。没有该服务归档时，可用[普通 HTML 离线入口](collector.md)。

```sh
python3 scripts/search_serpapi.py --keyword 'your search term' --work-dir ./work/keyword
```

要采集新词，在同一命令末尾加 `--live --download-images`。实时入口适用 macOS 或 Linux，使用本机已有的 `SERPAPI_API_KEY`，或 macOS 钥匙串已有的专用项目（服务 `amazon-competitor-bot.serpapi`、账户 `api`）。实时入口会先核对免费计划及剩余次数，只请求仍缺的页。中断后使用原工作目录。已发出但结果不确定的搜索会留在检查点中，先核对这次请求的结果。主图只从对应商品的图片 CDN 取得，用当前环境的 Pillow 校验文件。

命令返回 `verified_pages` 和 `products`，结果写入 `search.json`。退出码 2 表示覆盖有缺口；查看 `source_gaps`、`transport` 或图片缺项。默认回放只处理本地证据，返回的 `_image_url` 还需匹配已保存的真实主图或另行下载。价格写入需页面货币为美元，且两份来源的卡片价格一致。无购买框时价格留空。

## 从工具响应生成变体明细

先按搜索结果 ASIN 补齐主表，确认所属父 ASIN。Sorftime 分页接口调用 `product_variations(amz_site='US', asin=目标ASIN, page=N)`，根据第一页的 `item_total` 取齐页数，每页最多 20 行。每个响应按原样保存，以目标 ASIN 和物理页号绑定请求。支持两种输入：

- 已有 Sorftime 缓存使用 `--sorftime-cache /path/to/sorftime_cache.json`。带 `_mcp_entries` 索引的缓存与同目录的 `api/` 一起读取，逐页核对请求信息和响应哈希。
- 新取得的响应使用 `--responses ./work/keyword/responses`。每页保存为 `<ASIN>.page-<N>.json`，结构为 `{"tool":"product_variations","args":{"amz_site":"US","asin":"<ASIN>","page":1},"result":原始工具响应}`。两种方式可同时使用。将已授权 SellerDex 或卖家精灵 `asin_detail` 的备用响应保存为 `<ASIN>.detail.json`，用 `{"provider":"SellerDex","result":原始工具响应}` 或 `{"provider":"SellerSprite","result":原始工具响应}` 记录实际来源。兼容旧版无包装响应，未标记提供方时会在输出来源中注明。

```sh
python3 scripts/merge_variant_evidence.py --input ./work/keyword/enriched.json \
  --responses ./work/keyword/responses --output ./work/keyword/ready.json
python3 scripts/render_workbook.py ./work/keyword/ready.json --output ./outputs/report.xlsx
python3 scripts/validate_workbook.py ./outputs/report.xlsx --input ./work/keyword/ready.json
```

兼容 Sorftime 的 `asin/property/item_index/item_total` 和旧 `Asin/Property/ItemIndex/ItemTotal`。只接收完整、连续、成员唯一且包含目标商品的家族。备用详情的美国站、ASIN、父体、名单数量必须吻合。来源无数据或返回其他家族时，缺口写入 `variant_gaps` 与「说明」页；已有的成员行保留。使用 `--output` 写入新文件方便比较。最后按 [WPS 验收](wps-native-qa.md) 在副本中实际排序和筛选。

页面未披露近月购买量时，若需要补估算，可核对 SellerDex 和 Sorftime 均指向无其他子体的独立单款，再对同一 ASIN 最近 30 个已结束的站点日历日逐日预测求和。每天须有唯一的有效非负销量，保留起止日期、原始响应和来源，设置 `_sales_estimated: true`。取不到同口径的数据时留空。
