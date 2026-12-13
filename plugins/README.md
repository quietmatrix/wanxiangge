# 插件目录

每个插件一个子目录：

```text
plugins/<插件id>/
  plugin.json
  plugin.py
```

新增插件后，在程序里创建 `PluginLoader` 并调用 `load_all()`。

当前开发版可以先运行：

```powershell
python plugin_loader_demo.py
```

看加载状态和注册出来的工具。

插件清单字段和生命周期见 `../插件开发说明.md`。
