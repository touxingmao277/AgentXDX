const API = '';
const form = document.querySelector('#research-form');
const idea = document.querySelector('#idea');
const market = document.querySelector('#market');
const count = document.querySelector('#count');
const error = document.querySelector('#error');
let activeSessionId = localStorage.getItem('research-session-id');
let lastReportMarkdown = '';
let socket;
let lastSequence = 0;
let reconnectTimer;
let taskFinished = false;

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

function renderReport(report) {
  lastReportMarkdown = report.markdown || '';
  const content = report.content || {};
  const card = document.querySelector('#report');
  card.querySelector('.status-pill').textContent = '研究完成';
  const empty = card.querySelector('.empty-report');
  empty.replaceChildren();
  const heading = document.createElement('h4');
  heading.textContent = content.idea ? `调研结果：${content.idea}` : '竞品调研报告';
  empty.appendChild(heading);
  const intro = document.createElement('p');
  intro.textContent = `竞品 ${content.competitors?.length || 0} 款 · 来源 ${content.sources?.length || 0} 条`;
  empty.appendChild(intro);
  const article = document.createElement('article');
  article.className = 'report-markdown';
  // 搜索资料和模型输出不可信，渲染 Markdown 后必须过滤 HTML 和危险链接。
  article.innerHTML = DOMPurify.sanitize(marked.parse(lastReportMarkdown), {
    FORBID_TAGS: ['img', 'style', 'iframe', 'form'],
  });
  article.querySelectorAll('a').forEach((link) => {
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
  });
  empty.appendChild(article);
  const actions = document.createElement('div');
  actions.className = 'report-actions';
  for (const [label, format] of [['复制报告', 'copy'], ['下载 MD', 'md'], ['下载 PDF', 'pdf'], ['下载 Word', 'docx']]) {
    const button = document.createElement('button');
    button.type = 'button'; button.className = format === 'copy' ? 'primary' : 'export-button';
    button.textContent = label;
    button.addEventListener('click', () => format === 'copy' ? copyReport() : downloadReport(format));
    actions.appendChild(button);
  }
  empty.appendChild(actions);
  const followUp = document.createElement('form');
  followUp.className = 'follow-up';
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
  followUp.append(label, input, button, answer);
  followUp.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!input.value.trim()) { answer.textContent = '请先填写问题。'; return; }
    button.disabled = true; answer.textContent = '正在思考…';
    try {
      const response = await fetch(`${API}/api/sessions/${activeSessionId}/messages`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content: input.value.trim() }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || `请求失败：HTTP ${response.status}`);
      answer.textContent = `${result.answer}\n\n${result.memory_status}`;
    } catch (cause) { answer.textContent = cause.message; }
    finally { button.disabled = false; }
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

async function restoreSession() {
  if (!activeSessionId) return;
  try {
    const response = await fetch(`${API}/api/sessions/${activeSessionId}`);
    if (!response.ok) { localStorage.removeItem('research-session-id'); activeSessionId = null; return; }
    const tasks = await fetch(`${API}/api/sessions/${activeSessionId}/tasks`);
    if (!tasks.ok) return;
    const items = await tasks.json();
    const running = items.find((item) => item.status === 'pending' || item.status === 'running');
    if (running) {
      window.activeTaskId = running.id;
      taskFinished = false;
      lastSequence = 0;
      document.querySelector('#report .status-pill').textContent = '正在研究';
      showNotice('正在恢复研究进度…');
      connectEvents(running.id);
      return;
    }
    const completed = items.find((item) => item.status === 'succeeded');
    if (completed) {
      window.activeTaskId = completed.id;
      const report = await fetch(`${API}/api/tasks/${completed.id}/report`).then((res) => res.json());
      renderReport(report);
      document.querySelector('#progress-intro').textContent = '已恢复最近一份研究报告。';
      setAgentStage('completed', 'completed');
    }
  } catch (cause) { showNotice(`恢复会话失败：${cause.message}`); }
}

function connectEvents(taskId) {
  clearTimeout(reconnectTimer);
  socket?.close();
  const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
  socket = new WebSocket(`${scheme}//${location.host}${API}/api/tasks/${taskId}/events/ws`);
  const currentSocket = socket;
  socket.onmessage = async ({ data }) => {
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
      setAgentStage(payload.stage, 'failed');
      document.querySelector('#report .status-pill').textContent = '研究失败';
      showNotice(payload.error || payload.message || '研究任务失败。');
    } else if (event.type === 'task_completed') {
      taskFinished = true;
      setAgentStage('completed', 'completed');
      const response = await fetch(`${API}/api/tasks/${taskId}/report`);
      if (response.ok) renderReport(await response.json());
      showNotice('研究报告已生成。');
    }
  };
  socket.onclose = () => {
    if (currentSocket !== socket || taskFinished || window.activeTaskId !== taskId) return;
    showNotice('实时连接已断开，正在重新连接并恢复进度…');
    reconnectTimer = setTimeout(() => connectEvents(taskId), 2000);
  };
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const productIdea = idea.value.trim();
  if (!productIdea) { error.textContent = '请先填写你的产品想法。'; idea.focus(); return; }
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true; button.textContent = '正在创建研究…';
  error.textContent = '';
  try {
    if (!activeSessionId) {
      const created = await fetch(`${API}/api/sessions`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: productIdea.slice(0, 60) }),
      });
      if (!created.ok) throw new Error(`创建会话失败：HTTP ${created.status}`);
      activeSessionId = (await created.json()).id;
      localStorage.setItem('research-session-id', activeSessionId);
    }
    const response = await fetch(`${API}/api/sessions/${activeSessionId}/tasks`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ idea: productIdea, target_market: market.value.trim() }),
    });
    if (!response.ok) throw new Error((await response.json()).detail || `创建任务失败：HTTP ${response.status}`);
    const task = await response.json();
    window.activeTaskId = task.id;
    lastSequence = 0;
    taskFinished = false;
    activityList.replaceChildren();
    document.querySelector('#report .status-pill').textContent = '正在研究';
    document.querySelector('#progress-intro').textContent = '任务已进入后台队列，正在连接实时进度。';
    document.querySelector('#progress-status').textContent = '排队中';
    connectEvents(task.id);
    document.querySelector('.progress-card').scrollIntoView({ behavior: 'smooth', block: 'center' });
  } catch (cause) {
    error.textContent = cause.message;
    document.querySelector('#progress-intro').textContent = '无法连接后端服务，请确认 API 和 worker 已启动。';
  } finally { button.disabled = false; button.innerHTML = '开始竞品研究 <span aria-hidden="true">↗</span>'; }
});

document.querySelectorAll('.export-list span').forEach((item) => item.remove());
restoreSession();
