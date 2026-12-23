// 只保存会话内的选择。后端会再次验证文档归属和状态。
const scopeMode = document.querySelector('#source-mode');
const docList = document.querySelector('#documents');
const docFeedback = document.querySelector('#document-feedback');
const picker = document.querySelector('#document-files');
const upload = document.querySelector('#upload-documents');
const sessionScopes = new Map();
let pollDocuments;
let refreshNumber = 0;
let creatingSession;

function resetDocuments() {
  clearTimeout(pollDocuments);
  refreshNumber++;
  docList.replaceChildren();
  docFeedback.textContent = '';
  scopeMode.value = 'web';
  upload.disabled = false;
  creatingSession = null;
}

async function ensureSession(title, version) {
  if (activeSessionId) return activeSessionId;
  if (!creatingSession) {
    creatingSession = (async () => {
      const created = await fetch(API + '/api/sessions', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({title: title.slice(0, 60)}),
      });
      if (!created.ok) throw new Error('创建会话失败');
      const session = await created.json();
      if (version === viewVersion) {
        activeSessionId = session.id;
        document.querySelector('#session-current').textContent = '当前会话 · ' + session.title;
      }
      loadSessions();
      return session.id;
    })().finally(() => { if (version === viewVersion) creatingSession = null; });
  }
  return creatingSession;
}

function preference() {
  if (!sessionScopes.has(activeSessionId)) {
    sessionScopes.set(activeSessionId, {excluded: new Set()});
  }
  return sessionScopes.get(activeSessionId);
}

scopeMode.onchange = () => {
  if (activeSessionId) preference().mode = scopeMode.value;
};

function requestScope(mode = scopeMode.value) {
  if (mode === 'web') return {source_mode: mode};
  const ids = Array.from(docList.querySelectorAll('input:checked'), el => el.value);
  if (!ids.length) throw new Error('请先勾选至少一份已就绪的资料，或切换到仅联网搜索。');
  return {source_mode:mode, document_ids:ids};
}

async function docRequest(id, path = '', options = {}) {
  const response = await fetch(API + '/api/sessions/' + id + '/documents' + path, options);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || '资料操作失败，请检查文件大小和服务状态');
  }
  if (response.status !== 204) return response.json();
}

function documentRow(doc, id, version) {
  const row = document.createElement('div');
  const label = document.createElement('label');
  const box = document.createElement('input');
  const info = document.createElement('span');
  const status = document.createElement('small');
  const pref = preference();
  box.type = 'checkbox';
  box.value = doc.id;
  box.disabled = doc.status !== 'ready';
  box.checked = !box.disabled && !pref.excluded.has(doc.id);
  box.onchange = () => box.checked ? pref.excluded.delete(doc.id) : pref.excluded.add(doc.id);
  const states = {queued:'等待处理', parsing:'读取正文', splitting:'切分中', embedding:'向量化中',
    ready:'已就绪 · ' + doc.chunk_count + ' 个片段', failed:'处理失败'};
  info.textContent = doc.title;
  status.textContent = doc.error || states[doc.status];
  info.append(status);
  label.append(box, info);
  row.append(label);
  function action(retry) {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = retry ? '重试' : '删除';
    button.onclick = async () => {
      if (!retry && !confirm('删除「' + doc.title + '」的文件和索引？历史报告和对话中的摘录将保留。')) return;
      button.disabled = true;
      try {
        await docRequest(id, '/' + doc.id + (retry ? '/retry' : ''), {method:retry ? 'POST' : 'DELETE'});
        if (version === viewVersion) {
          docFeedback.textContent = '';
          await refreshDocuments();
        }
      } catch (e) {
        if (version === viewVersion) docFeedback.textContent = e.message;
        button.disabled = false;
      }
    };
    row.append(button);
  }
  if (doc.retryable) action(true);
  action(false);
  return row;
}

async function refreshDocuments() {
  const id = activeSessionId, version = viewVersion, serial = ++refreshNumber;
  clearTimeout(pollDocuments);
  try {
    const docs = await docRequest(id);
    if (serial !== refreshNumber) return;
    docList.replaceChildren(...docs.map(doc => documentRow(doc, id, version)));
    scopeMode.value = preference().mode || (docs.length ? 'combined' : 'web');
    if (docs.some(d => !['ready','failed'].includes(d.status))) {
      pollDocuments = setTimeout(refreshDocuments, 2500);
    }
  } catch (e) {
    if (serial === refreshNumber) docFeedback.textContent = e.message;
  }
}

upload.onclick = () => picker.click();
picker.onchange = async () => {
  const files = Array.from(picker.files);
  picker.value = '';
  if (!files.length) return;
  const version = viewVersion, errors = [];
  upload.disabled = true;
  try {
    const id = await ensureSession(idea.value.trim() || files[0].name, version);
    for (const file of files) {
      if (version !== viewVersion) return;
      docFeedback.textContent = '正在上传 ' + file.name;
      const body = new FormData();
      body.append('file', file);
      try {
        if (file.size > 10 * 1024 * 1024) throw new Error('超过 10 MB');
        await docRequest(id, '', {method:'POST', body});
      } catch (e) { errors.push(file.name + ' · ' + e.message); }
    }
    if (version === viewVersion) {
      docFeedback.textContent = errors.join(' / ');
      await refreshDocuments();
    }
  } catch (e) {
    if (version === viewVersion) docFeedback.textContent = e.message;
  } finally {
    if (version === viewVersion) upload.disabled = false;
  }
};
