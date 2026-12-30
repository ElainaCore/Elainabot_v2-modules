import { $, api, esc, orderedModels, toast } from './core.js';

const fmt = value => Number(value || 0).toLocaleString('zh-CN', {maximumFractionDigits: 8});
const post = (path, body) => api(path, {method: 'POST', body: JSON.stringify(body)});
const field = (title, name, value, attrs = '') =>
  `<label class="field"><span>${title}</span><input data-op="${name}" value="${esc(value)}" ${attrs}></label>`;
const numeric = (title, name, value, extra = '') => field(title, name, value, 'type="number" min="0" ' + extra);
const select = (title, name, value, options) => {
  const items = options.map(([key, label]) => `<option value="${esc(key)}"${key === value ? ' selected' : ''}>${esc(label)}</option>`);
  return `<label class="field"><span>${title}</span><select data-op="${name}">${items.join('')}</select></label>`;
};
const removeButton = '<button type="button" class="btn danger ops-remove">移除</button>';
const options = node => Object.fromEntries([...node.querySelectorAll('[data-op]')].map(input => {
  const value = input.type === 'checkbox' ? input.checked
    : input.type === 'number' ? (input.value === '' ? null : Number(input.value)) : input.value.trim();
  return [input.dataset.op, value];
}));

function validate(container) {
  const bad = container.querySelector('input:invalid, select:invalid');
  if (bad) {
    const details = bad.closest('details');
    if (details) details.open = true;
    bad.reportValidity();
    throw new Error('请检查输入格式或数值范围');
  }
}

function keyRow(item = {}) {
  return `<div class="ops-row key-row" data-id="${esc(item.id)}">
    ${field('密钥名称', 'name', item.name, 'placeholder="可选"')}
    ${field('API Key', 'api_key', '', 'type="password" autocomplete="new-password" ' +
      (item.api_key_set ? 'data-saved placeholder="已保存，留空保留"' : 'required placeholder="输入密钥"'))}
    ${numeric('每日 Token 上限', 'daily_limit', item.daily_limit ?? 0)}
    <label class="switch compact"><span><b>启用</b></span><input type="checkbox" data-op="enabled" ${item.enabled === false ? '' : 'checked'}></label>
    ${removeButton}
  </div>`;
}

function modelRow(id, model = '', config = {}) {
  const prices = [['input_price', '输入单价'], ['output_price', '输出单价'], ['cached_price', '缓存命中单价']];
  return `<div class="ops-row price-row">
    ${field('模型名', 'model', model, `required list="models-${esc(id)}" placeholder="选择或输入模型名"`)}
    ${numeric('上下文窗口（Token）', 'context_window', config.context_window ?? 0)}
    ${select('分词方式', 'tokenizer', config.tokenizer || '', [['', '自动'], ['o200k_base', 'o200k_base'], ['cl100k_base', 'cl100k_base'], ['remote', '远程接口']])}
    ${prices.map(([key, label]) => numeric(label, key, config[key], 'step="any" placeholder="未定价"')).join('')}
    ${removeButton}
  </div>`;
}

export function providerOperations(provider) {
  const list = orderedModels(provider).map(model => `<option value="${esc(model)}"></option>`).join('');
  return `<details class="provider-advanced limit-settings">
    <summary>流量控制、提示缓存与密钥池</summary>
    <p class="provider-help">每分钟请求数和每日 Token 上限填 0 表示不限。排队时间填 0 表示不等待。</p>
    <div class="grid ops-fields provider-limits">
      ${field('最大并发', 'max_concurrency', provider.max_concurrency ?? 4, 'type="number" min="1" max="128" required')}
      ${numeric('每分钟请求数', 'requests_per_minute', provider.requests_per_minute ?? 0, 'required max="1000000"')}
      ${numeric('最长排队时间（秒）', 'queue_timeout', provider.queue_timeout ?? 30, 'required max="3600"')}
      ${field('密钥冷却时间（秒）', 'key_cooldown', provider.key_cooldown ?? 60, 'type="number" min="1" max="86400" required')}
      ${numeric('主密钥每日 Token 上限', 'main_key_daily_limit', provider.main_key_daily_limit ?? 0)}
      ${select('提示缓存', 'prompt_cache', provider.prompt_cache || 'auto', [
        ['auto', '由接口自动处理'], ['key', '稳定缓存键（OpenAI）'], ['24h', '保留 24 小时（OpenAI）'], ['off', '不传缓存提示'],
      ])}
    </div>
    <div class="ops-toolbar"><b>附加密钥</b><div class="actions">
      <button class="btn key-status" type="button">查询运行状态</button>
      <button class="btn key-add" type="button">添加密钥</button>
    </div></div>
    <div class="key-report" role="status"></div>
    <div class="ops-rows key-pool" data-empty="未设置附加密钥">${(provider.key_pool || []).map(keyRow).join('')}</div>
  </details>
  <details class="provider-advanced price-settings">
    <summary>模型上下文与单价</summary>
    <div class="ops-toolbar"><p class="provider-help">窗口填 0 自动确定。按每百万 Token 填写单价，请统一币种。留空表示未配置，0 表示免费。</p>
      <button class="btn price-add" type="button">添加模型设置</button>
    </div>
    <datalist id="models-${esc(provider.id)}">${list}</datalist>
    <div class="ops-rows price-list" data-empty="未单独配置模型">${Object.entries(provider.model_settings || {}).map(([name, conf]) => modelRow(provider.id, name, conf)).join('')}</div>
  </details>`;
}

export function readProviderOperations(card) {
  validate(card.querySelector('.limit-settings'));
  validate(card.querySelector('.price-settings'));
  const key_pool = [...card.querySelectorAll('.key-row')].map(row => {
    const item = options(row);
    return {...item, id: row.dataset.id, api_key_set: !!row.querySelector('[data-saved]') && !item.api_key,
      daily_limit: item.daily_limit || 0};
  });
  const models = new Map();
  for (const row of card.querySelectorAll('.price-row')) {
    const {model, ...config} = options(row);
    if (!model || models.has(model)) throw new Error('模型名不能为空或重复');
    models.set(model, {...config, context_window: config.context_window || 0});
  }
  return {...options(card.querySelector('.provider-limits')), key_pool, model_settings: Object.fromEntries(models)};
}

function dataTable(head, rows) {
  if (!rows.length) return '<div class="empty">暂无数据</div>';
  return `<table><thead><tr>${head.map(name => `<th scope="col">${esc(name)}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(row => `<tr>${row.map(value => `<td>${esc(value)}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
}

async function showLimits(card, button) {
  const report = card.querySelector('.key-report');
  button.disabled = true;
  report.textContent = '正在读取已保存接口的状态…';
  try {
    const data = await api('/limits?provider_id=' + encodeURIComponent(card.dataset.providerId));
    const rows = (data.keys || []).map(key => {
      const reserved = Number(key.reserved_tokens || 0);
      const full = key.daily_limit > 0 && Number(key.used_tokens || 0) + reserved >= key.daily_limit;
      const status = !key.enabled ? '停用' : key.cooldown_seconds > 0 ? `冷却 ${fmt(key.cooldown_seconds)} 秒`
        : full ? '达到上限' : '可用';
      const reason = {authentication: '认证失败', insufficient_balance: '余额不足', rate_limit: '请求限频'};
      return [key.name || (key.id === 'main' ? '主密钥' : key.id), status, fmt(key.used_tokens), fmt(reserved),
        key.daily_limit ? fmt(key.daily_limit) : '不限', reason[key.last_error] || key.last_error || '—'];
    });
    report.innerHTML = `<div class="log-facts"><span>运行中 ${fmt(data.active)}</span>
      <span>排队 ${fmt(data.waiting)}</span><span>最近一分钟 ${fmt(data.requests_last_minute)} 次请求</span></div>
      <div class="ops-table">${dataTable(['密钥', '状态', '今日已用 Token', '预留 Token', '每日上限', '最近错误'], rows)}</div>
      <p class="provider-help">预留额度计入每日上限。当日批处理在取回结果时结算。</p>`;
  } catch (error) { report.textContent = error.message; }
  finally { button.disabled = false; }
}

function addRow(list, html) {
  list.insertAdjacentHTML('beforeend', html);
  list.lastElementChild.querySelector('input')?.focus();
}

export function bindProviderOperations(card) {
  card.querySelector('.key-status').onclick = event => showLimits(card, event.currentTarget);
  card.querySelector('.key-add').onclick = () => addRow(card.querySelector('.key-pool'), keyRow());
  card.querySelector('.price-add').onclick = () => addRow(card.querySelector('.price-list'), modelRow(card.dataset.providerId));
  card.querySelectorAll('.ops-rows').forEach(list => {
    list.onclick = event => {
      const row = event.target.closest('.ops-remove')?.closest('.ops-row');
      if (row && (!row.dataset.id || confirm('保存接口后会删除此密钥，确定移除？'))) row.remove();
    };
  });
}

let providers = [];
const providerName = id => providers.find(p => p.id === id)?.name || id || '默认接口';

function providerField(id, label = '接口', all = false) {
  const values = providers.filter(p => all || p.enabled).map(p => [p.id, p.name || p.id]);
  if (id && !values.some(([key]) => key === id)) values.push([id, id + '（不可用）']);
  return select(label, 'provider_id', id || '', [['', all ? '全部接口' : '自动选择'], ...values]);
}

// 旧版只返回已填写的配置，缺少能力目录时仍可编辑全部七项。
const legacyFeatures = ['embeddings', 'rerank', 'asr', 'tts', 'search', 'file', 'batch'];
function renderNative({native = {}, native_catalog: catalog = {}}) {
  const keys = Object.keys(catalog).length ? Object.keys(catalog) : legacyFeatures;
  $('native-list').innerHTML = keys.map(key => {
    const item = native[key] || {};
    const title = catalog[key]?.label || key;
    return `<div class="native-row" data-native="${key}">
      <b>${esc(title)}</b>${providerField(item.provider_id)}
      ${field('模型', 'model', item.model, `list="native-models-${key}"`)}
      <datalist id="native-models-${key}"></datalist>
      ${field('请求路径', 'path', item.path, 'pattern="/[^/].*"')}
      ${key === 'tts' ? field('默认音色', 'voice', item.voice, 'placeholder="alloy"') : ''}
    </div>`;
  }).join('');
  $('native-list').querySelectorAll('.native-row').forEach(row => {
    const provider = row.querySelector('select');
    provider.onchange = () => {
      const item = providers.find(p => p.id === provider.value);
      const key = row.dataset.native, gemini = item?.api_type === 'gemini';
      const defaults = catalog[key]?.[gemini ? 'gemini' : 'openai'];
      provider.setCustomValidity(defaults === null ? '此能力需要使用兼容的独立接口' : '');
      row.querySelector('[data-op="path"]').placeholder = item && defaults?.path || '自动适配接口';
      row.querySelector('[data-op="model"]').placeholder = item && (defaults?.model || item.model) || '自动选择';
      if (key === 'tts') row.querySelector('[data-op="voice"]').placeholder = gemini ? 'Kore' : 'alloy';
      row.querySelector('datalist').innerHTML = orderedModels(item).filter(name => !(item.disabled_models || []).includes(name))
        .map(name => `<option value="${esc(name)}"></option>`).join('');
    };
    provider.onchange();
  });
  $('save-native').disabled = false;
}

function budgetRow(item = {}) {
  return `<div class="ops-row budget-row">
    ${field('插件标识', 'plugin', item.plugin, 'placeholder="全部插件"')}
    ${field('任务标识', 'task', item.task, 'placeholder="全部任务" list="usage-tasks"')}
    ${providerField(item.provider_id, '接口', true)}
    ${field('模型名', 'model', item.model, 'placeholder="全部模型"')}
    ${numeric('每日 Token', 'daily_tokens', item.daily_tokens ?? 0)}
    ${numeric('每日费用', 'daily_cost', item.daily_cost ?? 0, 'step="any"')}
    ${removeButton}
  </div>`;
}

function renderBudgets(budgets) {
  $('budget-list').innerHTML = budgets.map(budgetRow).join('');
  $('budget-save').disabled = false;
}

const operationLoads = {native: 0, budgets: 0};

function readOperations(list, native) {
  if (native) return Object.fromEntries([...list.children].map(row => [row.dataset.native, options(row)]));
  return [...list.children].map(row => {
    const item = options(row);
    return {...item, daily_cost: item.daily_cost || 0, daily_tokens: item.daily_tokens || 0};
  });
}

async function saveOperations(button, section) {
  const generation = operationLoads[section];
  button.disabled = true;
  try {
    const native = section === 'native';
    const list = $(native ? 'native-list' : 'budget-list');
    validate(list);
    const value = readOperations(list, native);
    const revisions = {[section]: operationRevisions[section]};
    const data = await api('/config?section=operations', {method: 'PUT', body: JSON.stringify({[section]: value, revisions})});
    if (generation !== operationLoads[section]) return;
    operationRevisions[section] = data.revisions?.[section];
    if (JSON.stringify(readOperations(list, native)) !== JSON.stringify(value)) {
      toast('已保存提交时的设置，后续改动尚未保存');
      return;
    }
    if (native) renderNative(data);
    else renderBudgets(data.budgets || []);
    toast(native ? '扩展能力已保存' : '每日预算已保存');
  } catch (error) { toast(error.message, true); }
  finally { if (generation === operationLoads[section]) button.disabled = false; }
}

let usage = {items: []};
const counters = ['requests', 'input_tokens', 'output_tokens', 'cached_tokens', 'cache_hits', 'total_tokens', 'cost', 'unpriced', 'unknown_usage'];

function renderUsage() {
  const needle = $('usage-filter').value.trim().toLowerCase();
  const dimension = $('usage-group').value;
  const sum = {}, grouped = new Map();
  $('usage-tasks').innerHTML = [...new Set(['main', ...usage.items.map(row => row.task).filter(Boolean)])]
    .map(name => `<option value="${esc(name)}"></option>`).join('');
  for (const row of usage.items) {
    if (needle && ![row.plugin, row.plugin_group, row.task, row.model, row.operation, row.provider_id, providerName(row.provider_id)]
      .some(value => String(value || '').toLowerCase().includes(needle))) continue;
    const owner = row.plugin_group || row.plugin || '未标注';
    const name = dimension === 'plugin' ? owner : dimension === 'task'
      ? owner + ' / ' + (row.task || 'main') : row[dimension] || '未标注';
    if (!grouped.has(name)) grouped.set(name, {});
    const group = grouped.get(name);
    for (const key of counters) {
      const count = Number(row[key]) || 0;
      group[key] = (group[key] || 0) + count;
      sum[key] = (sum[key] || 0) + count;
    }
  }
  const cost = usage.currency ? '预估费用（' + usage.currency + '）' : '预估费用';
  $('usage-summary').innerHTML = [['请求次数','requests'], ['总 Token','total_tokens'], [cost,'cost'], ['未定价请求','unpriced']]
    .map(([label, key]) => `<div class="metric"><span>${esc(label)}</span><b>${fmt(sum[key])}</b></div>`).join('');
  const rows = [...grouped].sort(([a, v], [b, w]) => dimension === 'date' ? b.localeCompare(a) : w.total_tokens - v.total_tokens)
    .map(([name, values]) => [dimension === 'provider_id' ? providerName(name) : name, ...counters.map(key => fmt(values[key]))]);
  const title = $('usage-group').selectedOptions[0].textContent.slice(1);
  $('usage-table').innerHTML = dataTable([title, '请求', '输入', '输出', '缓存 Token', '缓存命中次数', '总 Token', cost, '未定价请求', '用量未知请求'], rows);
}

async function loadUsage() {
  const start = $('usage-start').value, end = $('usage-end').value;
  if (!start || !end || start > end) throw new Error('请填写有效的起止日期');
  $('usage-fetch').disabled = true;
  try {
    usage = await api(`/usage?start=${start}&end=${end}`);
    renderUsage();
  } finally { $('usage-fetch').disabled = false; }
}

export function testInput() {
  return {
    provider_id: $('test-provider').value, model: $('test-model').value,
    runtime_prompt: $('test-runtime-prompt').value.trim(), message: $('test-message').value.trim(),
    max_tokens: Number($('test-max-tokens').value || 200),
  };
}

let lastPreview, previewEpoch = 0;
export function refreshTokenPreview(input, meta) {
  if (lastPreview && lastPreview.key === JSON.stringify(input)
      && (lastPreview.provider !== meta.provider_id || lastPreview.model !== meta.model)) {
    countTokens(input, meta);
  }
}

async function countTokens(input, meta) {
  const button = $('count-tokens'), output = $('token-result');
  if (!input.message) return toast('请先输入测试消息', true);
  if (!$('test-max-tokens').reportValidity()) return;
  const epoch = ++previewEpoch;
  lastPreview = null;
  button.disabled = true;
  output.textContent = '正在计算…';
  try {
    const counts = await post('/tokens', {
      provider_id: meta?.provider_id || input.provider_id, model: meta?.model || input.model,
      messages: [{role: 'user', content: input.message}], runtime_prompt: input.runtime_prompt, max_tokens: input.max_tokens,
    });
    if (epoch !== previewEpoch) return;
    lastPreview = {key: JSON.stringify(input), provider: counts.provider_id, model: counts.model};
    const info = [['输入', counts.input_tokens], ['上下文窗口', counts.context_window || null],
      ['剩余', counts.remaining], ['输出上限', counts.output_limit]];
    const target = counts.model ? `<span>${esc(counts.provider_name || counts.provider_id)} / ${esc(counts.model)}</span>` : '';
    output.innerHTML = target + info.map(([title, n]) => `<span>${title} ${n == null ? '未知' : fmt(n)}</span>`).join('')
      + `<span>${counts.exact ? '精确计数' : '估算'} · ${esc(counts.source || '自动')}</span>`;
  } catch (error) { if (epoch === previewEpoch) output.textContent = error.message; }
  finally { if (epoch === previewEpoch) button.disabled = false; }
}

export function bindOperations() {
  const today = new Date();
  const localDay = d => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  $('usage-end').value = localDay(today);
  today.setDate(today.getDate() - 6);
  $('usage-start').value = localDay(today);
  $('usage-fetch').onclick = () => loadUsage().catch(error => toast(error.message, true));
  $('usage-group').onchange = $('usage-filter').oninput = renderUsage;
  $('budget-add').onclick = () => addRow($('budget-list'), budgetRow());
  $('budget-list').onclick = event => event.target.closest('.ops-remove')?.closest('.ops-row')?.remove();
  $('budget-save').onclick = event => saveOperations(event.currentTarget, 'budgets');
  $('save-native').onclick = event => saveOperations(event.currentTarget, 'native');
  $('count-tokens').onclick = () => countTokens(testInput());
  for (const id of ['test-model', 'test-provider', 'test-runtime-prompt', 'test-message', 'test-max-tokens']) {
    $(id).addEventListener('input', () => {
      previewEpoch++;
      lastPreview = null;
      $('token-result').textContent = '';
      $('count-tokens').disabled = false;
    });
  }
}

const operationRevisions = {};
let providerEpoch = 0;

// 更新下拉选项和模型提示，保留用户尚未提交的路径、价格和预算草稿。
export function refreshProviderOptions(items) {
  providerEpoch++;
  providers = items;
  for (const node of document.querySelectorAll('#native-list [data-op=provider_id], #budget-list [data-op=provider_id]')) {
    const temp = document.createElement('div');
    temp.innerHTML = providerField(node.value, '接口', !!node.closest('#budget-list'));
    node.replaceChildren(...temp.querySelector('select').options);
    node.onchange?.();
  }
}

export async function loadOperations(page) {
  const section = page === 'native' ? 'native' : 'budgets';
  const generation = ++operationLoads[section];
  const epoch = providerEpoch;
  const config = await api('/config?section=operations');
  if (generation !== operationLoads[section]) return;
  operationRevisions[section] = config.revisions?.[section];
  if (epoch === providerEpoch) refreshProviderOptions(config.providers || []);
  if (page === 'native') renderNative(config);
  else {
    renderBudgets(config.budgets || []);
    await loadUsage();
  }
}
