(function () {
  var $ = function (id) { return document.getElementById(id); };
  var activeTab = 'raw';

  async function call(name, args) {
    var r = await window.PluginHost.callAction(name, args || {});
    if (!r || r.ok === false) throw new Error((r && r.msg) || '操作失败');
    return r.result || r;
  }

  function esc(s) { return String(s == null ? '' : s); }
  function setText(id, value) {
    var el = $(id);
    if (el) el.textContent = value;
  }

  function empty(title, sub, glyph) {
    var box = document.createElement('div');
    box.className = 'mv-empty';
    var ring = document.createElement('div');
    ring.className = 'mv-empty-ring';
    ring.textContent = glyph || '·';
    var b = document.createElement('b');
    b.textContent = title;
    var s = document.createElement('span');
    s.textContent = sub || '';
    box.appendChild(ring);
    box.appendChild(b);
    box.appendChild(s);
    return box;
  }

  function messageNode(m) {
    var row = document.createElement('div');
    row.className = 'mv-msg';
    var time = document.createElement('time');
    var ts = Number(m.time || 0);
    time.textContent = ts
      ? new Date(ts * 1000).toLocaleTimeString('zh-CN',
          {hour: '2-digit', minute: '2-digit'})
      : '--:--';
    var body = document.createElement('div');
    var who = document.createElement('div');
    who.className = 'who';
    who.textContent = esc(m.sender || '?');
    var p = document.createElement('p');
    p.textContent = esc(m.text || '');
    body.appendChild(who);
    body.appendChild(p);
    row.appendChild(time);
    row.appendChild(body);
    return row;
  }

  function loadStats() {
    call('stats').then(function (s) {
      setText('mvFrag', s.fragments ?? '—');
      setText('mvLink', s.links ?? '—');
      setText('mvDiary', s.diary_days ?? '—');
      setText('mvDream', s.dreams ?? '—');
      var st = s.state || {};
      var bits = [];
      if (st.last_diary) bits.push('最近日记 ' + st.last_diary);
      if (st.last_dream) {
        bits.push('最近梦境 ' + new Date(st.last_dream * 1000)
          .toLocaleDateString('zh-CN'));
      }
      setText('mvStats', bits.join('  ·  ') || '还没有日记或梦境，记忆正在积累');
    }).catch(function (e) {
      setText('mvStats', '记忆系统未加载：' + esc(e.message || e));
    });
  }

  function renderRaw(rows) {
    var box = $('rawResult');
    box.innerHTML = '';
    if (!rows || !rows.length) {
      box.appendChild(empty('没有找到原文', '换一个会话、日期或关键词再试', '▸'));
      return;
    }
    rows.forEach(function (m) { box.appendChild(messageNode(m)); });
  }

  function renderMemories(rows) {
    var box = $('memResult');
    box.innerHTML = '';
    if (!rows || !rows.length) {
      box.appendChild(empty('没有匹配记忆', '试试人物名、群名或事件关键词', '◇'));
      return;
    }
    rows.forEach(function (m) {
      var card = document.createElement('div');
      card.className = 'mv-card';
      var head = document.createElement('div');
      head.className = 'mv-card-head';
      var day = document.createElement('span');
      day.textContent = esc(m.day || '未知日期');
      var conv = document.createElement('span');
      conv.textContent = esc(m.conversation_id || '');
      var line = document.createElement('i');
      head.appendChild(day);
      head.appendChild(line);
      head.appendChild(conv);
      var p = document.createElement('p');
      p.textContent = esc(m.text || '');
      card.appendChild(head);
      card.appendChild(p);
      var tags = m.tags || [];
      if (tags.length) {
        var tagBox = document.createElement('div');
        tagBox.className = 'tags';
        tags.slice(0, 8).forEach(function (t) {
          var tag = document.createElement('span');
          tag.textContent = esc(t);
          tagBox.appendChild(tag);
        });
        card.appendChild(tagBox);
      }
      box.appendChild(card);
    });
  }

  function splitFront(text) {
    var s = String(text || '');
    var meta = {};
    if (s.indexOf('---') === 0) {
      var parts = s.split('---');
      if (parts.length >= 3) {
        var lines = parts[1].split(/\r?\n/);
        lines.forEach(function (line) {
          var i = line.indexOf(':');
          if (i > 0) meta[line.slice(0, i).trim()] = line.slice(i + 1).trim();
        });
        s = parts.slice(2).join('---').trim();
      }
    }
    return {meta: meta, body: s};
  }

  function loadDiary() {
    call('diary_days').then(function (d) {
      var box = $('diaryList');
      box.innerHTML = '';
      var days = (d.days || []).slice().reverse();
      if (!days.length) {
        var e = empty('暂无日记', '等待第一次自动整理', '▤');
        e.classList.add('small');
        box.appendChild(e);
        return;
      }
      days.forEach(function (day, idx) {
        var item = document.createElement('button');
        item.className = 'mv-index-item' + (idx === 0 ? ' active' : '');
        var b = document.createElement('b');
        b.textContent = day;
        var s = document.createElement('span');
        s.textContent = idx === 0 ? '最近一篇' : '日记归档';
        item.appendChild(b);
        item.appendChild(s);
        item.onclick = function () {
          Array.prototype.forEach.call(
            box.querySelectorAll('.mv-index-item'),
            function (x) { x.classList.remove('active'); });
          item.classList.add('active');
          readDiary(day);
        };
        box.appendChild(item);
      });
      readDiary(days[0]);
    }).catch(function (e) {
      $('diaryList').innerHTML = '';
      var err = empty('读取失败', esc(e.message || e), '▤');
      err.classList.add('small');
      $('diaryList').appendChild(err);
    });
  }

  function readDiary(day) {
    call('read_diary', {date: day}).then(function (r) {
      var split = splitFront(r.body || '');
      setText('diaryMeta', 'DIARY / ' + day + ' / 本机归档');
      var box = $('diaryReader');
      box.innerHTML = '';
      if (!split.body) {
        box.appendChild(empty('这一天没有日记', '等待记忆系统整理', '▤'));
        return;
      }
      var text = document.createElement('div');
      text.textContent = split.body;
      box.appendChild(text);
    });
  }

  function loadDreams() {
    call('dreams').then(function (d) {
      var box = $('dreamList');
      box.innerHTML = '';
      var dreams = d.dreams || [];
      if (!dreams.length) {
        var e = empty('暂无梦境', '空闲时会自动串线', '☾');
        e.classList.add('small');
        box.appendChild(e);
        return;
      }
      dreams.forEach(function (dream, idx) {
        var item = document.createElement('button');
        item.className = 'mv-index-item' + (idx === 0 ? ' active' : '');
        var b = document.createElement('b');
        b.textContent = dream.name;
        var s = document.createElement('span');
        var n = (dream.meta && dream.meta.links || []).length;
        s.textContent = '串线 ' + n + ' 条';
        item.appendChild(b);
        item.appendChild(s);
        item.onclick = function () {
          Array.prototype.forEach.call(
            box.querySelectorAll('.mv-index-item'),
            function (x) { x.classList.remove('active'); });
          item.classList.add('active');
          showDream(dream);
        };
        box.appendChild(item);
      });
      showDream(dreams[0]);
    }).catch(function (e) {
      $('dreamList').innerHTML = '';
      var err = empty('读取失败', esc(e.message || e), '☾');
      err.classList.add('small');
      $('dreamList').appendChild(err);
    });
  }

  function showDream(dream) {
    var meta = dream.meta || {};
    var links = meta.links || [];
    setText('dreamMeta', 'DREAM / ' + (meta.created
      ? new Date(meta.created * 1000).toLocaleString('zh-CN') : dream.name));
    var box = $('dreamReader');
    box.innerHTML = '';
    var body = document.createElement('div');
    body.textContent = dream.body || '（空梦境）';
    box.appendChild(body);
    if (links.length) {
      var wrap = document.createElement('div');
      wrap.className = 'dream-links';
      var title = document.createElement('b');
      title.textContent = '串线来源 / ' + links.length;
      wrap.appendChild(title);
      links.forEach(function (link) {
        var row = document.createElement('div');
        row.textContent = (link.reason || (link.a + ' ↔ ' + link.b));
        wrap.appendChild(row);
      });
      box.appendChild(wrap);
    }
  }

  function switchTab(tab) {
    activeTab = tab;
    Array.prototype.forEach.call(
      document.querySelectorAll('.mv-nav-item'),
      function (x) { x.classList.toggle('active', x.dataset.tab === tab); });
    Array.prototype.forEach.call(
      document.querySelectorAll('.mv-panel'),
      function (p) { p.hidden = p.id !== 'mvPanel' + tab.charAt(0).toUpperCase() + tab.slice(1); });
    if (tab === 'diary') loadDiary();
    if (tab === 'dream') loadDreams();
  }

  Array.prototype.forEach.call(
    document.querySelectorAll('.mv-nav-item'),
    function (item) {
      item.onclick = function () { switchTab(item.dataset.tab); };
    });

  $('rawGo').onclick = function () {
    call('raw', {
      conversation_id: $('rawConv').value.trim(),
      date: $('rawDate').value.trim(),
      query: $('rawQuery').value.trim(),
      limit: 100
    }).then(function (r) {
      renderRaw(r.messages || []);
    }).catch(function (e) {
      $('rawResult').innerHTML = '';
      $('rawResult').appendChild(empty('读取失败', esc(e.message || e), '▸'));
    });
  };

  $('memGo').onclick = function () {
    call('search', {
      query: $('memQuery').value.trim(),
      limit: 30
    }).then(function (r) {
      renderMemories(r.memories || []);
    }).catch(function (e) {
      $('memResult').innerHTML = '';
      $('memResult').appendChild(empty('搜索失败', esc(e.message || e), '◇'));
    });
  };

  $('memQuery').addEventListener('keydown', function (e) {
    if (e.key === 'Enter') $('memGo').click();
  });

  $('mvBtnDiary').onclick = function () {
    call('request_diary', {date: '', force: false}).then(function () {
      setText('mvStats', '已排队：写昨天日记');
    }).catch(function (e) { setText('mvStats', esc(e.message || e)); });
  };
  $('mvBtnDream').onclick = function () {
    call('request_dream').then(function () {
      setText('mvStats', '已排队：做一次梦');
    }).catch(function (e) { setText('mvStats', esc(e.message || e)); });
  };

  loadStats();
  setInterval(loadStats, 8000);
})();
