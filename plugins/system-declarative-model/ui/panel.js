(function () {
  var $ = function (id) { return document.getElementById(id); };
  var config = {};

  async function callAction(name, args) {
    var r = await window.PluginHost.callAction(name, args || {});
    if (!r || r.ok === false) throw new Error((r && r.msg) || '操作失败');
    return r.result || r;
  }

  function fillNames(data) {
    var select = $('dmName');
    select.innerHTML = '';
    (data.calls || []).forEach(function (name) {
      var opt = document.createElement('option');
      opt.value = name;
      opt.textContent = name;
      select.appendChild(opt);
    });
  }

  async function load() {
    try {
      config = await window.PluginHost.getConfig();
      $('dmConfig').value = JSON.stringify(config || {}, null, 2);
      var data = await callAction('list');
      fillNames(data);
      $('dmHint').textContent = '已加载 ' + (data.calls || []).length + ' 个声明';
    } catch (e) {
      $('dmHint').textContent = '读取失败：' + (e.message || e);
    }
  }

  $('dmSave').onclick = async function () {
    var parsed;
    try {
      parsed = JSON.parse($('dmConfig').value);
    } catch (e) {
      $('dmHint').textContent = 'JSON 不合法：' + e.message;
      return;
    }
    try {
      await window.PluginHost.saveConfig(parsed);
      config = parsed;
      var data = await callAction('list');
      fillNames(data);
      $('dmHint').textContent = '配置已保存，共 ' + (data.calls || []).length + ' 个声明';
    } catch (e) {
      $('dmHint').textContent = '保存失败：' + (e.message || e);
    }
  };

  $('dmReload').onclick = load;

  $('dmCall').onclick = async function () {
    var name = $('dmName').value;
    var input = $('dmInput').value;
    if (!name) return ($('dmOutput').textContent = '没有可调用的声明');
    $('dmOutput').textContent = '调用中…';
    try {
      var result = await callAction('call', {name: name, input: input});
      $('dmOutput').textContent = String(result);
    } catch (e) {
      $('dmOutput').textContent = '失败：' + (e.message || e);
    }
  };

  load();
})();
