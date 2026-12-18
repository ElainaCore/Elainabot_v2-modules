import {formatJson, readJson} from './json-editor.js';

const previewLimit = 1024 * 1024;
const options = {credentials: 'same-origin', redirect: 'error', cache: 'no-store'};

function withTimeout(signal) {
  const timeout = AbortSignal.timeout(25000);
  return signal ? AbortSignal.any([signal, timeout]) : timeout;
}

const qqHints = {
  '11253': '当前机器人未获接口授权',
  '40011027': '访问凭证已过期',
  '40064009': '消息已被其他成员撤回',
  '40064010': '本机器人已撤回该消息',
  '40184001': '用户与机器人没有好友关系',
};

export function responseIssue(value, target, status) {
  const qq = target === 'qq';
  const containers = qq ? [value] : [value, value?.common, value?.res, value?.data];
  const fields = qq ? ['err_code'] : ['err_code', 'code', 'retcode', 'ret', 'error_code', 'errcode'];
  let code, failed = status >= 400, message;
  for (const row of containers) {
    if (!row || typeof row !== 'object' || Array.isArray(row)) continue;
    message ||= [row.err_msg, row.message, row.msg, row.errmsg, row.error_description, row.error]
      .find(text => typeof text === 'string' && text.trim());
    failed ||= row.success === false || row.ok === false || ['failed', 'error'].includes(row.status)
      || (typeof row.error === 'string' && !!row.error)
      || (row.error && typeof row.error === 'object' && !Array.isArray(row.error) && Object.keys(row.error).length > 0);
    for (const field of fields) {
      const raw = row[field];
      if (raw == null || raw === '') continue;
      const numeric = typeof raw === 'string' || typeof raw === 'number';
      if (!numeric || !/^-?\d+$/.test(String(raw))) {
        if (qq) return {label: '响应异常', message: 'err_code 格式无效'};
        continue;
      }
      if (/^0+$/.test(String(raw)) || (field === 'code' && String(raw) === '200')) continue;
      code ??= String(raw);
    }
  }
  if (code || failed) {
    const hint = qq && qqHints[code];
    const detail = [hint, message !== hint && message?.slice(0, 300)].filter(Boolean).join(' · ');
    return {label: code ? `业务码 ${code}` : '请求失败', message: detail};
  }
  const count = value?.fail_openids?.length;
  if (count) return {label: '部分失败', message: `有 ${count} 个 OpenID 未成功处理，请查看 fail_openids。`, partial: true};
  return null;
}

function frameworkUrl(request, template) {
  const route = request.route.replace(/\{([a-zA-Z_]\w*)\}/g, (_match, name) => {
    const value = request.path_params[name]?.trim();
    if (!value || value === '.' || value === '..') throw new Error(`请填写有效的路径参数 ${name}。`);
    return encodeURIComponent(value);
  });
  if (!route.startsWith('/') || route.startsWith('//') || /[\\\x00-\x1f\x7f#]/.test(route)) {
    throw new Error('请填写同源框架路由。');
  }
  const url = new URL(route, location.origin);
  if (url.origin !== location.origin || (!url.pathname.startsWith('/api/') && url.pathname !== '/health')) {
    throw new Error('此工作台支持调用同源 /api/ 接口和 /health。');
  }
  if (['/api/auth/login', '/api/auth/logout', '/api/sse/panel', '/api/openapi/v2/proxy'].includes(decodeURIComponent(url.pathname))) {
    throw new Error('请通过目录说明中的专用入口调用此接口。');
  }
  for (const {name, value} of request.query) url.searchParams.append(name, value);
  if ((url.searchParams.has('appid') || Object.hasOwn(template?.query ?? {}, 'appid')) && !url.searchParams.get('appid') && request.bot_id) {
    url.searchParams.set('appid', request.bot_id);
  }
  return url;
}

async function preview(response, requestLabel, started) {
  const reader = response.body?.getReader();
  const decoder = new TextDecoder();
  const parts = [];
  let bytes = 0;
  let truncated = false;
  if (reader) {
    try {
      while (true) {
        const {done, value} = await reader.read();
        if (done) break;
        const length = Math.min(value.byteLength, previewLimit - bytes);
        parts.push(decoder.decode(value.subarray(0, length), {stream: true}));
        bytes += length;
        if (length < value.byteLength) {
          truncated = true;
          await reader.cancel();
          break;
        }
      }
    } finally { reader.releaseLock(); }
  }
  parts.push(decoder.decode());
  return {
    status: response.status, reason: response.statusText, url: requestLabel,
    elapsed_ms: Math.round(performance.now() - started), bytes, truncated, body: parts.join(''),
    headers: Array.from(response.headers, ([name, value]) => ({name, value})),
  };
}

function jsonObject(source) {
  if (!source.trimStart().startsWith('{')) throw new Error('此请求体需要 JSON 对象。');
  return readJson(source);
}

function localBody(request, headers, attachment) {
  if (request.body_mode === 'none') return undefined;
  if (['GET', 'HEAD'].includes(request.method)) throw new Error('浏览器的 GET 和 HEAD 请求使用查询参数。');
  if (request.body_mode === 'json') {
    if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
    const value = readJson(request.body);
    if (value?.appid === '' && request.bot_id) return formatJson({...value, appid: request.bot_id});
    return request.body;
  }
  const fields = jsonObject(request.body);
  if (fields.appid === '' && request.bot_id) fields.appid = request.bot_id;
  if (fields.bot_appid === '' && request.bot_id) fields.bot_appid = request.bot_id;
  const form = new FormData();
  for (const [name, value] of Object.entries(fields)) form.append(name, typeof value === 'string' ? value : formatJson(value));
  if (attachment) {
    if (!request.file_field) throw new Error('请填写附件的表单字段。');
    if (attachment.size > 5 * 1024 * 1024) throw new Error('测试附件不能超过 5 MiB。');
    form.append(request.file_field, attachment);
  }
  headers.delete('Content-Type');
  return form;
}

export async function sendFramework(request, attachment, template, signal) {
  const url = frameworkUrl(request, template);
  const headers = new Headers(request.headers.map(({name, value}) => [name, value]));
  const body = localBody(request, headers, attachment);
  const started = performance.now();
  const response = await fetch(url, {...options, headers, body, method: request.method, signal: withTimeout(signal)});
  return preview(response, url.href, started);
}

function fillFeedbackRange(payload) {
  const end = new Date();
  end.setHours(23, 59, 59, 0);
  const start = new Date(end);
  start.setDate(start.getDate() - 6);
  start.setHours(0, 0, 0, 0);
  if (payload.start_time === null) payload.start_time = Math.floor(start.getTime() / 1000);
  if (payload.end_time === null) payload.end_time = Math.floor(end.getTime() / 1000);
}

function fillAppId(container, key, botId) {
  if (container[key] !== null && container[key] !== '') return;
  if (!/^[1-9]\d*$/.test(botId)) throw new Error('请选择机器人或手动填写有效的 AppID。');
  container[key] = container[key] === null ? readJson(botId) : botId;
}

export async function sendPlatform(request, template, signal) {
  if (template?.target !== 'platform' || template.reference_only || request.route !== template.route || request.method !== template.method) {
    throw new Error('请选择目录中已有的开放平台管理接口。');
  }
  if (request.body_mode !== (request.method === 'GET' ? 'none' : 'json')) {
    throw new Error('平台管理 GET 请求使用查询参数，POST 请求使用 JSON 对象。');
  }
  const query = Object.fromEntries(request.query.map(row => [row.name, row.value]));
  if (Object.hasOwn(template.query, 'bot_appid')) {
    query.bot_appid ??= '';
    fillAppId(query, 'bot_appid', request.bot_id);
  }
  const payload = request.body_mode === 'none' ? {} : jsonObject(request.body);
  fillAppId(payload, 'bot_appid', request.bot_id);
  if (template.body?.header && payload.header) fillAppId(payload.header, 'appid', request.bot_id);
  if (request.route === '/cgi-bin/v2/feedback/list') fillFeedbackRange(payload);
  if (request.route === '/cgi-bin/v2/feedback/modify') {
    if (!Array.isArray(payload.ids) || !payload.ids.length || payload.ids.some(id => typeof id !== 'string' || !id.trim())) {
      throw new Error('请填写反馈 ID 字符串列表。');
    }
    if (!['1', '2'].includes(payload.target_status?.raw)) throw new Error('处理状态仅支持数值 1（已处理）或 2（暂不处理）。');
  }
  const started = performance.now();
  const transport = {...options, method: 'POST', headers: {'Content-Type': 'application/json'}, signal: withTimeout(signal)};
  const session = await fetch('/api/openapi/v2/status', {...transport, body: '{}'});
  if (!session.ok) return preview(session, '/api/openapi/v2/status', started);
  const status = await session.json();
  signal?.throwIfAborted();
  if (!status.ready) throw new Error('请先在管理后台「开放平台」扫码登录并选择已授权的开发者主体。');
  for (const field of ['developer_id', 'receiver', 'operator']) {
    if (payload[field] === '' && status.developer_id) payload[field] = status.developer_id;
  }
  if (template.confirm) {
    const id = payload.bot_appid ?? payload.header?.appid;
    const target = id ? `机器人 AppID ${id.raw ?? id}` : `开发者主体 ${status.developer_id || '（当前登录）'}`;
    if (!window.confirm(`确认对${target}执行「${template.name}」？`)) throw new Error('已取消操作。');
  }
  signal?.throwIfAborted();
  const parameters = JSON.stringify({method: request.method, path: request.route, params: query});
  const body = `${parameters.slice(0, -1)},"payload":${formatJson(payload)}}`;
  const sent = performance.now();
  const response = await fetch('/api/openapi/v2/proxy', {...transport, body, signal: withTimeout(signal)});
  return preview(response, `${request.route}（开放平台转发）`, sent);
}
