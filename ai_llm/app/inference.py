"""将统一的思考强度和加速选项转换为当前候选模型的请求字段。"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

EFFORTS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')
SERVICE_TIERS = ('default', 'priority', 'ultrafast')
DEFAULT_EFFORT = 'auto'
DEFAULT_TIER = 'default'
_ULTRA = re.compile(r'gpt-6(?:-astra|\.1-sol|\.2-(?:astra|sol))(?:-|$)')
_OPENAI = re.compile(r'(?:gpt-[456](?:o|[.-]|$)|o[134](?:-|$))')
_SILICONFLOW = {'api.siliconflow.cn', 'api.siliconflow.com'}
_DASHSCOPE = re.compile(r'(?:dashscope(?:-[\w-]+)?|[\w.-]+\.maas)\.aliyuncs\.com$')
_QWEN_HYBRID = re.compile(r'qwen(?:3\.(?:5-|6-plus|7-)|3-(?:max|\d)|-plus|-flash)')
_BUDGETS = {'minimal': 512, 'low': 1024, 'medium': 4096, 'high': 8192, 'xhigh': 16384, 'max': 32768}


def normalize_inference(effort: str | None, tier: str | None, *, inherit: bool = False) -> dict[str, str]:
    effort = str(effort or '').strip().lower()
    tier = str(tier or '').strip().lower()
    if tier == 'fast':
        tier = 'priority'
    if effort and effort not in ('auto', *EFFORTS):
        raise ValueError('推理强度无效')
    if tier and tier not in SERVICE_TIERS:
        raise ValueError('模型加速档位无效')
    return {
        'reasoning_effort': effort or ('' if inherit else DEFAULT_EFFORT),
        'service_tier': tier or ('' if inherit else DEFAULT_TIER),
    }


def _limit(effort: str, lowest: str = 'low', highest: str = 'high') -> str:
    """限制到连续的可用区间。只有 none 而没有 minimal 的模型用 low 代替 minimal。"""
    if lowest == 'none' and effort == 'minimal':
        return 'low'
    return EFFORTS[max(EFFORTS.index(lowest), min(EFFORTS.index(effort), EFFORTS.index(highest)))]


def _gpt_effort(model: str, effort: str, responses: bool) -> str:
    if model.startswith(('o1-preview', 'o1-mini')) or '-chat' in model:
        return ''
    if model.startswith(('o1', 'o3', 'o4', 'gpt-oss-')):
        return _limit(effort)
    if model.startswith('gpt-6'):
        lowest = 'none' if model.startswith('gpt-6-sol') else 'low'
        return _limit(effort, lowest, 'max' if responses else 'xhigh')
    if not model.startswith('gpt-5'):
        return ''
    if model.startswith('gpt-5-pro'):
        return 'high'
    if '-pro' in model:
        return _limit(effort, 'medium', 'xhigh')
    if '-codex' in model:
        early = model.startswith(('gpt-5-codex', 'gpt-5.1-codex')) and '-max' not in model
        return _limit(effort, 'low', 'high' if early else 'xhigh')
    if model.startswith('gpt-5.6'):
        return _limit(effort, 'none', 'max' if responses else 'xhigh')
    if model.startswith('gpt-5.1'):
        return _limit(effort, 'none')
    if model.startswith('gpt-5.'):
        return _limit(effort, 'none', 'xhigh')
    return _limit(effort, 'minimal')


def _gemini_effort(model: str, effort: str) -> str:
    if 'image' in model or 'audio' in model:
        return ''
    if model.startswith('gemini-2.5-'):
        return _limit(effort, 'none' if 'flash' in model else 'low')
    if model.startswith('gemini-3-pro'):
        return 'low' if effort in ('none', 'minimal', 'low') else 'high'
    if model.startswith(('gemini-3-flash', 'gemini-3.1-flash-lite', 'gemini-3.5-flash-lite', 'gemini-3.6-flash')):
        return _limit(effort, 'minimal')
    if model.startswith(('gemini-3.1-pro', 'gemini-3.8-flash', 'gemini-4-carbon')):
        return _limit(effort)
    if model.startswith(('gemini-4-neon', 'gemini-4-hydrogen', 'gemini-helium')):
        return _limit(effort, 'minimal' if 'helium' in model else 'low', 'xhigh')
    return ''


def _thinking(payload: dict, enabled: bool) -> None:
    payload['thinking'] = {'type': 'enabled' if enabled else 'disabled'}


def _model_effort(payload: dict, model: str, effort: str, responses: bool) -> str:
    """返回可发给该模型的 effort。只接受开关的模型直接写入对应参数。"""
    if model.startswith(('gpt-', 'o1', 'o3', 'o4')):
        return _gpt_effort(model, effort, responses)
    if model.startswith(('deepseek-v4', 'deepseek-flash')):
        if not responses:
            _thinking(payload, effort != 'none')
        if effort == 'none':
            return 'none' if responses else ''
        payload.pop('temperature', None)
        return {'minimal': 'low', 'medium': 'high', 'xhigh': 'high'}.get(effort, effort)
    if model.startswith(('deepseek-v3.1', 'deepseek-v3.2')) and 'speciale' not in model and not responses:
        payload['enable_thinking'] = effort != 'none'
        return ''
    if model.startswith(('glm-5.3', 'glm-5.4')):
        # 这些版本不能关闭思考，也不接受 medium。
        return {'none': 'low', 'minimal': 'low', 'medium': 'high', 'xhigh': 'max'}.get(effort, effort)
    if model.startswith('glm-5.2'):
        enabled = effort not in ('none', 'minimal')
        if not responses:
            _thinking(payload, enabled)
        if not enabled:
            return 'none' if responses else ''
        return 'max' if effort in ('xhigh', 'max') else 'high'
    if model.startswith(('glm-4.5', 'glm-4.6', 'glm-4.7', 'glm-5', 'kimi-k2.5', 'kimi-k2.6')):
        if not responses:
            _thinking(payload, effort != 'none')
        if model.startswith('kimi-'):
            payload.pop('temperature', None)
    elif model.startswith('kimi-k3'):
        payload.pop('temperature', None)
        if model.startswith('kimi-k3.2-flash'):
            return _limit(effort, 'low', 'max')
        return {'none': 'low', 'minimal': 'low', 'medium': 'high', 'xhigh': 'max'}.get(effort, effort)
    elif model.startswith(('minimax-m4', 'minimax-m3.1-flash')):
        payload.pop('temperature', None)
        return _limit(effort, 'low', 'max')
    elif model == 'minimax-m3' and not responses:
        payload['thinking'] = {'type': 'disabled' if effort == 'none' else 'adaptive'}
    elif model.startswith(('qwen4-max', 'qwen4-35b-a3b', 'qwen3.8-', 'qwen3.6-flash')):
        return effort
    elif _QWEN_HYBRID.match(model) and not responses and 'instruct' not in model and 'thinking' not in model:
        payload['enable_thinking'] = effort != 'none'
    elif model.startswith('grok-4.3'):
        return _limit(effort, 'none', 'medium')
    elif model.startswith(('grok-4.6', 'grok-4.7')):
        return _limit(effort, 'low', 'xhigh')
    elif model.startswith('grok-4.5'):
        return _limit(effort)
    elif model.startswith('grok-3-mini'):
        return 'low' if effort in ('none', 'minimal', 'low') else 'high'
    return ''


def apply_inference(payload: dict, provider: dict, config: dict, overrides: dict[str, str]) -> None:
    """仅修改本次请求副本，故障切换时按新接口与模型重新选择。"""
    effort = overrides['reasoning_effort'] or provider.get('reasoning_effort') or config['reasoning_effort']
    tier = overrides['service_tier'] or provider.get('service_tier') or config['service_tier']
    model = str(payload['model']).lower().rsplit('/', 1)[-1].split(':', 1)[0]
    api_type = provider.get('api_type')
    host = urlsplit(provider.get('base_url', '')).hostname or ''
    if host == 'openrouter.ai':
        if effort != 'auto':
            payload['reasoning'] = {'effort': effort}
        return
    if _OPENAI.match(model):
        if tier == 'ultrafast' and _ULTRA.match(model):
            payload['service_tier'] = 'ultrafast'
        elif tier != 'default':
            payload['service_tier'] = 'fast' if model.startswith('gpt-6') else 'priority'
        elif host == 'api.openai.com' or api_type == 'openai':
            # 覆盖 OpenAI 项目级加速默认值。普通兼容站在标准档不附加字段。
            payload['service_tier'] = 'default'
    if model.startswith('gemini-'):
        if tier != 'default':
            payload['service_tier'] = 'priority'
        if effort == 'auto':
            return
        level = _gemini_effort(model, effort)
        if not level:
            return
        if api_type != 'gemini':
            payload['reasoning_effort'] = level
        elif model.startswith('gemini-2.5-'):
            budget = {'none': 0, 'low': 1024, 'medium': 8192, 'high': 24576}[level]
            payload['thinkingConfig'] = {'thinkingBudget': budget}
        else:
            payload['thinkingConfig'] = {'thinkingLevel': level.upper()}
        return
    if effort == 'auto' or api_type == 'gemini':
        return
    responses = api_type == 'openai_responses'
    level = _model_effort(payload, model, effort, responses)
    # 百炼和硅基流动对同名模型使用自己的开关和档位，不能直接套用原厂参数。
    silicon = host in _SILICONFLOW
    dashscope = bool(_DASHSCOPE.fullmatch(host))
    if not responses and (silicon or dashscope):
        if 'thinking' in payload and not model.startswith('minimax-'):
            payload['enable_thinking'] = payload.pop('thinking')['type'] == 'enabled'
        if (silicon and model.startswith(('deepseek-v4', 'glm-5.2'))) or (
            dashscope and model in {'deepseek-v4-pro', 'glm-5.2', 'glm-5.1', 'glm-5'}
        ):
            if payload.get('enable_thinking'):
                level = 'max' if effort in ('xhigh', 'max') else 'high'
        elif payload.get('enable_thinking') and model.startswith('qwen'):
            payload['thinking_budget'] = _BUDGETS[effort]
    if level:
        payload['reasoning_effort'] = level


def repair_parameters(payload: dict, error: str) -> bool:
    """只处理 400/422 中明确点名的参数。每次移除一个已发送的字段，避免无限重试。"""
    error = error.lower()
    for key in ('prompt_cache_retention', 'prompt_cache_key', 'parallel_tool_calls'):
        if key in payload and key in error:
            payload.pop(key)
            return True
    if 'max_tokens' in error and 'max_tokens' in payload:
        payload['max_completion_tokens'] = payload.pop('max_tokens')
        return True
    if 'temperature' in error and 'temperature' in payload:
        payload.pop('temperature')
        return True
    if ('service_tier' in error or 'servicetier' in error) and 'service_tier' in payload:
        payload.pop('service_tier')
        return True
    if re.search(r'\breasoning(?:_effort|\.effort)?\b', error):
        for key in ('reasoning_effort', 'reasoning'):
            if key in payload:
                payload.pop(key)
                return True
    if 'thinking_budget' in error and 'thinking_budget' in payload:
        payload.pop('thinking_budget')
        return True
    if re.search(r'\b(?:enable_)?thinking(?:_?config|_?budget|_?level)?\b', error):
        for key in ('thinking', 'enable_thinking', 'thinkingConfig'):
            if key in payload:
                payload.pop(key)
                payload.pop('thinking_budget', None)
                return True
    return False
