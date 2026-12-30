import { $, api, esc, toast } from './core.js';

const post = (path, body) => api(path, {method: 'POST', body: JSON.stringify(body)});
const date = seconds => seconds ? new Date(seconds * 1000).toLocaleString() : '';
const button = (action, label, style = '') => `<button type="button" class="btn ${style}" data-action="${action}">${label}</button>`;
const empty = text => `<div class="empty">${esc(text)}</div>`;
const statusNames = {
  validating: '校验中', in_progress: '处理中', finalizing: '整理结果', completed: '已完成',
  failed: '已失败', expired: '已过期', cancelling: '取消中', cancelled: '已取消', queued: '排队中',
};
const jobs = {knowledge: [], batches: []};
let queryTarget;
let exportRecords = [];

function show(id) {
  const node = $(id);
  node.hidden = false;
  node.scrollIntoView({block: 'nearest'});
}

function renderCollection(item, index) {
  return `<article class="item work-item" data-index="${index}">
    <div><strong>${esc(item.collection)}</strong> <span class="tag">${item.shared ? '已共享' : '私有'}</span>
      <p>归属 ${esc(item.owner)} · ${esc(item.count)} 篇文档 · ${esc(item.provider_id)} / ${esc(item.model)}</p>
      <small>更新于 ${date(item.updated_at)}</small></div>
    <div class="actions">${button('query', '检索')}${button('append', '追加文档')}
      ${button('share', item.shared ? '取消共享' : '共享')}${button('delete', '删除集合', 'danger')}</div>
  </article>`;
}

function batchErrors(item) {
  return (item.errors || []).map(error =>
    (error.line ? '第 ' + error.line + ' 行 · ' : '') + error.code).join('，');
}

function renderBatch(item, index) {
  const finished = ['completed', 'failed', 'expired', 'cancelled'].includes(item.status);
  return `<article class="item work-item" data-index="${index}">
    <div><strong>${esc(item.id)}</strong> <span class="tag">${esc(statusNames[item.status] || item.status)}</span>
      <p>归属 ${esc(item.consumer_plugin)} · ${esc(item.count)} 条请求 · ${esc(item.provider_id)} / ${esc(item.model)}</p>
      <small>提交于 ${date(item.created_at)}${finished ? (item.settled ? ' · 已结算' : ' · 待取回结算') : ''}</small>
      ${item.errors?.length ? '<p>' + esc(batchErrors(item)) + '</p>' : ''}</div>
    <div class="actions">${button('status', '查询状态')}
      ${finished ? button('results', '查看结果') : item.status === 'cancelling' ? '' : button('cancel', '取消任务', 'danger')}</div>
  </article>`;
}

export async function loadWorkloads(page) {
  const data = await api('/' + page);
  const knowledge = page === 'knowledge';
  jobs[page] = (knowledge ? data.collections : data.batches) || [];
  $(knowledge ? 'knowledge-list' : 'batch-list').innerHTML =
    jobs[page].map(knowledge ? renderCollection : renderBatch).join('')
    || empty(knowledge ? '暂无知识库，可导入文档创建集合。' : '暂无批处理任务。');
}

function parseRecords(input) {
  try {
    const rows = JSON.parse(input);
    return Array.isArray(rows) ? rows : [rows];
  } catch {
    return input.split(/\r?\n/).map((line, index) => {
      if (!line.trim()) return;
      try { return JSON.parse(line); }
      catch { throw new Error('第 ' + (index + 1) + ' 行 JSON 格式不正确'); }
    }).filter(row => row !== undefined);
  }
}

function loadTextFile(kind) {
  const input = $(kind + '-file');
  input.onchange = async () => {
    const file = input.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      $(kind + '-text').value = text;
      $(kind + '-mode').value = /\.jsonl?$/i.test(file.name) ? 'json' : 'plain';
    } catch { toast('无法读取文件，请选择 UTF-8 文本文件', true); }
    finally { input.value = ''; }
  };
}

function documents() {
  const text = $('kb-text').value.trim();
  const docs = $('kb-mode').value === 'json' ? parseRecords(text) : [text];
  if (!docs.length || docs.length > 256) throw new Error('一次可导入 1 至 256 篇文档');
  return docs.map((row, index) => {
    const item = typeof row === 'string' ? {text: row} : row;
    if (typeof item?.text !== 'string' || !item.text.trim()) throw new Error(`第 ${index + 1} 篇文档缺少内容`);
    return item;
  });
}

function requests() {
  const text = $('batch-text').value.trim();
  const rows = $('batch-mode').value === 'json' ? parseRecords(text) : text.split(/\r?\n/).filter(line => line.trim());
  if (!rows.length || rows.length > 10000) throw new Error('一次可提交 1 至 10,000 条请求');
  return rows.map((row, index) => {
    const item = typeof row === 'string' ? {messages: [{role: 'user', content: row.trim()}]} : row;
    if (!Array.isArray(item?.messages) || !item.messages.length) throw new Error(`第 ${index + 1} 条请求缺少 messages`);
    return {...item, custom_id: item.custom_id || 'request-' + (index + 1)};
  });
}

function target(item) {
  return {owner: item.owner, collection: item.collection};
}

async function collectionAction(action, item) {
  if (action === 'append') return openImport(item);
  if (action === 'query') {
    queryTarget = target(item);
    $('kb-query-title').textContent = '检索 · ' + item.owner + ' / ' + item.collection;
    $('kb-results').replaceChildren();
    $('knowledge-query').querySelector('.work-feedback').textContent = '';
    $('knowledge-query').reset();
    show('knowledge-query');
    $('kb-query').focus();
    return;
  }
  const name = item.owner + ' / ' + item.collection;
  const prompt = action === 'delete' ? `永久删除集合“${name}”及其中的 ${item.count} 篇文档？`
    : item.shared ? `停止向其他插件共享“${name}”？` : `允许其他插件检索“${name}”的内容？`;
  if (!confirm(prompt)) return;
  await post('/knowledge', {action, ...target(item), ...(action === 'share' ? {shared: !item.shared} : {})});
  if (queryTarget?.owner === item.owner && queryTarget.collection === item.collection && action === 'delete') {
    queryTarget = null;
    $('knowledge-query').hidden = true;
    $('kb-results').replaceChildren();
  }
  await loadWorkloads('knowledge');
  toast(action === 'delete' ? '集合已删除' : '共享设置已更新');
}

function openImport(item) {
  const form = $('knowledge-import');
  form.reset();
  form.querySelector('.work-feedback').textContent = '';
  $('kb-owner').value = item?.owner || 'admin';
  $('kb-name').value = item?.collection || '';
  $('kb-owner').readOnly = $('kb-name').readOnly = !!item;
  $('kb-shared').checked = !!item?.shared;
  $('kb-shared').disabled = !!item;
  show('knowledge-import');
  $(item ? 'kb-text' : 'kb-name').focus();
}

async function importDocuments() {
  const owner = $('kb-owner').value.trim(), collection = $('kb-name').value.trim();
  if (!owner || !collection) throw new Error('请填写归属插件和集合名');
  const docs = documents();
  const existing = jobs.knowledge.find(item => item.owner === owner && item.collection === collection);
  if ($('kb-shared').disabled && !existing) throw new Error('原集合已删除，请选择其他集合或新建集合');
  const shared = existing ? !!existing.shared : $('kb-shared').checked;
  const warning = existing ? '若文档 ID 重复，会更新对应文档。' : '';
  if ((shared || existing) && !confirm(`向${shared ? '共享' : '私有'}集合“${owner} / ${collection}”导入 ${docs.length} 篇文档？${warning}`)) return '';
  const data = await post('/knowledge', {
    action: 'import', owner, collection, documents: docs,
    ...(!existing && !$('kb-shared').disabled ? {shared} : {}),
  });
  $('kb-text').value = '';
  await loadWorkloads('knowledge');
  return `已导入 ${data.count ?? docs.length} 篇文档`;
}

async function queryDocuments() {
  const active = queryTarget;
  const query = $('kb-query').value.trim();
  if (!query || !active) throw new Error('请选择集合并输入检索内容');
  $('kb-results').replaceChildren();
  const data = await post('/knowledge', {action: 'query', ...active, query,
    top_k: Number($('kb-top').value), rerank: $('kb-rerank').checked});
  if (active !== queryTarget) return '';
  const rows = data.results || [];
  $('kb-results').innerHTML = rows.map(row => `<article class="item work-result" data-document="${esc(row.id)}">
    <div class="work-item"><div><strong>${esc(row.metadata?.title || row.id)}</strong><p>相关度 ${Number(row.score).toFixed(4)} · 文档 ${esc(row.id)}</p></div>
      ${button('remove-document', '删除整篇文档', 'danger')}</div><pre>${esc(row.text)}</pre></article>`).join('');
  return '找到 ' + rows.length + ' 篇相关文档';
}

async function deleteDocument(row) {
  const id = row.dataset.document, active = queryTarget;
  if (!active || !id || !confirm(`从“${active.owner} / ${active.collection}”永久删除整篇文档“${id}”？`)) return;
  await post('/knowledge', {action: 'delete', ...active, document_ids: [id]});
  row.remove();
  await loadWorkloads('knowledge');
  toast('文档已删除');
}

async function submitBatch() {
  const consumer_plugin = $('batch-owner').value.trim();
  if (!consumer_plugin) throw new Error('请填写归属插件');
  const items = requests();
  if (!confirm(`以“${consumer_plugin}”提交 ${items.length} 条批处理请求？服务商可能收取费用。`)) return '';
  const data = await post('/batches', {action: 'submit', consumer_plugin, requests: items});
  $('batch-text').value = '';
  await loadWorkloads('batches');
  return '任务已提交 · ' + data.id;
}

async function batchAction(action, item) {
  if (action === 'cancel' && !confirm(`取消任务“${item.id}”？已完成的请求仍可能计费。`)) return;
  const data = await post('/batches', {action, consumer_plugin: item.consumer_plugin, batch_id: item.id});
  if (action !== 'results') {
    await loadWorkloads('batches');
    toast(statusNames[data.status] || data.status || '状态已刷新');
    return;
  }
  exportRecords = data.results || [];
  $('batch-output-title').textContent = '任务结果 · ' + item.id;
  $('batch-output-info').textContent = [
    statusNames[data.status] || data.status, batchErrors(data),
    exportRecords.length ? `共 ${exportRecords.length} 条，预览前 50 条。下载可查看全部结果。` : '未生成逐条结果',
  ].filter(Boolean).join(' · ');
  $('batch-export').disabled = !exportRecords.length;
  $('batch-results').innerHTML = exportRecords.slice(0, 50).map(result => `<details class="item work-result">
    <summary>${esc(result.custom_id)} · ${result.error ? '失败' : '完成'}</summary>
    <pre>${esc(result.error || result.text)}</pre></details>`).join('');
  show('batch-output');
  await loadWorkloads('batches');
}

function bindForm(id, submit) {
  const form = $(id);
  const feedback = form.querySelector('.work-feedback');
  const save = form.querySelector('[type="submit"]');
  form.onsubmit = async event => {
    event.preventDefault();
    if (save.disabled) return;
    save.disabled = true;
    feedback.textContent = '处理中…';
    try { feedback.textContent = await submit(); }
    catch (error) { feedback.textContent = error.message; toast(error.message, true); }
    finally { save.disabled = false; }
  };
}

function bindList(id, action) {
  $(id).onclick = async event => {
    const node = event.target.closest('button[data-action]');
    if (!node) return;
    node.disabled = true;
    try { await action(node.dataset.action, node.closest('article')); }
    catch (error) { toast(error.message, true); }
    finally { node.disabled = false; }
  };
}

export function bindWorkloads() {
  document.querySelectorAll('.work-panel [data-dismiss]').forEach(node => {
    node.onclick = () => { node.closest('.work-panel').hidden = true; };
  });
  $('knowledge-new').onclick = () => openImport();
  $('batch-new').onclick = () => { show('batch-submit'); $('batch-text').focus(); };
  loadTextFile('kb');
  loadTextFile('batch');
  bindList('knowledge-list', (action, row) => collectionAction(action, jobs.knowledge[row.dataset.index]));
  bindList('batch-list', (action, row) => batchAction(action, jobs.batches[row.dataset.index]));
  bindList('kb-results', (_, row) => deleteDocument(row));
  bindForm('knowledge-import', importDocuments);
  bindForm('knowledge-query', queryDocuments);
  bindForm('batch-submit', submitBatch);
  $('batch-export').onclick = () => {
    const file = new Blob(exportRecords.map(row => JSON.stringify(row) + '\n'), {type: 'application/x-ndjson'});
    const link = document.createElement('a');
    link.href = URL.createObjectURL(file);
    link.download = 'batch-results.jsonl';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
}
