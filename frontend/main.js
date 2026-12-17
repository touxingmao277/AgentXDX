const API = '';
const form = document.querySelector('#research-form');
const idea = document.querySelector('#idea');
const market = document.querySelector('#market');
const researchFocus = document.querySelector('#research-focus');
const count = document.querySelector('#count');
const error = document.querySelector('#error');
// 新打开的页面先进入空白工作区；只有用户选择历史记录才恢复会话。
let activeSessionId = null;
let lastReportMarkdown = '';
let socket;
let lastSequence = 0;
let reconnectTimer;
let taskFinished = false;
let viewVersion = 0;
const initialReport = document.querySelector('#report .empty-report').innerHTML;
const sessionList = document.querySelector('#session-list');
const retryButton = document.querySelector('#retry-task');
const cancelButton = document.querySelector('#cancel-task');
const systemStatus = document.querySelector('#system-status');
const taskHistory = document.querySelector('#task-history');

function setThinking(active) {
  document.querySelector('.progress-card').classList.toggle('is-thinking', active);
  document.querySelector('.status-dot').setAttribute('aria-label', active ? '正在处理' : '当前没有处理中的任务');
}

function resetWorkspace() {
  viewVersion += 1;
  taskFinished = true;
  clearTimeout(reconnectTimer);
  socket?.close();
  socket = null;
  window.activeTaskId = null;
  lastSequence = 0;
  lastReportMarkdown = '';
  idea.value = '';
  market.value = '';
  researchFocus.value = '';
  count.textContent = '0 / 3000';
  error.textContent = '';
  retryButton.hidden = true;
  cancelButton.hidden = true;
  taskHistory.replaceChildren();
  document.querySelector('#report .status-pill').textContent = '等待生成';
  document.querySelector('#report .empty-report').innerHTML = initialReport;
  activityList.replaceChildren();
  setThinking(false);
  document.querySelectorAll('.agent-list li').forEach((row) => {
    row.dataset.state = 'pending';
    row.querySelector('.agent-state').textContent = '待开始';
  });
  document.querySelector('#progress-status').textContent = '尚未开始';
  showNotice('提交想法后，你可以在这里查看研究进展。');
}

async function loadSessions() {
  try {
    const response = await fetch(`${API}/api/sessions`);
    if (!response.ok) throw new Error('历史会话暂时无法加载');
    const sessions = await response.json();
    sessionList.replaceChildren();
    if (!sessions.length) {
      sessionList.textContent = '还没有研究记录。';
      return;
    }
    sessions.forEach((session) => {
      const card = document.createElement('div');
      card.className = 'session-card';
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'session-item';
      button.setAttribute('aria-pressed', String(session.id === activeSessionId));
      const title = document.createElement('strong');
      title.textContent = session.title;
      const date = document.createElement('span');
      date.textContent = new Date(session.created_at).toLocaleString('zh-CN');
      button.append(title, date);
      button.addEventListener('click', () => openSession(session));
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'session-delete';
      remove.textContent = '删除';
      remove.setAttribute('aria-label', `删除会话：${session.title}`);
      remove.addEventListener('click', async () => {
        if (!window.confirm(`确定删除“${session.title}”吗？\n相关对话、研究任务、报告和记忆也会被删除，且无法恢复。`)) return;
        remove.disabled = true;
        try {
          const response = await fetch(`${API}/api/sessions/${session.id}`, {method: 'DELETE'});
          if (!response.ok) {
            const result = await response.json().catch(() => ({}));
            throw new Error(result.detail || `删除失败（HTTP ${response.status}）`);
          }
          if (activeSessionId === session.id) {
            resetWorkspace();
            activeSessionId = null;
            document.querySelector('#session-current').textContent = '新会话 · 输入想法后开始';
          }
          await loadSessions();
          document.querySelector('#session-feedback').textContent = '会话已删除。';
        } catch (cause) {
          document.querySelector('#session-feedback').textContent = cause.message || '删除失败，请重试。';
          remove.disabled = false;
        }
      });
      card.append(button, remove);
      sessionList.appendChild(card);
    });
  } catch (cause) { sessionList.textContent = cause.message; }
}

document.querySelector('#new-session').addEventListener('click', () => {
  resetWorkspace();
  activeSessionId = null;
  document.querySelector('#session-current').textContent = '新会话 · 输入想法后开始';
  loadSessions();
  idea.focus();
});

const activity = document.createElement('section');
activity.className = 'activity';
activity.setAttribute('aria-label', '研究动态');
const activityHeading = document.createElement('h4');
activityHeading.textContent = '研究动态';
const activityList = document.createElement('ol');
activityList.className = 'activity-list';
activityList.setAttribute('aria-live', 'polite');
activity.append(activityHeading, activityList);
document.querySelector('.progress-bottom').before(activity);

function addActivity(event) {
  const payload = event.payload || event;
  const message = payload.error || payload.message;
  if (!message) return;
  const item = document.createElement('li');
  const label = document.createElement('span');
  label.className = 'activity-label';
  label.textContent = stages[payload.stage] || (event.type === 'task_failed' ? '任务失败' : '任务');
  const detail = document.createElement('span');
  detail.textContent = message;
  item.append(label, detail);
  activityList.appendChild(item);
  activityList.scrollTop = activityList.scrollHeight;
}

const stages = {
  research: '研究', analysis: '分析', product: '产品', critique: '质疑', report: '报告',
};

idea.addEventListener('input', () => {
  count.textContent = `${idea.value.length} / 3000`;
  if (idea.value.trim()) error.textContent = '';
});

function setAgentStage(stage, state) {
  const order = ['research', 'analysis', 'product', 'critique'];
  const index = stage === 'report' || stage === 'completed' ? order.length : order.indexOf(stage);
  document.querySelectorAll('.agent-list li').forEach((row, rowIndex) => {
    const label = row.querySelector('.agent-state');
    row.dataset.state = rowIndex < index ? 'done' : (rowIndex === index && state === 'running' ? 'active' : 'pending');
    if (row.dataset.state === 'done') label.textContent = '已完成';
    else if (row.dataset.state === 'active') label.textContent = '进行中';
    else if (state === 'failed' && rowIndex === index) label.textContent = '失败';
    else label.textContent = '待开始';
  });
  if (stage === 'completed') {
    document.querySelectorAll('.agent-list li .agent-state').forEach((label) => { label.textContent = '已完成'; });
  }
  document.querySelector('#progress-status').textContent = state === 'failed' ? '研究失败' : (state === 'completed' ? '已完成' : (stages[stage] ? `${stages[stage]}中` : '进行中'));
}

function renderMarkdown(element, text) {
  // 搜索资料和模型输出不可信，渲染后过滤 HTML 和危险链接。
  element.innerHTML = DOMPurify.sanitize(marked.parse(text), {
    FORBID_TAGS: ['img', 'style', 'iframe', 'form'],
  });
  element.querySelectorAll('a').forEach((link) => {
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
  });
}

function renderReport(report, messages = [], chatOnly = false) {
  lastReportMarkdown = report.markdown || '';
  const content = report.content || {};
  if (!chatOnly) {
    idea.value = content.idea || idea.value;
    market.value = content.target_market || '';
    researchFocus.value = content.research_focus || '';
  }
  const card = document.querySelector('#report');
  card.querySelector('.status-pill').textContent = chatOnly ? '对话中' : '研究完成';
  const empty = card.querySelector('.empty-report');
  empty.replaceChildren();
  const heading = document.createElement('h4');
  heading.textContent = chatOnly ? '对话' : (content.idea ? `调研结果：${content.idea}` : '竞品调研报告');
  empty.appendChild(heading);
  const intro = document.createElement('p');
  intro.textContent = `竞品 ${content.competitors?.length || 0} 款 · 来源 ${content.sources?.length || 0} 条`;
  if (!chatOnly) empty.appendChild(intro);
  const article = document.createElement('article');
  article.className = 'report-markdown';
  renderMarkdown(article, lastReportMarkdown);
  if (!chatOnly) empty.appendChild(article);
  const actions = document.createElement('div');
  actions.className = 'report-actions';
  for (const [label, format] of [['复制报告', 'copy'], ['下载 MD', 'md'], ['下载 PDF', 'pdf'], ['下载 Word', 'docx']]) {
    const button = document.createElement('button');
    button.type = 'button'; button.className = format === 'copy' ? 'primary' : 'export-button';
    button.textContent = label;
    button.addEventListener('click', () => format === 'copy' ? copyReport() : downloadReport(format));
    actions.appendChild(button);
  }
  if (!chatOnly) empty.appendChild(actions);
  if (!chatOnly) {
    const rerun = document.createElement('button');
    rerun.type = 'button';
    rerun.className = 'export-button';
    rerun.textContent = '按新条件重新研究';
    rerun.addEventListener('click', async () => {
      if (!activeSessionId || !idea.value.trim()) return;
      try {
        await startResearch(activeSessionId, idea.value.trim(), market.value.trim(), viewVersion);
        showNotice('已创建新的研究版本，之前的报告会保留。');
      } catch (cause) {
        showNotice(cause.message || '无法创建新的研究版本。');
      }
    });
    actions.appendChild(rerun);
  }
  const followUp = document.createElement('form');
  followUp.className = 'follow-up';
  const conversation = document.createElement('div');
  conversation.className = 'conversation-history';
  const conversationTitle = document.createElement('h4');
  conversationTitle.textContent = '对话记录';
  conversation.appendChild(conversationTitle);
  const addMessage = (role, text) => {
    const entry = document.createElement('div');
    entry.className = 'conversation-message';
    const name = document.createElement('strong');
    name.textContent = role === 'user' ? '你' : '研究助手';
    const body = document.createElement('div');
    body.className = 'conversation-content';
    if (role === 'assistant') {
      renderMarkdown(body, text);
    } else { body.textContent = text; }
    entry.append(name, body);
    conversation.appendChild(entry);
  };
  messages.filter((message) => message.content !== lastReportMarkdown).forEach((message) => addMessage(message.role, message.content));
  const label = document.createElement('label');
  label.textContent = '继续提问';
  label.htmlFor = 'follow-up-input';
  const input = document.createElement('textarea');
  input.id = 'follow-up-input'; input.rows = 2; input.maxLength = 3000;
  input.placeholder = '例如：请解释第一版为什么优先做任务看板。';
  const answer = document.createElement('p');
  answer.className = 'follow-up-answer';
  const button = document.createElement('button');
  button.type = 'submit'; button.className = 'export-button'; button.textContent = '发送追问';
  followUp.append(conversation, label, input, button, answer);
  followUp.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (button.disabled) return;
    if (!input.value.trim()) { answer.textContent = '请先填写问题。'; return; }
    const sessionId = activeSessionId;
    const question = input.value.trim();
    button.disabled = true; answer.textContent = '正在思考…';
    answer.classList.add('is-thinking');
    try {
      const intent = await classifyMessage(sessionId, question);
      if (activeSessionId !== sessionId) return;
      if (intent === 'research') {
        await startResearch(sessionId, question, '', viewVersion);
        input.value = '';
        answer.textContent = '已开始新的研究，可在协作进度中查看。';
        return;
      }
      const result = await sendMessage(sessionId, question, intent);
      if (activeSessionId !== sessionId) return;
      addMessage('user', question);
      addMessage('assistant', result.answer);
      input.value = '';
      answer.textContent = result.memory_status;
    } catch (cause) { answer.textContent = cause.message; }
    finally { button.disabled = false; answer.classList.remove('is-thinking'); }
  });
  empty.appendChild(followUp);
}

async function copyReport() {
  await navigator.clipboard.writeText(lastReportMarkdown);
  showNotice('报告已复制。');
}

async function downloadReport(format) {
  const response = await fetch(`${API}/api/tasks/${window.activeTaskId}/export?format=${format}`);
  if (!response.ok) throw new Error(`导出失败：HTTP ${response.status}`);
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url; anchor.download = `research-${window.activeTaskId}.${format}`; anchor.click();
  URL.revokeObjectURL(url);
}

function showNotice(message) {
  const intro = document.querySelector('#progress-intro');
  intro.textContent = message;
}

async function openSession(session) {
  resetWorkspace();
  activeSessionId = session.id;
  const version = viewVersion;
  document.querySelector('#session-current').textContent = `当前会话 · ${session.title}`;
  loadSessions();
  try {
    const tasks = await fetch(`${API}/api/sessions/${session.id}/tasks`);
    if (!tasks.ok) return;
    const items = await tasks.json();
    if (version !== viewVersion) return;
    renderTaskHistory(items);
    const running = items[0]?.status === 'pending' || items[0]?.status === 'running' ? items[0] : null;
    if (running) {
      window.activeTaskId = running.id;
      taskFinished = false;
      lastSequence = 0;
      document.querySelector('#report .status-pill').textContent = '正在研究';
      showNotice('正在恢复研究进度…');
      setThinking(true);
      connectEvents(running.id);
      cancelButton.hidden = false;
      return;
    }
    if (items[0]?.status === 'failed') {
      window.activeTaskId = items[0].id;
      document.querySelector('#report .status-pill').textContent = '研究失败';
      setAgentStage(items[0].stage, 'failed');
      retryButton.hidden = false;
      const labels = {
        model_configuration: '模型配置错误', tavily_search: 'Tavily 搜索失败',
        database_unavailable: '数据库不可用', redis_unavailable: 'Redis 不可用',
        task_timeout: '任务超时', unknown_error: '未知错误',
      };
      showNotice(`${labels[items[0].error_code] || '研究未完成'}：${items[0].error || ''}`);
      cancelButton.hidden = true;
      return;
    }
    if (items[0]?.status === 'cancelled') {
      document.querySelector('#report .status-pill').textContent = '已取消';
      document.querySelector('#progress-status').textContent = '已取消';
      showNotice('研究任务已取消。');
    }
    const completed = items.find((item) => item.status === 'succeeded');
    if (completed) {
      window.activeTaskId = completed.id;
      const [reportResponse, messageResponse] = await Promise.all([
        fetch(`${API}/api/tasks/${completed.id}/report`),
        fetch(`${API}/api/sessions/${session.id}/messages`),
      ]);
      if (!reportResponse.ok || !messageResponse.ok) throw new Error('无法读取历史报告或对话');
      const [report, messages] = await Promise.all([reportResponse.json(), messageResponse.json()]);
      if (version !== viewVersion) return;
      renderReport(report, messages);
      document.querySelector('#progress-intro').textContent = '已恢复最近一份研究报告。';
      setAgentStage('completed', 'completed');
    }
    if (!items.length) {
      const messagesResponse = await fetch(`${API}/api/sessions/${session.id}/messages`);
      if (!messagesResponse.ok) throw new Error('无法读取历史对话');
      const messages = await messagesResponse.json();
      if (version !== viewVersion) return;
      renderReport({markdown: '', content: {}}, messages, true);
      showNotice('已恢复历史对话。');
    }
  } catch (cause) { showNotice(`恢复会话失败：${cause.message}`); }
}

async function classifyMessage(sessionId, content) {
  const response = await fetch(`${API}/api/sessions/${sessionId}/intent`, {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({content}),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || '无法判断消息意图');
  return result.intent;
}

async function sendMessage(sessionId, content, intent) {
  const response = await fetch(`${API}/api/sessions/${sessionId}/messages`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content, clarify_intent: intent === 'clarify' }),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || `请求失败：HTTP ${response.status}`);
  return result;
}

async function startResearch(sessionId, productIdea, targetMarket, version) {
  const response = await fetch(`${API}/api/sessions/${sessionId}/tasks`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      idea: productIdea,
      target_market: targetMarket,
      research_focus: researchFocus.value.trim(),
    }),
  });
  if (!response.ok) throw new Error((await response.json()).detail || `创建任务失败：HTTP ${response.status}`);
  const task = await response.json();
  if (version !== viewVersion) return;
  window.activeTaskId = task.id;
  lastSequence = 0;
  taskFinished = false;
  setThinking(true);
  cancelButton.hidden = false;
  activityList.replaceChildren();
  document.querySelector('#report .status-pill').textContent = '正在研究';
  showNotice('任务已进入后台队列，正在连接实时进度。');
  document.querySelector('#progress-status').textContent = '排队中';
  connectEvents(task.id);
  document.querySelector('.progress-card').scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function connectEvents(taskId, afterSequence = lastSequence) {
  clearTimeout(reconnectTimer);
  socket?.close();
  const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
  socket = new WebSocket(`${scheme}//${location.host}${API}/api/tasks/${taskId}/events/ws?after=${afterSequence}`);
  const currentSocket = socket;
  socket.onmessage = async ({ data }) => {
    if (currentSocket !== socket || window.activeTaskId !== taskId) return;
    const event = JSON.parse(data);
    if (event.type === 'error') { showNotice(event.message); return; }
    if (event.sequence && event.sequence <= lastSequence) return;
    if (event.sequence) lastSequence = event.sequence;
    addActivity(event);
    const payload = event.payload || event;
    if (event.type === 'stage_started') {
      setAgentStage(payload.stage, 'running');
      showNotice(payload.message || '正在处理研究任务。');
    } else if (event.type === 'task_failed') {
      taskFinished = true;
      setThinking(false);
      setAgentStage(payload.stage, 'failed');
      document.querySelector('#report .status-pill').textContent = '研究失败';
      const labels = {
        model_configuration: '模型配置错误', tavily_search: 'Tavily 搜索失败',
        database_unavailable: '数据库不可用', redis_unavailable: 'Redis 不可用',
        task_timeout: '任务超时', unknown_error: '未知错误',
      };
      showNotice(`${labels[payload.error_code] || '研究失败'}：${payload.error || payload.message || ''}`);
      retryButton.hidden = false;
      cancelButton.hidden = true;
    } else if (event.type === 'task_retrying') {
      taskFinished = false;
      setThinking(true);
      document.querySelector('#progress-status').textContent = '等待自动重试';
      showNotice(payload.message || '遇到暂时故障，稍后自动重试。');
    } else if (event.type === 'task_retry_scheduled') {
      taskFinished = false;
      setThinking(true);
      retryButton.hidden = true;
      cancelButton.hidden = false;
      document.querySelector('#progress-status').textContent = '继续执行';
      showNotice(payload.message || '正在从失败步骤继续。');
    } else if (event.type === 'task_completed') {
      taskFinished = true;
      setThinking(false);
      setAgentStage('completed', 'completed');
      const sessionId = activeSessionId;
      const [response, historyResponse] = await Promise.all([
        fetch(`${API}/api/tasks/${taskId}/report`),
        fetch(`${API}/api/sessions/${sessionId}/messages`),
      ]);
      if (currentSocket !== socket || window.activeTaskId !== taskId) return;
      if (response.ok) {
        const report = await response.json();
        const messages = historyResponse.ok ? await historyResponse.json() : [];
        if (currentSocket !== socket || window.activeTaskId !== taskId) return;
        renderReport(report, messages);
      }
      showNotice('研究报告已生成。');
      cancelButton.hidden = true;
      const tasksResponse = await fetch(`${API}/api/sessions/${sessionId}/tasks`);
      if (tasksResponse.ok) renderTaskHistory(await tasksResponse.json());
    } else if (event.type === 'task_cancelled') {
      taskFinished = true;
      setThinking(false);
      retryButton.hidden = true;
      cancelButton.hidden = true;
      document.querySelector('#report .status-pill').textContent = '已取消';
      document.querySelector('#progress-status').textContent = '已取消';
      showNotice(payload.message || '研究任务已取消。');
    }
  };
  socket.onclose = () => {
    if (currentSocket !== socket || taskFinished || window.activeTaskId !== taskId) return;
    showNotice('实时连接已断开，正在重新连接并恢复进度…');
    reconnectTimer = setTimeout(() => connectEvents(taskId, lastSequence), 2000);
  };
}

retryButton.addEventListener('click', async () => {
  const taskId = window.activeTaskId;
  if (!taskId || retryButton.disabled) return;
  retryButton.disabled = true;
  retryButton.textContent = '正在安排…';
  try {
    const history = await fetch(`${API}/api/tasks/${taskId}/events`);
    if (!history.ok) throw new Error('无法读取任务进度');
    const events = await history.json();
    const after = events.reduce((latest, item) => Math.max(latest, item.sequence), 0);
    const response = await fetch(`${API}/api/tasks/${taskId}/retry`, {method: 'POST'});
    const task = await response.json();
    if (!response.ok) throw new Error(task.detail || '无法重新尝试任务');
    taskFinished = false;
    lastSequence = after;
    retryButton.hidden = true;
    activityList.replaceChildren();
    setThinking(true);
    document.querySelector('#report .status-pill').textContent = '正在继续';
    document.querySelector('#progress-status').textContent = '继续执行';
    showNotice('正在从失败步骤继续；之前已完成的步骤会沿用结果。');
    connectEvents(task.id, after);
  } catch (cause) {
    showNotice(cause.message || '重新尝试失败，请稍后再试。');
  } finally {
    retryButton.disabled = false;
    retryButton.textContent = '从失败步骤继续';
  }
});

cancelButton.addEventListener('click', async () => {
  if (!window.activeTaskId || cancelButton.disabled) return;
  cancelButton.disabled = true;
  cancelButton.textContent = '正在取消…';
  try {
    const response = await fetch(`${API}/api/tasks/${window.activeTaskId}/cancel`, {method: 'POST'});
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || '无法取消任务');
    taskFinished = true;
    setThinking(false);
    cancelButton.hidden = true;
    document.querySelector('#report .status-pill').textContent = '已取消';
    document.querySelector('#progress-status').textContent = '已取消';
    showNotice('研究任务已取消；正在进行的外部请求返回后会停止后续步骤。');
  } catch (cause) {
    showNotice(cause.message || '取消任务失败。');
  } finally {
    cancelButton.disabled = false;
    cancelButton.textContent = '取消研究';
  }
});

async function refreshSystemStatus() {
  try {
    const response = await fetch(`${API}/api/system/status`);
    if (!response.ok) throw new Error();
    const status = await response.json();
    const labels = [
      ['chat_model', '聊天模型', 'configured'],
      ['tavily', 'Tavily', 'configured'],
      ['embedding_model', '嵌入模型', 'configured'],
      ['postgres', 'PostgreSQL', 'healthy'],
      ['redis', 'Redis', 'healthy'],
    ];
    systemStatus.replaceChildren(...labels.map(([key, label, property]) => {
      const item = document.createElement('span');
      item.textContent = `${label}${status[key][property] ? (property === 'configured' ? '已配置' : '正常') : (property === 'configured' ? '未配置' : '不可用')}`;
      return item;
    }));
  } catch {
    systemStatus.textContent = '系统状态暂不可用';
  }
}

function renderTaskHistory(items) {
  taskHistory.replaceChildren();
  if (!items.length) return;
  const heading = document.createElement('strong');
  heading.textContent = '本会话研究版本';
  taskHistory.appendChild(heading);
  const labels = {succeeded: '已完成', failed: '失败', cancelled: '已取消', running: '进行中', pending: '排队中'};
  items.forEach((item, index) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'task-version';
    button.textContent = `研究 ${items.length - index} · ${labels[item.status] || item.status}`;
    button.disabled = item.status !== 'succeeded';
    button.addEventListener('click', async () => {
      const response = await fetch(`${API}/api/tasks/${item.id}/report`);
      if (!response.ok) return;
      window.activeTaskId = item.id;
      renderReport(await response.json());
      document.querySelector('#report .status-pill').textContent = `研究 ${items.length - index}`;
      taskHistory.querySelectorAll('button').forEach((entry) => entry.setAttribute('aria-pressed', String(entry === button)));
    });
    taskHistory.appendChild(button);
  });
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (form.querySelector('button[type="submit"]').disabled) return;
  const productIdea = idea.value.trim();
  if (!productIdea) { error.textContent = '请先填写你的产品想法。'; idea.focus(); return; }
  const button = form.querySelector('button[type="submit"]');
  const version = viewVersion;
  button.disabled = true; button.textContent = '正在创建研究…';
  error.textContent = '';
  try {
    if (!activeSessionId) {
      const created = await fetch(`${API}/api/sessions`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: productIdea.slice(0, 60) }),
      });
      if (!created.ok) throw new Error(`创建会话失败：HTTP ${created.status}`);
      const createdSession = await created.json();
      if (version !== viewVersion) { loadSessions(); return; }
      activeSessionId = createdSession.id;
      document.querySelector('#session-current').textContent = `当前会话 · ${productIdea.slice(0, 60)}`;
      loadSessions();
    }
    const sessionId = activeSessionId;
    button.textContent = '正在判断消息意图…';
    const intent = await classifyMessage(sessionId, productIdea);
    if (version !== viewVersion) return;
    if (intent === 'research') {
      await startResearch(sessionId, productIdea, market.value.trim(), version);
    } else {
      button.textContent = '正在回复…';
      await sendMessage(sessionId, productIdea, intent);
      if (version !== viewVersion) return;
      const history = await fetch(`${API}/api/sessions/${sessionId}/messages`);
      if (!history.ok) throw new Error('无法读取对话记录');
      const messages = await history.json();
      if (version !== viewVersion) return;
      if (window.activeTaskId && lastReportMarkdown) {
        const reportResponse = await fetch(`${API}/api/tasks/${window.activeTaskId}/report`);
        if (!reportResponse.ok) throw new Error('无法读取研究报告');
        const report = await reportResponse.json();
        if (version !== viewVersion) return;
        renderReport(report, messages);
      } else {
        renderReport({markdown: '', content: {}}, messages, true);
      }
      showNotice('消息已回复。');
    }
  } catch (cause) {
    error.textContent = cause.message;
    document.querySelector('#progress-intro').textContent = '无法连接后端服务，请确认 API 和 worker 已启动。';
  } finally { button.disabled = false; button.innerHTML = '发送 <span aria-hidden="true">↗</span>'; }
});

document.querySelectorAll('.export-list span').forEach((item) => item.remove());
loadSessions();
refreshSystemStatus();
setInterval(refreshSystemStatus, 30000);
