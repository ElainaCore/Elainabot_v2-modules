import { $, api, esc, modelPolicyFields, orderedModels, providerOptions, setState, state, toast } from './core.js';
import { bindProviderOperations, providerOperations, readProviderOperations, refreshProviderOptions } from './operations.js';

const expanded = new Set();
const modelsExpanded = new Set();
const capabilityJobs = new Map();
const featureLabels = {
  stream: '流式', tools: '工具', tool_stream: '流式工具', vision: '识图', structured: '结构化', reasoning: '推理',
};
const taskLabels = {chat: '日常对话', vision: '图片理解', review: '内容审核', auxiliary: '辅助任务'};
let balances = {};
let balanceRequest;
let balancesAt = 0;
let balanceEpoch = 0;
function balanceText(id) {
  if ((state.providers || []).find(item => item.id === id)?.balance_enabled === false) return '';
  const value = balances[id];
  return value?.available ? '额度余额 $' + Number(value.remaining).toLocaleString(undefined, {maximumFractionDigits: 4}) : '';
}
function refreshBalances() {
  if (balanceRequest || Date.now() - balancesAt < 300000) return;
  const epoch = balanceEpoch;
  balanceRequest = api('/balances').then(data => {
    if (epoch !== balanceEpoch) return;
    balances = data || {}; balancesAt = Date.now();
    document.querySelectorAll('[data-provider-balance]').forEach(node => {
      node.textContent = balanceText(node.dataset.providerBalance);
      node.hidden = !node.textContent;
    });
  }).catch(() => {}).finally(() => { balanceRequest = null; if (epoch !== balanceEpoch) refreshBalances(); });
}
// 类型、标签和默认值由中央服务提供。旧服务缺少目录时保留已有类型。
function typeOptions(current) {
  const types = Object.entries(state.provider_catalog || {});
  if (!types.some(([key]) => key === current)) types.push([current, {label: current}]);
  return types.map(([key, spec]) => '<option value="' + esc(key) + '" ' + (key === current ? 'selected' : '') + '>' + esc(spec.label) + '</option>').join('');
}

function pathDefaults(type) {
  return state.provider_catalog?.[type]?.paths || {};
}
function pathInput(provider, key, label) {
  return '<div class="field"><label>' + label + '</label><input data-key="' + key + '" value="' + esc(provider[key] || '') + '" placeholder="自动：' + esc(pathDefaults(provider.api_type)[key] || '使用接口默认值') + '"></div>';
}

function routingDraft() {
  const task_routes = {};
  for (const field of $('task-routes').querySelectorAll('[data-task]')) {
    const [provider, model] = field.querySelectorAll('select');
    if (provider.value) task_routes[field.dataset.task] = {provider_id: provider.value, model: model.value};
  }
  return {smart_routing: $('smart-routing').checked, task_routes};
}

function renderRouting(draft = state) {
  const tasks = state.routing_catalog?.tasks || Object.keys(taskLabels);
  const toggle = $('smart-routing'), routes = $('task-routes'), save = $('save-routing');
  const available = (state.providers || []).filter(item => item.enabled && !item.draft);
  toggle.checked = draft.smart_routing !== false;
  toggle.disabled = save.disabled = !state.providers?.some(item => Array.isArray(item.models));
  toggle.onchange = () => {
    $('routing-status').textContent = toggle.checked ? '已开启' : '已关闭';
    routes.disabled = !toggle.checked;
  };
  toggle.onchange();
  routes.innerHTML = tasks.map(task => {
    const label = esc(taskLabels[task] || task);
    const id = draft.task_routes?.[task]?.provider_id || '';
    const missing = id && !available.some(provider => provider.id === id);
    return `<div class="field" data-task="${task}">
      <label for="route-${task}-provider">${label}</label>
      <select id="route-${task}-provider" aria-label="${label}首选接口">
        <option value="">自动选择接口</option>${providerOptions(id)}
        ${missing ? `<option selected disabled value="${esc(id)}">${esc(id)}（不可用）</option>` : ''}
      </select>
      <select id="route-${task}-model" aria-label="${label}首选模型"></select>
    </div>`;
  }).join('');
  for (const task of tasks) {
    const provider = $('route-' + task + '-provider'), model = $('route-' + task + '-model');
    function setModels(current = '') {
      const item = available.find(entry => entry.id === provider.value);
      const models = orderedModels(item).filter(name => !(item.disabled_models || []).includes(name));
      model.innerHTML = '<option value="">按模型优先级</option>'
        + models.map(name => `<option value="${esc(name)}">${esc(name)}</option>`).join('')
        + (current && !models.includes(current) ? `<option disabled value="${esc(current)}">${esc(current)}（不可用）</option>` : '');
      model.value = current;
      model.disabled = !item;
    }
    setModels(draft.task_routes?.[task]?.model || '');
    provider.onchange = () => setModels();
  }
  save.onclick = async () => {
    const body = {...routingDraft(), revisions: {routing: state.revisions?.routing}};
    save.disabled = toggle.disabled = routes.disabled = true;
    try {
      const data = await api('/config?section=providers', {
        method: 'PUT', body: JSON.stringify(body),
      });
      setState({smart_routing: data.smart_routing, task_routes: data.task_routes, revisions: {routing: data.revisions?.routing}});
      renderRouting();
      toast('智能路由已保存');
    } catch (error) {
      save.disabled = toggle.disabled = false;
      toggle.onchange();
      toast(error.message, true);
    }
  };
}

function capabilityLabels(record = {}) {
  const features = state.routing_catalog?.features || Object.keys(featureLabels);
  return features.map(key => {
    const label = esc(featureLabels[key] || key);
    const value = record?.[key];
    const [kind, symbol, status] = value === true ? ['yes', '✓', '支持']
      : value === false ? ['no', '×', '不支持'] : ['unknown', '?', '未知'];
    return `<span class="cap-${kind}" aria-label="${label}${status}" title="${label} · ${status}"><b>${symbol}</b>${label}</span>`;
  }).join('');
}

function modelRow(provider, model, index) {
  const result = provider.health?.[model] || {};
  const dot = result.ok === true ? 'ok' : result.ok === false ? 'fail' : '';
  const status = dot === 'ok' ? '可用' : dot === 'fail' ? '异常' : '未测活';
  const detail = [result.error || result.warning || status, result.latency_ms && result.latency_ms + ' ms'].filter(Boolean).join(' · ');
  const info = provider.capabilities?.[model];
  const name = esc(model);
  return `<div class="model-row" draggable="true" data-model="${name}">
    <span class="handle" title="拖动调整优先级">⠿</span>
    <input class="model-enabled" type="checkbox" aria-label="启用 ${name}" ${(provider.disabled_models || []).includes(model) ? '' : 'checked'}>
    <span class="model-name" title="${name}">${name}</span><span class="rank">P${index + 1}</span>
    <span class="model-health" title="${esc(detail)}"><span class="health-dot ${dot}"></span><span class="health-status">${status}</span></span>
    <div class="model-capabilities">${capabilityLabels(info)}</div>
    <button class="btn probe-capability" type="button" aria-label="检测 ${name} 的能力" title="${checkedTime(info)}">检测能力</button>
  </div>`;
}

function checkedTime(record) {
  return record?.checked_at ? '能力更新于 ' + new Date(record.checked_at * 1000).toLocaleString() : '尚未检测能力';
}

export function providerTemplate(provider) {
  const models = orderedModels(provider);
  const rows = models.length ? models.map((model, index) => modelRow(provider, model, index)).join('')
    : '<div class="empty">点击“获取模型”同步列表，也可在高级设置手动添加模型。</div>';
  const apiKey = provider.api_key_set ? '********' : (provider.api_key || '');
  const isExpanded = expanded.has(provider.id);
  return '<article class="provider' + (provider.id === state.active_provider ? ' active' : '') + (isExpanded ? '' : ' collapsed') + '" data-provider-id="' + esc(provider.id) + '">'
    + '<div class="provider-head"><div class="provider-title"><input type="radio" name="active-provider" ' + (provider.id === state.active_provider ? 'checked' : '') + '><strong>' + esc(provider.name || provider.id) + '</strong><span class="tag">' + esc(state.provider_catalog?.[provider.api_type]?.label || provider.api_type || 'OpenAI 兼容') + '</span><span class="tag">' + models.length + ' 个模型</span><span class="tag provider-balance" data-provider-balance="' + esc(provider.id) + '"' + (balanceText(provider.id) ? '' : ' hidden') + '>' + esc(balanceText(provider.id)) + '</span></div>'
    + '<div class="actions"><button class="btn primary save-provider" type="button">保存接口</button><button class="btn fetch-models" type="button">获取模型</button><button class="btn probe-models" type="button">一键测活</button><button class="btn danger remove-provider" type="button">删除</button><button class="btn fold-provider" type="button" aria-expanded="' + isExpanded + '" aria-label="展开或收起接口设置">' + (isExpanded ? '收起' : '展开') + '</button></div></div>'
    + '<div class="provider-body"><div class="grid provider-basic">'
    + '<div class="field"><label>接口名称</label><input data-key="name" value="' + esc(provider.name) + '"></div>'
    + '<div class="field"><label>接口类型</label><select data-key="api_type" class="provider-type">' + typeOptions(provider.api_type || 'openai_compatible') + '</select></div>'
    + '<div class="field"><label>URL</label><input data-key="base_url" required type="url" placeholder="例如 https://api.example.com/v1" value="' + esc(provider.base_url) + '"></div>'
    + '<div class="field"><label>主密钥 · ' + (provider.api_key_set ? '已设置' : '未设置') + '</label><input data-key="api_key" data-key-set="' + (provider.api_key_set ? '1' : '0') + '" type="password" autocomplete="new-password" placeholder="留空保留原值" value="' + esc(apiKey) + '">'
    + (provider.api_key_set ? '<label class="clear-key"><input type="checkbox" class="clear-api-key">保存时移除主密钥</label>' : '') + '</div>'
    + '<div class="field"><label>接口优先级</label><input data-key="priority" type="number" min="0" max="10000" value="' + (provider.priority ?? 100) + '"></div></div>'
    + providerOperations(provider)
    + '<details class="provider-advanced connection-settings"><summary>高级设置 · 推理、加速、路径与模型</summary>'
    + '<div class="grid two model-policy">' + modelPolicyFields(provider) + '</div>'
    + '<p class="provider-help">路径留空即按接口类型自动适配。仅在获取失败或服务商要求不同路径时填写。</p><div class="grid">'
    + pathInput(provider, 'models_path', '获取模型路径') + pathInput(provider, 'chat_path', '对话路径') + pathInput(provider, 'image_path', '生图路径') + pathInput(provider, 'image_edit_path', '图片编辑路径')
    + '<div class="field"><label>指定模型（可选）</label><input data-key="model" placeholder="留空使用模型优先级" value="' + esc(provider.model) + '"></div>'
    + '<div class="field"><label>手动添加模型（每行一个）</label><textarea class="manual-models" placeholder="获取不到模型时填写"></textarea></div></div>'
    + '<div class="switches"><label class="switch compact"><span><b>启用接口</b></span><input data-key="enabled" type="checkbox" ' + (provider.enabled ? 'checked' : '') + '></label><label class="switch compact"><span><b>启用模型优先级</b></span><input data-key="model_priority_enabled" type="checkbox" ' + (provider.model_priority_enabled ? 'checked' : '') + '></label><label class="switch compact"><span><b>自动查询余额</b><small>不支持时自动跳过，不影响调用</small></span><input data-key="balance_enabled" type="checkbox" ' + (provider.balance_enabled !== false ? 'checked' : '') + '></label></div></details>'
    + `<details class="model-zone"${modelsExpanded.has(provider.id) ? ' open' : ''}>
        <summary>模型列表与能力 · ${models.length} 个模型</summary>
        <div class="model-toolbar">
          <span>勾选启用模型，拖动调整优先级。能力检测会消耗 Token，每个模型约发起 2 至 6 次请求。</span>
          <div class="actions">
            <button class="btn select-all-models" type="button">全选</button>
            <button class="btn select-none-models" type="button">全不选</button>
            <button class="btn probe-capabilities" type="button">检测勾选模型</button>
          </div>
        </div>
        <div class="cap-legend"><span>✓ 支持</span><span>× 不支持</span><span>? 未知</span><span class="cap-status" role="status"></span></div>
        <div class="health-summary" role="status"></div>
        <div class="model-list">${rows}</div>
      </details></div></article>`;
}

function providerFromCard(card) {
  const old = state.providers.find(item => item.id === card.dataset.providerId) || {};
  const item = {...old};
  card.querySelectorAll('[data-key]').forEach(input => {
    let value = input.type === 'checkbox' ? input.checked : input.value.trim();
    if (input.dataset.key === 'priority') value = Number(value);
    item[input.dataset.key] = value;
    if (input.dataset.key === 'api_key') item.api_key_set = input.dataset.keySet === '1';
  });
  const rows = [...card.querySelectorAll('.model-row')];
  const manual = card.querySelector('.manual-models').value.split(/[\n,，]+/).map(value => value.trim()).filter(Boolean);
  item.models = [...new Set([...rows.map(row => row.dataset.model), ...manual])];
  delete item.draft;
  if (card.querySelector('.clear-api-key')?.checked) item.clear_api_key = true;
  item.custom_paths = true;
  item.model_priority = [...item.models];
  item.disabled_models = rows.filter(row => !row.querySelector('.model-enabled').checked).map(row => row.dataset.model);
  return item;
}

function replaceCard(card, data, onChange) {
  const id = card.dataset.providerId;
  const item = data.providers.find(p => p.id === id);
  const route = routingDraft();
  const selected = $('provider-list').querySelector('input[type=radio]:checked')?.closest('.provider').dataset.providerId;
  const preserve = selected && selected !== state.active_provider && selected !== id;
  // 其他接口的表单依然使用原版本。不能用最新版本号提交旧的表单内容。
  const key = 'provider:' + id;
  const revisions = {[key]: data.revisions?.[key]};
  const providers = state.providers.flatMap(p => p.id !== id ? [p] : item ? [item] : []);
  if (!preserve) revisions.active_provider = data.revisions?.active_provider;
  setState({providers, active_provider: preserve ? state.active_provider : data.active_provider, revisions});
  delete balances[id]; balancesAt = 0; balanceEpoch++;
  if (item) card.outerHTML = providerTemplate(item);
  else card.remove();
  for (const node of $('provider-list').querySelectorAll('.provider')) {
    const active = node.dataset.providerId === (preserve ? selected : data.active_provider);
    node.querySelector('input[type=radio]').checked = active;
    node.classList.toggle('active', active);
  }
  renderRouting(route);
  bindProviders(onChange);
  refreshProviderOptions(data.providers);
  refreshBalances();
  onChange();
}

function versionOf(id) {
  const key = 'provider:' + id;
  return {[key]: state.revisions?.[key] || ''};
}

async function saveProvider(card, onChange, fetch = false) {
  if (card.inert) return;
  const provider = {...providerFromCard(card), ...readProviderOperations(card)};
  const id = provider.id;
  const input = card.querySelector('[data-key=base_url]');
  if (!/^https?:\/\/[^/\s]+/i.test(provider.base_url) || !input.checkValidity()) {
    if (card.classList.contains('collapsed')) card.querySelector('.fold-provider').click();
    input.focus();
    throw new Error('请填写完整的 HTTP 或 HTTPS 接口地址');
  }
  const body = {provider, revisions: versionOf(id)};
  if (card.querySelector('input[type=radio]').checked && id !== state.active_provider) {
    body.active_provider = id;
    body.revisions.active_provider = state.revisions?.active_provider;
  }
  card.inert = true;
  let data, count;
  try {
    data = await api('/config?section=providers', {method: 'PUT', body: JSON.stringify(body)});
    if (fetch) {
      const response = await api('/models', {method: 'POST', body: JSON.stringify({provider_id: id})});
      count = response.models.length;
      data = await api('/config?section=providers');
    }
  } finally {
    card.inert = false;
    if (data && card.isConnected) replaceCard(card, data, onChange);
  }
  toast(fetch ? '已获取 ' + count + ' 个模型' : provider.name + ' 已保存');
}

function savedConnection(card) {
  const saved = state.providers.find(provider => provider.id === card.dataset.providerId);
  const draft = providerFromCard(card);
  if (!saved?.enabled || saved.draft || !draft.enabled) throw new Error('请先启用并保存该接口');
  if (draft.clear_api_key || ['api_type', 'base_url', 'api_key', 'chat_path'].some(key => (saved[key] || '') !== draft[key])) {
    throw new Error('接口信息有改动，请先保存接口再检测');
  }
  return saved;
}

async function probeModels(card, button) {
  const item = savedConnection(card);
  const disabled = new Set(item.disabled_models || []);
  const rows = [...card.querySelectorAll('.model-row')].filter(row =>
    !disabled.has(row.dataset.model) && row.querySelector('.model-enabled').checked);
  if (!rows.length) throw new Error('请先启用并保存需要测活的模型');
  if (!confirm('测活 ' + rows.length + ' 个已启用模型？会消耗少量 Token，不改变模型启用状态和排序。')) return;
  button.disabled = true;
  const summary = card.querySelector('.health-summary');
  let ok = 0, complete = 0;
  try {
    for (let start = 0; start < rows.length; start += 100) {
      const batch = rows.slice(start, start + 100);
      summary.textContent = '正在测活 ' + (start + 1) + '–' + (start + batch.length) + ' / ' + rows.length;
      const data = await api('/health', {
        method: 'POST', body: JSON.stringify({provider_id: item.id, models: batch.map(row => row.dataset.model), apply_results: false}),
      });
      const results = new Map(data.results.map(result => [result.model, result]));
      item.health ||= {};
      for (const row of batch) {
        const result = results.get(row.dataset.model);
        if (!result) continue;
        item.health[row.dataset.model] = result;
        complete++;
        if (result.ok) ok++;
        const dot = row.querySelector('.health-dot');
        dot.className = 'health-dot ' + (result.ok ? 'ok' : 'fail');
        dot.nextElementSibling.textContent = result.ok ? '可用' : '异常';
        dot.parentElement.title = result.ok ? ((result.warning || '可用') + ' · ' + result.latency_ms + 'ms') : (result.error || '不可用');
      }
    }
    summary.textContent = '测活完成，' + ok + '/' + complete + ' 可用';
    toast(summary.textContent, ok === 0);
  } catch (error) {
    summary.textContent = error.message;
    throw error;
  } finally { button.disabled = false; }
}

function updateBatchButton(card) {
  const job = capabilityJobs.get(card.dataset.providerId);
  const count = card.querySelectorAll('.model-enabled:checked').length;
  const batch = card.querySelector('.probe-capabilities');
  batch.disabled = job ? !job.canStop : !count;
  batch.textContent = job ? (job.canStop ? '停止后续批次' : '检测中…') : '检测勾选模型（' + count + '）';
}

function updateProbeControls(card) {
  const job = capabilityJobs.get(card.dataset.providerId);
  updateBatchButton(card);
  card.querySelectorAll('.probe-capability, .save-provider, .remove-provider, .fetch-models, .probe-models')
    .forEach(button => { button.disabled = !!job; });
  if (job) card.querySelector('.cap-status').textContent = job.status;
}

async function probeCapabilities(card, model) {
  const id = card.dataset.providerId;
  const running = capabilityJobs.get(id);
  if (running) {
    if (!model && running.canStop) {
      running.canStop = false;
      running.stopped = true;
      running.status = '本批完成后停止';
      updateProbeControls(card);
    }
    return;
  }
  if (card.querySelector('.probe-models:disabled, .fetch-models:disabled')) return toast('请等待当前接口操作完成', true);
  let saved;
  try { saved = savedConnection(card); }
  catch (error) { return toast(error.message, true); }
  const models = model ? [model] : [...card.querySelectorAll('.model-enabled:checked')].map(node => node.closest('.model-row').dataset.model);
  if (!models.length) return;
  const target = model || models.length + ' 个勾选的模型';
  if (!confirm(`检测 ${target} 的能力？\n将向 ${saved.name || id} 发起约 ${models.length * 2} 至 ${models.length * 6} 次请求，会消耗 Token。检测不会修改勾选状态和排序。`)) return;
  const job = {status: '', canStop: false, stopped: false};
  capabilityJobs.set(id, job);
  let completed = 0;
  const currentCard = () => [...$('provider-list').children].find(node => node.dataset.providerId === id);
  try {
    for (let start = 0; start < models.length && !job.stopped; start += 20) {
      const batch = models.slice(start, start + 20);
      job.canStop = start + batch.length < models.length;
      job.status = `正在检测 ${start + 1}–${start + batch.length} / ${models.length}`;
      card = currentCard();
      if (!card) break;
      updateProbeControls(card);
      const data = await api('/capabilities', {
        method: 'POST', body: JSON.stringify({provider_id: id, models: batch}),
      });
      const results = new Map(data.results.filter(item => batch.includes(item.model)).map(item => [item.model, item]));
      const provider = state.providers.find(item => item.id === id);
      if (!provider) break;
      provider.capabilities = {...provider.capabilities, ...Object.fromEntries(results)};
      completed += results.size;
      currentCard()?.querySelectorAll('.model-row').forEach(row => {
        const info = results.get(row.dataset.model);
        if (!info) return;
        row.querySelector('.model-capabilities').innerHTML = capabilityLabels(info);
        row.querySelector('.probe-capability').title = checkedTime(info);
      });
    }
    job.status = `${job.stopped ? '已停止' : '已收到检测结果'} ${completed} / ${models.length}`;
    toast(job.status, !job.stopped && completed !== models.length);
  } catch (error) {
    job.status = `已完成 ${completed} / ${models.length}，${error.message}`;
    toast(job.status, true);
  } finally {
    capabilityJobs.delete(id);
    card = currentCard();
    if (card) {
      card.querySelector('.cap-status').textContent = job.status;
      updateProbeControls(card);
    }
  }
}

async function removeProvider(card, onChange) {
  const id = card.dataset.providerId;
  const saved = state.providers.find(item => item.id === id);
  if (saved?.draft) {
    setState({providers: state.providers.filter(item => item.id !== id)});
    card.remove();
    if (!$('provider-list').querySelector('input[type=radio]:checked')) {
      [...$('provider-list').children].find(item => item.dataset.providerId === state.active_provider)?.querySelector('input[type=radio]').click();
    }
    return;
  }
  if (!confirm('确定删除接口“' + saved.name + '”及其密钥和模型配置？')) return;
  card.inert = true;
  try {
    const body = {delete_provider_id: id, revisions: versionOf(id)};
    const data = await api('/config?section=providers', {method: 'PUT', body: JSON.stringify(body)});
    if (card.isConnected) replaceCard(card, data, onChange);
    toast('接口已删除');
  } finally { card.inert = false; }
}

export function addProvider(onChange) {
  const item = {id: 'provider-' + Date.now(), name: '新接口', api_type: 'openai_compatible', base_url: '', api_key: '',
    model: '', models: [], model_priority: [], disabled_models: [], model_priority_enabled: true, priority: 50, enabled: true, draft: true};
  setState({providers: [...state.providers, item]});
  expanded.add(item.id);
  $('provider-list').insertAdjacentHTML('beforeend', providerTemplate(item));
  bindProviders(onChange);
  $('provider-list').lastElementChild.querySelector('[data-key=name]').select();
}

export function renderProviders(onChange) {
  const ready = Array.isArray(state.providers) && state.providers.every(item => Array.isArray(item.models));
  $('add-provider').disabled = !ready;
  renderRouting();
  // 日志页加载的名称摘要不可作为可编辑接口。
  $('provider-list').innerHTML = ready ? state.providers.map(providerTemplate).join('') : '';
  if (ready) refreshProviderOptions(state.providers);
  bindProviders(onChange);
  refreshBalances();
}

function bindProviders(onChange) {
  document.querySelectorAll('.clear-api-key').forEach(box => box.onchange = () => {
    box.closest('.field').querySelector('[data-key=api_key]').disabled = box.checked;
  });
  document.querySelectorAll('.provider-type').forEach(select => select.onchange = () => {
    const defaults = state.provider_catalog?.[select.value] || {};
    const card = select.closest('.provider');
    const url = card.querySelector('[data-key="base_url"]');
    const knownUrls = Object.values(state.provider_catalog || {}).map(item => item.base_url).filter(Boolean);
    if (!url.value || knownUrls.includes(url.value)) url.value = defaults.base_url || '';
    for (const [key, path] of Object.entries(pathDefaults(select.value))) {
      const input = card.querySelector('[data-key="' + key + '"]');
      input.value = ''; input.placeholder = '自动：' + path;
    }
  });
  document.querySelectorAll('.provider input[type=radio]').forEach(input => input.onchange = () => {
    const card = input.closest('.provider');
    document.querySelectorAll('.provider').forEach(item => item.classList.toggle('active', item === card));
  });
  document.querySelectorAll('.fold-provider').forEach(button => button.onclick = () => {
    const card = button.closest('.provider'), id = card.dataset.providerId;
    card.classList.toggle('collapsed');
    const open = !card.classList.contains('collapsed');
    button.textContent = open ? '收起' : '展开';
    button.setAttribute('aria-expanded', String(open));
    open ? expanded.add(id) : expanded.delete(id);
  });
  document.querySelectorAll('.model-zone').forEach(details => details.ontoggle = () => {
    const id = details.closest('.provider').dataset.providerId;
    details.open ? modelsExpanded.add(id) : modelsExpanded.delete(id);
  });
  document.querySelectorAll('.save-provider').forEach(button => button.onclick = () => saveProvider(button.closest('.provider'), onChange).catch(error => toast(error.message, true)));
  document.querySelectorAll('.fetch-models').forEach(button => button.onclick = () => saveProvider(button.closest('.provider'), onChange, true).catch(error => toast(error.message, true)));
  document.querySelectorAll('.probe-models').forEach(button => button.onclick = () => probeModels(button.closest('.provider'), button).catch(error => toast(error.message, true)));
  document.querySelectorAll('.provider').forEach(card => {
    bindProviderOperations(card);
    updateProbeControls(card);
    card.querySelector('.probe-capabilities').onclick = () => probeCapabilities(card);
    card.querySelector('.model-list').onchange = () => updateBatchButton(card);
    card.querySelector('.model-list').onclick = event => {
      const button = event.target.closest('.probe-capability');
      if (button) probeCapabilities(card, button.closest('.model-row').dataset.model);
    };
  });
  document.querySelectorAll('.select-all-models').forEach(button => button.onclick = () => {
    button.closest('.provider').querySelectorAll('.model-enabled').forEach(input => { input.checked = true; });
    updateBatchButton(button.closest('.provider'));
  });
  document.querySelectorAll('.select-none-models').forEach(button => button.onclick = () => {
    button.closest('.provider').querySelectorAll('.model-enabled').forEach(input => { input.checked = false; });
    updateBatchButton(button.closest('.provider'));
  });
  document.querySelectorAll('.remove-provider').forEach(button => button.onclick = () => removeProvider(button.closest('.provider'), onChange).catch(error => toast(error.message, true)));
  document.querySelectorAll('.model-row').forEach(row => {
    row.ondragstart = () => row.classList.add('dragging');
    row.ondragend = () => { row.classList.remove('dragging'); rerank(row.closest('.model-list')); };
    row.ondragover = event => {
      event.preventDefault();
      const list = row.parentElement, drag = list.querySelector('.dragging');
      if (drag && drag !== row) {
        const box = row.getBoundingClientRect();
        list.insertBefore(drag, event.clientY < box.top + box.height / 2 ? row : row.nextSibling);
      }
    };
  });
}
function rerank(list) { [...list.querySelectorAll('.model-row')].forEach((row, index) => { row.querySelector('.rank').textContent = 'P' + (index + 1); }); }
