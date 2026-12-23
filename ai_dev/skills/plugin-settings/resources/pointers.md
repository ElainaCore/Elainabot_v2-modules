直接使用 settings 返回的完整键。下表用于辨认字段，提交时不要重复转义。

| 配置中的位置 | 返回的 JSON Pointer |
| --- | --- |
| reply 下的 enabled | /reply/enabled |
| rules 数组首项的 limit | /rules/0/limit |
| 标签名 a/b | /a~1b |
| 标签名 a~b | /a~0b |

数组顺序可能随版本变化。冲突后重新读取并核对目标元素，不能只替换 revision 后沿用旧下标。
