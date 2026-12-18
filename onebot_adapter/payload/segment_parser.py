"""消息段解析 — Strategy 模式

将 OneBot 11 消息段 (text/at/image/record/video/file/markdown/ark/reply/keyboard) 解析为 ParsedMessage。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from modules.onebot_adapter.payload.image_decoder import ImageDecoder


@dataclass
class ParsedMessage:
    """解析后的消息结构体，承载所有消息段类型的数据"""

    text_content: str = ''  # 合并后的纯文本
    image_data: bytes | str | None = None  # 图片 bytes 或 URL
    voice_data: bytes | str | None = None  # 语音 bytes 或 URL
    video_data: bytes | str | None = None  # 视频 bytes 或 URL
    file_data: bytes | str | None = None  # 文件 bytes 或 URL
    file_name: str | None = None  # 文件名
    buttons: list | None = None  # 键盘按钮 [{label, ...}, ...]
    message_reference: dict | None = None  # 消息引用 (reply)
    msg_type: str = 'text'  # text | markdown | ark | record | video | file
    markdown_content: str = ''  # markdown 源码 (msg_type=markdown 时)
    ark_args: list[Any] | None = None  # reply_ark 的位置参数
    ark_kwargs: dict[str, Any] | None = None  # reply_ark 的关键字参数
    error: str | None = None

    @property
    def has_media(self) -> bool:
        return bool(self.image_data or self.voice_data or self.video_data or self.file_data)

    @property
    def media_type(self) -> int | None:
        """返回 sender.py 的 file_type: 1=image, 2=video, 3=voice, 4=file"""
        if self.image_data:
            return 1
        if self.video_data:
            return 2
        if self.voice_data:
            return 3
        if self.file_data:
            return 4
        return None

    @property
    def media_data(self) -> bytes | str | None:
        """返回第一个非空媒体数据"""
        return self.image_data or self.video_data or self.voice_data or self.file_data


class SegmentParser:
    """OneBot 消息段解析器

    每种 segment type 对应一个解析策略, 将 JSON segment 转换为 ParsedMessage。
    """

    # ==================== 各类型解析策略 ====================

    @staticmethod
    def _parse_text(seg_data: dict, pm: ParsedMessage) -> None:
        pm.text_content += seg_data.get('text', '')
        pm.msg_type = 'text'

    @staticmethod
    def _parse_raw_text(seg_data: dict, pm: ParsedMessage) -> None:
        pm.text_content += seg_data.get('text', '')
        pm.msg_type = 'raw_text'

    @staticmethod
    def _parse_at(seg_data: dict, pm: ParsedMessage) -> None:
        pm.text_content += f'@{seg_data.get("qq", "")}'

    @staticmethod
    def _parse_image(seg_data: dict, pm: ParsedMessage) -> None:
        if pm.image_data is not None:
            return
        file = seg_data.get('file') or seg_data.get('url')
        if not file:
            return
        if isinstance(file, str) and file.startswith('http'):
            pm.image_data = file  # URL, 后续由 upload_media_via_url 处理
        else:
            pm.image_data = ImageDecoder.decode(file)

    @staticmethod
    def _parse_record(seg_data: dict, pm: ParsedMessage) -> None:
        """语音消息段"""
        pm.msg_type = 'record'
        file = seg_data.get('file') or seg_data.get('url')
        if not file:
            return
        if isinstance(file, str) and file.startswith('http'):
            pm.voice_data = file
        else:
            pm.voice_data = ImageDecoder.decode(file)

    @staticmethod
    def _parse_video(seg_data: dict, pm: ParsedMessage) -> None:
        """视频消息段"""
        pm.msg_type = 'video'
        file = seg_data.get('file') or seg_data.get('url')
        if not file:
            return
        if isinstance(file, str) and file.startswith('http'):
            pm.video_data = file
        else:
            pm.video_data = ImageDecoder.decode(file)

    @staticmethod
    def _parse_file(seg_data: dict, pm: ParsedMessage) -> None:
        """文件消息段"""
        pm.msg_type = 'file'
        file = seg_data.get('file') or seg_data.get('url')
        if not file:
            return
        if isinstance(file, str) and file.startswith('http'):
            pm.file_data = file
        else:
            pm.file_data = ImageDecoder.decode(file)
        pm.file_name = seg_data.get('name') or seg_data.get('file_name')

    @staticmethod
    def _parse_markdown(seg_data: dict, pm: ParsedMessage) -> None:
        """Markdown 消息段"""
        pm.msg_type = 'markdown'
        pm.markdown_content = seg_data.get('content', '') or seg_data.get('data', '')

    @staticmethod
    def _parse_ark(seg_data: dict, pm: ParsedMessage) -> None:
        """Ark 卡片消息段，参数语义与 core 的 reply_ark 一致。"""
        pm.msg_type = 'ark'
        if not isinstance(seg_data, dict):
            pm.error = 'ark data 必须为对象'
            return

        args = seg_data.get('args', [])
        kwargs = seg_data.get('kwargs', {})
        if not isinstance(args, list | tuple):
            pm.error = 'ark data.args 必须为数组'
            return
        if not isinstance(kwargs, dict):
            pm.error = 'ark data.kwargs 必须为对象'
            return

        pm.ark_args = list(args)
        pm.ark_kwargs = dict(kwargs)

    @staticmethod
    def _parse_reply(seg_data: dict, pm: ParsedMessage) -> None:
        """回复 (引用) 消息段"""
        mid = seg_data.get('message_id') or seg_data.get('id')
        if mid:
            pm.message_reference = {
                'message_id': str(mid),
                'ignore_get_message_error': True,
            }

    @staticmethod
    def _parse_keyboard(seg_data: dict, pm: ParsedMessage) -> None:
        """键盘 / 按钮消息段

        OneBot 扩展格式:
          {type: 'keyboard', data: {rows: [{buttons: [{label, ...}, ...]}, ...]}}
        或简化格式:
          {type: 'keyboard', data: {buttons: [{label, ...}, ...]}}
        """
        rows = seg_data.get('rows')
        if rows:
            pm.buttons = rows
            return
        btns = seg_data.get('buttons')
        if btns:
            # 包装为单行
            pm.buttons = [{'buttons': btns}]

    @staticmethod
    def _parse_face(seg_data: dict, pm: ParsedMessage) -> None:
        """QQ 表情 (转义为 [CQ:face,id=xxx])"""
        fid = seg_data.get('id', '')
        pm.text_content += f'[CQ:face,id={fid}]'

    # ==================== 聚合解析 ====================

    _SEGMENT_HANDLERS = {
        'text': _parse_text,
        'raw_text': _parse_raw_text,
        'at': _parse_at,
        'image': _parse_image,
        'record': _parse_record,
        'video': _parse_video,
        'file': _parse_file,
        'markdown': _parse_markdown,
        'ark': _parse_ark,
        'reply': _parse_reply,
        'keyboard': _parse_keyboard,
        'button': _parse_keyboard,  # 别名
        'face': _parse_face,
    }

    @classmethod
    def parse(
        cls,
        message: str | list[dict[str, Any]] | Any,
    ) -> ParsedMessage:
        """解析 OneBot message 字段, 返回 ParsedMessage"""
        pm = ParsedMessage()

        if isinstance(message, str):
            pm.text_content = message
            return pm

        if not isinstance(message, list):
            message = [message]

        # 单段消息: 解包后按 segment 处理
        if len(message) == 1:
            seg = message[0]
            if isinstance(seg, dict):
                cls._handle_single_segment(seg, pm)
                return pm

        # 多段消息: 逐段解析
        for seg in message:
            if not isinstance(seg, dict):
                continue
            seg_type = seg.get('type', '')
            seg_data = seg.get('data', {})
            handler = cls._SEGMENT_HANDLERS.get(seg_type)
            if handler:
                handler(seg_data, pm)

        return pm

    @classmethod
    def _handle_single_segment(cls, seg: dict, pm: ParsedMessage) -> None:
        """处理单段消息 (可能为 markdown/record 等顶层 structure)"""
        seg_type = seg.get('type', '')
        seg_data = seg.get('data', seg)
        # 回退: 逐段处理
        handler = cls._SEGMENT_HANDLERS.get(seg_type)
        if handler:
            handler(seg_data, pm)
            return
        pm.error = f'未支持的segment类型:{seg_type}'
