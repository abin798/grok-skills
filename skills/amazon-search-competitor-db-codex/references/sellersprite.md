# 工具、分页与恢复

以当次可调用工具定义及响应为准，工具可见不代表权限/余额已核实。不要将已有连接密钥复制进Skill。

## 连接优先级

用户确认的费用偏好是：字段覆盖、统计粒度、时效、可信度和可用条件相当时优先SellerDex，卖家精灵为同口径备用。先命中有效缓存，再选一条连接批量查询；另一条仅补缺项或核对冲突，不将同一批商品全量重复查询。余额、权限与调用记录按三个连接分别管理，不假定共用额度或独立底层数据。以下接口名是示例，实际以当前连接暴露的schema为准。

| 目的 | 工具示例 | 要点 |
|---|---|---|
| 详情/真实更新时间 | 优先mcp__sellerdex__asin_detail，备用卖家精灵同口径详情接口 | 单ASIN，marketplace=US；只用真实updatedTime并标实际连接 |
| 批量商品快照 | 优先mcp__sellerdex__competitor_lookup，备用卖家精灵同口径批量接口 | asins最多40个；variation=N可能扩展同父系列并分页，数量以实时schema为准 |
| 历史观测 | 可用的Keepa历史接口，同等条件优先SellerDex | 不含销量；返回窗口起点不证明上架日 |
| 卖家公司/地址 | mcp__sorftime__seller_detail | 美国站，query_type=2，name=卖家ID；明确第三方快照 |
| FBA配送费与包装重量 | Sorftime product_detail | 核对确切ASIN后取fba_fee、weight_g |
| 包装尺寸（M列） | Sorftime product_detail，缺失或明显异常时用 SellerDex competitor_lookup / ss_keepa_info | 只取确切ASIN的独立包装字段，换算和留空规则见 [补齐资料](enrichment.md#fba配送费包装尺寸与包装重量) |

## 批量结果

按响应pages/分页标记读取到结束，不能因输入40项就认为结果最多40项。完整缓存后对输入ASIN精确join，保持搜索页顺序和排名；额外同父变体仅放副表。字段随接口不同，list可能用bsr，详情用bsrRank/bsrLabel；nodeLabelPath首段不一定是当前BSR类目。

units在同父子体中可能完全相同，粒度未确认时不填主表子体销量，也不把同父子体相加。

## AA列

批量未返回更新时间时，优先用SellerDex详情补查，条件不满足再用卖家精灵同口径接口；记录剩余缺项与各连接可用预算，不能为日期盲目耗尽额度。把响应ASIN、实际连接及原始updatedTime UTC毫秒存证，记录 `_sellersprite_updated_at_ms`；该兼容键名不替代来源标注。由生成器转成北京时间的日期，主表只写 `yyyy-mm-dd`。createdTime、查询时刻、amzUnitDate均不能代替商品更新时间。接口未返回或连接不可用时保留具体缺口。

## FBA与包装缓存

`product_detail` 的结果按ASIN放进本次任务目录的 `sorftime_cache.json`。键是ASIN，值至少包含 `fba_fee`、`package_size_cm`、`weight_g`；没有的字段写 null，不要省略成另一个商品的值。记录响应身份、站点、获取时间、原始证据及原因，错误不缓存为成功。普通续做先命中缓存，只查未成功取得的ASIN；用户明确要求复查旧缺项时，可按 [batch-revision.md](batch-revision.md) 定向刷新，每轮每个唯一ASIN至多一次。写回用临时文件加 rename。多个搜索词共用这一份任务缓存，不把缓存路径写成某一环境的固定绝对路径。

合并时只认确切ASIN。Sorftime缓存保留原始厘米、克和美元口径。M列按补齐规则核验SellerDex独立包装尺寸，单独保留来源。

## 分钟流控

缓存每个成功ASIN/卖家响应。限制以服务实际返回为准；默认可从最多4并发、每恢复窗不超过30–35次开始。遇ERROR_MAXIMUM_ACCESS_PER_MINUTE停当前批次，等待窗口后只重试失败/未查项；可用65秒间隔，拆成不超过60秒的等待，继续报告进度。

同一失败项每窗口最多一次；连续两个窗口仍受同一流控则降批量，后续仍无法取得时交付具体缺口，不无限轮询。权限无效、总额度耗尽或不可恢复参数错误应停相应路径，不当作分钟限流重试。请求次数不等于点数。

SellerDex总访问上限、额度不足或权限不足时停止该连接，切换到仍可用的卖家精灵补同口径字段；再用已授权Sorftime补其能覆盖的字段，不反复请求耗尽来源。分钟限流才执行上述有界等待。Sorftime也受限时保留明确缺口，不回退直接批量访问Amazon。不能将Sorftime抓取时间冒充所需商品更新时间。

SellerDex、卖家精灵和Sorftime的余额、请求及可核实扣点分别记录。Sorftime共享余额的前后变化不证明永久费率，用户的费用偏好也不替代实证计费。product_detail 当前标示1点/ASIN；分别报告缓存命中、发起请求、成功确切响应和有实证的扣点，未知实际扣点时注明，不能直接把请求数写成账单金额。
