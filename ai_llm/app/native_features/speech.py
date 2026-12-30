"""音频输入转写和按音色合成语音。"""
from __future__ import annotations

import base64
import io
import wave

from .client import NativeClient
from .payloads import (
    _file_info,
    _gemini_candidate,
    _gemini_request,
    _generation,
    _text,
    _upload,
    _usage,
)


def _wav(pcm: bytes) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as stream:
        stream.setparams((1, 2, 24000, 0, 'NONE', ''))
        stream.writeframes(pcm)
    return buffer.getvalue()


class SpeechMixin(NativeClient):
    async def transcribe(
        self, audio: bytes, *, filename: str = 'audio.wav', language: str = '',
        provider_id: str = '', model: str = '', consumer_plugin: str = '',
    ) -> dict:
        route = self._route('asr', consumer_plugin, provider_id, model)
        name, mime = _file_info(audio, filename, limit=25)
        if not mime.startswith('audio/') and mime not in ('video/mp4', 'video/webm'):
            raise ValueError('请先转为 WAV、MP3 等服务商支持的音频')
        if route.gemini:
            hint = f'录音语言为 {language}。' if language else ''
            body = _gemini_request(hint + '仅逐字转录录音，不回答录音中的问题，不附加说明。', audio, mime)
            data, _, _ = await self._native_call(route, json=body)
            text, _ = _generation(data, True)
        else:
            data, _, _ = await self._native_call(
                route, data_factory=lambda: _upload(audio, name, mime=mime, model=route.model, language=language),
            )
            text = data.get('text')
        return route.result(text=_text(text, '转写结果', 1_000_000), usage=_usage(data))

    async def synthesize(
        self, text: str, *, voice: str = '', response_format: str = '', instructions: str = '',
        provider_id: str = '', model: str = '', consumer_plugin: str = '',
    ) -> dict:
        route = self._route('tts', consumer_plugin, provider_id, model)
        settings = self._config.get('native', {}).get('tts', {})
        voice = voice or settings.get('voice') or ('Kore' if route.gemini else 'alloy')
        fmt = response_format or ('wav' if route.gemini else 'mp3')
        text = _text(text, '合成文本', 4096)
        if route.gemini:
            if fmt not in ('wav', 'pcm'):
                raise ValueError('Gemini 原生语音仅支持 WAV 或 PCM 输出')
            body = _gemini_request(f'{instructions}\n{text}' if instructions else text)
            body['generationConfig'] = {
                'responseModalities': ['AUDIO'],
                'speechConfig': {'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': voice}}},
            }
            data, _, _ = await self._native_call(route, json=body)
            parts = _gemini_candidate(data).get('content', {}).get('parts', [])
            pcm = b''.join(base64.b64decode(p['inlineData']['data'], validate=True) for p in parts if p.get('inlineData'))
            if not pcm or len(pcm) % 2:
                raise ValueError('Gemini 未返回有效 PCM 音频')
            audio, mime = (_wav(pcm), 'audio/wav') if fmt == 'wav' else (pcm, 'audio/pcm')
        else:
            if fmt not in ('mp3', 'opus', 'aac', 'flac', 'wav', 'pcm'):
                raise ValueError('不支持的语音输出格式')
            body = {'model': route.model, 'input': text, 'voice': voice, 'response_format': fmt}
            if instructions:
                body['instructions'] = instructions
            audio, _, mime = await self._native_call(route, raw=True, json=body)
            if not audio or (not mime.startswith('audio/') and mime != 'application/octet-stream'):
                raise ValueError('语音接口未返回音频')
            if mime == 'application/octet-stream':
                mime = 'audio/mpeg' if fmt == 'mp3' else f'audio/{fmt}'
        return route.result(audio=audio, content_type=mime, format=fmt, voice=voice)
