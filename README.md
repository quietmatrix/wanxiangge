# 万象阁 alphaV0.2.0

> 命名层级：**万象阁**（项目）· **明镜台**（控制台基础页面）· **鉴镜 / 知镜**（实例）

一个把 QQ 群/私聊接入大模型的控制台程序。

支持 NapCat（OneBot 11）后端、多账号实例、群聊自动接话、管理员工具、控制台对话，以及可替换的控制台皮肤。

## 快速开始

### 使用打包版

1. 双击 `启动万象阁控制台.bat`，打开控制台。
2. 在「账号管理」里添加账号。
3. 给每个账号单独部署一份 NapCat，在 NapCat WebUI 登录 QQ。
4. 在控制台选择「NapCat」后端，点「一键部署 NapCat」。
5. 勾选要接的群/好友，点右上角「启动」。

不想看到终端窗口时，双击：

```text
启动控制台-无终端.bat
```

### 源码运行

需要 Python 3.10+，并安装控制台依赖（`pywebview` 等）。

```powershell
cd wanxiangge
python console_web.py
```

## 主要功能

- NapCat / OneBot 11 后端，按账号独立实例、独立端口
- 多账号管理，一台机器可跑多个号
- 群聊自然接话、私聊回复、语音、图片理解
- 管理员私聊指令、群要求 `/require`
- 控制台全屏对话，支持 Markdown、搜索群成员、发普通群消息、写群要求、禁言/踢人/公告
- 控制台对话内容独立上下文，不污染群聊
- 本地快速登录 / 密码 MD5 回退，支持隐藏启动 NapCat
- 记忆系统：原文归档、事件记忆、每日日记、做梦串线
- 控制台皮肤系统：`ui/custom.css` 覆盖即可，不需要改主样式

## 插件系统

插件系统已落地：

- 插件安装/卸载/启停/配置
- 工具、命令、动作、事件
- UI 面板、声明式布局、主页面 widget
- 独立插件管理页（系统级插件，必加载）
- 权限 scope、授权/撤销、有效期、二次确认
- 插件命令、热重载、审计日志

正式插件放在：

```text
plugins/
```

UI 示例放在：

```text
examples/plugins/
```

## 目录说明

```text
wanxiangge/        核心代码
ui/                 控制台界面（HTML/CSS/JS）
plugins/            正式插件
examples/plugins/   UI 示例插件（不参与正式加载）
实例/               每个账号的配置、数据、上下文
tulpa/              随包 Tulpa 运行环境
snowluma/           旧 SnowLuma 运行环境（兼容保留）
tests/              开发测试（仅开发版提供）
```

实例目录、模型配置、群上下文都属于本地数据，不要随源码提交。

## 给控制台写皮肤

控制台样式加载顺序：

```html
style.css   → 基础布局
skin.css    → 默认视觉主题
custom.css  → 你的皮肤，最后加载，优先级最高
```

### 最简单的换色

编辑 `ui/custom.css`：

```css
:root {
  --bg: #070b12;
  --panel: #101827;
  --panel-2: #172235;
  --line: #25344c;
  --text: #edf5ff;
  --muted: #8ea3bd;
  --blue: #6ee7ff;
  --blue-soft: #1e4a63;
  --amber: #ffb86b;
}

body {
  letter-spacing: .2px;
}
```

常用变量：

| 变量 | 用途 |
|---|---|
| `--bg` | 页面背景 |
| `--panel` | 面板背景 |
| `--panel-2` | 悬浮/次级面板 |
| `--line` | 边框/分割线 |
| `--text` | 主文字 |
| `--muted` | 次要文字 |
| `--blue` | 链接/次级强调 |
| `--amber` | 主强调色、按钮、标题 |

### 改控制台对话

```css
/* 对话背景 */
.chat-stage {
  background: radial-gradient(circle at 50% 0%, #10233a, #02060b 70%);
}

/* AI 气泡 */
.chat-item.ai .chat-bubble {
  background: rgba(10, 30, 45, .82);
  border-color: rgba(110, 231, 255, .26);
}

/* Markdown 重点 */
.chat-bubble.md strong {
  color: #7ef0c0;
}

/* 发送按钮 */
.chat-send {
  background: linear-gradient(180deg, #7ef0c0, #35b98b);
  color: #04130d;
}
```

### 改标题/侧栏/快捷提示

```css
.chat-brand h2 { color: #9ff3ff; letter-spacing: 6px; }
.chat-side { border-right-color: rgba(110, 231, 255, .25); }
.chat-chip:hover { border-color: #6ee7ff; color: #d9fbff; }
```

### 浅色主题

控制台切换到浅色时会加 `body.light`，可以只针对浅色覆盖：

```css
body.light {
  --bg: #eef4fa;
  --panel: #ffffff;
  --text: #17202b;
  --muted: #5b6b7d;
}
```

### 注意事项

- 只改 `ui/custom.css`，升级时不容易丢。
- 保存后刷新控制台页面即可，不需要重新打包。
- 不确定类名时，在控制台按 F12 检查元素，或参考 `skin.css`。
- 不要用外部 CDN 字体/图片，离线环境会加载失败。

## NapCat 登录

推荐顺序：

1. 每个账号使用独立 NapCat 目录和端口。
2. 第一次在 NapCat WebUI 扫码或密码登录一次。
3. 如果 QQ 要求验证码/新设备验证，控制台会弹「需要完成 QQ 验证」：
   - 点「复制 Token 并打开验证页」
   - 在 NapCat WebUI 完成验证
   - 回控制台点「重新检测」
4. 之后启动时使用本地快速登录。

密码回退可在实例配置中填写 QQ 密码的 MD5：

```ini
[onebot]
napcat_quick_password_md5 =
```

也可以设置 Windows 环境变量：

```text
ACCOUNT=<QQ号>
NAPCAT_QUICK_PASSWORD_MD5=<密码MD5>
```

QQ 的验证码/新设备验证无法绕过，遇到时仍需人工确认一次。

## 直接后台启动

不需要控制台时，可以直接启动 runner：

```powershell
python -u autochat.py --config 实例\鉴镜\config.ini
```

隐藏启动 NapCat：

- `启动NapCat-知镜-隐藏.vbs`
- `启动NapCat-鉴镜-隐藏.vbs`

## 常见问题

**控制台显示未连接本机 OneBot**

先确认 NapCat 的 HTTP/WS 端口在运行，且实例配置里的 token 与 NapCat 节点一致。控制台「一键部署」会先检查 token。

**NapCat 要扫码**

本机没有保存的快速登录态。先完成一次扫码/密码验证，之后会保存快速登录。

**不想显示终端**

控制台用 `启动控制台-无终端.bat`；NapCat 用隐藏 VBS。进程仍在后台运行，不要用任务管理器误杀。

## License

见 `LICENSE`。
