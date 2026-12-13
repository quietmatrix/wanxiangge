# 语音插件

把文字合成语音，发到 QQ 群。两个后端：**CosyVoice（收费、有情感）** 和 **Edge TTS（免费、生硬）**。

## 后端怎么选

| 后端                             | 情感控制      | 费用        | 需要什么    |
| ------------------------------ | --------- | --------- | ------- |
| **CosyVoice v3.5 Plus**（阿里云百炼） | ✅ 自然语言指令  | 1.5 元/万字符 | API Key |
| Edge TTS（微软）                   | ❌ 只有语速/音高 | 免费        | 无       |

**配了 Key 就自动用 CosyVoice**；没配就回退 Edge TTS。

## 配 CosyVoice（推荐）

1. 打开 [阿里云百炼控制台](https://bailian.console.aliyun.com/)
2. 开通百炼服务（有免费额度）
3. 在「API-KEY 管理」创建 Key
4. 填进 [config.ini](config.ini)：

```ini
[aliyun]
api_key = sk-你的密钥
voice = longxiaochun
instruct = 用温柔、安抚的语气，语速偏慢，像在跟人说别急
```

**`instruct` 就是情感控制**——用大白话写你想要什么语气，CosyVoice 会照做。这是 Edge TTS 没有的。

成本参考：一条群语音约 30 字，1 万字符能发 330 条，1.5 元。

## 用法

```powershell
# 最常用（知镜发到小马座群）
python voice\say.py "要说的文字"

# /talk 触发时的标准调用（AGENTS.md 规定的）
python voice\say.py "回复内容" --group 1000000004 --account zhijing --tone soothe

# 换群换号
python voice\say.py "文字" --group 1000000002 --account jianjing

# 只合成不发
python voice\say.py "文字" --dry-run

# 换情感指令
python voice\say.py "文字" --instruct "用轻松调侃的语气，语速稍快"
```

## `/talk` 语音回复规则

见 [AGENTS.md](../AGENTS.md) 的「`/talk` 语音回复」一节。要点：

- 只有 **管理员 1234567899** 发 `/talk` 才转语音
- 语气固定 `soothe`
- 语音内容要口语化，不念 markdown

## Edge TTS 音色（回退时用）

| 预设         | 完整名                          | 特点          |
| ---------- | ---------------------------- | ----------- |
| `xiaoxiao` | zh-CN-XiaoxiaoNeural         | **温暖女声**，默认 |
| `xiaoyi`   | zh-CN-XiaoyiNeural           | 活泼女声        |
| `yunxi`    | zh-CN-YunxiNeural            | 阳光男声        |
| `yunyang`  | zh-CN-YunyangNeural          | 播音腔男声       |
| `yunxia`   | zh-CN-YunxiaNeural           | 可爱男声        |
| `yunjian`  | zh-CN-YunjianNeural          | 热血男声        |
| `xiaobei`  | zh-CN-liaoning-XiaobeiNeural | 东北话         |
| `xiaoni`   | zh-CN-shaanxi-XiaoniNeural   | 陕西话         |

## 语气预设（Edge 用）

| 预设           | 语速       | 音高       | 停顿         |
| ------------ | -------- | -------- | ---------- |
| `plain`      | +0%      | +0Hz     | 无          |
| `chat`       | -8%      | -2Hz     | 中          |
| `gentle`     | -12%     | -4Hz     | 长          |
| **`soothe`** | **-18%** | **-6Hz** | **最长（安抚）** |
| `lively`     | +6%      | +3Hz     | 短          |

## 账号与群

| 账号            | OneBot 端口 | 已知群号                          |
| ------------- | --------- | ----------------------------- |
| 知镜 1234567890 | 3100      | 小马座 1000000004、玄镜 1000000002  |
| 鉴镜 1234567891 | 3000      | 玄镜 1000000002、摸鱼部落 1000000005 |

## 怎么工作的

```
文字 → CosyVoice / Edge TTS → MP3 → base64 → OneBot send_group_msg(record) → 群
```

**走 OneBot 直发，不经过 Tulpa 的会话队列**：

- 不需要开持续聊天，不打扰正在跑的群聊会话
- 不需要 Tulpa 的 `chat_voice` 权限
- 缺点：需要主动调用，不会"自己说话"

## 限制

- **合成必须联网**，断网失败
- 单条最多 500 字
- 每次调用是独立动作，**没有自动/定时**
- 合成音不代表真人在说话，注意场合

## 文件

| 文件              | 用途                     |
| --------------- | ---------------------- |
| `say.py`        | 合成 + 发送，一条命令搞定         |
| `tts_engine.py` | 后端封装（CosyVoice / Edge） |
| `config.ini`    | 配置（含密钥，**别提交到公开仓库**）   |
| `tts_voice.py`  | 旧的纯 Edge 合成脚本，保留备用     |
| `out/`          | 临时产物                   |

## 常见问题

**CosyVoice 失败，但没报具体原因**
看控制台输出。常见是 Key 无效、额度用完、服务没开通。失败会自动回退 Edge TTS。

**发送失败：连不上 127.0.0.1:3100**
知镜的 Napcat 没跑。先确认 QQ 登录、Napcat 启动。

**群里听不到声音**
QQ 有时把语音转成文件显示。让对方点一下播放。
