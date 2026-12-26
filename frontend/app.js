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

function finishLive(finalText = null) {
  if (live.raf) { cancelAnimationFrame(live.raf); live.raf = 0; }
  if (live.row) {
    live.body.innerHTML = md(finalText === null ? live.text : finalText);
    const row = live.row;
    live.row = live.body = null;
    live.text = '';
    return row;
  }
  return null;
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

const flowPause = document.querySelector('#flow-pause');
const flowResume = document.querySelector('#flow-resume');
const flowEnd = document.querySelector('#flow-end');
const flowStep = document.querySelector('#flow-step');
const flowBadge = document.querySelector('#flow-status');
let checkpoint = null;
const nodeNames = {begin:'载入任务', think:'模型决策', gate:'工具调用前', act:'执行工具',
                   respond:'核对答案', limit_hit:'步数上限', closed:'收尾'};
function renderFlow(info) {
  const labels = {paused:'已暂停', interrupted:'可恢复', completed:'已完成',
                  uncertain:'结果待核对', abandoned:'已结束', limited:'步数上限', empty:'待开始'};
  checkpoint = info.resumable ? info.checkpoint_id : null;
  flowBadge.textContent = labels[info.status] || '待开始';
  const parts = [];
  if (info.limit) parts.push('第 ' + info.step + ' / ' + info.limit + ' 步');
  if (info.next?.length) parts.push('恢复节点 ' + (nodeNames[info.next[0]] || info.next[0]));
  if (info.tools?.length) parts.push('涉及工具 ' + info.tools.join('、'));
  if (info.checkpoint_id) parts.push('检查点 ' + info.checkpoint_id.slice(0,8));
  flowStep.textContent = parts.join(' · ') || '发送消息后显示执行节点';
  flowStep.title = info.checkpoint_id || '';
  document.querySelector('#flow-option').hidden = Boolean(checkpoint);
  document.querySelector('#flow-actions').hidden = !checkpoint;
  if (checkpoint) notice.textContent = '本轮尚未结束，请在执行流程中继续或结束。';
}
async function refreshFlow() {
  const id = sessionId;
  try {
    const info = await api('/api/sessions/' + id + '/workflow');
    if (id === sessionId) renderFlow(info);
  } catch {
    if (id === sessionId) flowBadge.textContent = '刷新重试';
  }
}
flowResume.onclick = () => submitMessage('', checkpoint);
flowEnd.onclick = async () => {
  if (pending || !checkpoint || !confirm('结束本轮并保留已有记录？已执行的操作不会撤销。')) return;
  busy(true);
  try {
    const response = await fetch('/api/sessions/' + sessionId + '/abandon', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({checkpoint_id:checkpoint})
    });
    if (!response.ok) throw new Error((await response.json()).detail);
    renderFlow(await response.json());
    notice.textContent = '本轮已结束，历史已保留';
  } catch (error) { notice.textContent = error.message; await refreshFlow(); }
  finally { busy(false); }
};

async function submitMessage(text, resume=null) {
  if (!sessionId || pending || (!resume && (!text.trim() || checkpoint))) return;
  text = text.trim();
  busy(true);
  notice.textContent = '';
  flowBadge.textContent = '运行中';
  if (!resume) addMessage('user', text);
  input.value = '';
  resizeComposer();
  try {
    const response = await fetch('/api/chat/stream', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(resume ? {session_id:sessionId, resume}
                                : {message:text, session_id:sessionId, pause_before_tools:flowPause.checked})
    });
    if (!response.ok) throw new Error('请求失败，请稍后重试。');
    const data = await readStream(response, event => {
      if (event.workflow_node && !event.agent_id) {
        flowStep.textContent = '第 ' + event.step + ' / ' + event.limit + ' 步 · ' + nodeNames[event.workflow_node];
      }
      if (event.kind === 'token') tokenIn(event.text);
      else if (event.kind === 'context') pushContext(event);
      else if (event.kind === 'board') renderBoard(event.tasks);
      else if (event.kind === 'mail') renderMail(event.messages);
      else if (event.kind === 'members') renderMembers(event.members);
      else if (event.run) updateRun(event);
    });
    const completedRow = finishLive(data.reply);
    if (data.reply !== null && !completedRow) addMessage('assistant', data.reply);
    if (data.compressed) notice.textContent = '已自动压缩，原记录仍可回看';
    loadSessions();
    refreshPlan();
  } catch (error) {
    finishLive();
    live.text = '';
    addMessage('assistant', '请求失败：' + error.message, true);
  } finally {
    refreshMembers();
    refreshMail();
    refreshBoard();
    await refreshFlow();
    busy(false);
    if (checkpoint) workspace.classList.add('open');
    else input.focus();
  }
}
form.addEventListener('submit', event => {event.preventDefault();
  if (!commands.hidden || input.value.toLowerCase() === '/compact' || input.value === '/全量压缩') {
    compactButton.click();
    return;
  }
  submitMessage(input.value);});
input.addEventListener('keydown', event => {if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {event.preventDefault(); form.requestSubmit();}});
function resizeComposer() {
  const top = input.scrollTop;
  input.style.overflowY = 'hidden';
  input.style.height = 'auto';
  const border = input.offsetHeight - input.clientHeight;
  input.style.height = (input.scrollHeight + border) + 'px';
  if (input.scrollHeight > input.clientHeight) {
    input.style.overflowY = 'auto';
    input.scrollTop = top;
  }
}
input.addEventListener('input', resizeComposer);
let composerWidth;
new ResizeObserver(([entry]) => {
  if (entry.contentRect.width === composerWidth) return;
  composerWidth = entry.contentRect.width;
  resizeComposer();
}).observe(form);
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

const sidebar = document.querySelector('#sidebar');
const sideToggle = document.querySelector('#sidebar-toggle');
function showSidebar(show) {
  sidebar.hidden = !show;
  sideToggle.setAttribute('aria-expanded', String(show));
}
const narrow = matchMedia('(max-width: 640px)');
showSidebar(!narrow.matches);
narrow.onchange = () => showSidebar(!narrow.matches);
sideToggle.onclick = () => showSidebar(sidebar.hidden);
document.querySelector('#ws-toggle').onclick = () => workspace.classList.toggle('open');

async function api(url, method='GET', body) {
  const response = await fetch(url, {method, cache:'no-store', body});
  const value = await response.json();
  if (!response.ok) throw Object.assign(new Error(value.detail || '请求失败'), {status:response.status});
  return value;
}

function busy(value) {
  pending = value;
  if (value) commands.hidden = true;
  for (const el of [send, input, compactButton]) el.disabled = value || Boolean(checkpoint);
  for (const el of [createButton, flowPause, flowResume, flowEnd]) el.disabled = value;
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
    if (narrow.matches) showSidebar(false);
    loadSessions();
    messages.replaceChildren(welcome);
    records.length = 0;
    runs.clear();
    resetPanels();
    renderFlow({});
    flowPause.checked = false;
    renderBoard([]);
    refreshBoard();
    renderMail([]);
    refreshMail();
    renderMembers([]);
    refreshMembers();
    notice.textContent = '';
    await refreshFlow();
    if (checkpoint) workspace.classList.add('open');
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
const commands = document.querySelector('#commands');
function showCommands() {
  const value = input.value.toLowerCase();
  commands.hidden = input.disabled || !value.startsWith('/') ||
    !['/compact', '/全量压缩'].some(name => name.startsWith(value));
}
input.addEventListener('input', showCommands);
input.addEventListener('click', showCommands);
form.addEventListener('keydown', event => {
  if (event.isComposing || commands.hidden) return;
  if (event.key === 'Escape') {
    event.preventDefault();
    commands.hidden = true;
    input.focus();
  } else if (['ArrowDown','ArrowUp'].includes(event.key)) {
    event.preventDefault();
    (event.target === input ? compactButton : input).focus();
  }
});
document.addEventListener('pointerdown', event => {
  if (!form.contains(event.target)) commands.hidden = true;
});
form.addEventListener('focusout', event => {
  if (event.relatedTarget && !form.contains(event.relatedTarget)) commands.hidden = true;
});
compactButton.onclick = async () => {
  if (pending || !sessionId || checkpoint) return;
  commands.hidden = true;
  input.value = '';
  resizeComposer();
  if (pending || !sessionId) return;
  busy(true);
  notice.textContent = '正在生成摘要…';
  try {
    const data = await api('/api/sessions/' + sessionId + '/compact','POST');
    for (const event of data.contexts || []) pushContext(event);
    notice.textContent = '已全量压缩，原记录仍可回看';
  } catch (error) {
    notice.textContent = error.message;
  } finally { busy(false); input.focus(); }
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

let boardVersion = 0;
async function refreshBoard() {
  const id = sessionId, version = ++boardVersion;
  if (!id) return;
  try {
    const tasks = await api('/api/sessions/' + id + '/board');
    if (id === sessionId && version === boardVersion) renderBoard(tasks);
  } catch {
    if (version === boardVersion) document.querySelector('#board-count').textContent = '同步失败';
  }
}

function renderBoard(tasks) {
  boardVersion++;
  const box = document.querySelector('#board');
  const open = new Set(Array.from(box.querySelectorAll('details[open]'), el => el.dataset.id));
  const done = tasks.filter(t => t.status === 'completed').length;
  document.querySelector('#board-count').textContent = tasks.length ? done + ' / ' + tasks.length + ' 完成' : '';
  box.replaceChildren();
  box.classList.toggle('ws-empty', !tasks.length);
  if (!tasks.length) box.textContent = '暂无团队任务';
  const labels = {completed:'已完成', in_progress:'执行中', failed:'失败'};
  const ids = list => list.map(i => '#' + i).join('、');
  const sorted = [...tasks].sort((a,b) => Number(a.status === 'completed') - Number(b.status === 'completed'));
  for (const t of sorted) {
    const row = document.createElement('details');
    row.dataset.id = String(t.task_id);
    row.open = open.has(row.dataset.id);
    row.dataset.state = t.blocked_by.length ? 'blocked' : t.status;
    const head = document.createElement('summary');
    head.textContent = '#' + t.task_id + ' ' + t.title;
    const info = document.createElement('small');
    const owner = t.owner === '@lead' ? '主智能体' : t.owner || '未指派';
    const state = labels[t.status] || (t.ready ? (t.owner ? '待领取' : '开放领取') : '等待 ' + ids(t.blocked_by));
    info.textContent = state + ' · ' + owner + ' · v' + t.revision;
    head.append(info);
    row.append(head);
    const lines = [t.description];
    if (t.depends_on.length) lines.push('前置任务 ' + ids(t.depends_on));
    if (t.result) lines.push((t.status === 'failed' ? '失败原因 ' : '成果 ') + t.result);
    for (const line of lines) {
      const p = document.createElement('p');
      p.textContent = line;
      row.append(p);
    }
    box.append(row);
  }
}

let mailVersion = 0;
async function refreshMail() {
  const id = sessionId, version = ++mailVersion;
  if (!id) return;
  try {
    const list = await api('/api/sessions/' + id + '/mail');
    if (id === sessionId && version === mailVersion) renderMail(list);
  } catch {
    if (version === mailVersion) document.querySelector('#mail-count').textContent = '同步失败';
  }
}

function renderMail(list) {
  mailVersion++;
  const box = document.querySelector('#team-mail');
  const label = document.querySelector('#mail-count');
  const expanded = new Set(Array.from(box.querySelectorAll('details[open]'), item => item.dataset.id));
  label.textContent = list.length ? '最近 ' + list.length + ' 条' : '';
  box.classList.toggle('ws-empty', !list.length);
  box.replaceChildren();
  if (!list.length) box.textContent = '暂无团队消息';
  const name = s => s === '@lead' ? '主智能体' : s === '@board' ? '任务看板' : s;
  for (const m of list) {
    const row = document.createElement('details');
    row.dataset.id = m.message_id;
    row.open = expanded.has(m.message_id);
    const head = document.createElement('summary');
    const status = document.createElement('span');
    status.textContent = m.delivered_at ? '已入上下文' : '待投递';
    status.title = '进入上下文不代表任务已完成';
    head.append(name(m.sender) + ' → ' + name(m.recipient), status);
    const body = document.createElement('p');
    body.textContent = m.body;
    const stamp = document.createElement('small');
    stamp.textContent = new Date(m.created_at).toLocaleString() + ' · ' + m.message_id.slice(0,8);
    stamp.title = m.message_id;
    row.append(head, body, stamp);
    box.append(row);
  }
}

const memberStates = {idle:'空闲', queued:'排队中', running:'执行中', failed:'失败',
                      interrupted:'已中断', stopped:'已关闭'};
let memberVersion = 0;
async function refreshMembers() {
  const id = sessionId, version = ++memberVersion;
  if (!id) return;
  try {
    const list = await api('/api/sessions/' + id + '/members');
    if (id === sessionId && version === memberVersion) renderMembers(list);
  } catch {
    if (version === memberVersion) document.querySelector('#members').textContent = '成员状态加载失败';
  }
}

function renderMembers(list) {
  memberVersion++;
  const box = document.querySelector('#members');
  const active = list.filter(m => m.status !== 'stopped');
  document.querySelector('#members-count').textContent = active.length + ' / 5';
  box.replaceChildren();
  box.classList.toggle('ws-empty', !list.length);
  if (!list.length) box.textContent = '暂无后台成员';
  for (const member of [...active, ...list.filter(m => m.status === 'stopped')]) {
    const row = document.createElement('div');
    row.className = 'team-member';
    row.dataset.state = member.status;
    row.innerHTML = '<b></b><span></span><small></small>';
    row.querySelector('b').textContent = member.name;
    row.querySelector('span').textContent = memberStates[member.status] || member.status;
    row.querySelector('small').textContent = member.role + ' · ' + member.runs + ' 次 · ' + member.agent_id.slice(0,8);
    row.title = 'agent_id ' + member.agent_id + (member.job_id ? ' · job_id ' + member.job_id : '');
    box.append(row);
  }
}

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

const modeNames = {isolated:'独立 · Isolated', selective:'部分继承 · Selective', fork:'全量继承 · Fork'};

function updateRun(event) {
  let run = runs.get(event.run);
  if (!run) {
    if (!runs.size) activityBody.replaceChildren();
    activityBody.classList.remove('ws-empty');
    const card = document.createElement('article');
    card.className = 'run';
    card.innerHTML = '<header><b></b><strong></strong></header><div class="run-mode" hidden></div><div class="run-prompt"></div>' +
      '<div class="run-metrics"></div><div class="run-tools"></div>';
    activityBody.append(card);
    run = {card, el: {}};
    runs.set(event.run, run);
  }
  const el = run.el;
  const main = !event.agent_id && !event.context_mode;
  if (run.main === undefined) {
    run.main = main;
    run.index = Array.from(runs.values()).filter(r => r !== run && r.main === main).length + 1;
  }
  run.card.querySelector('b').textContent = main ? '主任务' : (event.background ? '后台委派 ' : '委派 ') + String(run.index).padStart(2,'0');
  if (event.member_name) run.card.querySelector('b').textContent += ' · ' + event.member_name;
  run.card.querySelector('header strong').textContent = event.state + (event.error ? ' · ' + event.error : '');
  run.card.dataset.phase = !event.done ? 'live' : (event.state === '完成' ? 'ok' : 'warn');
  const mode = run.card.querySelector('.run-mode');
  mode.hidden = main;
  if (!main) {
    const label = modeNames[event.context_mode] || '独立 · Isolated（旧记录）';
    mode.textContent = event.resumed ? '恢复原分支 · ' + label + ' · 未追加背景' : label +
      (event.inherited_tokens != null ? ' · 新增背景约 ' + fmtTokens(event.inherited_tokens) + ' Tokens' : '');
    mode.dataset.mode = event.context_mode || 'isolated';
    mode.title = event.agent_id || '等待分配 ID';
    if (event.background && event.agent_id) mode.textContent += ' · ID ' + event.agent_id.slice(0,8);
  }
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
