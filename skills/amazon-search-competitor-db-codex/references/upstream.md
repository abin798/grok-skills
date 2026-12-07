# 来源

本独立Codex Skill参考同仓库Grok版的商品及卖家业务结构。主表固定33列，含FBA配送费、包装尺寸(cm)和包装重量(g)，不含原价、折扣或商标列。Grok版的33列流程见提交 `b9f0cd1e8d809d734717593dc45a49af28495d42`：

https://github.com/abin798/grok-skills/tree/main/skills/amazon-search-competitor-db

最初参考提交 `0ba3e5a0dcf8a70e9aec29d603686229e8b95f68`。本目录有独立名称和安装路径，不覆盖或自动更新Grok版，也不使用Grok环境里的固定目录。

Codex版包含动态行数、目标环境表格运行时、原生单元格图片、D列商品链接及E列无链接、数字年月日、真实更新时间补查和来源明确的公司补齐流程。沿用已确认Grok格式，同时支持多词完整打包、Sorftime缺项复查及逐份WPS原生排序/筛选验收。禁止直接批量访问Amazon。真实任务数据与代码分开，仓库只分发可复用Skill。
