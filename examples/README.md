# examples / UI 示例插件

这里的插件**不参与正式加载**，只用于开发和查看 UI 能力。

正式运行只加载：

```text
plugins/
```

示例：

```text
examples/plugins/
├─ example-hello/        工具、命令、按钮示例
├─ console-ui-demo/      HTML/CSS/JS + Host API 示例
└─ console-layout-demo/  声明式布局、标签页、主题示例
```

如果要试运行某个示例，可以把目录复制到 `plugins/`，或临时把 `PluginLoader` 的扫描目录指向这里。
