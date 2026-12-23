---
name: statistics-report
description: 按机器人生成日报、活跃排行、群事件概览和多日趋势，核对统计口径。
metadata:
  title: 运营统计
  tools: list_bots get_bot_statistics get_statistics statistics_dates
  workflow: workflows/weekly.yaml
  resources:
    examples/week.json: 最近七日趋势查询，替换 appid
    templates/trend.md: 含数据覆盖范围的趋势简报
---

从 `list_bots` 选定 appid。今天的消息收发与活跃量用 `get_bot_statistics`，pending 为真时注明数据可能尚未写完。
用 `statistics_dates` 获取可选日期，再调用 `get_statistics`。指定 day（YYYY-MM-DD）可选 overview、core、summary、active、top、events。查询趋势传 view=chart 和 days（1 到 30），不要同时传 day。totals 和 hourly 均省略 day、days。
报告注明机器人、日期区间和指标口径。比较相同时间跨度，区分缺少记录和实际为零。活跃用户或群的跨日去重总数无法通过每日人数直接相加得到。
