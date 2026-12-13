(function () {
  var $ = function (id) { return document.getElementById(id); };
  var lastData = null;

  async function call(name, args) {
    var r = await window.PluginHost.callAction(name, args || {});
    if (!r || r.ok === false) {
      throw new Error((r && r.msg) || '操作失败');
    }
    return r.result || r;
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function btn(label, cls, fn) {
    var b = el('button', 'pm-btn ' + (cls || ''), label);
    b.onclick = fn;
    return b;
  }

  function showLog(text) {
    var log = $('pmLog');
    log.hidden = false;
    log.textContent = text;
  }

  function render(data) {
    lastData = data;
    var list = $('pmList');
    list.innerHTML = '';
    var plugins = data.plugins || [];
    var runtime = data.runtime || {};
    $('pmHint').textContent = '共 ' + plugins.length + ' 个插件';
    plugins.forEach(function (p) {
      var card = el('div', 'pm-card');
      var head = el('div', 'pm-card-head');
      head.appendChild(el('b', '', p.name + '  v' + (p.version || '')));
      head.appendChild(el('span', 'pm-meta',
        p.id + ' · ' + p.status + (p.error ? ' · ' + p.error : '')));
      if (p.system) head.appendChild(el('span', 'pm-badge system', 'SYSTEM'));
      if (runtime.status && runtime.status[p.id]) {
        head.appendChild(el('span', 'pm-meta',
          'runner:' + runtime.status[p.id]));
      }
      var buttons = el('div', 'pm-buttons');
      buttons.appendChild(btn('重载', 'ghost', function () {
        run(function () { return call('reload', {plugin_id: p.id}); });
      }));
      if (!p.system) {
        buttons.appendChild(btn('卸载', 'ghost', function () {
          if (!confirm('确定卸载「' + p.name + '」并删除文件？')) return;
          run(function () { return call('uninstall', {plugin_id: p.id}); });
        }));
        buttons.appendChild(btn(p.enabled ? '禁用' : '启用', 'ghost', function () {
          run(function () {
            return call('set_enabled', {
              plugin_id: p.id, enabled: !p.enabled,
            });
          });
        }));
      }
      head.appendChild(buttons);
      card.appendChild(head);

      if (p.config_schema && Object.keys(p.config_schema).length) {
        var cfg = el('div', 'pm-config');
        var ta = el('textarea');
        ta.value = JSON.stringify(p.config || {}, null, 2);
        cfg.appendChild(ta);
        cfg.appendChild(btn('保存配置', 'primary', function () {
          var parsed;
          try { parsed = JSON.parse(ta.value); }
          catch (e) { alert('配置不是合法 JSON：' + e.message); return; }
          run(function () {
            return call('save_config', {plugin_id: p.id, config: parsed});
          });
        }));
        card.appendChild(cfg);
      }

      var perms = p.permission_requests || [];
      if (perms.length) {
        var box = el('div', 'pm-perms');
        perms.forEach(function (perm) {
          var row = el('div', 'pm-perm');
          row.appendChild(el('b', '', perm.scope));
          row.appendChild(el('span', '',
            (perm.reason || '') + ' · ' + (perm.risk || 'low')));
          var state = el('span', 'pm-state ' + (perm.granted ? 'on' : 'off'),
            perm.granted ? '已授权' : '未授权');
          row.appendChild(state);
          if (!perm.legacy) {
            row.appendChild(btn(perm.granted ? '撤销' : '授权', 'ghost', function () {
              if (perm.granted) {
                run(function () { return call('revoke', {plugin_id: p.id, scope: perm.scope}); });
                return;
              }
              var hours = prompt('授权时长（小时，0=永久）', '0');
              if (hours === null) return;
              var n = Math.max(0, Number(hours) || 0);
              var expires = n > 0 ? Math.floor(Date.now() / 1000) + n * 3600 : 0;
              run(function () {
                return call('grant', {
                  plugin_id: p.id, scope: perm.scope, expires: expires,
                });
              });
            }));
          }
          box.appendChild(row);
        });
        card.appendChild(box);
      }
      list.appendChild(card);
    });
  }

  async function run(fn) {
    try {
      var data = await fn();
      if (data && data.plugins) render(data);
      else await reload();
    } catch (e) {
      alert(e.message || String(e));
    }
  }

  async function reload() {
    try {
      render(await call('list'));
    } catch (e) {
      $('pmHint').textContent = '读取失败：' + (e.message || e);
    }
  }

  $('pmInstall').onclick = function () {
    var source = $('pmSource').value.trim();
    if (!source) return alert('请填写插件目录或 zip 路径');
    run(function () {
      return call('install', {
        source: source, replace: $('pmReplace').checked,
      });
    });
  };
  $('pmReloadAll').onclick = function () {
    run(function () { return call('reload_all', {}); });
  };
  $('pmLogs').onclick = function () {
    call('logs', {limit: 200}).then(function (d) {
      showLog((d.logs || []).map(function (x) {
        return (x.t || '') + ' ' + (x.plugin || '') + ' '
          + (x.action || '') + ' ' + (x.ok ? 'ok' : 'fail')
          + (x.error ? ' ' + x.error : '');
      }).join('\n') || '没有审计日志');
    }).catch(function (e) { showLog(String(e.message || e)); });
  };

  reload();
})();
