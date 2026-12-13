/* 明镜台 · 控制台 「alphaV0.2.0」 前端 */
'use strict';

const SOURCE_LABEL = {
  tulpa: '全部从 Tulpa 读',
  both: '两边都读，合并去重',
  'tulpa+summary': '近期读 Tulpa，更早读摘要',
  local: '全部从本地读',
};
const SOURCE_ORDER = ['tulpa', 'both', 'tulpa+summary', 'local'];

let api = null;
let state = null;
let logOffset = 0;
let logGroup = '';
let logTimer = null;
let stateTimer = null;
let autoScroll = true;
// 表单编辑中标记：5 秒状态轮询不能把用户正在改的值覆盖掉
const dirty = { context: false, behavior: false, groups: false, persona: false };
function markDirty(kind) { dirty[kind] = true; }
function clearDirty() {
  dirty.context = false; dirty.behavior = false;
  dirty.groups = false; dirty.persona = false;
}

const $ = (id) => document.getElementById(id);

function toast(text, isErr) {
  const el = $('toast');
  el.textContent = text;
  el.classList.toggle('err', !!isErr);
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 2400);
}

function openNotice(title, body) {
  $('noticeTitle').textContent = title;
  $('noticeBody').textContent = body;
  $('maskNotice').classList.add('show');
}

/* ---------------- 渲染 ---------------- */
function render() {
  if (!state) return;
  syncLogGroupOptions(state.log_groups || []);
  const cur = state.current;
  const inst = state.instances.find(i => i.name === cur) || {};
  const cfg = state.config;
  if ($('btnRepair')) $('btnRepair').style.display = 'none';

  // 顶栏
  $('whoName').textContent = cur;
  $('whoState').textContent = inst.running ? '· 运行中' : '· 已停止';
  $('whoDot').classList.toggle('on', !!inst.running);
  $('btnStart').disabled = !!inst.running;
  $('btnStop').disabled = !inst.running;

  // 账号
  $('accCount').textContent = state.instances.length;
  $('accounts').innerHTML = '';
  state.instances.forEach((it, i) => {
    const div = document.createElement('div');
    div.className = 'account' + (it.name === cur ? ' active' : '');
    div.innerHTML = `
      <div class="avatar ${i % 2 ? 'b' : 'a'}">${(it.name || '?').slice(0, 1)}</div>
      <div class="meta">
        <div class="name"></div>
        <div class="sub"></div>
      </div>
      <div class="state ${it.running ? '' : 'off'}">${it.running ? '运行中' : '已停止'}</div>`;
    div.querySelector('.name').textContent = it.name;
    div.querySelector('.sub').textContent =
      `${it.account || '未设账号'} · ${(it.groups_selected || []).length} 个群`;
    div.onclick = () => switchAccount(it.name);
    $('accounts').appendChild(div);
  });

  // 群
  const selected = new Set(state.selected || []);
  const box = $('groups');
  if (dirty.groups) {
    const on = box.querySelectorAll('.group.on').length;
    $('groupCount').textContent = `已选 ${on} / ${state.groups.length}（未保存）`;
  } else {
  $('groupCount').textContent = `已选 ${selected.size} / ${state.groups.length}`;
  box.innerHTML = '';
  if (!state.groups.length) {
    box.innerHTML = '<div class="muted" style="padding:10px 12px">还没有群列表，点「从 Tulpa 刷新」</div>';
  }
  state.groups.forEach(g => {
    const gid = String(g.id).split(':').pop();
    const div = document.createElement('div');
    div.className = 'group' + (selected.has(gid) ? ' on' : '');
    div.innerHTML = '<span class="check"></span><span class="gname"></span><span class="gid"></span>';
    div.querySelector('.gname').textContent = g.name || gid;
    div.querySelector('.gid').textContent = gid;
    div.onclick = () => {
      div.classList.toggle('on');
      markDirty('groups');
      const on = box.querySelectorAll('.group.on').length;
      $('groupCount').textContent = `已选 ${on} / ${state.groups.length}（未保存）`;
    };
    box.appendChild(div);
  });
  }

  // 状态
  $('bridgeState').textContent = state.bridge_running
    ? 'Bridge：运行中' : 'Bridge：未运行（点下面按钮拉起）';
  $('bridgeState').style.color = state.bridge_running ? '' : '#e3b341';
  $('statRun').textContent = inst.running ? '运行' : '停止';
  $('statGroups').textContent = selected.size;
  $('statCtx').innerHTML = `${cfg.context_messages} <span>条</span>`;
  $('statCap').innerHTML = `${cfg.daily_cap} <span>条</span>`;

  // 上下文
  $('ctxChip').textContent = '记忆系统';
  const sr = $('sourceRadios');
  if (!dirty.context) {
  sr.innerHTML = '';
  SOURCE_ORDER.forEach(key => {
    const on = cfg.context_source === key;
    const div = document.createElement('div');
    div.className = 'radio' + (on ? ' on' : '');
    div.innerHTML = '<span class="ring"></span><span></span>';
    div.querySelector('span:last-child').textContent = SOURCE_LABEL[key];
    div.dataset.source = key;
    div.onclick = () => {
      sr.querySelectorAll('.radio').forEach(x => x.classList.remove('on'));
      div.classList.add('on');
      markDirty('context');
    };
    sr.appendChild(div);
  });
  $('inpMessages').value = cfg.context_messages;
  $('inpSummary').value = cfg.summary_attach;
  }
  $('chipCompress').textContent = `压缩阈值 ${cfg.compress_threshold}`;

  // 人格 / 规则
  const sp = $('selPersona');
  const sa = $('selAgents');
  if (!dirty.persona) {
    sp.innerHTML = (state.personas || []).map(n =>
      `<option ${n === cfg.persona ? 'selected' : ''}>${n}</option>`).join('');
    const agents = ['AGENTS.md', ...(state.agents || []).filter(n => n !== 'AGENTS.md')];
    sa.innerHTML = agents.map(n =>
      `<option ${n === cfg.agents ? 'selected' : ''}>${n}</option>`).join('');
  }
  sp.onchange = () => savePersona();
  sa.onchange = () => savePersona();

  // 行为
  if (!dirty.behavior) {
    $('tgDry').checked = cfg.dry_run === 'true';
    $('tgAuto').checked = !!state.auto_restart;
    $('tgFriends').checked = !!cfg.friends.trim();
    $('selMode').value = cfg.mode || 'natural';
    $('inpWait').value = cfg.wait_seconds;
  }

  // 底栏
  $('fWait').textContent = `${cfg.wait_seconds}s`;
  const insReason = cfg.reasoning_instruction || cfg.reasoning;
  $('fReason').textContent = cfg.reasoning === insReason
    ? cfg.reasoning
    : `聊天 ${cfg.reasoning} / 指令 ${insReason}`;
  $('fWeb').textContent = cfg.web_mode;
  $('fDry').textContent = cfg.dry_run === 'true' ? '开' : '关';
  $('fCap').textContent = `0 / ${cfg.daily_cap}`;
  maybeLoadPluginUi();
  renderMemoryOverview();
  maybeShowNapcatVerify();
}

let napcatVerifyShownFor = '';

async function maybeShowNapcatVerify() {
  const v = state && state.napcat_verify;
  if (!v || !v.need_captcha) return;
  if (napcatVerifyShownFor === state.current) return;
  if (!$('maskNapcatVerify') ||
      $('maskNapcatVerify').classList.contains('show')) return;
  napcatVerifyShownFor = state.current;
  $('napcatVerifyText').textContent =
    '自动启动时检测到 QQ 验证。请在 NapCat 页面完成验证后重新检测。';
  try {
    const info = await api.napcat_webui_info(state.current);
    if (info && info.ok) $('napcatVerifyToken').value = info.token || '';
  } catch (e) {}
  $('maskNapcatVerify').classList.add('show');
}

/* ---------------- 数据 ---------------- */
async function boot() {
  try {
    state = await api.boot();
    render();
    resetLogs();
    startPolling();
    if (location.hash.includes('quick')) openQuick();
  } catch (e) {
    toast('初始化失败：' + e, true);
  }
}

async function refreshState() {
  if (!api) return;
  try {
    state = await api.state(state ? state.current : '');
    render();
  } catch (e) { /* 忽略轮询错误 */ }
}

async function switchAccount(name) {
  clearDirty();
  try {
    state = await api.state(name);
    render();
    resetLogs();
    if (currentView === 'relations') refreshRelations(false);
  } catch (e) {
    toast('切换失败：' + e, true);
  }
}

/* ---------------- 日志 ---------------- */
function syncLogGroupOptions(groups) {
  const sel = $('logGroup');
  if (!sel) return;
  groups = Array.isArray(groups) ? groups : [];
  const wanted = ['', ...groups];
  const existing = [...sel.options].map(o => o.value);
  if (existing.join('|') !== wanted.join('|')) {
    sel.innerHTML = '<option value="">全部日志</option>' +
      groups.map(g => `<option value="${g}">${g}</option>`).join('');
  }
  if (logGroup && !groups.includes(logGroup)) logGroup = '';
  sel.value = logGroup;
}

function applyLogFilter() {
  const box = $('log');
  if (!box) return;
  [...box.querySelectorAll('.line')].forEach(el => {
    const g = el.dataset.group || '';
    el.style.display = (!logGroup || g === logGroup) ? '' : 'none';
  });
  if (autoScroll) box.scrollTop = box.scrollHeight;
}

function resetLogs() {
  $('log').innerHTML = '<div class="line dim">（还没有日志。点「启动」后这里会实时刷新）</div>';
  logOffset = 0;
  logGroup = '';
  const sel = $('logGroup');
  if (sel) sel.value = '';
}

async function pollLogs() {
  if (!api || !state) return;
  try {
    const r = await api.get_logs(state.current, logOffset);
    if (r.lines.length) {
      const box = $('log');
      if (box.firstElementChild && box.firstElementChild.classList.contains('dim')
          && box.childElementCount === 1) {
        box.innerHTML = '';
      }
      const frag = document.createDocumentFragment();
      r.lines.forEach(l => {
        const div = document.createElement('div');
        div.className = 'line';
        div.dataset.group = l.group || '';
        div.innerHTML = `<span class="t">${l.t}</span><span class="${l.tag || ''}"></span>`;
        div.querySelector('span:last-child').textContent = l.text;
        frag.appendChild(div);
      });
      box.appendChild(frag);
      // 只保留最近 2000 行
      while (box.childElementCount > 2000) box.removeChild(box.firstChild);
      applyLogFilter();
    }
    logOffset = r.offset;
  } catch (e) { /* 忽略 */ }
}

/* ---------------- 操作 ---------------- */
async function startRunner() {
  $('btnStart').disabled = true;
  const r = await api.start(state.current);
  if (!r.ok) toast(r.msg || '启动失败', true);
  if (r.state) { state = r.state; render(); }
}

async function stopRunner() {
  $('btnStop').disabled = true;
  const r = await api.stop(state.current);
  if (!r.ok) toast(r.msg || '停止失败', true);
  setTimeout(refreshState, 800);
}

async function refreshGroups() {
  const btn = $('btnRefreshGroups');
  btn.disabled = true;
  btn.textContent = '刷新中…';
  try {
    const r = await api.refresh_groups(state.current);
    if (!r.ok) toast(r.msg || '刷新失败', true);
    dirty.groups = false;          // 手动刷新就是要看新列表
    await refreshState();
  } finally {
    btn.disabled = false;
    btn.textContent = '从 Tulpa 刷新';
  }
}

async function saveGroups() {
  const ids = [...$('groups').querySelectorAll('.group.on')]
    .map(d => d.querySelector('.gid').textContent);
  const full = (state.groups || [])
    .filter(g => ids.includes(String(g.id).split(':').pop()))
    .map(g => g.id);
  const r = await api.save_groups(state.current, full);
  if (!r.ok) return toast(r.msg || '保存失败', true);
  dirty.groups = false;
  state = r.state; render();
  toast('授权已更新，重启 runner 后生效');
}

async function saveContext() {
  const srcEl = $('sourceRadios').querySelector('.radio.on');
  const src = srcEl ? srcEl.dataset.source : state.config.context_source;
  const r = await api.save_context(state.current, src,
    $('inpMessages').value, $('inpSummary').value);
  if (!r.ok) return toast(r.msg || '保存失败', true);
  dirty.context = false;
  state = r.state; render();
  toast('上下文设置已保存（重启 runner 生效）');
}

async function saveBehavior() {
  const r = await api.save_behavior(
    state.current, $('selMode').value, $('tgDry').checked,
    $('inpWait').value, $('tgFriends').checked, $('tgAuto').checked);
  if (!r.ok) return toast(r.msg || '保存失败', true);
  dirty.behavior = false;
  state = r.state; render();
  toast('行为设置已保存（重启 runner 生效）');
}

async function savePersona() {
  const r = await api.save_persona(state.current,
    $('selPersona').value, $('selAgents').value);
  if (!r.ok) return toast(r.msg || '保存失败', true);
  dirty.persona = false;
  state = r.state; render();
  toast('人格/规则已保存（重启 runner 生效）');
}

let instrTimer = null;

async function openInstruction() {
  $('maskInstruction').classList.add('show');
  refreshInstructions();
  if (instrTimer) clearInterval(instrTimer);
  instrTimer = setInterval(refreshInstructions, 2000);
}

function closeInstruction() {
  $('maskInstruction').classList.remove('show');
  if (instrTimer) { clearInterval(instrTimer); instrTimer = null; }
}

async function refreshInstructions() {
  if (!api || !state) return;
  const r = await api.instruction_list(state.current);
  if (!r.ok) return;
  $('instrPending').textContent = r.pending
    ? `排队 ${r.pending} 条` : '没有排队中的指令';
  const box = $('instrList');
  box.innerHTML = '';
  (r.jobs || []).forEach(j => {
    const div = document.createElement('div');
    div.className = 'instr-item';
    const chip = j.status === 'pending'
      ? '<span class="chip amber">排队中</span>'
      : (j.ok ? '<span class="chip green">完成</span>'
              : '<span class="chip" style="color:#ffb3b8;border-color:rgba(244,97,107,.4)">失败</span>');
    div.innerHTML = `<div class="ihead">${chip}<span class="itime"></span></div>
      <div class="itext"></div><div class="ireply"></div>`;
    div.querySelector('.itime').textContent = j.time || '';
    div.querySelector('.itext').textContent = j.text || '（旧记录，没有原文）';
    const rep = div.querySelector('.ireply');
    if (j.reply || j.error) {
      rep.textContent = j.ok ? j.reply : (j.error || '失败');
      rep.classList.toggle('err', !j.ok);
    } else if (j.status === 'pending') {
      rep.textContent = '等 runner 认领…';
      rep.style.borderColor = 'var(--line)';
    } else {
      rep.style.display = 'none';
    }
    box.appendChild(div);
  });
  if (!(r.jobs || []).length) {
    box.innerHTML = '<div class="muted" style="padding:8px">还没有指令</div>';
  }
}

async function sendInstruction() {
  const text = $('instrText').value.trim();
  if (!text) return toast('指令是空的', true);
  const r = await api.instruction(state.current, text);
  if (!r.ok) return toast(r.msg || '投递失败', true);
  $('instrText').value = '';
  toast('指令已投递，等 runner 执行');
  refreshInstructions();
}

/* ---------------- 好友私聊 ---------------- */
let friendData = null;
let friendRows = [];

async function openFriends() {
  if (!api) return openNotice('好友私聊', '普通浏览器预览拿不到接口，用 console_web.py 启动。');
  const r = await api.friends_state(state.current);
  if (!r.ok) return toast(r.msg || '读取好友失败', true);
  friendData = r;
  renderFriends();
  $('maskFriends').classList.add('show');
}

function renderFriends() {
  const box = $('friendList');
  box.innerHTML = '';
  const saved = new Set(friendData.saved || []);
  const live = new Map((friendData.friends || []).map(f => [f.uid, f.name]));
  // 已选但不在在线列表里的也要显示（Tulpa 没返回 / 好友离线）
  friendRows = [];
  (friendData.friends || []).forEach(f => friendRows.push({ ...f, missing: false }));
  saved.forEach(uid => {
    if (!live.has(uid)) friendRows.push({ uid, name: uid, missing: true });
  });
  friendRows.forEach(f => {
    const div = document.createElement('div');
    div.className = 'friend-item' + (saved.has(f.uid) ? ' on' : '');
    div.dataset.uid = f.uid;
    div.innerHTML = '<span class="fcheck"></span><span class="fname"></span>'
      + '<span class="fuid"></span>'
      + (f.missing ? '<span class="fmiss">不在线列表</span>' : '');
    div.querySelector('.fname').textContent = f.name;
    div.querySelector('.fuid').textContent = f.uid;
    div.onclick = () => div.classList.toggle('on');
    box.appendChild(div);
  });
  if (!friendRows.length) {
    box.innerHTML = '<div class="muted" style="padding:10px">没有好友。检查 Tulpa 和 QQ 是否在线。</div>';
  }
  $('friendHint').textContent = friendData.msg
    ? friendData.msg
    : `${friendRows.length} 个好友 · 已选 ${saved.size} 个` +
      '（保存后需要重启 runner 才生效）';
  $('friendHint').style.color = friendData.msg ? '#f4616b' : '';
}

async function saveFriends() {
  const uids = [...$('friendList').querySelectorAll('.friend-item.on')]
    .map(d => d.dataset.uid);
  const r = await api.friends_save(state.current, uids);
  if (!r.ok) return toast(r.msg || '保存失败', true);
  friendData = r.state;
  renderFriends();
  const cfg = state.config;
  if (state) { cfg.friends = uids.join(','); }
  toast(r.msg || ('私聊好友已保存'
        + (uids.length ? '：' + uids.join(',') : '（无）')
        + '，重启 runner 生效'), !!r.msg);
}

function addFriendManual() {
  const uid = ($('friendManual').value || '').trim();
  if (!/^\d{5,12}$/.test(uid)) return toast('QQ 号不对', true);
  if (!friendRows.some(f => f.uid === uid)) {
    friendRows.push({ uid, name: uid, missing: true });
  }
  const saved = new Set(friendData.saved || []);
  saved.add(uid);
  friendData.saved = [...saved];
  renderFriends();
  $('friendManual').value = '';
  // 勾上刚加的
  const row = $('friendList').querySelector(`[data-uid="${uid}"]`);
  if (row) row.classList.add('on');
}

/* ---------------- 拉起服务 ---------------- */
async function bringUp() {
  if (!api) return openNotice('拉起服务', '普通浏览器预览拿不到接口，用 console_web.py 启动。');
  const r = await api.bring_up(state.current);
  toast(r.bridge ? 'Bridge 已在运行，正在自检 Tulpa/OneBot…' : '正在拉起 Bridge / Tulpa / OneBot…');
  setTimeout(refreshState, 2000);
  setTimeout(refreshState, 6000);
}

/* ---------------- 修复 SnowLuma 密码 ---------------- */
async function repairSnow() {
  if (!api) return openNotice('修复 SnowLuma 密码', '普通浏览器预览拿不到接口，用 console_web.py 启动。');
  if (!confirm('把 SnowLuma 的 WebUI 密码重置为 AutoChat#2026，并重启一次 SnowLuma？\n\n'
             + 'QQ 不会掉线，OneBot 会断十几秒。')) return;
  toast('正在修复，约 20 秒…');
  const r = await api.repair_snowluma(state.current);
  toast(r.ok ? r.msg : ('修复失败：' + (r.msg || '')), !r.ok);
}

/* ---------------- 群要求 ---------------- */
let reqData = null;
let reqCurrent = '';

async function openReq() {
  if (!api) return openNotice('群要求', '普通浏览器预览拿不到接口，用 console_web.py 启动。');
  const r = await api.req_state(state.current);
  if (!r.ok) return toast(r.msg || '读取群要求失败', true);
  reqData = r;
  renderReqList();
  const first = (r.groups || [])[0];
  if (first) selectReq(first.id);
  $('maskReq').classList.add('show');
}

function renderReqList() {
  const box = $('reqList');
  box.innerHTML = '';
  (reqData.groups || []).forEach(g => {
    const div = document.createElement('div');
    div.className = 'req-item' + (g.exists ? ' has' : '') + (g.id === reqCurrent ? ' on' : '');
    div.dataset.id = g.id;
    div.innerHTML = '<span class="badge"></span><span class="gid2"></span><span class="rid"></span>';
    div.querySelector('.gid2').textContent = g.name || g.id;
    div.querySelector('.rid').textContent = g.id;
    div.onclick = () => selectReq(g.id);
    box.appendChild(div);
  });
  if (!(reqData.groups || []).length) {
    box.innerHTML = '<div class="muted" style="padding:10px">没有群。先在主界面刷新群列表。</div>';
  }
}

function selectReq(id) {
  reqCurrent = id;
  const g = (reqData.groups || []).find(x => x.id === id) || { id };
  $('reqTitle').textContent = g.name || id;
  $('reqMeta').textContent = g.exists
    ? `群 ${id} · ${g.chars} 字 · ${g.owner || '未署名'} · ${g.updated || ''}`
    : `群 ${id} · 还没写过`;
  $('reqText').value = g.content || '';
  $('reqHint').textContent = `保存后立刻生效（文件改了按 mtime 热读）。目录：${reqData.dir || ''}`;
  renderReqList();
}

async function saveReq() {
  if (!reqCurrent) return toast('先选一个群', true);
  const r = await api.req_save(state.current, reqCurrent, $('reqText').value);
  if (!r.ok) return toast(r.msg || '保存失败', true);
  reqData = r.state;
  const g = (reqData.groups || []).find(x => x.id === reqCurrent);
  if (!g) { reqCurrent = ''; renderReqList(); return; }
  selectReq(reqCurrent);
  toast(r.state.groups.some(x => x.id === reqCurrent && x.exists)
    ? '群要求已保存，下一条消息生效' : '群要求已清空');
}

async function clearReq() {
  if (!reqCurrent) return;
  if (!confirm(`清空 ${reqCurrent} 的群要求？`)) return;
  $('reqText').value = '';
  await saveReq();
}

function openReqManual() {
  const v = ($('reqManual').value || '').trim();
  if (!/^\d{5,12}$/.test(v)) return toast('群号不对', true);
  if (!(reqData.groups || []).some(g => g.id === v)) {
    reqData.groups.unshift({ id: v, content: '', chars: 0, exists: false,
                             owner: '', updated: '' });
  }
  selectReq(v);
}

/* ---------------- 快捷回复 ---------------- */
async function openQuick() {
  if (!api) {
    return openNotice('快捷回复', PREVIEW_MODE
      ? '这是普通浏览器预览，拿不到 Python 接口。用 console_web.py 启动才能改。'
      : '接口还没就绪');
  }
  const r = await api.quick_state(state.current);
  if (!r.ok) return toast(r.msg || '读取快捷回复失败', true);
  renderQuick(r);
  $('maskQuick').classList.add('show');
}

function renderQuick(data) {
  const box = $('quickRows');
  box.innerHTML = '';
  (data.commands || []).forEach(cmd => {
    const row = document.createElement('div');
    row.className = 'qr-row';
    row.dataset.id = cmd.id;
    row.innerHTML = `
      <span class="qr-label"></span>
      <span class="slash">/</span>
      <input class="key" spellcheck="false">
      <span class="grow"></span>
      <span class="len"></span>
      <button class="btn sm ghost">查看内容</button>`;
    row.querySelector('.qr-label').textContent = cmd.label;
    row.querySelector('.key').value = cmd.keyword;
    row.querySelector('.len').textContent = cmd.type === 'admin'
      ? '随消息' : `${(cmd.content || '').length} 字`;
    if (cmd.type === 'voice') {
      const sel = document.createElement('select');
      sel.className = 'mode';
      sel.innerHTML = '<option value="once">单次</option><option value="toggle">切换</option>';
      sel.value = cmd.mode === 'toggle' ? 'toggle' : 'once';
      row.insertBefore(sel, row.querySelector('.len'));
    }
    row.querySelector('button').onclick = () => {
      if (cmd.type === 'admin') {
        if (cmd.id === 'group_command') {
          return showPreview(cmd.label,
            '用法（只有「管理员 QQ」里的号能用）：\n\n' +
            '/群指令 指令内容\n\n' +
            '在群里下一条管理指令（禁言、撤回、统计都行），' +
            '执行结果会同时回执到本群和管理员私聊。');
        }
        return showPreview(cmd.label,
          '用法（只有「指令授权 QQ」里的号能用）：\n\n' +
          '/require 1 指令内容   → 一次性，只对下一条回复生效\n' +
          '/require 2 指令内容   → 并入本群「群要求」，以后每条都注入\n' +
          '/require 指令内容     → 不带模式默认一次性\n\n' +
          '回执会私聊发给管理员，群里不会多一条消息。');
      }
      showPreview(cmd.label, cmd.content || '（内容为空）');
    };
    box.appendChild(row);
  });
  $('quickHint').textContent =
    `直接改关键词，保存后立刻生效。内容固定，要改请编辑：${data.dir || ''}`
    + '　·　/require 只有管理员能用：1=一次性，2=并入群要求'
    + '　·　/群指令 管理员在群里下指令，回执同时发群和私聊';
}

function showPreview(title, text) {
  $('previewTitle').textContent = title + ' · 内容';
  $('previewBody').textContent = text;
  $('maskPreview').classList.add('show');
}

async function saveQuick() {
  const items = [...$('quickRows').querySelectorAll('.qr-row')].map(row => {
    const modeEl = row.querySelector('select.mode');
    return {
      id: row.dataset.id,
      keyword: row.querySelector('input.key').value,
      mode: modeEl ? modeEl.value : '',
    };
  });
  const r = await api.quick_save(state.current, items);
  if (!r.ok) return toast(r.msg || '保存失败', true);
  $('maskQuick').classList.remove('show');
  const kw = (r.state.commands || []).map(c => '/' + c.keyword).join('、');
  toast('快捷回复已保存：' + kw);
}

/* ---------------- 页面路由 + 关系网页面 ---------------- */
// 每个页面一个显示函数；内容由各自 render 加载，皮肤只改表面样式。
let currentView = 'console';
let relData = null;
let relBusy = false;

const VIEWS = {
  console: { show: showConsoleView },
  relations: { show: showRelationsView },
};

function closeAllMasks() {
  document.querySelectorAll('.mask.show').forEach(el => el.classList.remove('show'));
}

function switchView(name) {
  closeAllMasks();
  if (name && name.indexOf('plugin:') === 0) {
    showPluginView(name.slice(7));
    return;
  }
  const view = VIEWS[name] || VIEWS.console;
  currentView = name;
  document.querySelectorAll('.nav-tab').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.page === name);
  });
  view.show();
}

function showConsoleView() {
  stopRelationsAnimation();
  document.querySelector('main').style.display = '';
  $('pageRelations').hidden = true;
  if ($('pagePlugin')) {
    $('pagePlugin').hidden = true;
    $('pagePlugin').classList.remove('plugin-no-scroll');
  }
  refreshState();
}

function showRelationsView() {
  if (!api) {
    switchView('console');
    return openNotice('关系网', PREVIEW_MODE
      ? '普通浏览器预览拿不到 Python 接口，用 console_web.py 启动才能读取本地聊天记录。'
      : '接口还没就绪');
  }
  document.querySelector('main').style.display = 'none';
  $('pageRelations').hidden = false;
  if ($('pagePlugin')) $('pagePlugin').hidden = true;
  requestAnimationFrame(() => refreshRelations(false));
}

function relWithTimeout(promise, ms) {
  return Promise.race([
    promise,
    new Promise((_, reject) => setTimeout(
      () => reject(new Error('接口超时：控制台可能还是旧进程，重开一次 console_web.py')), ms)),
  ]);
}

async function refreshRelations(generate) {
  if (!api || relBusy) return;
  if (typeof api.relations_state !== 'function') {
    $('relMeta').textContent = '接口未加载：请重开控制台';
    return toast('控制台是旧进程，请关闭后重新打开', true);
  }
  relBusy = true;
  $('relMeta').textContent = generate ? '模型正在整理关系描述…' : '读取中…';
  if (generate) $('btnRelGen').textContent = '生成中…';
  try {
    const call = generate
      ? api.relations_generate(state.current)
      : api.relations_state(state.current);
    const r = await relWithTimeout(call, generate ? 90000 : 20000);
    if (!r || !r.ok) {
      $('relMeta').textContent = (r && r.msg) || '读取失败';
      toast((r && r.msg) || '读取关系网失败', true);
      return;
    }
    relData = r;
    updateRelMeta();
    startRelationsAnimation();
  } catch (e) {
    $('relMeta').textContent = '读取失败：' + e.message;
    toast('关系网读取失败：' + e, true);
  } finally {
    relBusy = false;
    $('btnRelGen').textContent = '✨ 生成跨群关系';
  }
}

function updateRelMeta() {
  if (!relData) return;
  const n = (relData.nodes || []).length;
  const msgs = relData.message_count || 0;
  const src = relData.source === 'model' ? '模型生成'
    : relData.source === 'cache' ? '本地缓存' : '本地统计';
  const ts = relData.generated_at
    ? new Date(relData.generated_at * 1000).toLocaleString('zh-CN', { hour12: false })
    : '';
  $('relMeta').textContent = `${n} 人 · ${msgs} 条本地消息 · ${src}${ts ? ' · ' + ts : ''}`;
  $('relHint').textContent = `主体账号：${(relData.center || {}).name || '—'}${(relData.center || {}).account ? '（' + relData.center.account + '）' : ''} · 悬停节点或连线看详情`;
}

function relRoundRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

let relAnimFrame = 0;
let relNodes = [];
let relMouse = { x: 0, y: 0, inside: false };
let relHoverId = '';
let relClock = 0;
let relLast = 0;
let relSize = { w: 0, h: 0, dpr: 1 };
let relEdges = [];

function stopRelationsAnimation() {
  if (relAnimFrame) cancelAnimationFrame(relAnimFrame);
  relAnimFrame = 0;
}

function resizeRelationsCanvas() {
  const canvas = $('relCanvas');
  if (!canvas || !relData) return;
  const stage = canvas.parentElement.getBoundingClientRect();
  const w = Math.max(320, stage.width), h = Math.max(320, stage.height);
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = Math.floor(w * dpr);
  canvas.height = Math.floor(h * dpr);
  canvas.style.width = w + 'px';
  canvas.style.height = h + 'px';
  canvas.style.display = 'block';
  relSize = { w, h, dpr };
  layoutRelationNodes();
}

function relationNodeRadius(n) {
  const base = Math.min(relSize.w, relSize.h);
  return n.center ? Math.max(36, base * 0.048)
    : Math.max(18, Math.min(26, 13 + (n.count || 0) * 0.28));
}

function layoutRelationNodes() {
  if (!relData || !relData.nodes || !relData.nodes.length) { relNodes = []; return; }
  const cx = relSize.w / 2, cy = relSize.h / 2;
  const others = relData.nodes.filter(n => !n.center);
  const base = Math.min(relSize.w, relSize.h);
  const innerCount = Math.min(5, others.length);
  const rIn = base * 0.27, rOut = base * 0.41;
  const positions = new Map();
  positions.set((relData.center || {}).id,
    { x: cx, y: cy, node: relData.nodes.find(n => n.center) });
  others.forEach((n, i) => {
    const onInner = i < innerCount;
    const idx = onInner ? i : i - innerCount;
    const total = onInner ? innerCount : Math.max(1, others.length - innerCount);
    const angle = -Math.PI / 2 + (Math.PI * 2 * idx) / total + (onInner ? 0 : Math.PI / 7);
    const r = onInner ? rIn : rOut;
    positions.set(n.id, { x: cx + Math.cos(angle) * r, y: cy + Math.sin(angle) * r, node: n });
  });
  const old = new Map(relNodes.map(n => [n.id, n]));
  relNodes = [];
  positions.forEach((pos, id) => {
    const node = pos.node || { id, name: id, count: 0 };
    const prev = old.get(id);
    relNodes.push({ id, name: node.name || id, count: node.count || 0,
      account: node.account || '', center: !!node.center,
      homeX: pos.x, homeY: pos.y,
      x: prev ? prev.x : pos.x, y: prev ? prev.y : pos.y,
      seed: (id.charCodeAt(0) || 1) % 100, hover: false, r: 20 });
  });
  relEdges = (relData.edges || []).filter(e => positions.has(e.a) && positions.has(e.b));
}

function startRelationsAnimation() {
  stopRelationsAnimation();
  resizeRelationsCanvas();
  relLast = 0;
  relAnimFrame = requestAnimationFrame(relationsTick);
}

function relationsTick(ts) {
  if (!relData || currentView !== 'relations') return;
  if (!relLast) relLast = ts;
  const dt = Math.min(0.05, (ts - relLast) / 1000);
  relLast = ts;
  relClock += dt;
  const w = relSize.w, h = relSize.h;
  const maxDist = Math.hypot(w, h) * 0.75;
  relNodes.forEach(n => {
    let tx = n.homeX + Math.sin(relClock * 0.55 + n.seed) * 2;
    let ty = n.homeY + Math.cos(relClock * 0.48 + n.seed * 1.7) * 2;
    if (relMouse.inside) {
      const dx = relMouse.x - n.x, dy = relMouse.y - n.y;
      const dist = Math.hypot(dx, dy) || 1;
      const hover = n.id === relHoverId;
      const pull = hover ? 0.34 : Math.max(0, 0.14 * (1 - dist / maxDist));
      tx += dx * pull; ty += dy * pull;
    }
    const k = Math.min(1, dt * (n.id === relHoverId ? 12 : 7));
    n.x += (tx - n.x) * k; n.y += (ty - n.y) * k;
    n.r = relationNodeRadius(n);
  });
  drawRelationFrame();
  relAnimFrame = requestAnimationFrame(relationsTick);
}

function onRelMouseMove(e) {
  const canvas = $('relCanvas');
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  relMouse.x = (e.clientX - rect.left) * (relSize.w / rect.width || 1);
  relMouse.y = (e.clientY - rect.top) * (relSize.h / rect.height || 1);
  relMouse.inside = true;
  let best = null, bestD = 1e9;
  relNodes.forEach(n => {
    const d = Math.hypot(n.x - relMouse.x, n.y - relMouse.y);
    if (d < n.r + 18 && d < bestD) { bestD = d; best = n; }
  });
  const id = best ? best.id : '';
  if (id !== relHoverId) {
    relHoverId = id;
    relNodes.forEach(n => n.hover = n.id === id);
    canvas.style.cursor = id ? 'pointer' : 'default';
  }
}

function onRelMouseLeave() {
  relMouse.inside = false; relHoverId = '';
  relNodes.forEach(n => n.hover = false);
  const c = $('relCanvas'); if (c) c.style.cursor = 'default';
}

function drawRelationFrame() {
  const canvas = $('relCanvas'); if (!canvas) return;
  const { w, h, dpr } = relSize;
  if (!w || !h) return;
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const bg = ctx.createRadialGradient(w / 2, h / 2, 10, w / 2, h / 2, Math.max(w, h) * .66);
  bg.addColorStop(0, 'rgba(92, 55, 15, .5)');
  bg.addColorStop(.42, 'rgba(26, 16, 8, .62)');
  bg.addColorStop(1, 'rgba(5, 5, 6, .94)');
  ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);
  const cx = w / 2, cy = h / 2, base = Math.min(w, h), time = relClock;
  for (let i = 0; i < 110; i++) {
    const a = (i * 2.399963 + time * (0.02 + (i % 5) * 0.006)) % (Math.PI * 2);
    const rr = base * (0.11 + ((i * 47) % 120) / 300);
    const x = cx + Math.cos(a) * rr + Math.sin(time * .2 + i) * 2;
    const y = cy + Math.sin(a) * rr + Math.cos(time * .17 + i) * 2;
    const tw = 0.35 + 0.45 * (0.5 + 0.5 * Math.sin(time * 1.2 + i));
    ctx.beginPath(); ctx.arc(x, y, i % 9 === 0 ? 1.7 : 0.8, 0, Math.PI * 2);
    ctx.fillStyle = `rgba(255, 204, 128, ${tw * .55})`; ctx.fill();
  }
  ctx.save(); ctx.translate(cx, cy); ctx.rotate(time * 0.04);
  [0.2, 0.3, 0.41, 0.52].forEach((k, i) => {
    ctx.beginPath(); ctx.arc(0, 0, base * k, 0, Math.PI * 2);
    ctx.strokeStyle = `rgba(255, 180, 80, ${0.14 - i * 0.018})`;
    ctx.lineWidth = 1; ctx.setLineDash(i % 2 ? [2, 9] : [1, 14]); ctx.stroke();
  });
  ctx.setLineDash([]); ctx.rotate(-time * 0.09);
  ctx.beginPath(); ctx.arc(0, 0, base * 0.33, -0.6, 0.7);
  ctx.strokeStyle = 'rgba(255, 205, 130, .55)'; ctx.lineWidth = 2; ctx.stroke();
  for (let i = 0; i < 36; i++) {
    const a = (Math.PI * 2 * i) / 36;
    const r1 = base * 0.335, r2 = base * (i % 6 === 0 ? 0.35 : 0.342);
    ctx.beginPath(); ctx.moveTo(Math.cos(a) * r1, Math.sin(a) * r1); ctx.lineTo(Math.cos(a) * r2, Math.sin(a) * r2);
    ctx.strokeStyle = 'rgba(255, 190, 100, .22)'; ctx.lineWidth = 1; ctx.stroke();
  }
  ctx.restore();
  ctx.save(); ctx.strokeStyle = 'rgba(255, 180, 80, .45)'; ctx.lineWidth = 1.4;
  const m = 18, l = 26;
  [[m, m, 1, 1], [w - m, m, -1, 1], [m, h - m, 1, -1], [w - m, h - m, -1, -1]].forEach(([x, y, sx, sy]) => {
    ctx.beginPath(); ctx.moveTo(x, y + sy * l); ctx.lineTo(x, y); ctx.lineTo(x + sx * l, y); ctx.stroke();
  });
  ctx.restore();
  if (!relNodes.length) {
    ctx.fillStyle = 'rgba(255, 210, 150, .8)';
    ctx.font = '14px "Microsoft YaHei UI", sans-serif';
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText('还没有本地聊天记录，先让 runner 跑一会儿', cx, cy);
    return;
  }
  const byId = new Map(relNodes.map(n => [n.id, n]));
  const incident = new Set();
  if (relHoverId) relEdges.forEach(e => { if (e.a === relHoverId || e.b === relHoverId) { incident.add(e.a); incident.add(e.b); } });
  relEdges.forEach(e => {
    const a = byId.get(e.a), b = byId.get(e.b); if (!a || !b) return;
    const hovered = relHoverId && (e.a === relHoverId || e.b === relHoverId);
    if (e.kind === 'peer') {
      ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y);
      ctx.strokeStyle = hovered ? 'rgba(255, 200, 110, .85)' : 'rgba(255, 180, 80, .16)';
      ctx.lineWidth = hovered ? 1.6 : 1; ctx.setLineDash([5, 7]); ctx.stroke(); ctx.setLineDash([]);
      if (hovered) drawEdgeLabel(ctx, (a.x + b.x) / 2, (a.y + b.y) / 2, e.label, 'rgba(255, 215, 150, .95)', 10);
      return;
    }
    const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
    const dx = b.x - a.x, dy = b.y - a.y; const nx = -dy, ny = dx;
    const len = Math.hypot(nx, ny) || 1; const bend = Math.min(28, len * .08);
    const qx = mx + (nx / len) * bend, qy = my + (ny / len) * bend;
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.quadraticCurveTo(qx, qy, b.x, b.y);
    const grad = ctx.createLinearGradient(a.x, a.y, b.x, b.y);
    grad.addColorStop(0, hovered ? 'rgba(255, 226, 160, 1)' : 'rgba(255, 190, 95, .55)');
    grad.addColorStop(1, hovered ? 'rgba(255, 150, 45, .95)' : 'rgba(255, 140, 40, .16)');
    ctx.strokeStyle = grad; ctx.lineWidth = hovered ? 2 : 1.2; ctx.stroke();
    const flow = (time * .22 + (b.seed || 0) * .01) % 1;
    const fx = (1 - flow) * (1 - flow) * a.x + 2 * (1 - flow) * flow * qx + flow * flow * b.x;
    const fy = (1 - flow) * (1 - flow) * a.y + 2 * (1 - flow) * flow * qy + flow * flow * b.y;
    ctx.beginPath(); ctx.arc(fx, fy, hovered ? 2.4 : 1.5, 0, Math.PI * 2); ctx.fillStyle = 'rgba(255, 220, 150, .85)'; ctx.fill();
    drawEdgeLabel(ctx, (a.x + qx + b.x) / 3, (a.y + qy + b.y) / 3 - 5, e.label,
      hovered ? 'rgba(255, 225, 170, 1)' : 'rgba(255, 205, 145, .62)', hovered ? 11 : 10);
  });
  const ordered = [...relNodes].sort((a, b) => (a.center ? 1 : 0) - (b.center ? 1 : 0) || (a.hover ? 1 : 0) - (b.hover ? 1 : 0));
  ordered.forEach(n => {
    const dim = relHoverId && !incident.has(n.id) && !n.hover;
    const hover = n.hover || n.id === relHoverId; const r = n.r;
    ctx.save(); ctx.globalAlpha = dim ? .28 : 1;
    if (hover || n.center) {
      const halo = ctx.createRadialGradient(n.x, n.y, r * .6, n.x, n.y, r * 2.6);
      halo.addColorStop(0, n.center ? 'rgba(255, 190, 90, .38)' : 'rgba(255, 210, 140, .22)');
      halo.addColorStop(1, 'rgba(255, 160, 50, 0)');
      ctx.beginPath(); ctx.arc(n.x, n.y, r * 2.6, 0, Math.PI * 2); ctx.fillStyle = halo; ctx.fill();
    }
    const g = ctx.createLinearGradient(n.x - r, n.y - r, n.x + r, n.y + r);
    if (n.center) { g.addColorStop(0, '#ffe6a8'); g.addColorStop(.45, '#ffc45c'); g.addColorStop(1, '#e58a1f'); }
    else if (hover) { g.addColorStop(0, '#ffd894'); g.addColorStop(1, '#ff9f2e'); }
    else { g.addColorStop(0, '#c98a3c'); g.addColorStop(1, '#7d4a17'); }
    ctx.beginPath(); ctx.arc(n.x, n.y, r, 0, Math.PI * 2); ctx.fillStyle = g;
    ctx.shadowColor = 'rgba(255, 180, 80, .65)'; ctx.shadowBlur = hover ? 30 : (n.center ? 18 : 8); ctx.fill(); ctx.shadowBlur = 0;
    ctx.strokeStyle = hover ? 'rgba(255, 245, 210, .95)' : (n.center ? 'rgba(255, 230, 180, .7)' : 'rgba(255, 205, 140, .35)');
    ctx.lineWidth = hover ? 2 : 1; ctx.stroke();
    if (hover) {
      ctx.beginPath(); ctx.arc(n.x, n.y, r + 6 + Math.sin(time * 4) * 1.5, 0, Math.PI * 2);
      ctx.strokeStyle = 'rgba(255, 215, 140, .55)'; ctx.setLineDash([3, 6]); ctx.stroke(); ctx.setLineDash([]);
    }
    ctx.fillStyle = '#1a1006'; ctx.font = `${n.center ? 17 : 13}px "Microsoft YaHei UI", sans-serif`;
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText((n.name || '?').slice(0, n.center ? 2 : 1), n.x, n.y + .5);
    ctx.fillStyle = hover ? 'rgba(255, 245, 220, .98)' : 'rgba(240, 210, 165, .86)';
    ctx.font = `${n.center ? 14 : 12}px "Microsoft YaHei UI", sans-serif`; ctx.textBaseline = 'top';
    ctx.fillText(n.name || n.id, n.x, n.y + r + 6);
    ctx.font = '10px Consolas, "Microsoft YaHei UI", monospace';
    ctx.fillStyle = hover ? 'rgba(255, 220, 160, .95)' : 'rgba(190, 150, 95, .7)';
    ctx.fillText(n.center ? 'CENTER' : `${n.count || 0} MSG`, n.x, n.y + r + 22);
    ctx.restore();
  });
  if (relHoverId) {
    const n = byId.get(relHoverId);
    if (n) {
      const lines = relEdges.filter(e => e.a === n.id || e.b === n.id).map(e => e.label).filter(Boolean).slice(0, 4);
      const title = `${n.name || n.id} · ${n.center ? '中心人物' : (n.count || 0) + ' 条发言'}`;
      ctx.save(); ctx.font = '12px "Microsoft YaHei UI", sans-serif';
      let width = ctx.measureText(title).width;
      lines.forEach(l => { width = Math.max(width, ctx.measureText(l).width); });
      width = Math.min(330, width + 24); const bh = 26 + lines.length * 19;
      let bx = relMouse.x + 18, by = relMouse.y + 18;
      if (bx + width > w - 12) bx = relMouse.x - width - 18;
      if (by + bh > h - 12) by = relMouse.y - bh - 18;
      bx = Math.max(12, bx); by = Math.max(12, by);
      ctx.fillStyle = 'rgba(18, 12, 6, .94)'; relRoundRect(ctx, bx, by, width, bh, 5); ctx.fill();
      ctx.strokeStyle = 'rgba(255, 190, 90, .7)'; ctx.lineWidth = 1; ctx.stroke();
      ctx.fillStyle = 'rgba(255, 225, 170, .98)'; ctx.textAlign = 'left'; ctx.textBaseline = 'top';
      ctx.font = '12px "Microsoft YaHei UI", sans-serif'; ctx.fillText(title, bx + 12, by + 8);
      ctx.font = '11px "Microsoft YaHei UI", sans-serif'; ctx.fillStyle = 'rgba(235, 195, 135, .88)';
      lines.forEach((l, i) => ctx.fillText('· ' + l, bx + 12, by + 28 + i * 19));
      ctx.restore();
    }
  }
}

function drawEdgeLabel(ctx, x, y, text, color, size) {
  if (!text) return;
  const label = text.length > 18 ? text.slice(0, 17) + '…' : text;
  ctx.save(); ctx.font = `${size || 11}px "Microsoft YaHei UI", sans-serif`;
  const tw = ctx.measureText(label).width;
  ctx.fillStyle = 'rgba(20, 13, 6, .82)';
  relRoundRect(ctx, x - tw / 2 - 6, y - size - 2, tw + 12, size + 9, 4); ctx.fill();
  ctx.strokeStyle = 'rgba(255, 195, 95, .24)'; ctx.lineWidth = 1; ctx.stroke();
  ctx.fillStyle = color || 'rgba(255, 210, 150, .82)';
  ctx.textAlign = 'center'; ctx.textBaseline = 'top'; ctx.fillText(label, x, y - size);
  ctx.restore();
}

/* ---------------- 控制台对话 ---------------- */
let chatFxRaf = 0;
let chatParticles = [];
let chatFxCtx = null;

function chatTime() {
  const d = new Date();
  return String(d.getHours()).padStart(2, '0') + ':'
    + String(d.getMinutes()).padStart(2, '0');
}

function updateChatClock() {
  const el = $('chatClock');
  if (el) el.textContent = chatTime();
}

function initChatFx() {
  const canvas = $('chatFx');
  if (!canvas || chatFxCtx) return;
  const ctx = canvas.getContext('2d');
  chatFxCtx = ctx;

  const size = () => {
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.floor(window.innerWidth * dpr);
    canvas.height = Math.floor(window.innerHeight * dpr);
    canvas.style.width = window.innerWidth + 'px';
    canvas.style.height = window.innerHeight + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const count = Math.max(28, Math.min(72, Math.floor(window.innerWidth / 26)));
    chatParticles = Array.from({ length: count }, () => ({
      x: Math.random() * window.innerWidth,
      y: Math.random() * window.innerHeight,
      r: Math.random() * 1.4 + .35,
      vx: (Math.random() - .5) * .16,
      vy: (Math.random() - .5) * .12,
      a: Math.random() * .38 + .10,
      warm: Math.random() > .38,
    }));
  };
  size();
  window.addEventListener('resize', size);

  const draw = () => {
    chatFxRaf = requestAnimationFrame(draw);
    const mask = $('maskChat');
    if (!mask || !mask.classList.contains('show')) return;
    const w = window.innerWidth;
    const h = window.innerHeight;
    ctx.clearRect(0, 0, w, h);
    ctx.globalCompositeOperation = 'lighter';
    for (const p of chatParticles) {
      p.x += p.vx;
      p.y += p.vy;
      if (p.x < -12) p.x = w + 12;
      if (p.x > w + 12) p.x = -12;
      if (p.y < -12) p.y = h + 12;
      if (p.y > h + 12) p.y = -12;
      ctx.beginPath();
      ctx.fillStyle = p.warm
        ? `rgba(255, 185, 95, ${p.a})`
        : `rgba(105, 205, 255, ${p.a})`;
      ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalCompositeOperation = 'source-over';
  };
  chatFxRaf = requestAnimationFrame(draw);
}

function chatEscapeHtml(text) {
  return String(text || '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;',
    '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function chatInlineMarkdown(escaped) {
  const codes = [];
  let s = escaped.replace(/`([^`\n]+)`/g, (_, code) => {
    codes.push('<code>' + code + '</code>');
    return `\u0000IC${codes.length - 1}\u0000`;
  });
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener">$1</a>');
  s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/__([^_\n]+)__/g, '<strong>$1</strong>');
  s = s.replace(/(^|[\s(])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  s = s.replace(/~~([^~\n]+)~~/g, '<del>$1</del>');
  codes.forEach((html, i) => {
    s = s.replace(`\u0000IC${i}\u0000`, html);
  });
  return s;
}

function renderChatMarkdown(src) {
  const text = String(src || '').replace(/\r\n/g, '\n');
  const codeBlocks = [];
  const protectedText = text.replace(/```([^\n`]*)\n([\s\S]*?)```/g,
    (_, lang, code) => {
      const cls = lang ? ` class="language-${chatEscapeHtml(lang.trim())}"` : '';
      codeBlocks.push('<pre><code' + cls + '>'
        + chatEscapeHtml(code.replace(/\n$/, '')) + '</code></pre>');
      return `\u0000CODE${codeBlocks.length - 1}\u0000`;
    });

  const lines = protectedText.split('\n');
  const out = [];
  let para = [];
  let listType = '';
  let listItems = [];

  const flushPara = () => {
    if (!para.length) return;
    out.push('<p>' + para.map(chatInlineMarkdown).join('<br>') + '</p>');
    para = [];
  };
  const flushList = () => {
    if (!listType || !listItems.length) { listType = ''; listItems = []; return; }
    const tag = listType === 'ol' ? 'ol' : 'ul';
    out.push(`<${tag}>` + listItems.map(x => '<li>' + x + '</li>').join('')
      + `</${tag}>`);
    listType = ''; listItems = [];
  };
  const flushAll = () => { flushPara(); flushList(); };

  for (const raw of lines) {
    const line = raw.replace(/\s+$/, '');
    const codeMatch = line.match(/^\u0000CODE(\d+)\u0000$/);
    if (codeMatch) {
      flushAll();
      out.push(codeBlocks[Number(codeMatch[1])] || '');
      continue;
    }
    if (!line.trim()) { flushAll(); continue; }

    const heading = line.match(/^(#{1,4})\s+(.+)$/);
    if (heading) {
      flushAll();
      const level = Math.min(4, heading[1].length);
      out.push(`<h${level}>` + chatInlineMarkdown(
        chatEscapeHtml(heading[2].trim())) + `</h${level}>`);
      continue;
    }
    if (/^\s*(---+|\*\*\*+|___+)\s*$/.test(line)) {
      flushAll(); out.push('<hr>'); continue;
    }
    const quote = line.match(/^>\s?(.*)$/);
    if (quote) {
      flushAll();
      out.push('<blockquote>' + chatInlineMarkdown(
        chatEscapeHtml(quote[1])) + '</blockquote>');
      continue;
    }
    const ul = line.match(/^\s*[-*+]\s+(.+)$/);
    const ol = line.match(/^\s*\d+[.)]\s+(.+)$/);
    if (ul || ol) {
      flushPara();
      const type = ol ? 'ol' : 'ul';
      if (listType && listType !== type) flushList();
      listType = type;
      listItems.push(chatInlineMarkdown(chatEscapeHtml((ul || ol)[1])));
      continue;
    }
    flushList();
    para.push(chatEscapeHtml(line));
  }
  flushAll();
  return out.join('');
}

function chatAppend(direction, text, isErr, typing) {
  const box = $('chatLog');
  if (!box) return null;
  const item = document.createElement('div');
  item.className = 'chat-item ' + (direction === 'admin' ? 'me' : 'ai')
    + (isErr ? ' err' : '') + (typing ? ' chat-typing' : '');
  const avatar = document.createElement('div');
  avatar.className = 'chat-avatar';
  avatar.textContent = direction === 'admin' ? 'YOU' : 'AI';
  const body = document.createElement('div');
  body.className = 'chat-body';
  const meta = document.createElement('div');
  meta.className = 'chat-meta';
  const who = document.createElement('b');
  who.textContent = direction === 'admin' ? '你' : (state.current || '实例');
  const time = document.createElement('time');
  time.textContent = chatTime();
  meta.append(who, time);
  const bubble = document.createElement('div');
  bubble.className = 'chat-bubble';
  if (typing) {
    bubble.innerHTML = '<i class="dot"></i><i class="dot"></i><i class="dot"></i>';
  } else if (direction !== 'admin' && !isErr) {
    bubble.classList.add('md');
    bubble.innerHTML = renderChatMarkdown(text || '');
    if (!bubble.innerHTML) bubble.textContent = text || '';
  } else {
    bubble.textContent = text || '';
  }
  body.append(meta, bubble);
  item.append(avatar, body);
  box.appendChild(item);
  box.scrollTop = box.scrollHeight;
  return item;
}

function chatRender(rows) {
  const box = $('chatLog');
  if (!box) return;
  box.innerHTML = '';
  if (!rows || !rows.length) {
    const empty = document.createElement('div');
    empty.className = 'chat-empty';
    empty.innerHTML = '<div class="chat-empty-glyph">◈</div>'
      + '<b>控制台已就绪</b>'
      + '<span>和当前实例的模型对话 · 不会发送到 QQ</span>';
    box.appendChild(empty);
    return;
  }
  rows.forEach(r => chatAppend(
    r.direction === 'admin' ? 'admin' : 'instance', r.text || ''));
}

async function openChat() {
  if (!api) return openNotice('控制台对话', PREVIEW_MODE
    ? '普通浏览器预览拿不到接口，用 console_web.py 启动。'
    : '接口还没就绪');
  $('chatInstance').textContent = (state && state.current) || '当前实例';
  updateChatClock();
  initChatFx();
  try {
    const r = await api.chat_state(state.current);
    if (!r.ok) return toast(r.msg || '读取对话失败', true);
    chatRender(r.messages || []);
    $('maskChat').classList.add('show');
    setTimeout(() => $('chatInput').focus(), 80);
  } catch (e) {
    toast('读取对话失败：' + e, true);
  }
}

function chatInputResize() {
  const input = $('chatInput');
  if (!input) return;
  input.style.height = 'auto';
  input.style.height = Math.min(160, input.scrollHeight) + 'px';
}

async function sendChat(textArg) {
  if (!api || !state) return;
  const input = $('chatInput');
  const raw = typeof textArg === 'string' ? textArg : (input.value || '');
  const text = raw.trim();
  if (!text) return;
  input.value = '';
  chatInputResize();
  chatAppend('admin', text);
  const typing = chatAppend('instance', '', false, true);
  const btn = $('btnChatSend');
  btn.disabled = true;
  try {
    const r = await api.chat_send(state.current, text);
    typing.remove();
    if (!r.ok) chatAppend('instance', '调用失败：' + (r.msg || '未知错误'), true);
    else chatAppend('instance', r.reply || '（空回复）');
  } catch (e) {
    typing.remove();
    chatAppend('instance', '调用失败：' + e, true);
  } finally {
    btn.disabled = false;
    input.focus();
  }
}

async function clearChat() {
  if (!api) return;
  btnClearChatBusy(true);
  try {
    const r = await api.chat_clear(state.current);
    if (!r.ok) toast(r.msg || '清空失败', true);
    else chatRender([]);
  } catch (e) {
    toast('清空失败：' + e, true);
  } finally {
    btnClearChatBusy(false);
  }
}

function btnClearChatBusy(busy) {
  const b = $('btnChatClear');
  if (b) b.disabled = !!busy;
}

/* ---------------- 修改配置 ---------------- */
function cfgResetStatus() {
  ['cfgStTulpa', 'cfgStOnebot', 'cfgStLlm', 'cfgStVoice'].forEach(id => {
    const el = $(id);
    if (el) { el.textContent = ''; el.className = 'cfg-st'; }
  });
}

let cfgOwners = [];

function renderCfgOwners() {
  const box = $('cfgOwners');
  if (!box) return;
  box.innerHTML = '';
  if (!cfgOwners.length) {
    box.innerHTML = '<span class="muted" style="font-size:11px">还没有管理员</span>';
    return;
  }
  cfgOwners.forEach(q => {
    const chip = document.createElement('span');
    chip.className = 'owner-chip';
    chip.innerHTML = '<span></span><button title="移除">×</button>';
    chip.querySelector('span').textContent = q;
    chip.querySelector('button').onclick = () => {
      cfgOwners = cfgOwners.filter(x => x !== q);
      renderCfgOwners();
    };
    box.appendChild(chip);
  });
}

function addCfgOwner() {
  const el = $('cfgOwnerInput');
  const v = (el.value || '').trim();
  if (!/^\d{5,12}$/.test(v)) return toast('QQ 号格式不对（5-12 位数字）', true);
  if (cfgOwners.includes(v)) { el.value = ''; return toast('这个号已经在列表里'); }
  cfgOwners.push(v);
  el.value = '';
  renderCfgOwners();
}

function fillConfigWeb(r) {
  $('cfgName').textContent = '· ' + (r.name || state.current);
  $('cfgTulpaUrl').value = r.tulpa_url || '';
  $('cfgOnebotBackend').value = r.onebot_backend || 'napcat';
  $('cfgOnebotUrl').value = r.onebot_url || '';
  $('cfgOnebotWsUrl').value = r.onebot_ws_url || '';
  $('cfgOnebotToken').value = r.onebot_token || '';
  $('cfgOnebotWsToken').value = r.onebot_ws_token || '';
  if ($('cfgNapcatDir')) $('cfgNapcatDir').value = r.napcat_dir || '';
  if ($('cfgNapcatWebui')) $('cfgNapcatWebui').value = r.napcat_webui || '';
  if ($('cfgNapcatPasswordMd5')) {
    $('cfgNapcatPasswordMd5').value = r.napcat_quick_password_md5 || '';
  }
  if ($('cfgNapcatPassword')) {
    $('cfgNapcatPassword').value = r.napcat_quick_password || '';
  }
  $('cfgApiKey').value = r.api_key || '';
  $('cfgReasoning').value = r.reasoning_effort || 'off';
  $('cfgReasoningIns').value = r.reasoning_effort_instruction || 'off';
  $('cfgWebMode').value = r.web_mode || 'fallback';
  cfgOwners = String(r.owner_qq || '').split(/[,，]/).map(x => x.trim()).filter(Boolean);
  renderCfgOwners();
  $('cfgDryRun').checked = !!r.dry_run;
  const v = r.voice || {};
  $('cfgVoiceMode').value = v.mode || 'auto';
  $('cfgVoiceKey').value = v.key || '';
  $('cfgVoiceName').value = v.name || '';
  $('cfgVoiceInstruct').value = v.instruct || '';
  cfgResetStatus();
}

async function openConfigWeb() {
  if (!api) {
    return openNotice('修改配置', PREVIEW_MODE
      ? '这是普通浏览器预览，拿不到 Python 接口。用 console_web.py 启动才能读写配置。'
      : '接口还没就绪');
  }
  const r = await api.config_state(state.current);
  if (!r.ok) return toast(r.msg || '读取配置失败', true);
  fillConfigWeb(r);
  $('maskConfigWeb').classList.add('show');
}

function collectConfigWeb() {
  return {
    tulpa_url: $('cfgTulpaUrl').value.trim(),
    onebot_backend: $('cfgOnebotBackend').value,
    onebot_url: $('cfgOnebotUrl').value.trim(),
    onebot_ws_url: $('cfgOnebotWsUrl').value.trim(),
    onebot_token: $('cfgOnebotToken').value.trim(),
    onebot_ws_token: $('cfgOnebotWsToken').value.trim(),
    napcat_dir: $('cfgNapcatDir') ? $('cfgNapcatDir').value.trim() : '',
    napcat_webui: $('cfgNapcatWebui') ? $('cfgNapcatWebui').value.trim() : '',
    napcat_quick_password_md5: $('cfgNapcatPasswordMd5')
      ? $('cfgNapcatPasswordMd5').value.trim() : '',
    napcat_quick_password: $('cfgNapcatPassword')
      ? $('cfgNapcatPassword').value.trim() : '',
    api_key: $('cfgApiKey').value.trim(),
    reasoning_effort: $('cfgReasoning').value,
    reasoning_effort_instruction: $('cfgReasoningIns').value,
    web_mode: $('cfgWebMode').value,
    owner_qq: cfgOwners.join(','),
    dry_run: $('cfgDryRun').checked,
    voice_mode: $('cfgVoiceMode').value,
    voice_key: $('cfgVoiceKey').value.trim(),
    voice_name: $('cfgVoiceName').value.trim(),
    voice_instruct: $('cfgVoiceInstruct').value.trim(),
  };
}

async function testConfigWeb(kind, statusId) {
  const el = $(statusId);
  if (!api) return;
  el.className = 'cfg-st';
  el.textContent = '测试中…';
  try {
    const r = await api.config_test(state.current, kind, collectConfigWeb());
    el.textContent = (r.ok ? '✓ ' : '✗ ') + (r.msg || '');
    el.className = 'cfg-st ' + (r.ok ? 'ok' : 'err');
  } catch (e) {
    el.textContent = '✗ ' + e;
    el.className = 'cfg-st err';
  }
}

async function deployNapcat(opts = {}) {
  const auto = !!opts.auto;
  if (!api) {
    if (!auto) {
      return openNotice('NapCat 部署', PREVIEW_MODE
        ? '普通浏览器预览拿不到接口，用 console_web.py 启动。'
        : '接口还没就绪');
    }
    return null;
  }
  const btn = $('btnNapcatDeploy');
  const st = $('cfgStNapcat');
  if (!auto && (!btn || btn.disabled)) return;
  if (btn && btn.disabled && !auto) return;
  const old = btn ? btn.textContent : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = '部署中…';
  }
  if (st) { st.className = 'cfg-st'; st.textContent = '正在下载/启动…'; }
  try {
    const r = await api.napcat_deploy(state.current);
    if (st) {
      st.textContent = (r.ok ? '✓ ' : '✗ ') + (r.msg || '');
      st.className = 'cfg-st ' + (r.ok ? 'ok' : 'err');
    }
    if (!r.ok) {
      if (r.need_captcha) {
        napcatVerifyShownFor = state.current;
        $('napcatVerifyText').textContent = r.msg ||
          '密码登录被 QQ 拦截，请在 NapCat 验证页面完成验证后重新检测。';
        try {
          const info = await api.napcat_webui_info(state.current);
          if (info && info.ok) $('napcatVerifyToken').value = info.token || '';
        } catch (e) {}
        $('maskNapcatVerify').classList.add('show');
        return r;
      }
      if (auto) {
        toast('NapCat 自动部署失败：' + (r.msg || '未知错误'), true);
      } else {
        openNotice('NapCat 部署失败', r.msg || '未知错误');
      }
      return r;
    }
    $('maskNapcatVerify').classList.remove('show');
    napcatVerifyShownFor = '';
    if (auto) {
      await refreshState();
      openNotice('NapCat 自动登录', r.msg || '部署完成，已尝试快速登录。');
    } else {
      await openConfigWeb();
      openNotice('NapCat 已启动', r.msg || '请到 NapCat WebUI 登录');
    }
    return r;
  } catch (e) {
    if (st) { st.textContent = '✗ ' + e; st.className = 'cfg-st err'; }
    if (auto) toast('NapCat 自动部署失败：' + e, true);
    else openNotice('NapCat 部署失败', String(e));
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = old;
    }
  }
}

async function saveConfigWeb() {
  if (!api) return;
  const cfg = collectConfigWeb();
  const r = await api.config_save(state.current, cfg);
  if (!r.ok) return toast(r.msg || '保存失败', true);
  toast(r.msg || '配置已保存');
  if (r.warning) openNotice('配置已保存，但有提醒', r.warning);
  else $('maskConfigWeb').classList.remove('show');
  await refreshState();

  // 保存 NapCat 配置后自动部署，并用刚保存的密码尝试快速/密码登录。
  const autoLogin = cfg.onebot_backend === 'napcat'
    && (cfg.napcat_quick_password || cfg.napcat_quick_password_md5);
  if (autoLogin) {
    toast('配置已保存，正在自动部署并快速登录…');
    await deployNapcat({auto: true});
  }
}

/* ---------------- 账号管理 ---------------- */
let accData = null;

function setAccHint(text, isErr) {
  const el = $('accHint');
  if (!el) return;
  el.textContent = text || '';
  el.classList.toggle('err', !!isErr);
}

async function openAccounts() {
  if (!api) {
    return openNotice('账号管理', PREVIEW_MODE
      ? '这是普通浏览器预览，拿不到 Python 接口。用 console_web.py 启动才能管理账号。'
      : '接口还没就绪');
  }
  const r = await api.accounts_state();
  if (!r.ok) return toast(r.msg || '读取账号失败', true);
  accData = r;
  setAccHint('');
  renderAccounts();
  $('maskAccounts').classList.add('show');
}

/* 操作成功后只刷新账号弹窗，不碰主界面 5 秒轮询；输入框不会被清掉。 */
async function reloadAccounts() {
  if (!api) return;
  try {
    const r = await api.accounts_state();
    if (r.ok) {
      accData = r;
      renderAccounts();
    }
  } catch (e) { /* 忽略刷新失败，界面保留旧数据 */ }
}

function renderAccounts() {
  const box = $('accList');
  box.innerHTML = '';
  const accounts = (accData && accData.accounts) || [];
  if (!accounts.length) {
    box.innerHTML = '<div class="muted" style="padding:10px">'
      + '还没有账号。在下面添加，或把已有的实例目录导入。</div>';
  }
  accounts.forEach(acc => {
    const div = document.createElement('div');
    div.className = 'acc-item' + (acc.enabled ? '' : ' off')
      + (acc.running ? ' running' : '');
    div.innerHTML = `
      <span class="acc-dot"></span>
      <div class="acc-main">
        <div class="acc-name"></div>
        <div class="acc-sub"></div>
      </div>
      <div class="acc-actions">
        <button class="btn sm ghost" data-act="toggle"></button>
        <button class="btn sm ghost" data-act="rename">改名</button>
        <button class="btn sm ghost" data-act="remove">删除</button>
        <button class="btn sm" data-act="onebot">🔧 OneBot</button>
      </div>`;
    div.querySelector('.acc-name').textContent = acc.name;
    const bits = [
      acc.account ? `QQ ${acc.account}` : '未绑 QQ',
      acc.enabled ? '启用' : '停用',
      `${acc.groups || 0} 个群`,
      acc.running ? '运行中' : '已停止',
      acc.key ? `key ${acc.key}` : '',
    ].filter(Boolean);
    if (!acc.exists) bits.push('配置缺失');
    div.querySelector('.acc-sub').textContent = bits.join(' · ');
    const toggle = div.querySelector('[data-act="toggle"]');
    toggle.textContent = acc.enabled ? '停用' : '启用';

    toggle.onclick = async () => {
      toggle.disabled = true;
      try {
        const r = await api.account_toggle(acc.name);
        if (!r.ok) return toast(r.msg || '切换失败', true);
        if (r.state) { state = r.state; render(); }
        await reloadAccounts();
        setAccHint(r.msg || '已切换');
        toast(r.msg || '已切换');
      } finally { toggle.disabled = false; }
    };

    div.querySelector('[data-act="rename"]').onclick = async () => {
      const input = prompt(`把账号「${acc.name}」改名为：`, acc.name);
      if (input === null) return;
      const name = input.trim();
      if (!name || name === acc.name) return;
      const wasCurrent = !!state && state.current === acc.name;
      const r = await api.account_rename(acc.name, name);
      if (!r.ok) return toast(r.msg || '改名失败', true);
      // 改的是当前账号时，state.current 必须跟着换，否则整个界面会切走。
      if (r.state) state = r.state;
      if (wasCurrent && state) state.current = name;
      if (state) render();
      await reloadAccounts();
      setAccHint(r.msg || '已改名');
      toast(r.msg || '已改名');
    };

    div.querySelector('[data-act="remove"]').onclick = async () => {
      if (!confirm(`删除账号「${acc.name}」？\n\n`
        + '只从 accounts.ini 移除，实例目录保留；之后可以再导入。')) return;
      const wasCurrent = !!state && state.current === acc.name;
      const r = await api.account_remove(acc.name, false);
      if (!r.ok) return toast(r.msg || '删除失败', true);
      if (r.state) state = r.state;
      if (wasCurrent && state && !state.current) {
        state.current = (state.instances && state.instances[0])
          ? state.instances[0].name : '';
      }
      if (state) render();
      await reloadAccounts();
      setAccHint(r.msg || '已删除');
      toast(r.msg || '已删除');
    };

    div.querySelector('[data-act="onebot"]').onclick = async () => {
      const btn = div.querySelector('[data-act="onebot"]');
      const label = btn.textContent;
      btn.disabled = true;
      btn.textContent = '配置中…';
      setAccHint(`正在配置 ${acc.name} 的 OneBot，可能要 10–30 秒…`);
      try {
        const r = await api.onebot_configure(acc.name);
        setAccHint(r.msg || '', !r.ok);
        toast(r.ok ? `${acc.name} 的 OneBot 已配置`
                   : `${acc.name} 的 OneBot 配置失败`, !r.ok);
        if (r.ok) await reloadAccounts();
      } catch (e) {
        setAccHint('配置失败：' + e, true);
        toast('配置失败：' + e, true);
      } finally {
        btn.disabled = false;
        btn.textContent = label;
      }
    };

    box.appendChild(div);
  });

  // 添加区：复制来源
  const sel = $('accCopy');
  const prev = sel.value;
  sel.innerHTML = '';
  const none = document.createElement('option');
  none.value = '';
  none.textContent = '复制自：模板';
  sel.appendChild(none);
  accounts.forEach(a => {
    const opt = document.createElement('option');
    opt.value = a.name;
    opt.textContent = '复制自：' + a.name;
    sel.appendChild(opt);
  });
  if ([...sel.options].some(o => o.value === prev)) sel.value = prev;

  // 未登记目录
  const un = (accData && accData.untracked) || [];
  $('accUntracked').textContent = un.length
    ? `发现 ${un.length} 个未登记目录：${un.join('、')}`
    : '';
  $('btnAccImport').disabled = !un.length;
}

async function addAccount() {
  const name = ($('accName').value || '').trim();
  const qq = ($('accQQ').value || '').trim();
  const copyFrom = $('accCopy').value || '';
  if (!name) return toast('账号名不能为空', true);
  const btn = $('btnAccAdd');
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = '添加中…';
  try {
    const r = await api.account_add(name, qq, copyFrom);
    if (!r.ok) return toast(r.msg || '添加失败', true);
    if (r.state) { state = r.state; render(); }
    $('accName').value = '';
    $('accQQ').value = '';
    await reloadAccounts();
    setAccHint(r.msg || '已添加');
    toast(r.msg || '已添加');
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}

async function importAccounts() {
  const btn = $('btnAccImport');
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = '导入中…';
  try {
    const r = await api.account_import();
    if (!r.ok) return toast(r.msg || '导入失败', true);
    if (r.state) { state = r.state; render(); }
    await reloadAccounts();
    setAccHint(r.msg || '已导入');
    toast(r.msg || '已导入');
  } finally {
    btn.disabled = !(((accData && accData.untracked) || []).length);
    btn.textContent = label;
  }
}

/* ---------------- 动态背景 ---------------- */
function applyMotion(on) {
  document.body.classList.toggle('no-motion', !on);
  $('motionBtn').textContent = on ? '✦ 背景：动态' : '✦ 背景：静态';
  try { localStorage.setItem('console.motion', on ? '1' : '0'); } catch (e) {}
}
let motionOn = true;

/* ---------------- 玻璃 / 主题 ---------------- */
const GLASS = ['on', 'bar', 'off'];
const GLASS_LABEL = { on: '全开', bar: '只顶栏', off: '关' };
let glassIdx = 0;
function applyGlass() {
  const mode = GLASS[glassIdx];
  document.body.classList.toggle('glass-bar', mode === 'bar');
  document.body.classList.toggle('glass-off', mode === 'off');
  $('glassBtn').textContent = `◫ 玻璃：${GLASS_LABEL[mode]}`;
}

/* ---------------- 插件面板 ---------------- */
let pluginUiFor = '';
let pluginUiData = null;
let pluginTabsData = [];
let pluginThemeVars = [];

function applyPluginTheme(theme) {
  const root = document.documentElement;
  (pluginThemeVars || []).forEach(name => root.style.removeProperty(name));
  pluginThemeVars = [];
  const vars = theme && theme.vars || {};
  Object.keys(vars).forEach(name => {
    if (name.indexOf('--') !== 0) return;
    root.style.setProperty(name, String(vars[name]));
    pluginThemeVars.push(name);
  });
}

function renderPluginTabs(tabs) {
  pluginTabsData = tabs || [];
  document.querySelectorAll('.nav-tab.plugin-nav-tab').forEach(el => el.remove());
  const nav = $('mainNav');
  if (!nav) return;
  pluginTabsData.forEach(tab => {
    const btn = document.createElement('button');
    btn.className = 'nav-tab plugin-nav-tab';
    btn.dataset.page = 'plugin:' + tab.id;
    btn.textContent = `${tab.icon || '🧩'} ${tab.title || tab.id}`;
    btn.onclick = () => switchView('plugin:' + tab.id);
    nav.appendChild(btn);
  });
}

function showPluginView(tabId) {
  closeAllMasks();
  const tab = pluginTabsData.find(t => t.id === tabId);
  if (!tab) return switchView('console');
  if (!pluginUiData) return loadPluginUi(true).then(() => showPluginView(tabId));
  const panel = (pluginUiData.panels || []).find(p => p.id === tab.panel);
  const page = $('pagePlugin');
  const body = $('pluginPageBody');
  if (!page || !body) return;
  document.querySelector('main').style.display = 'none';
  if ($('pagePlugin')) $('pagePlugin').classList.remove('plugin-no-scroll');
  $('pageRelations').hidden = true;
  page.hidden = false;
  page.classList.toggle('plugin-no-scroll',
    tab.plugin_id === 'system-memory');
  currentView = 'plugin:' + tabId;
  document.querySelectorAll('.nav-tab').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.page === 'plugin:' + tabId);
  });
  $('pluginPageTitle').textContent = `${tab.icon || '🧩'} ${tab.title || tab.id}`;
  $('pluginPageSub').textContent = `${tab.plugin_id} · 插件标签页`;
  body.innerHTML = '';
  if (!panel) {
    body.textContent = '插件没有提供对应面板';
    return;
  }
  if (panel.layout && panel.layout.length) {
    body.append(renderPluginLayout(panel));
  } else if (panel.html) {
    body.append(createPluginFrame(panel, 'plugin-frame plugin-page-frame'));
  } else if (panel.content) {
    const pre = document.createElement('pre');
    pre.className = 'plugin-panel-content';
    pre.textContent = panel.content;
    body.append(pre);
  }
}

/* ---------------- 插件 iframe Host API ---------------- */
const pluginFrameMeta = new Map();   // iframe -> {pluginId, panelId}
const pluginFrameWindows = new Map(); // contentWindow -> frame meta

function pluginBootstrapScript() {
  return `
(function(){
  const pending = new Map();
  let seq = 0;
  function call(method, args) {
    return new Promise((resolve, reject) => {
      const id = ++seq;
      pending.set(id, {resolve, reject});
      parent.postMessage({__wanxiangge: true, id, method, args}, '*');
    });
  }
  window.addEventListener('message', e => {
    const d = e.data;
    if (!d || d.__wanxianggeReply !== true) return;
    const p = pending.get(d.id);
    if (!p) return;
    pending.delete(d.id);
    if (d.ok) p.resolve(d.result);
    else p.reject(new Error(d.error || 'host error'));
  });
  window.PluginHost = {
    callAction: (action, args) => call('callAction', {action, args: args || {}}),
    openPanel: id => call('openPanel', {id}),
    getConfig: () => call('getConfig', {}),
    saveConfig: cfg => call('saveConfig', {config: cfg}),
    log: msg => call('log', {message: String(msg)}),
    resize: height => call('resize', {height}),
  };
  function reportSize() {
    const h = Math.max(
      document.documentElement.scrollHeight || 0,
      document.body ? document.body.scrollHeight : 0,
      40);
    parent.postMessage({__wanxiangge: true, type: 'resize',
      height: h}, '*');
  }
  window.addEventListener('load', () => {
    reportSize();
    setTimeout(reportSize, 60);
    setTimeout(reportSize, 240);
    setTimeout(reportSize, 600);
  });
  window.addEventListener('resize', reportSize);
  if (window.ResizeObserver && document.body) {
    new ResizeObserver(reportSize).observe(document.body);
  }
  parent.postMessage({__wanxiangge: true, type: 'ready'}, '*');
})();`;
}

function buildPluginSrcdoc(panel) {
  const scripts = (panel.scripts || []).map(s => '<script>' + s + '<\/script>')
    .join('\n');
  return '<!doctype html><html><head><meta charset="utf-8">'
    + '<style>html,body{margin:0;padding:0;background:#070d14;color:#dce8f2;'
    + 'font:13px/1.7 "Microsoft YaHei UI",sans-serif}'
    + (panel.css || '') + '</style></head><body>'
    + (panel.html || '')
    + '<script>' + pluginBootstrapScript() + '<\/script>'
    + scripts + '</body></html>';
}

function createPluginFrame(panel, className) {
  const frame = document.createElement('iframe');
  frame.className = className || 'plugin-frame';
  frame.setAttribute('sandbox', 'allow-scripts');
  frame.srcdoc = buildPluginSrcdoc(panel);
  const meta = {pluginId: panel.plugin_id, panelId: panel.id};
  pluginFrameMeta.set(frame, meta);
  if (frame.contentWindow) pluginFrameWindows.set(frame.contentWindow, meta);
  frame.addEventListener('load', () => {
    if (frame.contentWindow) pluginFrameWindows.set(frame.contentWindow, meta);
  });
  return frame;
}

async function pluginHostCall(meta, method, args) {
  if (!meta) throw new Error('未知插件 frame');
  if (method === 'callAction') {
    let r = await api.plugin_action(state.current, meta.pluginId,
                                    args.action, args.args || {}, false);
    if (r.need_confirm) {
      if (!confirm(`插件「${meta.pluginId}」请求执行「${args.action}」，是否允许？`)) {
        throw new Error('用户取消');
      }
      r = await api.plugin_action(state.current, meta.pluginId,
                                  args.action, args.args || {}, true);
    }
    return r;
  }
  if (method === 'openPanel') {
    await openPlugins(args.id);
    return {ok: true};
  }
  if (method === 'getConfig') {
    const r = await api.plugin_state(state.current);
    const p = (r.plugins || []).find(x => x.id === meta.pluginId);
    return p ? p.config : {};
  }
  if (method === 'saveConfig') {
    const r = await api.plugin_save_config(state.current, meta.pluginId,
                                            args.config || {});
    if (!r.ok) throw new Error(r.msg || '保存失败');
    return r;
  }
  if (method === 'log') {
    console.log('[plugin:' + meta.pluginId + ']', args.message);
    return {ok: true};
  }
  if (method === 'resize') {
    return {ok: true};
  }
  throw new Error('不支持的方法：' + method);
}

window.addEventListener('message', async event => {
  const data = event.data;
  if (!data || data.__wanxiangge !== true) return;
  let meta = pluginFrameWindows.get(event.source);
  if (!meta) {
    // 面板脚本可能早于 iframe load 事件执行；按 contentWindow 反查。
    for (const [frame, info] of pluginFrameMeta.entries()) {
      if (frame.contentWindow === event.source) {
        meta = info;
        pluginFrameWindows.set(event.source, info);
        break;
      }
    }
  }
  if (!meta) return;
  if (data.type === 'resize') {
    const frame = [...pluginFrameMeta.entries()]
      .find(([, m]) => m === meta);
    if (frame) {
      const h = Math.max(80, Math.min(12000, Number(data.height) || 0));
      frame[0].style.height = h + 'px';
    }
    return;
  }
  if (data.type === 'ready') return;
  if (!data.id) return;
  try {
    const result = await pluginHostCall(meta, data.method, data.args || {});
    if (data.method === 'callAction' && result && result.ok === false) {
      throw new Error(result.msg || '插件动作失败');
    }
    event.source.postMessage({__wanxianggeReply: true, id: data.id,
      ok: true, result}, '*');
  } catch (err) {
    event.source.postMessage({__wanxianggeReply: true, id: data.id,
      ok: false, error: String(err && err.message || err)}, '*');
  }
});

function pluginSchemaProps(schema) {
  if (!schema || typeof schema !== 'object') return {};
  if (schema.type === 'object' && schema.properties) return schema.properties;
  return schema;
}

function pluginFieldValue(spec, value) {
  if (value !== undefined && value !== null) return value;
  if (spec && spec.default !== undefined) return spec.default;
  if (spec && spec.type === 'boolean') return false;
  if (spec && (spec.type === 'integer' || spec.type === 'number')) return 0;
  return '';
}

function renderPluginButtons(buttons) {
  const side = $('pluginSidebar');
  const top = $('pluginToolbar');
  if (!side || !top) return;
  side.innerHTML = '';
  top.innerHTML = '';
  (buttons || []).forEach(btn => {
    const el = document.createElement('button');
    el.className = 'btn sm' + (btn.placement === 'toolbar' ? ' ghost' : '');
    el.style.justifyContent = 'flex-start';
    el.textContent = `${btn.icon || '🧩'} ${btn.label}`;
    el.title = `${btn.plugin_id} / ${btn.action}`;
    el.onclick = () => handlePluginButton(btn);
    (btn.placement === 'toolbar' ? top : side).appendChild(el);
  });
  side.style.display = side.children.length ? 'flex' : 'none';
  top.style.display = top.children.length ? 'inline-flex' : 'none';
}

function renderPluginWidgets(widgets) {
  const zones = {
    main: $('pluginMainWidgets'),
    left: $('pluginLeftWidgets'),
    right: $('pluginRightWidgets'),
    'main-bottom': $('pluginMainBottomWidgets'),
    'left-bottom': $('pluginLeftBottomWidgets'),
    'right-bottom': $('pluginRightBottomWidgets'),
  };
  Object.values(zones).forEach(z => { if (z) z.innerHTML = ''; });
  (widgets || []).forEach(widget => {
    const zone = zones[widget.placement] || zones.main;
    if (!zone) return;
    const card = document.createElement('div');
    card.className = 'card plugin-widget';
    const head = document.createElement('div');
    head.className = 'card-h';
    head.textContent = widget.title || widget.id;
    card.append(head);
    const body = document.createElement('div');
    body.className = 'plugin-widget-body';
    if (widget.description) {
      const desc = document.createElement('div');
      desc.className = 'plugin-widget-desc';
      desc.textContent = widget.description;
      body.append(desc);
    }
    if (widget.layout && widget.layout.length) {
      body.append(renderPluginLayout(widget));
    } else if (widget.html) {
      body.append(createPluginFrame(widget,
        'plugin-frame plugin-widget-frame'));
    }
    card.append(body);
    zone.append(card);
  });
  Object.values(zones).forEach(z => {
    if (z) z.style.display = z.children.length ? 'flex' : 'none';
  });
}

async function handlePluginButton(btn, args) {
  if (btn.action === 'open_panel') {
    await openPlugins(btn.panel_id);
    return;
  }
  if (btn.action === 'plugin_action') {
    let confirmed = false;
    if (btn.confirm) {
      if (!confirm(`确定执行「${btn.label}」？`)) return;
      confirmed = true;
    }
    let r = await api.plugin_action(state.current, btn.plugin_id,
                                   btn.plugin_action, args || {},
                                   confirmed);
    if (r.need_confirm) {
      if (!confirm(`确定执行「${btn.label}」？`)) return;
      r = await api.plugin_action(state.current, btn.plugin_id,
                                  btn.plugin_action, args || {}, true);
    }
    if (!r.ok) return toast(r.msg || '插件动作失败', true);
    toast('插件动作完成：' + (typeof r.result === 'string'
      ? r.result : JSON.stringify(r.result)));
    await loadPluginUi(true);
  }
}

async function loadPluginUi(force) {
  if (!api || !state) return;
  if (!force && pluginUiFor === state.current) return;
  pluginUiFor = state.current;
  try {
    const r = await api.plugin_ui(state.current);
    if (!r.ok) return;
    pluginUiData = r;
    renderPluginButtons(r.buttons || []);
    renderPluginWidgets(r.widgets || []);
    renderPluginTabs(r.tabs || []);
    applyPluginTheme(r.theme || {});
  } catch (e) {
    // 控制台没启动时忽略
  }
}

function maybeLoadPluginUi() {
  if (!api || !state || !state.current) return;
  if (pluginUiFor === state.current) return;
  loadPluginUi(false);
}

function pluginLayoutField(node, inputs) {
  const wrap = document.createElement('label');
  wrap.className = 'plugin-layout-field';
  const label = document.createElement('span');
  label.textContent = node.label || node.name || '';
  if (label.textContent) wrap.append(label);
  let input;
  if (node.type === 'radio') {
    const group = document.createElement('div');
    group.className = 'plugin-layout-radios';
    (node.options || []).forEach(opt => {
      const item = document.createElement('label');
      item.className = 'plugin-layout-radio';
      const r = document.createElement('input');
      r.type = 'radio';
      r.name = node.name || '';
      r.value = String(opt.value !== undefined ? opt.value : opt);
      r.checked = String(r.value) === String(node.value);
      r.dataset.layoutName = node.name || '';
      const text = document.createElement('span');
      text.textContent = opt.label !== undefined ? opt.label : opt;
      item.append(r, text);
      group.append(item);
      inputs.push(r);
    });
    wrap.append(group);
  } else if (node.type === 'select') {
    input = document.createElement('select');
    (node.options || []).forEach(opt => {
      const o = document.createElement('option');
      o.value = String(opt.value !== undefined ? opt.value : opt);
      o.textContent = opt.label !== undefined ? opt.label : opt;
      if (String(o.value) === String(node.value)) o.selected = true;
      input.append(o);
    });
    input.dataset.layoutName = node.name || '';
    input.className = 'plugin-layout-input';
    wrap.append(input);
    inputs.push(input);
  } else if (node.type === 'number') {
    input = document.createElement('input');
    input.type = 'number';
    input.value = node.value !== undefined ? node.value : 0;
    if (node.min !== undefined) input.min = node.min;
    if (node.max !== undefined) input.max = node.max;
    input.dataset.layoutName = node.name || '';
    input.className = 'plugin-layout-input';
    wrap.append(input);
    if (node.suffix) {
      const suffix = document.createElement('em');
      suffix.textContent = node.suffix;
      wrap.append(suffix);
    }
    inputs.push(input);
  } else if (node.type === 'text') {
    input = document.createElement('input');
    input.type = 'text';
    input.value = node.value || '';
    input.dataset.layoutName = node.name || '';
    input.className = 'plugin-layout-input';
    wrap.append(input);
    inputs.push(input);
  }
  return wrap;
}

function renderPluginLayout(panel) {
  const root = document.createElement('div');
  root.className = 'plugin-layout';
  const inputs = [];
  const values = () => {
    const out = {};
    inputs.forEach(el => {
      if (!el.dataset.layoutName) return;
      if (el.type === 'radio' && !el.checked) return;
      let v = el.value;
      if (el.type === 'number') v = Number(v);
      out[el.dataset.layoutName] = v;
    });
    return out;
  };
  const renderNode = (node) => {
    if (!node || typeof node !== 'object') return null;
    if (node.type === 'section') {
      const section = document.createElement('div');
      section.className = 'plugin-layout-section';
      const head = document.createElement('div');
      head.className = 'plugin-layout-head';
      const title = document.createElement('b');
      title.textContent = node.title || '';
      head.append(title);
      if (node.badge) {
        const badge = document.createElement('span');
        badge.className = 'plugin-layout-badge';
        badge.textContent = node.badge;
        head.append(badge);
      }
      section.append(head);
      (node.children || []).forEach(child => {
        const el = renderNode(child);
        if (el) section.append(el);
      });
      return section;
    }
    if (node.type === 'row') {
      const row = document.createElement('div');
      row.className = 'plugin-layout-row';
      (node.children || []).forEach(child => {
        const el = renderNode(child);
        if (el) row.append(el);
      });
      return row;
    }
    if (node.type === 'button') {
      const btn = document.createElement('button');
      btn.className = 'btn sm primary';
      btn.textContent = node.label || '执行';
      btn.onclick = () => handlePluginButton({
        plugin_id: panel.plugin_id,
        action: node.action || 'plugin_action',
        plugin_action: node.plugin_action || '',
        confirm: !!node.confirm,
        label: node.label || '执行',
      }, values());
      return btn;
    }
    return pluginLayoutField(node, inputs);
  };
  (panel.layout || []).forEach(node => {
    const el = renderNode(node);
    if (el) root.append(el);
  });
  return root;
}

async function openPlugins(panelId) {
  if (!api) return openNotice('插件面板', PREVIEW_MODE
    ? '普通浏览器预览拿不到接口。'
    : '接口还没就绪');
  const box = $('pluginPanels');
  const hint = $('pluginPanelsHint');
  box.innerHTML = '';
  hint.textContent = '正在读取插件…';
  $('maskPlugins').classList.add('show');
  try {
    const r = await api.plugin_ui(state.current);
    if (!r.ok) {
      hint.textContent = '加载失败：' + (r.msg || '未知错误');
      return;
    }
    pluginUiData = r;
    pluginUiFor = state.current;
    renderPluginButtons(r.buttons || []);
    renderPluginWidgets(r.widgets || []);
    renderPluginTabs(r.tabs || []);
    applyPluginTheme(r.theme || {});
    const panels = r.panels || [];
    hint.textContent = panels.length
      ? `已加载 ${panels.length} 个插件面板`
      : '没有注册任何插件面板。';
    panels.forEach(panel => {
      const card = document.createElement('div');
      card.className = 'plugin-panel';
      card.dataset.panelId = panel.id || '';
      const title = document.createElement('div');
      title.className = 'plugin-panel-title';
      title.textContent = panel.title || panel.id || '未命名插件';
      const desc = document.createElement('div');
      desc.className = 'plugin-panel-desc';
      desc.textContent = panel.description || '';
      const content = document.createElement('pre');
      content.className = 'plugin-panel-content';
      content.textContent = panel.content || '';
      card.append(title);
      if (panel.description) card.append(desc);
      if (panel.layout && panel.layout.length) {
        card.append(renderPluginLayout(panel));
      } else if (panel.html) {
        card.append(createPluginFrame(panel, 'plugin-frame'));
      } else if (panel.content) {
        card.append(content);
      }
      box.appendChild(card);
    });
    if (panelId) {
      const target = [...box.querySelectorAll('.plugin-panel')]
        .find(x => x.dataset.panelId === panelId);
      if (target) setTimeout(() => target.scrollIntoView({block: 'start'}), 80);
    }
  } catch (e) {
    hint.textContent = '加载失败：' + e;
  }
}

/* ---------------- 初始化 ---------------- */
async function openPluginManagerPage() {
  if (!api) return openNotice('插件管理', PREVIEW_MODE
    ? '普通浏览器预览拿不到接口。'
    : '接口还没就绪');
  closeAllMasks();
  if (!pluginTabsData.some(t => t.id === 'plugin-manager')) {
    await loadPluginUi(true);
  }
  if (pluginTabsData.some(t => t.id === 'plugin-manager')) {
    switchView('plugin:plugin-manager');
  } else {
    openPlugins();
  }
}

/* ---------------- 记忆状态总览 ---------------- */
let memoryOverviewBusy = false;
let memoryOverviewAt = 0;

async function renderMemoryOverview() {
  if (!api || !state || memoryOverviewBusy) return;
  if (Date.now() - memoryOverviewAt < 5000) return;
  memoryOverviewAt = Date.now();
  memoryOverviewBusy = true;
  try {
    const r = await api.plugin_action(state.current, 'system-memory',
                                      'stats', {});
    if (!r.ok) throw new Error(r.msg || '记忆系统不可用');
    const s = r.result || {};
    $('memoryFragments').textContent = s.fragments ?? '—';
    $('memoryLinks').textContent = s.links ?? '—';
    $('memoryDiaries').textContent = s.diary_days ?? '—';
    $('memoryDreams').textContent = s.dreams ?? '—';
    const st = s.state || {};
    const bits = [];
    if (st.last_diary) bits.push('最近日记 ' + st.last_diary);
    if (st.last_dream) {
      bits.push('最近梦境 ' + new Date(st.last_dream * 1000)
        .toLocaleString());
    }
    $('memoryLatest').textContent = bits.join(' · ') || '还没有日记或梦境';
  } catch (e) {
    $('memoryFragments').textContent = '—';
    $('memoryLinks').textContent = '—';
    $('memoryDiaries').textContent = '—';
    $('memoryDreams').textContent = '—';
    $('memoryLatest').textContent = '记忆系统未加载';
  } finally {
    memoryOverviewBusy = false;
  }
}

async function openMemoryPage() {
  if (!pluginTabsData.some(t => t.id === 'memory')) {
    await loadPluginUi(true);
  }
  if (pluginTabsData.some(t => t.id === 'memory')) {
    switchView('plugin:memory');
  } else {
    toast('记忆插件未加载', true);
  }
}

function bind() {
  $('btnStart').onclick = startRunner;
  $('btnStop').onclick = stopRunner;
  $('btnSync').onclick = async () => {
    await api.sync(state.current);
    toast('同步已开始，看日志');
  };
  $('btnConfig').onclick = openConfigWeb;
  $('btnChat').onclick = openChat;
  $('btnPlugins').onclick = openPluginManagerPage;
  if ($('btnMemoryPage')) $('btnMemoryPage').onclick = openMemoryPage;
  if ($('btnMemoryDiary')) {
    $('btnMemoryDiary').onclick = async () => {
      const r = await api.plugin_action(state.current, 'system-memory',
                                        'request_diary', {});
      toast(r.ok ? '已排队：写昨天日记'
                 : (r.msg || '操作失败'), !r.ok);
    };
  }
  if ($('btnMemoryDream')) {
    $('btnMemoryDream').onclick = async () => {
      const r = await api.plugin_action(state.current, 'system-memory',
                                        'request_dream', {});
      toast(r.ok ? '已排队：做一次梦'
                 : (r.msg || '操作失败'), !r.ok);
    };
  }
  if ($('btnPluginPageClose')) {
    $('btnPluginPageClose').onclick = () => switchView('console');
  }
  $('btnChatSend').onclick = () => sendChat();
  $('btnChatClear').onclick = clearChat;
  $('chatInput').addEventListener('input', chatInputResize);
  $('chatInput').addEventListener('keydown', e => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      sendChat();
    }
  });
  document.querySelectorAll('.chat-chip').forEach(chip => {
    chip.onclick = () => {
      $('chatInput').value = chip.dataset.prompt || chip.textContent || '';
      chatInputResize();
      $('chatInput').focus();
    };
  });
  setInterval(updateChatClock, 1000);
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && $('maskChat').classList.contains('show')) {
      $('maskChat').classList.remove('show');
    }
  });
  $('btnKnowledge').onclick = () => api.open_knowledge(state.current);
  document.querySelectorAll('.nav-tab').forEach(btn => {
    btn.onclick = () => switchView(btn.dataset.page);
  });
  $('btnRelRefresh').onclick = () => refreshRelations(false);
  $('btnRelGen').onclick = () => refreshRelations(true);
  const relCanvas = $('relCanvas');
  relCanvas.addEventListener('mousemove', onRelMouseMove);
  relCanvas.addEventListener('mouseleave', onRelMouseLeave);
  window.addEventListener('resize', () => { if (currentView === 'relations') resizeRelationsCanvas(); });
  $('btnInstruction').onclick = openInstruction;
  $('btnSendInstruction').onclick = sendInstruction;
  $('btnRefreshGroups').onclick = refreshGroups;
  $('btnClearGroups').onclick = () => {
    $('groups').querySelectorAll('.group').forEach(g => g.classList.remove('on'));
    markDirty('groups');
    $('groupCount').textContent = `已选 0 / ${state.groups.length}（未保存）`;
  };
  ['inpMessages', 'inpSummary'].forEach(id => {
    $(id).addEventListener('input', () => markDirty('context'));
  });
  ['inpWait'].forEach(id => {
    $(id).addEventListener('input', () => markDirty('behavior'));
  });
  ['selMode', 'tgDry', 'tgAuto', 'tgFriends'].forEach(id => {
    $(id).addEventListener('change', () => markDirty('behavior'));
  });
  ['selPersona', 'selAgents'].forEach(id => {
    $(id).addEventListener('change', () => markDirty('persona'));
  });
  $('btnSaveGroups').onclick = saveGroups;
  $('btnSaveContext').onclick = saveContext;
  $('btnSaveBehavior').onclick = saveBehavior;
  $('btnClearLog').onclick = async () => {
    await api.clear_logs(state.current);
    resetLogs();
  };
  $('autoChip').onclick = () => {
    autoScroll = !autoScroll;
    $('autoChip').textContent = autoScroll ? '自动滚动' : '手动';
  };
  $('logGroup').onchange = e => {
    logGroup = e.target.value || '';
    applyLogFilter();
  };
  $('motionBtn').onclick = () => {
    motionOn = !motionOn;
    applyMotion(motionOn);
  };
  $('glassBtn').onclick = () => {
    glassIdx = (glassIdx + 1) % GLASS.length;
    applyGlass();
  };
  $('themeBtn').onclick = () => document.body.classList.toggle('light');

  document.querySelectorAll('[data-close]').forEach(btn => {
    btn.onclick = () => {
      const id = btn.dataset.close;
      if (id === 'maskInstruction') closeInstruction();
      else $(id).classList.remove('show');
    };
  });

  // 还没移植的对话框
  $('btnReq').onclick = openReq;
  $('btnReqSave').onclick = saveReq;
  $('btnReqClear').onclick = clearReq;
  $('btnReqOpen').onclick = openReqManual;
  $('reqManual').addEventListener('keydown', e => {
    if (e.key === 'Enter') openReqManual();
  });
  $('btnFriend').onclick = openFriends;
  $('btnFriendAdd').onclick = addFriendManual;
  $('btnFriendReload').onclick = openFriends;
  $('btnFriendsSave').onclick = saveFriends;
  $('friendManual').addEventListener('keydown', e => {
    if (e.key === 'Enter') addFriendManual();
  });
  $('btnQuick').onclick = openQuick;
  $('btnConfigSave').onclick = saveConfigWeb;
  $('cfgTestTulpa').onclick = () => testConfigWeb('tulpa', 'cfgStTulpa');
  $('cfgTestOnebot').onclick = () => testConfigWeb('onebot', 'cfgStOnebot');
  if ($('btnNapcatDeploy')) $('btnNapcatDeploy').onclick = deployNapcat;
  if ($('btnNapcatVerifyOpen')) $('btnNapcatVerifyOpen').onclick = async () => {
    const input = $('napcatVerifyToken');
    try {
      await navigator.clipboard.writeText(input.value || '');
      toast('Token 已复制，打开页面后粘贴到 Token 输入框');
    } catch (e) {}
    if (api) await api.open_napcat_webui(state.current);
  };
  if ($('btnNapcatVerifyCopy')) $('btnNapcatVerifyCopy').onclick = async () => {
    const input = $('napcatVerifyToken');
    try {
      await navigator.clipboard.writeText(input.value || '');
      toast('Token 已复制');
    } catch (e) {
      input.select();
      document.execCommand('copy');
      toast('Token 已复制');
    }
  };
  if ($('btnNapcatVerifyRetry')) $('btnNapcatVerifyRetry').onclick = async () => {
    $('maskNapcatVerify').classList.remove('show');
    await deployNapcat();
  };
  $('cfgTestLlm').onclick = () => testConfigWeb('llm', 'cfgStLlm');
  $('cfgTestVoice').onclick = () => testConfigWeb('voice', 'cfgStVoice');
  $('btnOwnerAdd').onclick = addCfgOwner;
  $('cfgOwnerInput').addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); addCfgOwner(); }
  });
  $('btnAccounts').onclick = openAccounts;
  $('btnAccAdd').onclick = addAccount;
  $('btnAccImport').onclick = importAccounts;
  $('accName').addEventListener('keydown', e => {
    if (e.key === 'Enter') addAccount();
  });
  $('accQQ').addEventListener('keydown', e => {
    if (e.key === 'Enter') addAccount();
  });
  $('btnRepair').onclick = repairSnow;
  $('btnBringUp').onclick = bringUp;
  $('btnSaveQuick').onclick = saveQuick;
}

async function startPolling() {
  if (logTimer) clearInterval(logTimer);
  if (stateTimer) clearInterval(stateTimer);
  logTimer = setInterval(pollLogs, 700);
  stateTimer = setInterval(refreshState, 5000);
  pollLogs();
}

const PREVIEW_MODE = !(window.pywebview && window.pywebview.api);

function init() {
  try {
    motionOn = localStorage.getItem('console.motion') !== '0';
  } catch (e) { motionOn = true; }
  applyMotion(motionOn);
  applyGlass();
  bind();
  if (window.pywebview && window.pywebview.api) {
    api = window.pywebview.api;
    boot();
  } else {
    toast('请用 console_web.py 启动（当前是普通浏览器预览）', true);
    // 预览模式：加载示例数据，方便调样式
    state = {
      current: '预览',
      instances: [{ name: '预览', account: '—', running: false, groups_selected: [] }],
      groups: [
        { id: '1:group:100000001', name: '示例群 A' },
        { id: '1:group:100000002', name: '示例群 B' },
      ],
      selected: ['100000001'],
      config: {
        account: '—', context_source: 'both', context_messages: '12',
        summary_attach: '10', compress_threshold: '30', persona: '',
        agents: 'AGENTS.md', mode: 'natural', wait_seconds: '15',
        friends: '', owner_qq: '', dry_run: 'false', daily_cap: '300',
        reasoning: 'off', reasoning_instruction: 'high',
        vision: 'true', web_mode: 'fallback',
      },
      personas: [], agents: [], auto_restart: false,
    };
    render();
    if (location.hash.includes('instr')) {
      $('maskInstruction').classList.add('show');
      $('instrPending').textContent = '排队 1 条';
      const box = $('instrList');
      box.innerHTML = '';
      [
        { status: 'pending', ok: true, time: '11-21 13:50:02', text: '给 100000004 禁言 10 分钟', reply: '', error: '' },
        { status: 'done', ok: true, time: '11-21 13:44:10', text: '统计这周考勤', reply: '这周考勤：3 人请假，2 人缺勤（详见战报）。' },
        { status: 'done', ok: false, time: '11-21 13:40:00', text: '查一下联盟公告', reply: '', error: '模型调用失败：HTTP 429' },
      ].forEach(j => {
        const div = document.createElement('div');
        div.className = 'instr-item';
        const chip = j.status === 'pending'
          ? '<span class="chip amber">排队中</span>'
          : (j.ok ? '<span class="chip green">完成</span>'
                  : '<span class="chip" style="color:#ffb3b8">失败</span>');
        div.innerHTML = `<div class="ihead">${chip}<span class="itime"></span></div>
          <div class="itext"></div><div class="ireply"></div>`;
        div.querySelector('.itime').textContent = j.time;
        div.querySelector('.itext').textContent = j.text;
        const rep = div.querySelector('.ireply');
        rep.textContent = j.ok ? (j.reply || '等 runner 认领…') : j.error;
        if (!j.ok) rep.classList.add('err');
        box.appendChild(div);
      });
    }
    if (location.hash.includes('friends')) {
      friendData = {
        saved: ['100000003'], account: '100000000', online: true, msg: '',
        friends: [
          { uid: '100000003', name: '示例成员' },
          { uid: '100000004', name: '成员 B' },
          { uid: '100000005', name: '成员 C' },
        ],
      };
      renderFriends();
      $('maskFriends').classList.add('show');
    }
    if (location.hash.includes('req')) {
      reqData = {
        dir: '实例\\预览\\群要求',
        groups: [
          { id: '100000001', name: '示例群 A', content: '这个群说话成熟一点，不发表情包。',
            chars: 17, exists: true, owner: '100000003', updated: '2026-11-21 13:40' },
          { id: '100000002', name: '示例群 B', content: '', chars: 0, exists: false,
            owner: '', updated: '' },
        ],
      };
      reqCurrent = '';
      renderReqList();
      selectReq('100000001');
      $('maskReq').classList.add('show');
    }
    if (location.hash.includes('quick')) {
      renderQuick({
        dir: '实例\\预览\\快捷回复',
        commands: [
          { id: 'rule', label: '群规则', type: 'text', mode: 'text',
            keyword: 'rule', content: '【群规则】\n\n1. 打城：开打前先建集结前哨…',
            content_file: '', enabled: true },
          { id: 'talk', label: '语音', type: 'voice', mode: 'once',
            keyword: 'talk', content: '在的，我在。', content_file: '', enabled: true },
        ],
      });
      $('maskQuick').classList.add('show');
    }
  }
}

document.addEventListener('visibilitychange', () => {
  document.body.classList.toggle('anim-paused', document.hidden);
});
window.addEventListener('blur', () => document.body.classList.add('anim-paused'));
window.addEventListener('focus', () => document.body.classList.remove('anim-paused'));

window.addEventListener('pywebviewready', () => {
  if (api) return;
  api = window.pywebview.api;
  boot();
});

document.addEventListener('DOMContentLoaded', init);
