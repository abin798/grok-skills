# 搜索结果采集助手

`scripts/collect_amazon.py` 仅采集有页面证据的字段，不调用卖家精灵、不消耗其点数。它使用 Python 标准库；若环境已经安装 `curl_cffi` 或 `requests`，自动优先使用。不要求安装新依赖。

默认导入离线HTML，不自动发起Amazon请求。只有任务允许少量新搜索页取证、没有用户禁止访问或停止状态时，才可以使用 `--live-search`；单次单词最多3页、串行、不抓在线详情，不可循环此入口批量跑多个词。现有缓存/MCP优先，MCP关键词结果不能伪称自然排名。

输出 `competitors.json`、`images/` 主图和 `evidence/` HTML。JSON 可继续由 agent 补充卖家精灵、变体、卖家主体证据，再传给工作簿生成器。`status: search_complete` 只表示本次搜索页采集结束；`search_coverage_complete` 标记搜索覆盖，`details_complete` 和 `images_complete` 分别说明详情、主图覆盖。`enrichment_complete` 默认 `false`，不得据此宣称33列已全部补齐。FBA配送费、包装尺寸和包装重量不在本采集范围内。抓取受阻返回退出码2，但仍保存已取得的记录、覆盖状态与原因。

`--details` 只允许与 `--offline-html-dir` 合用，按ASIN读取已有详情HTML；`--max-details N` 限制解析数量（默认200）。在线详情请求在初始化网络前被拒绝。在线搜索遇验证码、重定向、HTTP错误或分页失效即停止，并写任务目录 `STOP_DIRECT_AMAZON`；后续在线调用会检查当前及上级目录同名标记，不能自动删除后重试。用户已有的其他停止约束同样须由调用方遵守，不能以脚本未识别该标记为由恢复。离线解析不受网络停止标记阻碍。

`--postcode 90001` 只核验页面顶部实际显示的邮编；脚本不修改会话地址。未核实、与请求邮编不符或不同页面邮编不一致时记录缺口。需要固定邮编时，可在正常浏览器设置后导入保存的页面，不声称脚本已自动设置。

`bought in past month` 的数字写入原有近一月销量列，原文另存 `_sales_display`；带加号的展示值用 `_sales_lower_bound: true` 标明是下限。它不是精确销量，也不是卖家精灵估算。后续若用第三方估算替换，设置 `_sales_estimated: true`、记录来源，并由生成器以原规则的浅橙色标记。

离线输入支持以下结构，整个离线模式不会请求网络：

```text
fixtures/
  sources.json                 # 页面本身没有完整 canonical 时需要
  page1.html
  page2.html
  page3.html
  details/B012345678.html      # 仅 --details 时需要
  images/网页图片URL中的文件名.png
```

```bash
python3 scripts/collect_amazon.py --keyword 'offline sample' --work-dir /绝对路径/work/check --offline-html-dir /绝对路径/fixtures
```

归档时请保存每一页实际打开的美国站搜索 URL。例如，`sources.json` 中的第一页可写为 `{"1":"https://www.amazon.com/s?k=offline+sample&page=1"}`，后续页按实际页码追加。若 HTML 有带关键词和正确页号的完整 canonical，可直接核实。缺少来源或页面标记与来源冲突时，采集停在上一个已核实页。

HTML来自离线导入时，`captured_at` 是本次处理时间；原始页面抓取时间须另行提供，不能把测试处理时间当作真实调研快照时间。广告过滤、字段解析依赖当前页面结构，运行后须抽样核对保留的HTML与自然排名，特别是布局变化、缺页或无结果情况。
