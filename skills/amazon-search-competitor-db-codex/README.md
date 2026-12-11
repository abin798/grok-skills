# 亚马逊竞品表（独立Codex版）

面向Codex的可安装Skill：根据美国站搜索词整理前3页自然竞品，固定33列Excel、FBA配送费、包装尺寸重量、原生单元格主图和WPS商品链接。本Skill独立维护，不依赖其他竞品表Skill。

## 安装

把下列地址发给目标Codex，并说“使用skill-installer安装这个Skill”：

https://github.com/abin798/grok-skills/tree/main/skills/amazon-search-competitor-db-codex

或用Codex自带安装器：

```text
python3 <skill-installer目录>/scripts/install-skill-from-github.py --repo abin798/grok-skills --path skills/amazon-search-competitor-db-codex
```

安装后下一条消息使用：

```text
热销品调研关键词：<搜索词>
```

主表共33列，从A「自然排名」到AG「卖家主页」。包含FBA配送费、包装尺寸(cm)和包装重量(g)。不设原价、折扣或商标列，后续也不进行商标调研。

## 输出格式

已按用户确认的 Grok 成品抽取纯格式资源，固定主表33列、变体7列、说明2列，复用字体、颜色、行高和精确列宽。E列保留原生单元格主图，不设置超链接或透明点击热区；商品页通过D列ASIN链接打开，卖家主页及子ASIN链接保留。

## 运行条件

目标Codex需有Spreadsheets工作流的bundled Node、Python、artifact-tool，路径从目标环境查询。同等字段、粒度、时效、可信度及可用条件下，按用户费用偏好优先SellerDex查询商品和真实更新时间，卖家精灵作为同口径备用；Sorftime `product_detail` 按确切ASIN补FBA配送费和包装重量，优先提供M列包装尺寸。Sorftime包装尺寸缺失或明显异常时，用SellerDex核对同一ASIN的独立包装字段，换算为厘米并逐款注明来源。未核实留空。公司资料通过Sorftime按卖家ID补齐。三路来源与用量分别记录。工具名称和权限以目标环境为准。Skill不含密钥、账号或真实调研文件，安装不会复制另一电脑的授权。

缺失资料应继续合理补查；不能核实的明确留缺口。第三方公司资料保留来源、底色和核实状态。完整流程见SKILL.md。

多个搜索词按输入顺序一词一份，跨词复用确切ASIN缓存；复查FBA/包装缺项时只刷新本轮仍缺部分，按ASIN和字段注明无法取得原因。SellerDex额度或权限受限时，先用仍可用的卖家精灵补同口径字段，再用已授权Sorftime继续补其可覆盖资料，不伪填真实更新时间。默认导入已有HTML，不直接批量访问Amazon搜索、详情或卖家页；采集器拒绝在线 `--details`。

批量 ZIP 只放本轮最终 Excel。验收记录保存在任务目录，打包后核对 CRC 和每个成员 SHA256。WPS可用时每份在副本中做原生排序、筛选后的主图/ASIN、D链接及E无链接检查，关闭不保存；明确实际抽样范围。原生Mac WPS流程见 [references/wps-native-qa.md](references/wps-native-qa.md)，批量和缺项复查见 [references/batch-revision.md](references/batch-revision.md)。历史通过不自动适用于新文件或新版本。

有 SerpApi 连接时可以逐页核对美国站 JSON 与网页。已保存的搜索页和变体响应可以在新电脑上离线复核。[采集、回放和变体处理命令](references/search-and-variants.md)

## 离线验收

在已具备上述表格运行时的目标Codex中，可运行以下测试。它只生成合成图片与数据，不访问Amazon或付费接口：

```text
python3 -m unittest discover -s <本Skill目录>/tests -p 'test_*.py'
python3 <本Skill目录>/tests/smoke_test.py --work-dir <本次测试目录>
```
