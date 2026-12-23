const form = document.querySelector('#chat-form');
const input = document.querySelector('#input');
const send = document.querySelector('#send');
const messages = document.querySelector('#messages');

let pending = false;

function addMessage(role, content, error = false) {
  document.querySelector('#welcome')?.remove();
  const row = document.createElement('div');
  row.className = 'message ' + role + (error ? ' error' : '');
  const avatar = document.createElement('div');
  avatar.className = 'avatar';
  avatar.textContent = role === 'user' ? '我' : '✳';
  const bubble = document.createElement('div');
  bubble.className = 'bubble';
  bubble.textContent = content;
  row.append(avatar, bubble);
  messages.append(row);
  messages.scrollTop = messages.scrollHeight;
  return row;
}
async function submitMessage(text) {
  if (!sessionId || pending || !text.trim()) return;
  text = text.trim();
  busy(true);
  notice.textContent = '';
  send.disabled = true;
  input.disabled = true;
  const userRow = addMessage('user', text);
  input.value = '';
  input.style.height = 'auto';
  const waiting = addMessage('assistant', '正在思考…');
  const monitor = createMonitor(waiting);
  try {
    const response = await fetch('/api/chat/stream', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message: text, session_id: sessionId})
    });
    if (!response.ok) throw new Error('请求失败，请稍后重试。');
    const data = await readStream(response, e => e.kind === 'context' ? addContext(userRow, e, true) : monitor.update(e));
    waiting.remove();
    addMessage('assistant', data.reply);
    if (data.compressed) notice.textContent = '已自动压缩，原记录仍可回看';
    if (messages.querySelectorAll('.user').length === 1)
      chooser.selectedOptions[0].text = text.slice(0,24) + ' · ' + sessionId.slice(0,6);
  } catch (error) {
    waiting.remove();
    addMessage('assistant', '请求失败：' + error.message, true);
  } finally {
    monitor.stop();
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

const chooser = document.querySelector('#sessions');
const createButton = document.querySelector('#create');
const compactButton = document.querySelector('#compact');
const notice = document.querySelector('#notice');
const welcome = document.querySelector('#welcome');
let sessionId;

async function api(url, method='GET') {
  const response = await fetch(url, {method, cache:'no-store'});
  const value = await response.json();
  if (!response.ok) throw Object.assign(new Error(value.detail || '请求失败'), {status:response.status});
  return value;
}

function busy(value) {
  pending = value;
  for (const el of [send,input,chooser,createButton,compactButton]) el.disabled = value;
}

async function openSession(id, create=false) {
  busy(true);
  notice.textContent = '正在加载…';
  try {
    let list = await api('/api/sessions');
    if (create || !list.length) {
      id = (await api('/api/sessions','POST')).id;
      list = await api('/api/sessions');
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
    chooser.replaceChildren(...list.map(item => new Option(item.title + ' · ' + item.id.slice(0,6),item.id)));
    chooser.value = sessionId = id;
    localStorage.setItem('my-agent-session',id);
    messages.replaceChildren(welcome);
    for (const item of items) {
      const row = addMessage(item.role,item.content);
      if (item.monitor?.length) {
        const monitor = createMonitor(null, row);
        item.monitor.forEach(monitor.update);
        monitor.stop();
      }
      for (const e of item.contexts || []) addContext(row, e, false);
    }
    messages.scrollTop = messages.scrollHeight;
    notice.textContent = '';
  } catch (error) {
    chooser.value = sessionId || '';
    notice.textContent = error.message;
  } finally {
    busy(false);
    if (!sessionId) send.disabled = compactButton.disabled = true;
  }
}
createButton.onclick = () => openSession(null,true);
chooser.onchange = () => openSession(chooser.value);
compactButton.onclick = async () => {
  if (pending || !sessionId) return;
  busy(true);
  notice.textContent = '正在生成摘要…';
  try {
    const data = await api('/api/sessions/' + sessionId + '/compact','POST');
    const row = [...messages.querySelectorAll('.message.user')].at(-1);
    if (row) for (const e of data.contexts || []) addContext(row, e, true);
    notice.textContent = '已全量压缩，原记录仍可回看';
  } catch (error) {
    notice.textContent = error.message;
  } finally { busy(false); }
};
openSession(localStorage.getItem('my-agent-session'));

async function readStream(response, update) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '', result;
  while (true) {
    const {done, value} = await reader.read();
    if (done) break;
    const lines = (buffer + value).split('\n');
    buffer = lines.pop();
    for (const line of lines) {
      const event = JSON.parse(line);
      if (event.error) throw new Error(event.error);
      if (event.result) result = event.result;
      else update(event);
    }
  }
  if (!result) throw new Error('连接中断，未收到最终回答');
  return result;
}

function createMonitor(waiting, historyRow) {
  const panel = document.createElement('details');
  panel.className = 'monitor';
  panel.open = !historyRow;
  panel.innerHTML = '<summary>子智能体监控 <span></span></summary><div class="runs"></div>';
  const rows = new Map();
  let origin, timer;
  function draw() {
    let active = 0, queued = 0, total = 0, estimated = false;
    const now = Math.max(...Array.from(rows.values(), r =>
      r.event.at + (r.event.done ? 0 : (performance.now() - r.received) / 1000)));
    for (const r of rows.values()) {
      const e = r.event;
      if (!e.done) e.state === '排队中' ? queued++ : active++;
      total += e.inputs + e.outputs;
      estimated ||= e.estimated;
      const end = e.done ? e.at : now;
      const range = Math.max(now - origin, 0.001);
      r.bar.style.marginLeft = 100 * ((r.start ?? end) - origin) / range + '%';
      r.bar.style.width = 100 * (end - (r.start ?? end)) / range + '%';
      r.time.textContent = r.start == null ? '等待 ' + (end-r.queued).toFixed(1)+'s' :
        '+' + (r.start-origin).toFixed(1) + 's 开始 · 用时 ' + (end-r.start).toFixed(1)+'s';
    }
    panel.querySelector('summary span').textContent =
      '执行中 ' + active + ' · 排队 ' + queued + ' · 已结束 ' + (rows.size-active-queued) +
      ' · ' + (estimated ? '约 ' : '') + total.toLocaleString() + ' Tokens';
    if (waiting?.isConnected) waiting.querySelector('.bubble').textContent =
      active || queued ? '等待子智能体返回…' : '主智能体正在处理结果…';
  }
  function update(e) {
    const follow = messages.scrollHeight - messages.scrollTop - messages.clientHeight < 90;
    if (!rows.size) {
      if (historyRow) historyRow.after(panel);
      else waiting.before(panel);
      origin = e.queued ?? e.at;
      if (!historyRow) timer = setInterval(draw, 250);
    }
    let r = rows.get(e.run);
    if (!r) {
      const el = document.createElement('article');
      el.innerHTML = '<header><b></b><strong></strong></header><details><summary></summary><code></code></details>' +
        '<div class="track"><i></i></div><small></small><div class="metrics"></div><div class="calls"></div>';
      panel.querySelector('.runs').append(el);
      r = {el, queued:e.queued ?? e.at, start:e.started, bar:el.querySelector('i'), time:el.querySelector('small')};
      rows.set(e.run, r);
      el.querySelector('b').textContent = '委派 ' + String(rows.size).padStart(2,'0');
      el.querySelector('summary').textContent = e.prompt;
    }
    r.event = e;
    r.received = performance.now();
    if (!e.done && e.state !== '排队中') r.start ??= e.at;
    const el = r.el;
    el.dataset.phase = !e.done ? 'live' : e.state === '完成' ? 'ok' : 'warn';
    el.querySelector('strong').textContent = e.state + (e.error ? ' · '+e.error : '');
    el.querySelector('code').textContent = e.agent_id || '尚未分配 ID';
    el.querySelector('.metrics').textContent = '第 ' + e.step + (e.limit ? ' / '+e.limit : '') +
      ' 步 · ' + (e.estimated ? '约 ' : '') + (e.inputs+e.outputs).toLocaleString() +
      ' Tokens（输入 ' + e.inputs + ' / 输出 ' + e.outputs + '）';
    el.querySelector('.calls').textContent = e.tools.map(t =>
      '第 ' + t.step + ' 步 · ' + t.name + ' · ' + t.status).join('\n') || '暂无工具调用';
    draw();
    if (!historyRow && follow) messages.scrollTop = messages.scrollHeight;
  }
  function stop() {
    clearInterval(timer);
    for (const r of rows.values()) {
      if (!r.event.done) update({...r.event, state:'连接中断', done:true,
        at:r.event.at + (performance.now()-r.received)/1000});
    }
  }
  return {update, stop};
}

// 每个用户轮次一个面板。查看旧请求时，新事件只更新下拉列表。
const contextPanels = new WeakMap();
function addContext(row, event, live) {
  if (!contextPanels.has(row)) {
    const panel = document.createElement('details');
    panel.className = 'ctx';
    panel.innerHTML = '<summary>上下文用量 <span></span></summary><div class="ctx-body">' +
      '<select aria-label="选择模型请求"></select><div class="ctx-view"></div></div>';
    row.after(panel);
    const select = panel.querySelector('select');
    const records = [];
    const render = () => renderContext(panel.querySelector('.ctx-view'), records[select.selectedIndex]);
    select.onchange = render;
    panel.ontoggle = () => { if (panel.open) render(); };
    contextPanels.set(row, {panel, select, records, render});
  }
  const {panel, select, records, render} = contextPanels.get(row);
  const follow = !panel.open || select.selectedIndex === records.length - 1;
  records.push(event);
  const agent = event.agent_id ? '子智能体 ' + event.agent_id.slice(0,8) + ' · 步骤 ' + event.step : '主智能体';
  const label = event.mode === 'manual' ? '手动压缩后 · 非模型请求' :
    agent + (event.mode === 'summary' ? ' · 生成摘要' : '');
  const compressed = 'summary' in event.report || 'duplicates' in event.report;
  select.add(new Option(records.length + ' · ' + label + ' · ' + event.total.toLocaleString() +
    ' Tokens' + (compressed ? ' · 已触发压缩' : '')));
  if (follow) select.selectedIndex = records.length - 1;
  const calls = records.filter(e => e.mode !== 'manual').length;
  const triggers = records.filter(e => 'summary' in e.report || 'duplicates' in e.report).length;
  panel.querySelector('summary span').textContent = calls + ' 次请求 · ' +
    (triggers ? triggers+' 次压缩' : '未触发压缩') + ' · 最新 ' + (100*event.total/event.window).toFixed(1)+'%';
  if (live && records.length === 1) panel.open = true;
  if (panel.open && follow) render();
}

function renderContext(view, e) {
  if (!e) return;
  const fmt = n => n.toLocaleString();
  const report = e.report;
  const delta = n => n < 0 ? '增加 '+fmt(-n) : '释放 '+fmt(n);
  view.replaceChildren();
  function line(cls, left, right) {
    const div = document.createElement('div');
    div.className = cls;
    for (const text of [left,right]) {
      const span = document.createElement('span');
      span.textContent = text;
      div.append(span);
    }
    view.append(div);
    return div;
  }
  line('ctx-heading', '预计输入 '+fmt(e.total)+' / '+fmt(e.window)+' Tokens',
    (100*e.total/e.window).toFixed(1)+'%');
  const meter = line('ctx-meter','','');
  const colors = ['#6553d9','#0d9286','#cf8038','#5384cc','#b6609a','#849241','#72658c','#439dac','#996c46','#555b73','#9f91d2'];
  Object.entries(e.parts).filter(([,n])=>n).sort((a,b)=>b[1]-a[1]).forEach(([key,n],i)=>{
    const color = colors[i%colors.length];
    const segment = document.createElement('i');
    segment.style.background = color;
    segment.style.width = (100*n/e.window)+'%';
    meter.append(segment);
    const entry = line('ctx-part', key, fmt(n));
    entry.style.setProperty('--dot',color);
  });
  if (e.mode === 'summary') {
    line('ctx-heading','独立摘要请求','不参与递归压缩');
  } else {
    const triggered = 'duplicates' in report || 'summary' in report;
    line('ctx-heading', e.mode === 'manual' ? '手动压缩' : '触发阈值 '+fmt(report.trigger),
         triggered ? '净'+delta(report.initial-e.total) : '未触发压缩');
    line('', '外置预处理（单独统计）',delta(e.external));
    line('', '压缩前输入',fmt(report.initial));
    let before = report.initial;
    for (const [key,label] of Object.entries({duplicates:'重复结果',duplicates_and_errors:'失败结果',micro:'微压缩',summary:'全量摘要'})) {
      if (!(key in report)) {line('ctx-muted',label,'未执行');continue;}
      line('',label,fmt(before)+' → '+fmt(report[key])+' · '+delta(before-report[key]));
      before = report[key];
    }
  }
  line('ctx-muted','本地分词估算，非计费用量。灰色区域为剩余窗口。','');
}
