(function () {
  var root = document.querySelector('.console-plugin-demo');
  if (!root) return;
  var box = document.createElement('div');
  box.style.marginTop = '14px';
  box.style.paddingTop = '12px';
  box.style.borderTop = '1px solid rgba(255, 190, 100, .16)';
  var btn = document.createElement('button');
  btn.textContent = '调用 Host API';
  btn.style.cssText = 'padding:7px 12px;background:#ffbe64;color:#241506;'
    + 'border:0;cursor:pointer;font:12px "Microsoft YaHei UI",sans-serif';
  var out = document.createElement('span');
  out.style.cssText = 'margin-left:10px;color:#8fe3bc;font:11px Consolas,monospace';
  btn.onclick = async function () {
    out.textContent = '调用中…';
    try {
      var r = await window.PluginHost.callAction('pong', {});
      out.textContent = String(r && r.result || r);
    } catch (e) {
      out.textContent = '失败：' + e.message;
    }
  };
  box.appendChild(btn);
  box.appendChild(out);
  root.appendChild(box);
})();
