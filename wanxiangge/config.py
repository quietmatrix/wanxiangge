# -*- coding: utf-8 -*-
"""读 config.ini。

结构分四段：
    [llm]       模型 Key、地址、模型名
    [onebot]    给 Tulpa 用的，wanxiangge 自己不直接用
    [behavior]  群号、人格、节奏
    [scope]     Tulpa 的 MCP 地址和 token（选群时由控制台写入）

读的时候把缺省值都补上，上层不用到处写 get(x, fallback=y)。
"""

from __future__ import annotations

import configparser
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent        # wanxiangge\
CONFIG_PATH = HERE / 'config.ini'

# 默认规则文件名。账号专属的规则命名成 AGENTS-{QQ号}.md，
# 这个默认名是不带账号那份，作为兜底。
DEFAULT_AGENTS = 'AGENTS.md'


class ConfigError(RuntimeError):
    """配置有问题。消息直接给人看。"""


class Config:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or CONFIG_PATH)
        cp = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
        if not self.path.exists():
            raise ConfigError(
                f'找不到配置文件：{self.path}\n'
                f'先运行 setup_gui.pyw 填好再启动。')
        cp.read(self.path, encoding='utf-8')
        self._cp = cp

    # ---- 原始读取 ----
    def get(self, section: str, key: str, default: str = '') -> str:
        return self._cp.get(section, key, fallback=default).strip()

    def get_int(self, section: str, key: str, default: int) -> int:
        try:
            return int(self.get(section, key, str(default)))
        except ValueError:
            return default

    def get_bool(self, section: str, key: str, default: bool) -> bool:
        raw = self.get(section, key, '').lower()
        if not raw:
            return default
        return raw in ('true', '1', 'yes', 'on')

    # ---- 常用组合 ----
    @property
    def llm_key(self) -> str:
        return self.get('llm', 'api_key')

    @property
    def llm_base(self) -> str:
        return self.get('llm', 'api_base', 'https://api.deepseek.com/v1')

    @property
    def llm_model(self) -> str:
        return self.get('llm', 'model', 'deepseek-chat')

    @property
    def llm_max_tokens(self) -> int:
        return self.get_int('llm', 'max_tokens', 400)

    @property
    def llm_temperature(self) -> float:
        try:
            return float(self.get('llm', 'temperature', '0.9'))
        except ValueError:
            return 0.9

    @property
    def reasoning_effort(self) -> str:
        """推理强度：off / low / medium / high。

        认不出来的值按 off 处理——推理开着会明显变慢变贵，
        配置写错时宁可不推理。
        """
        try:
            from .llm import normalize_effort
            return normalize_effort(self.get('llm', 'reasoning_effort', 'off'))
        except Exception:
            return 'off'

    @property
    def web(self) -> bool:
        """能不能联网查（DeepSeek 的服务端搜索/读链接工具）。"""
        return self.get_bool('web', 'enabled', False)

    @property
    def web_mode(self) -> str:
        """联网策略：off / fallback / always。

        fallback（默认）：先查本地，模型说「查不到」才联网补查。
        always：一开始就把联网工具给模型，它自己决定搜不搜。
        """
        if not self.web:
            return 'off'
        v = (self.get('web', 'mode', 'fallback') or '').strip().lower()
        return v if v in ('fallback', 'always') else 'fallback'

    @property
    def web_search(self) -> bool:
        return self.get_bool('web', 'search', True)

    @property
    def web_read(self) -> bool:
        return self.get_bool('web', 'read_url', True)

    @property
    def reasoning_effort_instruction(self) -> str:
        """指令场景的推理强度。

        没单独配就跟着聊天那档走（老配置不用改）。
        群里接话要快，控制台指令要准，所以允许分开。
        """
        try:
            from .llm import normalize_effort
            raw = (self.get('llm', 'reasoning_effort_instruction', '') or '').strip()
            return normalize_effort(raw) if raw else self.reasoning_effort
        except Exception:
            return self.reasoning_effort

    @property
    def vision(self) -> bool:
        """模型能不能读图。

        开了才会去 Tulpa 取图片像素（多一次 MCP 调用 + 每张图几千 token）。
        纯文本模型把 `[图片]` 当占位符，开了也没用，所以默认关。
        """
        return self.get_bool('llm', 'vision', False)

    @property
    def mcp_url(self) -> str:
        return self.get('scope', 'mcp_url')

    @property
    def mcp_token(self) -> str:
        return self.get('scope', 'mcp_token')

    @property
    def onebot_backend(self) -> str:
        """OneBot 接入后端：napcat / snowluma / manual。

        默认使用 NapCat；旧配置没有这个键时也按 NapCat 处理。
        """
        raw = self.get('onebot', 'backend', 'napcat') or 'napcat'
        name = str(raw).strip().lower()
        return name if name in ('snowluma', 'napcat', 'manual') else 'napcat'

    @property
    def onebot_url(self) -> str:
        return self.get('onebot', 'url', '')

    @property
    def onebot_token(self) -> str:
        return self.get('onebot', 'token', '')

    @property
    def onebot_ws_url(self) -> str:
        """显式 WS 地址。NapCat 的 WS 端口不一定等于 HTTP+1，必须单独存。"""
        return self.get('onebot', 'ws_url', '')

    @property
    def onebot_ws_token(self) -> str:
        return self.get('onebot', 'ws_token', '')

    @property
    def tulpa_url(self) -> str:
        return self.get('scope', 'tulpa_url', 'http://127.0.0.1:7861')

    @property
    def groups(self) -> list[str]:
        """要接话的群号。存的是纯 QQ 群号，不是 Tulpa 的 conversation_id。"""
        raw = self.get('behavior', 'groups')
        return [g.strip() for g in raw.split(',') if g.strip()]

    @property
    def friends(self) -> list[str]:
        """要接话的好友 QQ 号（私聊）。

        跟 groups 分开存：私聊和群聊是两种会话（`账号:direct:QQ` 和
        `账号:group:群号`），Tulpa 那边也是两个独立 session，
        混在一个字段里分不清哪个是哪个。
        """
        raw = self.get('behavior', 'friends')
        return [f.strip() for f in raw.split(',') if f.strip()]

    @property
    def account(self) -> str:
        """从 conversation_id 或群号里看不出账号，所以另存一份。

        Tulpa 的 conversation_id 是 `账号:group:群号`，
        拼的时候要用账号，所以这里单独存。
        """
        return self.get('scope', 'account')

    @property
    def persona(self) -> str:
        return self.get('behavior', 'persona', 'persona.md')

    @property
    def agents(self) -> str:
        """规则文件。跟人格分开：人格说「我是谁」，规则说「什么情况怎么办」。

        留空或者文件不存在就跳过——这是可选功能，没有它也能跑。
        这里返回的是配置里写的文件名，实际用哪份由
        agents_path_for_account() 按账号决定。
        """
        return self.get('behavior', 'agents', DEFAULT_AGENTS)

    @property
    def mode(self) -> str:
        return self.get('behavior', 'mode', 'natural')

    @property
    def owners(self) -> list[str]:
        """有权限给机器人下指令的 QQ 号。

        多个用逗号分隔，比如：

            owner_qq = <QQ号>, <QQ号>

        用途有两处：
          ① 私聊发指令：只有这里列出的号，私聊才会被当成指令执行
          ② 群要求署名：要求文件的署名人不在这个列表里，就不注入

        留空 = 私聊不收指令，群要求不校验署名。
        """
        raw = self.get('behavior', 'owner_qq', '')
        return [q.strip() for q in raw.replace('，', ',').split(',') if q.strip()]

    @property
    def owner_qq(self) -> str:
        """第一个授权号。兼容只认一个号的旧代码/配置。"""
        owners = self.owners
        return owners[0] if owners else ''

    @property
    def context_messages(self) -> int:
        return self.get_int('behavior', 'context_messages', 30)

    @property
    def wait_seconds(self) -> int:
        """每次 wait 挂多久。太长会让停止变慢，太短会空转。"""
        return max(15, self.get_int('behavior', 'wait_seconds', 120))

    @property
    def dry_run(self) -> bool:
        return self.get_bool('safety', 'dry_run', True)

    @property
    def send_enabled(self) -> bool:
        return self.get_bool('safety', 'send_enabled', True)

    @property
    def daily_cap(self) -> int:
        return self.get_int('safety', 'daily_cap', 200)

    @property
    def context_source(self) -> str:
        """上下文从哪读：tulpa / local / both / tulpa+summary。

        默认 both —— Tulpa 有的、本地有的都不丢，哪边挂了都不至于一片空白。
        """
        raw = self.get('context', 'source', 'both').strip().lower()
        valid = ('tulpa', 'local', 'both', 'tulpa+summary')
        return raw if raw in valid else 'both'

    @property
    def context_recent(self) -> int:
        """tulpa+summary 模式下，从 Tulpa 读多少条原文。"""
        return max(10, self.get_int('context', 'recent', 50))

    @property
    def summary_attach(self) -> int:
        """命中回指时带几天摘要。"""
        return self.get_int('context', 'summary_attach', 10)

    @property
    def compress_threshold(self) -> int:
        """攒够多少条才触发一次压缩。默认 30。"""
        return max(5, self.get_int('context', 'compress_threshold', 30))

    @property
    def compress_keep_recent(self) -> int:
        """最近多少条留在原文里、不参与压缩。默认跟 context_recent 一致。"""
        return max(0, self.get_int('context', 'compress_keep_recent',
                                   self.context_recent))

    @property
    def compress_batch(self) -> int:
        """单次压缩最多喂多少条给模型，防止一次塞太多。"""
        return max(10, self.get_int('context', 'compress_batch', 100))

    # ---- 路径 ----
    #
    # 一个代码目录要能跑两份实例（见 实例\ 目录），所以凡是「跟着实例走」的
    # 东西都从配置文件所在目录解析，不写死程序根目录：
    #
    #     wanxiangge\config.ini             → data\、personas\ 在 wanxiangge\ 下
    #     wanxiangge\实例\知镜\config.ini    → data\、personas\ 在 实例\知镜\ 下
    #
    # 这样两份实例的上下文、人格、知识库互不干扰，代码只有一份。
    def base_dir(self) -> Path:
        """实例目录：配置文件所在的目录。"""
        return self.path.parent

    def data_dir(self) -> Path:
        """上下文数据目录。跟实例走。"""
        return self.base_dir() / 'data'

    def _search_bases(self) -> tuple[Path, ...]:
        """找人格/规则/知识库时依次查这些目录。

        实例目录优先，程序根目录兜底——这样老配置（没建 personas 目录的）
        仍然能找到程序目录下的模板，不会一改就崩。
        """
        bases = [self.base_dir()]
        if self.base_dir() != HERE:
            bases.append(HERE)
        return tuple(bases)

    # ---- 知识库 ----
    @property
    def knowledge_enabled(self) -> bool:
        """知识库功能开不开。默认开。"""
        return self.get_bool('knowledge', 'enabled', True)

    @property
    def knowledge_dir_name(self) -> str:
        """知识库目录名。相对实例目录解析，也可以写绝对路径。"""
        return self.get('knowledge', 'dir', '知识库') or '知识库'

    def knowledge_dir(self) -> Path:
        """知识库目录的绝对路径。不保证存在。"""
        raw = Path(self.knowledge_dir_name).expanduser()
        return raw if raw.is_absolute() else (self.base_dir() / raw)

    def persona_path(self) -> Path:
        """人格文件路径。先找 personas\\，再找根目录（实例目录优先）。"""
        name = self.persona
        if name.startswith('preset:'):
            return Path()        # 用 Tulpa 内置人格，不需要本地文件
        for base in self._search_bases():
            for sub in (base / 'personas', base):
                p = sub / name
                if p.exists():
                    return p
        raise ConfigError(
            f'找不到人格文件：personas\\{name}\n'
            f'在 personas 目录下放一个 .md 文件，或者在配置里改 persona。')

    def agents_path(self) -> Path | None:
        """规则文件路径。找不到就返回 None，这不是错误。

        规则文件是可选的：没有它照样能跑，只是少了「什么情况怎么处理」
        那一层约束。找的位置跟人格文件一样，实例目录优先。
        """
        name = (self.agents or '').strip()
        if not name or name.lower() in ('none', 'off', '0'):
            return None
        for base in self._search_bases():
            for sub in (base / 'personas', base):
                p = sub / name
                if p.exists():
                    return p
        return None

    # ---- 按账号找规则 ----
    # 一个包跑一个 QQ 号，但规则文件名带账号，这样复制一份包给第二个号时
    # 两边的规则不会串。
    def _agents_lookup(self, name: str) -> Path | None:
        """按文件名在 personas 和根目录里找规则文件。

        跟 persona_path 一样，实例目录优先、程序根目录兜底。
        以前这里写死 HERE，结果实例自己的 AGENTS 被程序目录那份
        盖掉，两个号读到同一份规则。
        """
        if not name:
            return None
        for base in self._search_bases():
            for sub in (base / 'personas', base):
                p = sub / name
                if p.exists():
                    return p
        return None

    def agents_path_for_account(self) -> Path | None:
        """按当前账号找规则文件。找不到退默认，都没有返回 None。

        顺序：
            ① [behavior] agents 显式指定（不是默认值 AGENTS.md 时）
            ② personas\\AGENTS-{账号}.md      账号专属
            ③ personas\\AGENTS.md             默认
            ④ 都没有                          None

        账号专属是**替换**默认，不是叠加——叠加会让 prompt 越长越长，
        两次改的规则还会互相打架。
        """
        configured = (self.agents or '').strip()

        # 明确说要关掉
        if configured.lower() in ('none', 'off', '0'):
            return None

        # ① 显式指定了别的文件名 → 尊重它
        if configured and configured != DEFAULT_AGENTS:
            found = self._agents_lookup(configured)
            if found is not None:
                return found
            # 指定了但找不到，继续往下退，别让程序跑不起来
            return self._agents_lookup(DEFAULT_AGENTS)

        # ② 账号专属
        acc = (self.account or '').strip()
        if acc:
            found = self._agents_lookup(f'AGENTS-{acc}.md')
            if found is not None:
                return found

        # ③ 默认
        return self._agents_lookup(DEFAULT_AGENTS)

    @property
    def agents_effective(self) -> str:
        """当前实际生效的规则文件名。没加载规则时返回空串。

        给界面显示用：用户能看到「到底是哪份规则在起作用」，
        不用自己去猜解析顺序。
        """
        p = self.agents_path_for_account()
        return p.name if p is not None else ''

    def validate(self) -> list[str]:
        """启动前检查。返回问题列表，空列表表示没问题。"""
        problems: list[str] = []
        if not self.llm_key or self.llm_key.startswith('在这里填'):
            problems.append('[llm] api_key 没填')
        if not self.mcp_url:
            problems.append('[scope] mcp_url 没填（在控制台里选群后会自动写入）')
        if not self.mcp_token:
            problems.append('[scope] mcp_token 没填（在控制台里选群后会自动写入）')
        if not self.groups and not self.friends:
            problems.append('[behavior] groups / friends 都没填（在控制台里勾选）')
        if not self.account and (self.groups or self.friends):
            problems.append('[scope] account 没填（Tulpa 的账号号，用来拼 conversation_id）')
        return problems

    def conversation_id(self, group: str) -> str:
        """把纯群号拼成 Tulpa 要的 conversation_id：账号:group:群号。"""
        if ':' in group:
            return group          # 已经是完整格式
        acc = self.account
        if not acc:
            raise ConfigError(
                '不知道 Tulpa 用的账号号，拼不出 conversation_id。'
                '在配置的 [scope] account 里填上（就是那个 QQ 号）。')
        return f'{acc}:group:{group}'

    def direct_id(self, friend: str) -> str:
        """把好友 QQ 号拼成私聊的 conversation_id：账号:direct:好友号。"""
        if ':' in friend:
            return friend
        acc = self.account
        if not acc:
            raise ConfigError(
                '不知道 Tulpa 用的账号号，拼不出私聊 conversation_id。'
                '在配置的 [scope] account 里填上。')
        return f'{acc}:direct:{friend}'
