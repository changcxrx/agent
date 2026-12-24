const form = document.querySelector('#chat-form');
const input = document.querySelector('#input');
const send = document.querySelector('#send');
const messages = document.querySelector('#messages');
const welcome = document.querySelector('#welcome');
const notice = document.querySelector('#notice');

let pending = false;
let sessionId;
const live = {row: null, body: null, text: '', raf: 0};

function esc(text) {
  return String(text).replace(/[&<>"']/g, c =>
    ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}

function md(text) {
  if (window.marked && window.marked.parse) {
    try { return window.marked.parse(text, {breaks: true}); }
    catch (error) { console.warn('Markdown 渲染失败', error); }
  }
  return '<p>' + esc(text).replace(/\n/g, '<br>') + '</p>';
}

function addMessage(role, content, error = false) {
  document.querySelector('#welcome')?.remove();
  const row = document.createElement('div');
  row.className = 'message ' + role + (error ? ' error' : '');
  const avatar = document.createElement('div');
  avatar.className = 'avatar';
  avatar.textContent = role === 'user' ? '我' : '✳';
  const bubble = document.createElement('div');
  bubble.className = 'bubble md';
  if (role === 'assistant') bubble.innerHTML = md(content);
  else bubble.textContent = content;
  row.append(avatar, bubble);
  messages.append(row);
  messages.scrollTop = messages.scrollHeight;
  return row;
}

function tokenIn(text) {
  if (!live.row) {
    live.row = document.createElement('div');
    live.row.className = 'message assistant';
    live.row.innerHTML = '<div class="avatar">✳</div><div class="bubble md live-bubble"><span class="cursor"></span></div>';
    live.body = live.row.querySelector('.bubble');
    messages.append(live.row);
  }
  live.text += text;
  if (!live.raf) live.raf = requestAnimationFrame(flushLive);
}

function flushLive() {
  live.raf = 0;
  live.body.innerHTML = md(live.text) + '<span class="cursor"></span>';
  messages.scrollTop = messages.scrollHeight;
}

function finishLive() {
  if (live.raf) { cancelAnimationFrame(live.raf); live.raf = 0; }
  if (live.row) {
    live.body.innerHTML = md(live.text);
    live.row = live.body = null;
    live.text = '';
  }
}

async function readStream(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '', result;
  while (true) {
    const {done, value} = await reader.read();
    if (done) break;
    const lines = (buffer + decoder.decode(value, {stream: true})).split('\n');
    buffer = lines.pop();
    for (const line of lines) {
      const event = JSON.parse(line);
      if (event.error && !event.run) throw new Error(event.error);
      if (event.result) result = event.result;
      else onEvent(event);
    }
  }
  if (!result) throw new Error('连接中断，未收到最终回答');
  return result;
}

async function submitMessage(text) {
  if (!sessionId || pending || !text.trim()) return;
  text = text.trim();
  busy(true);
  notice.textContent = '';
  addMessage('user', text);
  input.value = '';
  input.style.height = 'auto';
  try {
    const response = await fetch('/api/chat/stream', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message: text, session_id: sessionId})
    });
    if (!response.ok) throw new Error('请求失败，请稍后重试。');
    const data = await readStream(response, event => {
      if (event.kind === 'token') tokenIn(event.text);
      else if (event.kind === 'context') pushContext(event);
      else if (event.run) updateRun(event);
    });
    finishLive();
    addMessage('assistant', data.reply);
    if (data.compressed) notice.textContent = '已自动压缩，原记录仍可回看';
    loadSessions();
    refreshPlan();
  } catch (error) {
    finishLive();
    live.text = '';
    addMessage('assistant', '请求失败：' + error.message, true);
  } finally {
    busy(false);
    send.disabled = false;
    input.disabled = false;
    input.focus();
  }
}
form.addEventListener('submit', event => {event.preventDefault(); submitMessage(input.value);});
input.addEventListener('keydown', event => {if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {event.preventDefault(); form.requestSubmit();}});
input.addEventListener('input', () => {input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 160) + 'px';});
document.querySelectorAll('[data-prompt]').forEach(button => button.addEventListener('click', () => submitMessage(button.dataset.prompt)));

const memoryDialog = document.querySelector('#memory-dialog');
const memoryContent = document.querySelector('#memory-content');
const memoryCount = document.querySelector('#memory-count');
const memoryStatus = document.querySelector('#memory-status');
let memoryVersion = '';
let memoryMax = 0;
function updateMemoryCount() {
  const count = Array.from(memoryContent.value).length;
  memoryCount.textContent = `${count} / ${memoryMax} 字符`;
  memoryCount.style.color = count > memoryMax ? '#a43e39' : '';
}
document.querySelector('#memory-open').addEventListener('click', async () => {
  try {
    const response = await fetch('/api/memory');
    if (!response.ok) throw new Error('无法读取长期记忆');
    const data = await response.json();
    memoryContent.value = data.content; memoryVersion = data.version; memoryMax = data.max_chars;
    memoryStatus.textContent = ''; updateMemoryCount(); memoryDialog.showModal();
  } catch (error) { alert(error.message); }
});
document.querySelector('#memory-close').addEventListener('click', () => memoryDialog.close());
memoryContent.addEventListener('input', updateMemoryCount);
document.querySelector('#memory-save').addEventListener('click', async () => {
  if (Array.from(memoryContent.value).length > memoryMax) {
    memoryStatus.textContent = '已超过最大长度，请手动删除部分内容后再保存。'; return;
  }
  try {
    const response = await fetch('/api/memory', {method:'PUT', headers:{'Content-Type':'application/json'}, body: JSON.stringify({content:memoryContent.value, version:memoryVersion})});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || '保存失败');
    memoryVersion = data.version; memoryStatus.textContent = '保存成功。';
  } catch (error) { memoryStatus.textContent = error.message; }
});

const sessionList = document.querySelector('#session-list');
const createButton = document.querySelector('#create');
const compactButton = document.querySelector('#compact');
const workspace = document.querySelector('#workspace');

document.querySelector('#ws-toggle').onclick = () => workspace.classList.toggle('open');

async function api(url, method='GET', body) {
  const response = await fetch(url, {method, cache:'no-store', body});
  const value = await response.json();
  if (!response.ok) throw Object.assign(new Error(value.detail || '请求失败'), {status:response.status});
  return value;
}

function busy(value) {
  pending = value;
  for (const el of [send, input, createButton, compactButton]) el.disabled = value;
}

async function loadSessions() {
  const list = await api('/api/sessions');
  sessionList.replaceChildren(...list.map(item => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'session-item' + (item.id === sessionId ? ' on' : '');
    button.textContent = item.title;
    button.onclick = () => { if (!pending && item.id !== sessionId) openSession(item.id); };
    return button;
  }));
  return list;
}

async function openSession(id, create=false) {
  busy(true);
  notice.textContent = '正在加载…';
  try {
    let list = await loadSessions();
    if (create || !list.length) {
      id = (await api('/api/sessions','POST')).id;
      list = await loadSessions();
    }
    if (!list.some(item => item.id === id)) id = list[0].id;
    let items;
    while (!items) {
      try {
        items = await api('/api/sessions/' + id);
      } catch (error) {
        if (error.status !== 409 || !error.message.includes('正在处理请求')) throw error;
        notice.textContent = '该会话仍在执行，结束后将自动载入记录…';
        await new Promise(resolve => setTimeout(resolve, 1500));
      }
    }
    sessionId = id;
    loadSessions();
    messages.replaceChildren(welcome);
    records.length = 0;
    runs.clear();
    resetPanels();
    notice.textContent = '';
    for (const item of items) {
      addMessage(item.role, item.content);
      for (const event of item.contexts || []) pushContext(event);
      for (const run of item.monitor || []) updateRun(run);
    }
    messages.scrollTop = messages.scrollHeight;
    refreshPlan();
  } catch (error) {
    notice.textContent = error.message;
  } finally {
    busy(false);
    if (!sessionId) send.disabled = compactButton.disabled = true;
  }
}
createButton.onclick = () => openSession(null,true);
compactButton.onclick = async () => {
  if (pending || !sessionId) return;
  busy(true);
  notice.textContent = '正在生成摘要…';
  try {
    const data = await api('/api/sessions/' + sessionId + '/compact','POST');
    for (const event of data.contexts || []) pushContext(event);
    notice.textContent = '已全量压缩，原记录仍可回看';
  } catch (error) {
    notice.textContent = error.message;
  } finally { busy(false); }
};

// ---- 工作区：主线计划 ----
const planBody = document.querySelector('#plan-body');
const planBadge = document.querySelector('#plan-badge');
const STATUS_CLASS = {'待开始': 'st-wait', '进行中': 'st-doing', '完成': 'st-done', '失败': 'st-bad', '异常': 'st-bad'};

async function refreshPlan() {
  let plan = null;
  try { plan = await api('/api/sessions/' + sessionId + '/plan'); } catch (error) { /* 会话可能刚切换 */ }
  renderPlan(plan);
}

function renderPlan(plan) {
  if (!plan) {
    planBody.className = 'ws-body ws-empty';
    planBody.textContent = '当前会话暂无活动计划';
    planBadge.textContent = '';
    return;
  }
  const done = plan.tasks.filter(t => t.status === '完成').length;
  planBadge.textContent = done + ' / ' + plan.tasks.length;
  planBody.className = 'ws-body';
  planBody.replaceChildren();
  const goal = document.createElement('div');
  goal.className = 'plan-goal';
  goal.textContent = plan.goal;
  planBody.append(goal);
  for (const task of plan.tasks) {
    const row = document.createElement('div');
    row.className = 'plan-row';
    const chip = document.createElement('span');
    chip.className = 'st ' + (STATUS_CLASS[task.status] || 'st-wait');
    chip.textContent = task.status;
    const name = document.createElement('div');
    name.className = 'plan-name';
    name.textContent = task.name;
    const desc = document.createElement('div');
    desc.className = 'plan-desc';
    desc.textContent = task.description;
    name.append(desc);
    row.append(chip, name);
    planBody.append(row);
  }
}

// ---- 工作区：执行活动 ----
const activityBody = document.querySelector('#activity-body');
const activityBadge = document.querySelector('#activity-badge');
const runs = new Map();

function resetPanels() {
  planBody.className = 'ws-body ws-empty';
  planBody.textContent = '当前会话暂无活动计划';
  planBadge.textContent = '';
  activityBody.replaceChildren();
  activityBody.className = 'ws-body ws-empty';
  activityBody.textContent = '发送消息后显示执行过程';
  activityBadge.textContent = '';
  records.length = 0;
  contextBody.className = 'ws-body ws-empty';
  contextBody.textContent = '发送消息后显示 token 构成';
}

function fmtTokens(n) { return Number(n || 0).toLocaleString(); }

function updateRun(event) {
  let run = runs.get(event.run);
  if (!run) {
    activityBody.classList.remove('ws-empty');
    const card = document.createElement('article');
    card.className = 'run';
    card.innerHTML = '<header><b></b><strong></strong></header><div class="run-prompt"></div>' +
      '<div class="run-metrics"></div><div class="run-tools"></div>';
    activityBody.append(card);
    run = {card, el: {}};
    runs.set(event.run, run);
  }
  const el = run.el;
  const main = !event.agent_id;
  if (run.main === undefined) {
    run.main = main;
    run.index = Array.from(runs.values()).filter(r => r !== run && r.main === main).length + 1;
  }
  run.card.querySelector('b').textContent = main ? '主任务' : '委派 ' + String(run.index).padStart(2,'0');
  run.card.querySelector('header strong').textContent = event.state + (event.error ? ' · ' + event.error : '');
  run.card.dataset.phase = !event.done ? 'live' : (event.state === '完成' ? 'ok' : 'warn');
  const prompt = run.card.querySelector('.run-prompt');
  prompt.textContent = event.prompt || '';
  prompt.title = event.prompt || '';
  run.card.querySelector('.run-metrics').textContent =
    '第 ' + event.step + (event.limit ? ' / ' + event.limit : '') + ' 步 · ' +
    (event.estimated ? '约 ' : '') + fmtTokens(event.inputs + event.outputs) + ' Tokens（输入 ' +
    fmtTokens(event.inputs) + ' / 输出 ' + fmtTokens(event.outputs) + '）';
  run.card.querySelector('.run-tools').textContent = (event.tools || []).map(t =>
    '第 ' + t.step + ' 步 · ' + t.name + ' · ' + t.status).join('\n') || '暂无工具调用';
  run.eventDone = !!event.done;
  const active = Array.from(runs.values()).filter(r => !r.eventDone).length;
  activityBadge.textContent = active ? '执行中 ' + active : runs.size + ' 项';
}

// ---- 工作区：上下文用量 ----
const contextBody = document.querySelector('#context-body');
const records = [];
const CTX_COLORS = ['#c96442','#15765d','#cf8038','#5384cc','#b6609a','#849241','#72658c','#439dac','#996c46','#555b73','#9f91d2'];

function pushContext(event) {
  if (!records.length) contextBody.classList.remove('ws-empty');
  records.push(event);
  renderContext(event);
}

function renderContext(event) {
  contextBody.replaceChildren();
  contextBody.className = 'ws-body ctx-view';
  const label = document.createElement('div');
  label.className = 'ctx-meta';
  const agent = event.agent_id ? '子智能体 ' + event.agent_id.slice(0,8) + ' · 步骤 ' + event.step : '主智能体';
  label.textContent = (records.length + ' · ' + agent + ' · ' +
    (event.mode === 'summary' ? '生成摘要' : event.mode === 'manual' ? '手动压缩' : '模型请求')) +
    ' · ' + fmtTokens(event.total) + ' Tokens（' + (100*event.total/event.window).toFixed(1) + '%）';
  contextBody.append(label);

  const meter = document.createElement('div');
  meter.className = 'ctx-meter';
  const entries = Object.entries(event.parts).filter(([,n])=>n).sort((a,b)=>b[1]-a[1]);
  entries.forEach(([key,n],i)=>{
    const segment = document.createElement('i');
    segment.style.background = CTX_COLORS[i%CTX_COLORS.length];
    segment.style.width = (100*n/event.window)+'%';
    meter.append(segment);
  });
  contextBody.append(meter);

  const line = (cls, left, right) => {
    const div = document.createElement('div');
    div.className = 'ctx-line ' + cls;
    const l = document.createElement('span'); l.textContent = left;
    const r = document.createElement('span'); r.textContent = right;
    div.append(l, r);
    contextBody.append(div);
    return div;
  };
  const report = event.report;
  const delta = n => n < 0 ? '增加 '+fmtTokens(-n) : '释放 '+fmtTokens(n);
  line('ctx-strong','预计输入 '+fmtTokens(event.total)+' / '+fmtTokens(event.window),(100*event.total/event.window).toFixed(1)+'%');
  entries.forEach(([key,n],i)=>{
    line('ctx-part', key, fmtTokens(n)).style.setProperty('--dot', CTX_COLORS[i%CTX_COLORS.length]);
  });
  if (event.mode !== 'summary') {
    const triggered = 'duplicates' in report || 'summary' in report;
    line('ctx-strong', event.mode === 'manual' ? '手动压缩' : '触发阈值 '+fmtTokens(report.trigger),
         triggered ? '净'+delta(report.initial-event.total) : '未触发压缩');
    line('ctx-muted','外置预处理（单独统计）', delta(event.external));
    let before = report.initial;
    for (const [key,label2] of Object.entries({duplicates:'重复结果',duplicates_and_errors:'失败结果',micro:'微压缩',summary:'全量摘要'})) {
      if (!(key in report)) continue;
      line('ctx-line','',label2+'：'+fmtTokens(before)+' → '+fmtTokens(report[key])+' · '+delta(before-report[key]));
      before = report[key];
    }
  }
  line('ctx-muted','本地分词估算，非计费用量','');
}

loadSessions().then(async list => {
  if (list.length) openSession(localStorage.getItem('my-agent-session') || list[0].id);
  else openSession(null, true);
}).catch(error => { notice.textContent = error.message; });
