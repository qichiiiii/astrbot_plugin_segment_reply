"""自定义分段回复插件。

拦截 LLM 的回复结果，按配置的分隔符切分成多段：
首段立即发送，后续段落按照“基础间隔 + 字数 × 每字间隔”计算等待时间，
并把间隔限制在 [min_delay, max_delay] 区间内，可选清除每段末尾的句号。
"""

import asyncio
import re

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.event import filter as event_filter
from astrbot.api.message_components import Plain
from astrbot.api.star import Context, Star, register
from astrbot.core.message.message_event_result import MessageChain

try:
    from astrbot.core import AstrBotConfig
except ImportError:  # pragma: no cover
    AstrBotConfig = dict


@register(
    "astrbot_plugin_segment_reply",
    "Arona",
    "按自定义分隔符把 LLM 回复切成多段逐条发送，间隔随字数自动调整",
    "1.0.0",
)
class SegmentReplyPlugin(Star):
    """自定义分隔符分段回复。"""

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config or {}
        self._load_config()
        logger.info(f"[分段回复] 插件已加载，当前分隔符：{self.separators}")

    async def terminate(self):
        """插件卸载时的清理工作（本插件无常驻资源）。"""
        logger.info("[分段回复] 插件已卸载")

    # ------------------------------------------------------------------ 配置

    def _load_config(self) -> None:
        """每次处理前重新读取配置，面板改完即时生效。"""
        cfg = self.config

        self.enable = bool(cfg.get("enable", True))
        self.separators = self._parse_list(
            cfg.get("separators"), ["\n\n", "\n"], escape_newline=True
        )
        self.keep_separator = bool(cfg.get("keep_separator", False))
        self.only_llm_result = bool(cfg.get("only_llm_result", True))
        self.skip_code_block = bool(cfg.get("skip_code_block", True))

        self.max_segments = max(0, self._to_int(cfg.get("max_segments"), 10))

        self.strip_trailing_period = bool(cfg.get("strip_trailing_period", False))
        self.trailing_chars = "".join(
            self._parse_list(cfg.get("trailing_chars"), ["。", "."])
        )

        self.base_delay = max(0.0, self._to_float(cfg.get("base_delay"), 0.4))
        self.per_char_delay = max(0.0, self._to_float(cfg.get("per_char_delay"), 0.08))
        self.min_delay = max(0.0, self._to_float(cfg.get("min_delay"), 0.6))
        self.max_delay = max(0.0, self._to_float(cfg.get("max_delay"), 5.0))
        if self.min_delay > self.max_delay:
            self.min_delay, self.max_delay = self.max_delay, self.min_delay

    @staticmethod
    def _to_float(value, default: float) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _to_int(value, default: int) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _parse_list(raw, default: list, escape_newline: bool = False) -> list:
        """把配置里的列表清洗成字符串列表（处理 \\n 转义、去空项）。"""
        items = raw if isinstance(raw, list) and raw else default
        result = []
        for item in items:
            if not isinstance(item, str):
                continue
            text = item.replace("\\n", "\n").replace("\\t", "\t") if escape_newline else item
            if text:
                result.append(text)
        return result

    # ------------------------------------------------------------------ 切分

    def _split(self, text: str) -> list:
        """按分隔符切分文本，返回清理后的段落列表。"""
        seps = sorted({s for s in self.separators if s}, key=len, reverse=True)
        if not seps:
            return [text]

        pattern = "|".join(re.escape(sep) for sep in seps)
        pieces = []
        cursor = 0
        for match in re.finditer(pattern, text):
            end = match.end() if self.keep_separator else match.start()
            pieces.append(text[cursor:end])
            cursor = match.end()
        pieces.append(text[cursor:])

        segments = []
        for piece in pieces:
            segment = piece.strip()
            if self.strip_trailing_period:
                segment = self._strip_tail(segment)
            if segment:
                segments.append(segment)

        # 段数保护：超出的部分合并到末尾，避免刷屏
        if self.max_segments and len(segments) > self.max_segments:
            head = segments[: self.max_segments - 1]
            segments = head + ["".join(segments[self.max_segments - 1 :])]

        return segments

    def _strip_tail(self, segment: str) -> str:
        """去掉结尾的句号等字符（支持 “…” 这种连续重复）。"""
        chars = self.trailing_chars
        if not chars:
            return segment
        while segment and segment[-1] in chars:
            segment = segment[:-1].rstrip()
        return segment

    def _delay_for(self, segment: str) -> float:
        """按下一段的字数计算发送间隔，并做上下限收敛。"""
        delay = self.base_delay + len(segment) * self.per_char_delay
        return max(self.min_delay, min(self.max_delay, delay))

    # ------------------------------------------------------------------ 事件

    @event_filter.on_decorating_result()
    async def handle_segment_reply(self, event: AstrMessageEvent):
        """拦截回复结果，切段后逐条发送。任何异常都回落到整条发送。"""
        self._load_config()
        if not self.enable:
            return

        result = event.get_result()
        if not result or not result.chain:
            return
        if getattr(result, "async_stream", None) is not None:
            # 流式结果交给平台适配器处理，不在这里切
            return
        if self.only_llm_result and not result.is_model_result():
            return
        if any(not isinstance(comp, Plain) for comp in result.chain):
            # 含图片、语音等非文本组件时保持原样
            return

        text = "".join(comp.text for comp in result.chain if isinstance(comp, Plain))
        if not text.strip():
            return
        if self.skip_code_block and "```" in text:
            logger.info("[分段回复] 检测到代码块，整条发送")
            return

        try:
            segments = self._split(text)
        except Exception as exc:  # pragma: no cover
            logger.error(f"[分段回复] 切分失败，整条发送：{exc}", exc_info=True)
            return

        if len(segments) <= 1:
            return

        result.chain.clear()
        sent = 0
        tail = segments[-1]
        try:
            for index, segment in enumerate(segments[:-1]):
                if index > 0:
                    delay = self._delay_for(segment)
                    if delay > 0:
                        await asyncio.sleep(delay)
                await event.send(MessageChain().message(segment))
                sent += 1
            # 末段交还给 respond 阶段发送：消息链若为空，AstrBot 会直接跳过发送，
            # after_message_sent 不触发，AngelHeart 等工作账本插件收不了口，
            # 同会话后续消息会被 assistant_busy 门闩拦住直到超时。
            delay = self._delay_for(tail)
            if delay > 0:
                await asyncio.sleep(delay)
            result.chain.append(Plain(tail))
        except Exception as exc:
            logger.error(f"[分段回复] 发送失败：{exc}", exc_info=True)
            # 无论失败在第几段，都保证链非空，交框架走完发送并触发 after_message_sent
            result.chain.append(Plain(text if sent == 0 else tail))
            return

        logger.info(f"[分段回复] 已发送 {sent} 段（末段随框架发送）")
