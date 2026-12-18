import {button, element, formatJson, JsonTree, readJson} from './json-editor.js';
import {responseIssue, sendFramework, sendPlatform} from './browser-requests.js';

const prefix = '/api/ext/bot-api-tool';
const $ = id => document.getElementById(id);
const all = selector => [...document.querySelectorAll(selector)];
const requestFields = all('#request-form > :not(.request-line, #request-error)');
const clone = value => structuredClone(value);
const lastBotKey = 'elaina.bot-api-tool.current-bot';
const tokenRoute = '/app/getAppAccessToken';
const credentialHeaders = new Set(['authorization', 'cookie', 'set-cookie', 'x-api-key', 'x-access-token', 'x-auth-token']);
const state = {
  catalog: [], framework: [], presets: [], bots: [], origins: {}, library: 'official', preset: null, source: null,
  edit: 'form', responseTab: 'body', response: null,
  sending: null, loading: false, saving: false, pathValues: new Map(),
  categories: new Set(['消息收发', '开放平台管理', '反馈与通知', '机器人与系统', '框架接入', '扩展动态路由']),
};

async function api(path, method = 'GET', payload, signal = AbortSignal.timeout(30000)) {
  const form = payload instanceof FormData;
  const response = await fetch(prefix + path, {
    method, signal, credentials: 'same-origin', cache: 'no-store',
    ...(form ? {body: payload} : payload === undefined ? {} : {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)}),
  });
  const result = await response.json().catch(() => { signal.throwIfAborted(); return {}; });
  if (response.status === 401) throw new Error('管理面板会话已过期，请重新登录后打开此页面。');
  if (!response.ok || !result.success) throw new Error(result.message || `请求失败（HTTP ${response.status}）`);
  return result.data;
}

function toast(message) {
  const output = $('toast');
  output.hidden = false;
  output.textContent = message;
  clearTimeout(output.timer);
  output.timer = setTimeout(() => { output.hidden = true; }, 3000);
}

function showError(id, message = '') {
  const output = $(id);
  output.textContent = message;
  output.hidden = !message;
}

function mayNavigate() {
  return !state.loading && !state.saving && !state.sending;
}

function presetPath(id) { return '/preset?' + new URLSearchParams({id}); }

function syncBusy() {
  const busy = !mayNavigate();
  $('send').disabled = $('save').disabled = busy || Boolean(currentSource()?.reference_only);
  $('send').hidden = Boolean(state.sending);
  $('stop').hidden = !state.sending;
  $('new-request').disabled = $('delete').disabled = busy;
  $('catalog-list').inert = $('quick-buttons').inert = busy;
  $('bot').disabled = busy;
  $('method').disabled = $('route').disabled = busy;
  for (const field of requestFields) field.inert = busy;
}

function botLabel(id) {
  const bot = state.bots.find(item => item.id === id);
  if (!bot) return `未运行 · ${id}`;
  return bot.name === id ? id : `${bot.name} · ${id}`;
}

function fillBotPicker(picker, selected, placeholder) {
  picker.replaceChildren();
  if (placeholder) picker.add(new Option(placeholder, ''));
  for (const bot of state.bots) picker.add(new Option(botLabel(bot.id), bot.id));
  if (selected && !state.bots.some(bot => bot.id === selected)) picker.add(new Option(botLabel(selected), selected));
  picker.value = selected;
}

function syncBots(current = $('bot').value, pinned = $('request-bot').value) {
  fillBotPicker($('bot'), current || state.bots[0]?.id || '', state.bots.length ? '' : '暂无运行中的机器人');
  fillBotPicker($('request-bot'), pinned, '跟随当前机器人');
  updateHost();
}

function currentBotId() {
  return $('bot').value || state.bots[0]?.id || '';
}

function effectiveBotId() {
  return $('request-bot').value || currentBotId();
}

function currentSource() {
  const source = state.source;
  if (!source || (source.target ?? 'qq') !== $('target').value) return null;
  return source.route === $('route').value.trim() && (source.method === $('method').value || source.method === '*') ? source : null;
}

function updateHost() {
  const target = $('target').value;
  const current = currentBotId();
  const picker = $('request-bot');
  picker.options[0].textContent = current ? `跟随当前机器人 · ${botLabel(current)}` : '跟随当前机器人';
  const id = effectiveBotId();
  const bot = state.bots.find(item => item.id === id);
  const usesBot = target !== 'qq' || $('auth').value === 'bot';
  $('effective-bot').hidden = !usesBot || Boolean(bot);
  picker.title = bot ? botLabel(id) : '';
  $('effective-bot').textContent = id ? botLabel(id) : (target === 'qq' ? '尚未选择机器人' : '未指定 AppID');
  all('[data-qq-option]').forEach(node => { node.hidden = target !== 'qq'; });
  if (target !== 'qq') {
    $('host').textContent = target === 'framework' ? location.origin : '开放平台扫码登录';
    return;
  }
  let origin = state.origins[$('origin').value] ?? bot?.origin ?? (id ? '' : state.origins.production);
  if (origin && $('route').value.trim().split('?')[0] === tokenRoute) {
    origin = origin === state.origins.legacy ? 'https://bots.qq.com' : state.origins.production;
  }
  $('host').textContent = origin;
}

function methodTag(method) {
  const tag = element('span', {className: 'method-tag', textContent: method});
  tag.dataset.method = method;
  return tag;
}

const catalogButtons = new WeakMap();
const searchIndex = new WeakMap();
const visibleButtons = new Map();
let selectedButton;

function updateSelection() {
  selectedButton?.removeAttribute('aria-current');
  selectedButton = visibleButtons.get(state.preset?.id ?? state.source?.id);
  selectedButton?.setAttribute('aria-current', 'true');
}

function catalogItem(item, saved) {
  if (catalogButtons.has(item)) {
    const cached = catalogButtons.get(item);
    visibleButtons.set(item.id, cached);
    return cached;
  }
  const label = element('span', {className: 'item-label'}, [item.name]);
  const badge = item.reference_only ? '只读' : item.access;
  if (badge) label.append(element('span', {className: 'access-pill', textContent: badge}));
  if (item.events?.length) label.append(element('span', {className: 'access-pill', textContent: `${item.events.length} 个事件`}));
  const title = element('span', {}, [label,
    element('span', {className: 'item-route', textContent: item.route}),
  ]);
  const pick = button('', {className: 'catalog-item', title: `${item.method} ${item.route}`});
  pick.append(methodTag(item.method), title);
  pick.addEventListener('click', () => {
    if (pick === selectedButton || !mayNavigate()) return;
    if (saved) openPreset(item.id, false);
    else openDraft(item);
  });
  catalogButtons.set(item, pick);
  visibleButtons.set(item.id, pick);
  return pick;
}

function searchTerms() {
  return $('search').value.trim().toLowerCase().split(/\s+/).filter(Boolean);
}

function eventKeywords(event) {
  return [event.type, event.name, ...Object.keys(event.data)].join(' ').toLowerCase();
}

function searchableText(item) {
  if (!searchIndex.has(item)) {
    searchIndex.set(item, [
      item.method, item.route, item.name, item.category, item.quick_label, item.access, item.note,
      ...Object.keys(item.body ?? {}), ...Object.keys(item.fields ?? {}), ...Object.keys(item.query ?? {}),
      ...Object.keys(item.examples ?? {}), ...(item.events ?? []).map(eventKeywords),
    ].join(' ').toLowerCase());
  }
  return searchIndex.get(item);
}

function renderEvents(events = []) {
  const container = $('related-events');
  container.hidden = !events.length;
  container.replaceChildren();
  if (!events.length) return;
  const terms = searchTerms();
  container.append(element('h3', {textContent: '相关推送事件'}), element('p', {
    textContent: '订阅 GROUP_AND_C2C_EVENT（1 << 25）后由 QQ 推送。展开查看事件体 d 的示例。',
  }));
  for (const event of events) {
    const open = terms.some(term => eventKeywords(event).includes(term));
    container.append(element('details', {open}, [
      element('summary', {}, [event.name, element('code', {textContent: event.type})]),
      element('pre', {className: 'mono', textContent: formatJson(event.data)}),
      element('a', {href: event.doc, textContent: '事件文档 ↗', target: '_blank', rel: 'noopener noreferrer'}),
    ]));
  }
}

function renderCatalog() {
  const {official, platform} = state;
  $('official-count').textContent = official.length;
  $('framework-count').textContent = state.framework.length;
  $('platform-count').textContent = platform.length;
  $('saved-count').textContent = state.presets.length;
  $('limited-filter').hidden = state.library !== 'official';
  $('refresh-framework').hidden = state.library !== 'framework';
  all('[data-library]').forEach(item => item.setAttribute('aria-pressed', item.dataset.library === state.library));
  const terms = searchTerms();
  const saved = state.library === 'saved';
  const items = {official, framework: state.framework, platform, saved: state.presets}[state.library];
  const matches = items.filter(item => {
    if (state.library === 'official' && $('limited-only').checked && !item.access) return false;
    if (!terms.length) return true;
    const haystack = searchableText(item);
    return terms.every(term => haystack.includes(term));
  });
  const list = $('catalog-list');
  visibleButtons.clear();
  list.replaceChildren();
  if (!matches.length) {
    list.append(element('p', {className: 'empty muted', textContent: saved && !terms.length ? '保存请求后会在这里显示。' : '没有匹配的接口。'}));
  } else if (saved) {
    list.append(...matches.map(item => catalogItem(item, true)));
  } else {
    const groups = new Map();
    for (const item of matches) {
      if (!groups.has(item.category)) groups.set(item.category, []);
      groups.get(item.category).push(item);
    }
    for (const [category, items] of groups) {
      const summary = element('summary', {}, [category, element('span', {textContent: items.length})]);
      const group = element('details', {open: Boolean(terms.length) || state.categories.has(category)}, [summary]);
      const populate = () => group.append(...items.map(item => catalogItem(item, false)));
      if (group.open) populate();
      group.addEventListener('toggle', () => {
        if (!group.isConnected) return;
        if (group.open && group.childElementCount === 1) {
          populate();
          updateSelection();
        }
        if (terms.length) return;
        if (group.open) state.categories.add(category);
        else state.categories.delete(category);
      });
      list.append(group);
    }
  }
  updateSelection();
}

function renderQuick() {
  const tests = state.presets.filter(item => item.quick_label);
  $('quick-tests').hidden = !tests.length;
  $('quick-buttons').replaceChildren(...tests.map(item => {
    const run = button(`▶ ${item.quick_label}`, {title: `${item.method} ${item.route}`});
    run.addEventListener('click', () => openPreset(item.id, true));
    return run;
  }));
  syncBusy();
}

function renderPath() {
  const path = $('route').value.split('?')[0];
  const params = [...new Set([...path.matchAll(/\{([a-zA-Z_]\w*)\}/g)].map(match => match[1]))];
  const current = [...$('path-fields').querySelectorAll('input')].map(input => input.name);
  if (params.length === current.length && params.every((param, index) => param === current[index])) return;
  $('path-block').hidden = !params.length;
  $('path-fields').replaceChildren(...params.map(name => {
    const input = element('input', {name, value: state.pathValues.get(name) ?? '', className: 'mono', spellcheck: false});
    input.addEventListener('input', () => state.pathValues.set(name, input.value));
    return element('label', {}, [name, input]);
  }));
}

function addPair(type, data = {}) {
  const noun = type === 'headers' ? '请求头' : '查询参数';
  const checkbox = element('input', {type: 'checkbox', checked: data.enabled ?? true});
  checkbox.setAttribute('aria-label', `启用${noun}`);
  const name = element('input', {value: data.name ?? '', placeholder: '名称', className: 'mono', spellcheck: false});
  name.setAttribute('aria-label', noun + '名称');
  const value = element('input', {value: data.value ?? '', placeholder: '值', className: 'mono', spellcheck: false, autocomplete: 'off'});
  value.setAttribute('aria-label', noun + '值');
  const remove = button('×', {className: 'remove', title: `移除${noun}`});
  remove.setAttribute('aria-label', `移除${noun}`);
  const row = element('div', {className: 'pair-row'}, [element('label', {}, [checkbox]), name, value, remove]);
  const toggleSecret = () => { value.type = type === 'headers' && credentialHeaders.has(name.value.trim().toLowerCase()) ? 'password' : 'text'; };
  toggleSecret();
  name.addEventListener('input', toggleSecret);
  value.addEventListener('input', () => { checkbox.checked = true; });
  remove.addEventListener('click', () => row.remove());
  $(`${type}-rows`).append(row);
  return name;
}

function readPairs(type) {
  return [...$(`${type}-rows`).children].flatMap(row => {
    const [enabled, name, value] = row.querySelectorAll('input');
    return enabled.checked && (name.value || value.value) ? [{name: name.value, value: value.value}] : [];
  });
}

const tree = new JsonTree($('tree-editor'), renderKnownFields);

function bodyText() {
  if (state.edit === 'form') return formatJson(tree.read());
  const raw = $('json-code').value;
  JSON.parse(raw);
  return raw;
}

function renderKnownFields() {
  const known = Object.keys(state.source?.fields ?? {});
  const present = new Set(tree.fields);
  const available = known.filter(name => !present.has(name));
  const selector = $('known-fields');
  selector.hidden = state.edit !== 'form' || !tree.isObject || !available.length;
  if (!selector.hidden) selector.replaceChildren(new Option('＋ 添加内置字段', ''), ...available.map(name => new Option(name, name)));
}

function syncBody() {
  const mode = $('body-mode').value;
  $('empty-body').hidden = mode !== 'none';
  $('body-editors').hidden = mode === 'none';
  $('editor-mode').hidden = mode === 'none';
  $('multipart').hidden = mode !== 'multipart';
  $('tree-editor').hidden = state.edit !== 'form';
  $('json-code').hidden = state.edit !== 'code';
  $('format').hidden = state.edit !== 'code';
  $('clear-file').hidden = !$('file').files.length;
  all('[data-edit]').forEach(item => item.setAttribute('aria-pressed', item.dataset.edit === state.edit));
  renderKnownFields();
}

function switchEdit(mode) {
  if (state.edit === mode) return;
  try {
    if (mode === 'code') $('json-code').value = bodyText();
    else tree.load(readJson($('json-code').value));
    state.edit = mode;
    showError('request-error');
    syncBody();
  } catch (error) {
    showError('request-error', error.message);
  }
}

function selectRequestTab(tab) {
  all('[data-request-tab]').forEach(item => {
    const active = item.dataset.requestTab === tab;
    item.setAttribute('aria-pressed', active);
    $(item.getAttribute('aria-controls')).hidden = !active;
  });
}

function defaultRequest(source) {
  const target = source?.target ?? (source || state.library !== 'framework' ? 'qq' : 'framework');
  return {
    target, method: source?.method === '*' ? 'GET' : (source?.method ?? 'POST'), route: source?.route ?? '', origin: 'auto', auth: 'bot',
    path_params: {}, headers: [],
    query: Object.entries(source?.query ?? {}).map(([name, value]) => ({name, value, enabled: Boolean(value)})),
    body_mode: source?.body_mode ?? (source?.body === null ? 'none' : 'json'),
    file_field: source?.file_field ?? 'file_image',
    body: JSON.stringify(source?.body ?? {}, null, 2),
  };
}

function loadBody(raw) {
  $('json-code').value = raw || '{}';
  if (state.edit === 'form') {
    try { tree.load(readJson($('json-code').value)); }
    catch { state.edit = 'code'; }
  }
  syncBody();
}

function updateHeading() {
  $('request-title').textContent = state.preset?.name ?? state.source?.name ?? '新建接口';
  $('category').textContent = state.preset ? '已保存的接口' : (state.source?.category ?? '自定义请求');
  $('docs').hidden = !state.source?.doc;
  if (state.source?.doc) $('docs').href = state.source.doc;
  $('delete').hidden = !state.preset;
  $('save').textContent = state.preset ? '更新接口' : '保存接口';
}

function openDraft(source, preset = null) {
  state.source = source;
  state.preset = preset;
  const request = preset?.request ?? defaultRequest(source);
  $('target').value = request.target ?? 'qq';
  $('method').value = request.method;
  $('method').dataset.method = request.method;
  $('route').value = request.route;
  $('origin').value = request.origin;
  $('auth').value = request.auth;
  syncBots($('bot').value, request.bot_id ?? '');
  state.pathValues = new Map(Object.entries(request.path_params));
  $('path-fields').replaceChildren();
  $('path-block').hidden = true;
  renderPath();
  for (const type of ['query', 'headers']) {
    $(`${type}-rows`).replaceChildren();
    request[type].forEach(pair => addPair(type, pair));
  }
  $('body-mode').value = request.body_mode;
  $('file').value = '';
  $('file-field').value = request.file_field ?? 'file_image';
  const examples = $('examples');
  examples.hidden = source?.body == null;
  examples.replaceChildren(new Option('载入请求体示例', ''), new Option('默认请求体', '0'),
    ...Object.keys(source?.examples ?? {}).map((name, index) => new Option(name, String(index + 1))));
  loadBody(request.body);
  syncTarget();
  updateHeading();
  updateSelection();
  selectRequestTab(request.body_mode === 'none' && request.query.length ? 'query' : 'body');
  showError('request-error');
  renderResponse();
}

async function openPreset(id, run) {
  if (!mayNavigate()) return;
  state.loading = true;
  syncBusy();
  let loaded = false;
  try {
    const preset = await api(presetPath(id));
    const source = [...state.catalog, ...state.framework].find(item => item.id === preset.source_id) ?? null;
    openDraft(source, preset);
    loaded = true;
  } catch (error) {
    toast(error.message);
  } finally {
    state.loading = false;
    syncBusy();
  }
  if (loaded && run) await sendRequest();
}

function readRequest(forRun = false) {
  const route = $('route').value.trim();
  if (!route) throw new Error('请填写 API 路由。');
  const mode = $('body-mode').value;
  const target = $('target').value;
  const botId = forRun ? effectiveBotId() : $('request-bot').value;
  if (forRun && target === 'qq' && $('auth').value === 'bot' && !botId) throw new Error('请选择用于本次请求的机器人。');
  if (currentSource()?.reference_only) throw new Error(currentSource().note);
  return {
    target, method: $('method').value, route, origin: $('origin').value, auth: $('auth').value, bot_id: botId,
    path_params: Object.fromEntries([...$('path-fields').querySelectorAll('input')].map(input => [input.name, input.value])),
    query: readPairs('query'), headers: readPairs('headers'), body_mode: mode, body: mode === 'none' ? '' : bodyText(),
    file_field: $('file-field').value,
  };
}

function runPayload(request) {
  const file = $('file').files[0];
  if (!file || request.body_mode !== 'multipart') return {request};
  if (file.size > 5 * 1024 * 1024) throw new Error('测试附件不能超过 5 MiB。');
  if (!request.file_field.trim()) throw new Error('请填写附件的文件字段名。');
  const form = new FormData();
  form.append('request', JSON.stringify(request));
  form.append('attachment', file);
  return form;
}

async function sendRequest() {
  if (!mayNavigate() || currentSource()?.reference_only) return;
  const controller = new AbortController();
  state.sending = controller;
  showError('request-error');
  syncBusy();
  renderResponse(null, '正在等待接口响应…', '停止等待不会撤销已发送的请求。');
  try {
    const request = readRequest(true);
    for (const [key, value] of Object.entries(request.path_params)) {
      if (!value.trim()) throw new Error(`请填写路径参数 ${key}。`);
    }
    let result;
    if (request.target === 'framework') {
      const matched = state.framework.find(item => item.method === request.method && item.route === request.route);
      result = await sendFramework(request, $('file').files[0], matched, controller.signal);
    } else if (request.target === 'platform') {
      const matched = state.platform.find(item => item.method === request.method && item.route === request.route);
      result = await sendPlatform(request, matched, controller.signal);
    } else {
      result = await api('/run', 'POST', runPayload(request), AbortSignal.any([controller.signal, AbortSignal.timeout(50000)]));
    }
    controller.signal.throwIfAborted();
    selectResponseTab('body');
    renderResponse(result);
  } catch (error) {
    if (controller.signal.aborted) {
      renderResponse(null, '已停止等待', '已发送的操作可能仍会执行，请先确认结果再重试。');
    } else {
      const message = error.name === 'TimeoutError' ? '请求超时，请先确认接口执行结果。' : error.message;
      showError('request-error', message);
      renderResponse(null, '请求未完成', message);
    }
  } finally {
    state.sending = null;
    syncBusy();
  }
}

function selectResponseTab(tab) {
  state.responseTab = tab;
  $('copy-response').textContent = tab === 'body' ? '复制原文' : '复制响应头';
  $('response-format').hidden = tab !== 'body' || !state.response?.isJson;
  all('[data-response-tab]').forEach(item => {
    const active = item.dataset.responseTab === tab;
    item.setAttribute('aria-pressed', active);
    $(item.getAttribute('aria-controls')).hidden = !active;
  });
}

function offerNextCursor(cursor) {
  const source = currentSource();
  if (typeof cursor !== 'string' || !cursor || !Object.hasOwn(source?.query ?? {}, 'cursor')) return;
  const next = button('填入下一页游标');
  next.addEventListener('click', () => {
    if (currentSource() !== source) return;
    const row = [...$('query-rows').children].find(item => item.querySelectorAll('input')[1].value === 'cursor');
    if (row) {
      const [enabled, , value] = row.querySelectorAll('input');
      enabled.checked = true;
      value.value = cursor;
    } else addPair('query', {name: 'cursor', value: cursor});
    selectRequestTab('query');
    next.remove();
  });
  $('response-meta').append(next);
}

function displayBody(formatted) {
  const response = state.response;
  let display = response.body;
  if (formatted) {
    try {
      response.pretty ??= formatJson(readJson(response.body));
      display = response.pretty;
    } catch {
      formatted = response.isJson = false;
      toast('无法安全格式化该响应，已保留原文。');
    }
  }
  response.formatted = formatted;
  $('response-format').hidden = !response.isJson;
  $('response-format').textContent = formatted ? '查看原文' : '格式化 JSON';
  $('response-body').textContent = display || '（空响应体）';
  $('response-body').scrollTop = 0;
}

function renderResponse(response = null, title = '等待发送请求', description = '发送后可查看 HTTP 状态、响应体和响应头。') {
  state.response = response;
  $('response-empty').hidden = Boolean(response);
  $('response-content').hidden = !response;
  $('copy-response').hidden = !response;
  $('response-meta').replaceChildren();
  if (!response) {
    $('response-body').replaceChildren();
    $('response-headers').replaceChildren();
    $('response-url').textContent = '';
    showError('response-problem');
    $('response-empty').querySelector('strong').textContent = title;
    $('response-empty').querySelector('p').textContent = description;
    return;
  }
  const {status, reason, body, headers, truncated} = response;
  let value;
  if (!truncated && body) {
    try { value = JSON.parse(body); } catch { /* 保留纯文本。 */ }
  }
  response.isJson = value !== undefined;
  const issue = responseIssue(value, $('target').value, status);
  const style = status >= 400 || (issue && !issue.partial) ? 'error' : (status >= 300 || issue ? 'warning' : 'ok');
  const tag = element('span', {className: `status-tag status-${style}`, textContent: `${status} ${reason ?? ''}`.trim()});
  $('response-meta').append(tag, element('span', {textContent: `${response.elapsed_ms} ms`}),
    element('span', {textContent: `${response.bytes.toLocaleString()} B`}));
  if (response.bot_id) $('response-meta').append(element('span', {textContent: `机器人 ${response.bot_id}`}));
  if (issue) {
    $('response-meta').append(element('span', {className: `status-tag status-${style}`, textContent: issue.label}));
  } else if (status === 200) offerNextCursor(value?.next_cursor);
  showError('response-problem', issue?.message);
  $('response-url').textContent = response.url;
  $('response-truncated').hidden = !truncated;
  displayBody(response.isJson && response.bytes <= 128 * 1024);
  $('response-headers').replaceChildren(...headers.flatMap(({name, value}) => [element('dt', {textContent: name}), element('dd', {textContent: value})]));
}

function openSave() {
  try { readRequest(); }
  catch (error) { showError('request-error', error.message); return; }
  $('preset-name').value = state.preset?.name ?? state.source?.name ?? '';
  $('quick-label').value = state.preset?.quick_label ?? '';
  const pinned = $('request-bot').value;
  const target = $('target').value;
  const account = pinned ? `固定 AppID 为 ${botLabel(pinned)}。` : '沿用顶部当前选择的 AppID。';
  $('save-bot').textContent = target === 'platform' ? `使用开放平台扫码登录，${account}` : (target === 'framework'
    ? `使用当前后台会话，${account}` : ($('auth').value === 'manual' ? '此请求使用手动请求头鉴权。' : account));
  $('save-title').textContent = state.preset ? '更新接口' : '保存接口';
  $('save-confirm').textContent = $('save-title').textContent;
  $('save-copy').hidden = !state.preset;
  showError('save-error');
  $('save-dialog').showModal();
}

async function saveRequest(event) {
  event.preventDefault();
  if (state.saving) return;
  state.saving = true;
  syncBusy();
  $('save-confirm').disabled = $('save-copy').disabled = $('cancel-save').disabled = true;
  showError('save-error');
  try {
    const id = event.submitter?.value === 'copy' ? null : state.preset?.id;
    const request = readRequest();
    const preset = await api(id ? presetPath(id) : '/presets', id ? 'PUT' : 'POST', {
      request, source_id: currentSource()?.id ?? '', name: $('preset-name').value, quick_label: $('quick-label').value,
    });
    state.preset = preset;
    state.presets = state.presets.filter(item => item.id !== preset.id);
    state.presets.push({id: preset.id, name: preset.name, quick_label: preset.quick_label, method: request.method, route: request.route});
    state.presets.sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'));
    state.library = 'saved';
    $('search').value = '';
    $('save-dialog').close();
    updateHeading();
    renderCatalog();
    renderQuick();
    toast('接口已保存。');
  } catch (error) {
    showError('save-error', error.message);
  } finally {
    state.saving = false;
    $('save-confirm').disabled = $('save-copy').disabled = $('cancel-save').disabled = false;
    syncBusy();
  }
}

async function deletePreset() {
  const preset = state.preset;
  if (!preset || !confirm(`删除已保存的接口「${preset.name}」？`)) return;
  state.saving = true;
  syncBusy();
  try {
    await api(presetPath(preset.id), 'DELETE');
    state.presets = state.presets.filter(item => item.id !== preset.id);
    openDraft(null);
    renderCatalog();
    renderQuick();
    toast('接口已删除。');
  } catch (error) {
    toast(error.message);
  } finally {
    state.saving = false;
    syncBusy();
  }
}

async function copyResponse() {
  const response = state.response;
  if (!response) return;
  const value = state.responseTab === 'body'
    ? response.body : response.headers.map(item => `${item.name}: ${item.value}`).join('\n');
  try {
    if (navigator.clipboard) await navigator.clipboard.writeText(value);
    else {
      const copy = element('textarea', {value, style: 'position:fixed;left:-10000px'});
      document.body.append(copy);
      copy.select();
      try { if (!document.execCommand('copy')) throw new Error(); }
      finally { copy.remove(); }
    }
    toast('已复制。');
  } catch { toast('无法访问剪贴板，请手动选中内容复制。'); }
}

async function refreshFramework() {
  const action = $('refresh-framework');
  if (action.disabled) return;
  action.disabled = true;
  try {
    state.framework = await api('/framework-routes');
    state.frameworkReadAt = performance.now();
    if (state.library === 'framework') renderCatalog();
    else $('framework-count').textContent = state.framework.length;
  }
  catch (error) { toast(error.message); }
  finally { action.disabled = false; }
}

function syncTarget() {
  const target = $('target').value;
  $('headers-note').textContent = {
    qq: '选用机器人凭证时，框架自动填写 Authorization。手动凭证与 Cookie 仅用于本次测试。',
    framework: '浏览器使用当前后台会话。已知模板的空 AppID 可沿用所选机器人。',
    platform: '使用开放平台的扫码登录会话，由现有开放平台入口组装请求头。',
  }[target];
  $('body-mode').querySelector('[value=multipart]').disabled = target === 'platform';
  $('headers-rows').hidden = $('add-header').hidden = target === 'platform';
  if (target === 'platform' && $('body-mode').value === 'multipart') $('body-mode').value = 'json';
  updateHost();
  syncBody();
  const source = currentSource();
  const note = source?.note ?? '';
  $('endpoint-note').textContent = note;
  $('endpoint-note').hidden = !note;
  renderEvents(source?.events);
  syncBusy();
}

function bind() {
  let searchFrame;
  $('search').addEventListener('input', () => {
    cancelAnimationFrame(searchFrame);
    searchFrame = requestAnimationFrame(renderCatalog);
  });
  $('limited-only').addEventListener('change', renderCatalog);
  $('refresh-framework').addEventListener('click', refreshFramework);
  all('[data-library]').forEach(item => item.addEventListener('click', () => {
    if (state.library === item.dataset.library) return;
    state.library = item.dataset.library;
    renderCatalog();
    if (state.library === 'framework' && performance.now() - state.frameworkReadAt >= 30000) refreshFramework();
  }));
  all('[data-request-tab]').forEach(item => item.addEventListener('click', () => selectRequestTab(item.dataset.requestTab)));
  all('[data-response-tab]').forEach(item => item.addEventListener('click', () => selectResponseTab(item.dataset.responseTab)));
  all('[data-edit]').forEach(item => item.addEventListener('click', () => switchEdit(item.dataset.edit)));
  all('[data-add-pair]').forEach(item => item.addEventListener('click', () => addPair(item.dataset.addPair).focus()));
  $('new-request').addEventListener('click', () => {
    if (mayNavigate()) { openDraft(null); $('route').focus(); }
  });
  $('request-form').addEventListener('input', () => {
    if (!state.sending) showError('request-error');
  });
  $('request-form').addEventListener('submit', event => { event.preventDefault(); sendRequest(); });
  $('stop').addEventListener('click', () => state.sending?.abort());
  $('request-form').addEventListener('keydown', event => {
    if (event.key !== 'Enter' || !(event.ctrlKey || event.metaKey) || event.isComposing) return;
    event.preventDefault();
    if (!event.repeat) sendRequest();
  });
  $('bot').addEventListener('change', () => {
    updateHost();
    try { sessionStorage.setItem(lastBotKey, $('bot').value); } catch { /* 存储不可用时保留本页选择。 */ }
  });
  $('request-bot').addEventListener('change', updateHost);
  $('auth').addEventListener('change', updateHost);
  $('origin').addEventListener('change', updateHost);
  $('target').addEventListener('change', syncTarget);
  $('route').addEventListener('input', () => { renderPath(); syncTarget(); });
  $('method').addEventListener('change', () => { $('method').dataset.method = $('method').value; syncTarget(); });
  $('body-mode').addEventListener('change', syncBody);
  $('file').addEventListener('change', syncBody);
  $('clear-file').addEventListener('click', () => { $('file').value = ''; syncBody(); });
  $('examples').addEventListener('change', () => {
    const index = $('examples').value;
    if (index === '') return;
    const value = index === '0' ? state.source.body : Object.values(state.source.examples)[Number(index) - 1];
    loadBody(JSON.stringify(value, null, 2));
    $('examples').value = '';
  });
  $('known-fields').addEventListener('change', () => {
    const name = $('known-fields').value;
    if (name) tree.addField(name, clone(state.source.fields[name]));
  });
  $('format').addEventListener('click', () => {
    try { $('json-code').value = formatJson(readJson($('json-code').value)); showError('request-error'); }
    catch (error) { showError('request-error', error.message); }
  });
  $('refresh-bots').addEventListener('click', async () => {
    $('refresh-bots').disabled = true;
    try { state.bots = await api('/bots'); syncBots(); }
    catch (error) { toast(error.message); }
    finally { $('refresh-bots').disabled = false; }
  });
  $('save').addEventListener('click', openSave);
  $('delete').addEventListener('click', deletePreset);
  $('cancel-save').addEventListener('click', () => $('save-dialog').close());
  $('save-dialog').addEventListener('cancel', event => { if (state.saving) event.preventDefault(); });
  $('save-form').addEventListener('submit', saveRequest);
  $('copy-response').addEventListener('click', copyResponse);
  $('response-format').addEventListener('click', () => displayBody(!state.response.formatted));
}

try {
  const theme = window.parent !== window && window.parent.ElainaWebPanelTheme;
  theme?.bind?.(document.documentElement, {variables: [], map: {
    '--bg': '--bg', '--card': '--bg2', '--surface': '--bg3', '--ink': '--text', '--ink2': '--text2',
    '--muted': '--text3', '--line': '--border', '--brand': '--accent', '--brand-hover': '--accent-hover',
    '--green': '--success', '--red': '--danger', '--amber': '--warning',
  }});
} catch { /* 独立页面使用系统主题。 */ }

try {
  const {catalog, framework, presets, bots, methods, origins} = await api('/boot');
  Object.assign(state, {catalog, framework, presets, bots, origins, frameworkReadAt: performance.now()});
  state.official = catalog.filter(item => !item.target || item.target === 'qq');
  state.platform = catalog.filter(item => item.target === 'platform');
  for (const method of methods) $('method').add(new Option(method, method));
  let remembered = '';
  try { remembered = sessionStorage.getItem(lastBotKey); } catch { /* 存储不可用时用默认选项。 */ }
  syncBots(bots.some(bot => bot.id === remembered) ? remembered : '');
  bind();
  renderCatalog();
  openDraft(catalog[0] ?? null);
  renderQuick();
  $('startup').hidden = true;
  $('workspace').hidden = false;
} catch (error) {
  $('startup').textContent = error.message;
}
