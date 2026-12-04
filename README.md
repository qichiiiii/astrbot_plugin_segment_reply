# 自定义分段回复（astrbot_plugin_segment_reply）

把 LLM 生成的回复按自定义分隔符切成多段，首段立即发出，后续段落按字数自动调整发送间隔。

## 功能

- 支持配置多个分隔符（默认 `\n\n`、`\n`，也可以写 `|||` 之类的自定义符号），优先匹配最长的分隔符
- 首段立即发送，后续段落间隔 = `base_delay + 字数 × per_char_delay`，并收敛在 `[min_delay, max_delay]`
- 可开启「清除每段末尾的句号」，末尾字符列表可自定义
- 可选仅在处理 LLM 回复时生效、含代码块时整条发送、最大分段数保护
- 含图片/语音等非纯文本组件时自动跳过分段

## 配置项

| 配置 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| enable | bool | true | 总开关 |
| separators | list | `["\n\n", "\n"]` | 分隔符列表 |
| keep_separator | bool | false | 分隔符是否保留在上一段末尾 |
| only_llm_result | bool | true | 只处理 LLM 回复 |
| skip_code_block | bool | true | 含 ``` 时整条发送 |
| max_segments | int | 10 | 最大段数，超出合并到末段；0 为不限 |
| strip_trailing_period | bool | false | 清除每段末尾句号 |
| trailing_chars | list | `["。", "."]` | 需要清除的末尾字符 |
| base_delay | float | 0.4 | 基础间隔（秒） |
| per_char_delay | float | 0.08 | 每字追加间隔（秒） |
| min_delay | float | 0.6 | 最短间隔（秒） |
| max_delay | float | 5.0 | 最长间隔（秒） |

## 实现要点

- 使用 `on_decorating_result` 钩子拿到最终回复链，仅处理纯 `Plain` 文本链
- 清空原消息链后调用 `event.send()` 逐段发送，原链为空时后续 respond 阶段不会重复发送
- 发送异常且一段都没发出时，把原文放回消息链兜底
