---
name: framework-interfaces
description: 按关键词或请求方法查找框架接口，识别当前密钥可用的外部工具和未开放原因。
metadata:
  title: 框架接口与权限查询
  tools: search_interfaces
  workflow: workflows/mapping.yaml
  resources:
    examples/lookup.json: 查找当前授权可用的插件查询接口
---

## 查找功能

不知道某项功能对应哪个工具时，调用 search_interfaces，例如 {"keyword":"plugin","method":"GET","callable_only":true}。关键词匹配路径和已授权工具名。每页 50 条，按 total 决定是否继续传 page。查询插件自行注册的接口应使用 plugin-routes。

## 使用结果

按 tools 选择当前已授权工具，查看该工具的参数定义后再调用。没有匹配时去掉 callable_only，查看 reason，区分权限不足和没有适配。列出的框架内部路径仅用于定位功能。不要以外部凭据直接请求后台或索取管理员登录信息。
