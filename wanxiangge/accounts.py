# -*- coding: utf-8 -*-
"""账号清单（实例\\accounts.ini）。

为什么要有这个模块
------------------
以前「有哪些账号」是靠扫描 实例\\ 下带 config.ini 的子目录猜出来的。
目录名一改、或者某个实例只是临时放了一份配置，控制台就跟着变。
现在账号清单有唯一真相源：

    实例\\accounts.ini

界面上的顺序就是文件里段的顺序。这个模块只负责读写清单、增删改账号，
不 import tkinter / panel / console_web，方便测试和命令行复用。

文件长这样（[auto] 必须最先）：

    [auto]
    start_max = 3
    snowluma_max = 3

    [知镜]
    config = 实例\\知镜\\config.ini
    key = zj
    enabled = true

    [鉴镜]
    config = 实例\\鉴镜\\config.ini
    key = jj
    enabled = true

key 是 MQTT 状态里的账号缩写。知镜 / 鉴镜 已经被手机 App 和 MQTT
硬编码成 zj / jj，这两个名字对应的 key 永远不要改；其它账号自动生成。

所有 public 函数都接受 root，默认是本项目根目录。测试传临时目录就不会
碰到真实的 实例\\。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import snowluma_launcher as _snowluma

# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent        # wanxiangge\
INSTANCE_DIR = ROOT / '实例'
ACCOUNTS_FILE = INSTANCE_DIR / 'accounts.ini'

# Windows 文件名/段名不能用的字符。段名最终会变成 实例\<名字>\ 目录名。
_BAD_NAME_CHARS = set('\\/:*?"<>|')

# Windows 保留设备名。CON.txt 也算 CON，所以检查第一个点之前的部分。
_RESERVED_NAMES = {
    'CON', 'PRN', 'AUX', 'NUL',
    *{f'COM{i}' for i in range(1, 10)},
    *{f'LPT{i}' for i in range(1, 10)},
}

# 名字 → 固定 key。这两个是历史约定，改了就断手机端。
_FIXED_KEYS = {
    '知镜': 'zj',
    '鉴镜': 'jj',
}

_NAME_MAX = 24


class AccountError(RuntimeError):
    """账号清单有问题。消息直接给人看。"""


@dataclass(frozen=True)
class Account:
    """清单里的一个账号。config 始终是绝对路径。"""

    name: str
    config: Path
    key: str
    enabled: bool = True

    @property
    def exists(self) -> bool:
        """配置文件在不在。目录还在但配置没了也算不存在。"""
        return self.config.is_file()

    @property
    def dir(self) -> Path:
        """账号目录（配置文件所在目录）。"""
        return self.config.parent


@dataclass
class Settings:
    """[auto] 段：启动策略。"""

    start_max: int = 3
    snowluma_max: int = 3


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _root(root: Path | None) -> Path:
    return Path(root).resolve() if root is not None else ROOT


def _instance_dir(root: Path | None) -> Path:
    return _root(root) / '实例'


def _accounts_file(root: Path | None) -> Path:
    return _instance_dir(root) / 'accounts.ini'


def _parse_ini(path: Path) -> list[tuple[str, dict[str, str]]]:
    """把 ini 读成 [(段名, {键: 值}), ...]，保留段顺序。

    自己逐行解析而不是用 configparser：账号段名是用户起的名字，
    坏段只需要跳过，不能让整个文件解析失败；另外 token 里可能有
    configparser 的插值字符（%），逐行读最省事。
    """
    try:
        text = path.read_text('utf-8-sig')
    except OSError:
        return []

    sections: list[tuple[str, dict[str, str]]] = []
    current: dict[str, str] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith((';', '#')):
            continue
        if line.startswith('[') and line.endswith(']'):
            current = {}
            sections.append((line[1:-1].strip(), current))
            continue
        if current is not None and '=' in line:
            key, value = line.split('=', 1)
            key = key.strip()
            if key:
                current[key] = value.strip()
    return sections


def _parse_int(raw: str, default: int) -> int:
    """非数字 / 负数回默认值。"""
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    text = str(raw).strip().lower()
    if not text:
        return default
    return text in ('true', '1', 'yes', 'on')


def _settings_from(sections: list[tuple[str, dict[str, str]]]) -> Settings:
    st = Settings()
    for name, values in sections:
        if name.casefold() != 'auto':
            continue
        if 'start_max' in values:
            st.start_max = _parse_int(values['start_max'], 3)
        if 'snowluma_max' in values:
            st.snowluma_max = _parse_int(values['snowluma_max'], 3)
    return st


def _base_key(name: str) -> str:
    """自动 key 的基底：优先固定映射，否则取名字里的 ASCII 字母数字。"""
    fixed = _FIXED_KEYS.get(name)
    if fixed:
        return fixed
    ascii_part = ''.join(
        ch for ch in name if ch.isascii() and ch.isalnum()).lower()
    return ascii_part[:2]


def _auto_key(name: str, used: set[str]) -> str:
    """生成一个没被占用的 key。

    规则：
        知镜 → zj、鉴镜 → jj（固定）
        其它取名字里 ASCII 字母数字，小写，前 2 个
        一个 ASCII 都没有 → a1、a2……
        撞了 → 依次追加 2、3
    """
    base = _base_key(name)
    if not base:
        n = 1
        while f'a{n}' in used:
            n += 1
        return f'a{n}'
    if base not in used:
        return base
    n = 2
    while f'{base}{n}' in used:
        n += 1
    return f'{base}{n}'


def _find(items: list[Account], name: str) -> Account | None:
    """按名字找账号。Windows 目录不区分大小写，这里也按 casefold 比。"""
    target = str(name).strip().casefold()
    for item in items:
        if item.name.casefold() == target:
            return item
    return None


def _display_config(config: Path, root: Path) -> str:
    """写进清单的路径：在 root 下面就用相对路径（Windows 反斜杠）。"""
    path = Path(config)
    if not path.is_absolute():
        path = root / path
    try:
        rel = path.resolve().relative_to(root)
    except (OSError, ValueError):
        return str(path)
    return str(rel)


def _read_settings_file(path: Path) -> Settings:
    if not path.is_file():
        return Settings()
    return _settings_from(_parse_ini(path))


# ---------------------------------------------------------------------------
# 名字校验
# ---------------------------------------------------------------------------

def validate_name(name: str) -> str:
    """校验账号名，合法时返回去掉首尾空白后的名字。

    账号名就是 实例\\<名字>\\ 目录名，所以规则跟 Windows 文件名一致。
    """
    if not isinstance(name, str):
        raise AccountError('账号名必须是文字。')
    if not name.strip():
        raise AccountError('账号名不能为空。')
    if name != name.strip():
        raise AccountError('账号名首尾不能有空格。')
    if len(name) > _NAME_MAX:
        raise AccountError(f'账号名最多 {_NAME_MAX} 个字符。')

    for ch in name:
        if ch in _BAD_NAME_CHARS:
            raise AccountError(f'账号名不能包含这些字符：\\ / : * ? " < > |')
        if ord(ch) < 32 or ord(ch) == 127:
            raise AccountError('账号名不能包含制表、换行等控制字符。')

    if name in ('.', '..'):
        raise AccountError('账号名不能是 . 或 ..。')
    if name.endswith('.'):
        raise AccountError('账号名不能以点结尾。')
    if name.split('.', 1)[0].upper() in _RESERVED_NAMES:
        raise AccountError(f'{name} 是 Windows 保留名，换一个吧。')
    return name


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------

def migrate(root: Path | None = None) -> list[Account]:
    """扫描 实例\\ 下的老目录，算出清单内容（只算不写盘）。

    这是给没有 accounts.ini 的老用户做的一次性迁移。之后清单说了算，
    再往 实例\\ 里丢目录也不会自动多出账号。
    """
    root = _root(root)
    instance_dir = _instance_dir(root)
    items: list[Account] = []
    if not instance_dir.is_dir():
        return items

    found: list[tuple[str, Path]] = []
    for p in sorted(instance_dir.iterdir(), key=lambda x: x.name):
        if not p.is_dir():
            continue
        cfg = p / 'config.ini'
        if not cfg.is_file():
            continue
        try:
            name = validate_name(p.name)
        except AccountError:
            # 目录名本身不能当账号名，跳过，别让一个坏目录拖垮启动。
            continue
        found.append((name, cfg.resolve()))

    # 先给固定 key 的账号占位，保证 知镜=zj、鉴镜=jj 不会被别的
    # 账号（名字里恰好有 ZJ 之类）先抢走。
    used: set[str] = set()
    keys: dict[int, str] = {}
    for index, (name, _) in enumerate(found):
        fixed = _FIXED_KEYS.get(name)
        if fixed and fixed.casefold() not in used:
            keys[index] = fixed
            used.add(fixed.casefold())
    for index, (name, _) in enumerate(found):
        if index in keys:
            continue
        key = _auto_key(name, used)
        keys[index] = key
        used.add(key.casefold())

    for index, (name, cfg) in enumerate(found):
        items.append(Account(name, cfg, keys[index], True))
    return items


def load(root: Path | None = None) -> tuple[list[Account], Settings]:
    """读账号清单。清单不存在时先迁移（不落盘）。

    一个坏条目（缺 config、名字非法）只跳过它自己，不抛异常；
    否则控制台会因为用户手抖写错一行而整个打不开。
    """
    root = _root(root)
    path = _accounts_file(root)
    if not path.is_file():
        items = migrate(root)
        return items, Settings()

    sections = _parse_ini(path)
    settings = _settings_from(sections)
    entries: list[tuple[str, Path, str, bool]] = []

    for raw_name, values in sections:
        if raw_name.casefold() == 'auto':
            continue
        raw_config = values.get('config', '').strip()
        if not raw_config:
            # 没有 config 的段没法用，跳过。
            continue
        try:
            name = validate_name(raw_name)
        except AccountError:
            continue

        # 同名段只认第一个，避免界面上出现两行一模一样的账号。
        if any(entry[0].casefold() == name.casefold() for entry in entries):
            continue

        cfg = Path(raw_config).expanduser()
        if not cfg.is_absolute():
            cfg = root / cfg
        cfg = cfg.resolve()

        entries.append((name, cfg, values.get('key', '').strip(),
                        _parse_bool(values.get('enabled'), True)))

    # 先固定 知镜 / 鉴镜 的 key，再按清单顺序处理其它账号。这样即使
    # 文件被手工改乱，手机端硬编码的 zj / jj 也不会被别的账号抢走。
    used: set[str] = set()
    keys: dict[int, str] = {}
    for index, (name, _, _, _) in enumerate(entries):
        fixed = _FIXED_KEYS.get(name)
        if fixed and fixed.casefold() not in used:
            keys[index] = fixed
            used.add(fixed.casefold())
    for index, (name, _, raw_key, _) in enumerate(entries):
        if index in keys:
            continue
        if raw_key and raw_key.casefold() not in used:
            key = raw_key
        else:
            key = _auto_key(name, used)
        keys[index] = key
        used.add(key.casefold())

    items = [Account(name, cfg, keys[index], enabled)
             for index, (name, cfg, _, enabled) in enumerate(entries)]
    return items, settings


def list_instances(root: Path | None = None) -> list[tuple[str, Path]]:
    """兼容 panel.pyw 旧契约：[(名字, config.ini 绝对路径), ...]。

    跟旧扫描逻辑不同，这里返回清单里的全部账号（包括 enabled=false、
    包括配置文件已经不存在的），顺序就是界面顺序。清单为空时退回老行为：
    根目录有 config.ini 就叫「默认」。
    """
    root = _root(root)
    items, _ = load(root)
    if items:
        return [(item.name, item.config) for item in items]
    legacy = root / 'config.ini'
    if legacy.is_file():
        return [('默认', legacy)]
    return []


def settings(root: Path | None = None) -> Settings:
    """只读 [auto]。清单不存在就用默认值，不触发迁移。"""
    return _read_settings_file(_accounts_file(root))


# ---------------------------------------------------------------------------
# 写
# ---------------------------------------------------------------------------

def save(items: list[Account], settings: Settings | None = None,
         root: Path | None = None) -> None:
    """把账号清单写盘。保持传入顺序，[auto] 永远在最前面。

    原子写：先写同目录临时文件，再 os.replace 换过去。写到一半断电也不会
    留下半份清单。settings=None 时保留文件里原有的值。
    """
    root = _root(root)
    path = _accounts_file(root)
    if settings is None:
        settings = _read_settings_file(path)

    lines = [
        '[auto]',
        f'start_max = {settings.start_max}',
        f'snowluma_max = {settings.snowluma_max}',
    ]
    for item in items:
        lines.append('')
        lines.append(f'[{item.name}]')
        lines.append(f'config = {_display_config(item.config, root)}')
        lines.append(f'key = {item.key}')
        lines.append(f'enabled = {"true" if item.enabled else "false"}')
    text = '\n'.join(lines) + '\n'

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix='.accounts-', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def ensure_registry(root: Path | None = None) -> bool:
    """没有清单时迁移并落盘。返回是否新建了清单。

    **一个老实例都没扫到就不写盘。** 理由：没清单的时候 program 仍然按
    「扫 实例\\ 目录」的老规矩走，凭空造一份空清单会让之后手工丢进
    实例\\ 的目录反而看不见——新手最容易这么干。
    真要从空开始用界面加账号，add() 会自己把清单写出来。
    """
    path = _accounts_file(root)
    if path.exists():
        return False
    items = migrate(root)
    if not items:
        return False
    save(items, Settings(), root)
    return True


def untracked(root: Path | None = None) -> list[str]:
    """实例\\ 下有 config.ini、但清单里没有登记的目录名。

    「用户把别人的实例目录直接拷进来」时，界面用它提示「发现 N 个未登记
    目录，要不要导入」，而不是静默忽略。
    """
    root = _root(root)
    items, _ = load(root)
    known = {item.name.casefold() for item in items}
    out: list[str] = []
    idir = _instance_dir(root)
    if not idir.is_dir():
        return out
    for p in sorted(idir.iterdir()):
        if not p.is_dir() or not (p / 'config.ini').is_file():
            continue
        if p.name.casefold() in known:
            continue
        out.append(p.name)
    return out


# ---------------------------------------------------------------------------
# 配置改写（保留注释）
# ---------------------------------------------------------------------------

def _set_ini_line(path: Path, section: str, key: str, value: str) -> None:
    """改 ini 里的一行，保留注释和顺序。

    跟 startup.set_ini 同一个思路，但这里不能 import startup（它还会拉起
    别的模块，容易循环依赖），所以自己留一份私有实现。

    key 不存在时插到该段最后一行有效内容后面；段不存在才追加新段。
    """
    try:
        text = path.read_text('utf-8-sig')
    except OSError:
        return

    out: list[str] = []
    current = ''
    done = False
    insert_at = -1

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            # 换段之前，把缺的键补在上一个目标段的末尾。
            if not done and current == section and insert_at >= 0:
                out.insert(insert_at, f'{key} = {value}')
                done = True
                insert_at = -1
            current = stripped[1:-1].strip()
            out.append(line)
            if current == section:
                insert_at = len(out)
            continue

        if current == section:
            if stripped and not stripped.startswith((';', '#')):
                insert_at = len(out) + 1      # 当前行会被 append 到这里
            if (not done and '=' in stripped
                    and not stripped.startswith((';', '#'))):
                body = line.split('=', 1)[0].strip()
                if body == key:
                    out.append(f'{key} = {value}')
                    done = True
                    continue
        out.append(line)

    if not done and current == section and insert_at >= 0:
        out.insert(insert_at, f'{key} = {value}')
        done = True

    if not done:
        if out and out[-1].strip():
            out.append('')
        out.append(f'[{section}]')
        out.append(f'{key} = {value}')

    path.write_text('\n'.join(out).rstrip('\n') + '\n', 'utf-8')


# ---------------------------------------------------------------------------
# 增删改
# ---------------------------------------------------------------------------

# 新账号的最小配置。故意不写任何密钥、群号、MCP 地址；这些由用户在
# 配置界面里填。dry_run=true 保证第一跑不会真的往群里发消息。
_TEMPLATE = """\
[llm]
api_key =
api_base = https://api.deepseek.com/v1
model = deepseek-chat
max_tokens = 400
temperature = 0.9

[onebot]
backend = napcat
url = http://127.0.0.1:3000
ws_url =
token =
ws_token =
napcat_dir =
napcat_webui = http://127.0.0.1:6099
napcat_auto_start = true
napcat_quick_login = true
napcat_quick_password_md5 =

[scope]
account =
mcp_url =
mcp_token =
tulpa_url = http://127.0.0.1:7861
scope_groups =
scope_friends =

[behavior]
groups =
friends =
owner_qq =
persona = persona.md
agents = AGENTS.md
mode = natural
context_messages = 30
wait_seconds = 120

[context]
source = both
recent = 50
summary_attach = 10
compress_threshold = 30
compress_keep_recent = 50
compress_batch = 100

[knowledge]
enabled = true
dir = 知识库

[safety]
send_enabled = true
dry_run = true
daily_cap = 200
"""

# 新账号这些键一律清空：密钥不能跟着模板/复制源走，旧绑定也不能。
# onebot.url 也在里面——复制别人的号时不能连端口一起继承，
# 否则两个号指向同一个 OneBot 实例（最难查的一类故障）。
_CLEAR_KEYS = (
    ('llm', 'api_key'),
    ('onebot', 'url'),
    ('onebot', 'ws_url'),
    ('onebot', 'token'),
    ('onebot', 'ws_token'),
    ('scope', 'mcp_url'),
    ('scope', 'mcp_token'),
    ('scope', 'scope_groups'),
    ('scope', 'scope_friends'),
    ('behavior', 'groups'),
    ('behavior', 'friends'),
)


def _copy_source(copy_from, items: list[Account], root: Path) -> Path | None:
    """把 copy_from 解释成一份配置文件路径。解释不了就当没有。"""
    if copy_from is None:
        return None
    if isinstance(copy_from, Account):
        return copy_from.config
    raw = str(copy_from).strip()
    if not raw:
        return None

    direct = Path(raw).expanduser()
    if not direct.is_absolute():
        direct = root / direct
    if direct.is_file():
        return direct

    found = _find(items, raw)
    return found.config if found else None


def _copy_template_files(root: Path, target_dir: Path) -> None:
    """建新账号的 personas\\，并从根目录 personas\\ 拷模板。源文件没有就跳过。"""
    source_dir = root / 'personas'
    dest_dir = target_dir / 'personas'
    dest_dir.mkdir(parents=True, exist_ok=True)
    for name in ('persona.md', 'AGENTS.md'):
        src = source_dir / name
        if src.is_file():
            shutil.copy2(src, dest_dir / name)


def add(name, qq: str = '', copy_from=None,
        root: Path | None = None) -> Account:
    """新建账号：建目录、生成配置、注册到清单。

    新账号默认 enabled=False：密钥和人格都没配好之前不该被自动拉起。
    """
    root = _root(root)
    name = validate_name(name)
    items, current_settings = load(root)

    if _find(items, name) is not None:
        raise AccountError(f'账号已存在：{name}')

    target_dir = _instance_dir(root) / name
    if target_dir.exists():
        raise AccountError(f'目录已存在：{target_dir}')

    target_dir.mkdir(parents=True)
    config_path = target_dir / 'config.ini'

    source = _copy_source(copy_from, items, root)
    if source is not None:
        try:
            text = source.read_text('utf-8-sig')
        except OSError:
            text = _TEMPLATE
    else:
        text = _TEMPLATE
    config_path.write_text(text.rstrip('\n') + '\n', 'utf-8')

    for section, key in _CLEAR_KEYS:
        _set_ini_line(config_path, section, key, '')
    # qq 为空也写空，明确表示「这个号还没绑定」。
    _set_ini_line(config_path, 'scope', 'account', str(qq).strip())

    _copy_template_files(root, target_dir)

    # 端口在创建这一刻就分配好，而且写入配置：
    #   * OneBot：一对连号（3200/3201…），不会两个新号都写 3000
    #   * Tulpa ：一个号一个进程，从 7861 往上找空位
    # 这样「加了号却连到别人身上」这种问题从根上没有了；
    # 启动失败只会是「token 没配 / Tulpa 没起」，提示能对上。
    http_port, ws_port = suggest_ports(root)
    tulpa_port = suggest_tulpa_port(root)
    _set_ini_line(config_path, 'onebot', 'url',
                  f'http://127.0.0.1:{http_port}')
    _set_ini_line(config_path, 'scope', 'tulpa_url',
                  f'http://127.0.0.1:{tulpa_port}')

    used = {item.key.casefold() for item in items}
    account = Account(name, config_path.resolve(),
                      _auto_key(name, used), False)
    items.append(account)
    save(items, current_settings, root)
    return account


def remove(name, purge: bool = False, root: Path | None = None) -> None:
    """从清单删掉账号。

    purge=True 时把整个账号目录移到 实例\\已删除\\<名字>-<时间>\\，
    用移动而不是 rmtree：删错了还能捞回来。
    """
    root = _root(root)
    items, current_settings = load(root)
    target = _find(items, name)
    if target is None:
        raise AccountError(f'账号不存在：{name}')

    if purge and target.dir.is_dir():
        # 根目录的 config.ini 永远不是账号；万一清单被写坏也不能把整个项目移走。
        if target.dir.resolve() != root:
            deleted_dir = _instance_dir(root) / '已删除'
            deleted_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
            dest = deleted_dir / f'{target.name}-{stamp}'
            n = 2
            while dest.exists():
                dest = deleted_dir / f'{target.name}-{stamp}-{n}'
                n += 1
            shutil.move(str(target.dir), str(dest))

    keep = [item for item in items
            if item.name.casefold() != target.name.casefold()]
    save(keep, current_settings, root)


def rename(old, new, root: Path | None = None) -> Account:
    """改账号名：目录跟着改名，清单里的名字和路径一起更新。

    配置内容一个字也不动——Config.base_dir() 跟着配置文件走，
    data\\ / personas\\ / 知识库 自动跟到新目录。
    """
    root = _root(root)
    new = validate_name(new)
    items, current_settings = load(root)

    target = _find(items, old)
    if target is None:
        raise AccountError(f'账号不存在：{old}')
    if target.name.casefold() != new.casefold():
        if _find(items, new) is not None:
            raise AccountError(f'账号已存在：{new}')

    instance_dir = _instance_dir(root)
    target_dir = instance_dir / new
    old_dir = target.dir

    same_dir = False
    try:
        same_dir = old_dir.resolve() == target_dir.resolve()
    except OSError:
        pass
    if target_dir.exists() and not same_dir:
        raise AccountError(f'目录已存在：{target_dir}')

    new_config = target.config
    # 只搬 实例\ 下面的账号目录。清单如果是手写的、config 指到项目外，
    # 改名不应该把外面那个目录也拖进来。
    inside_instance = False
    try:
        inside_instance = old_dir.parent.resolve() == instance_dir.resolve()
    except OSError:
        pass
    if inside_instance:
        new_config = target_dir / target.config.name
        if old_dir.is_dir() and not same_dir:
            os.rename(old_dir, target_dir)

    account = Account(new, new_config.resolve(), target.key, target.enabled)
    index = next(i for i, item in enumerate(items)
                 if item.name.casefold() == target.name.casefold())
    items[index] = account
    save(items, current_settings, root)
    return account


# ---------------------------------------------------------------------------
# OneBot / 端口
# ---------------------------------------------------------------------------

def detect_onebot(qq: str, snowluma_dir: Path | None = None) -> dict | None:
    """从 SnowLuma 的 onebot_<qq>.json 读端口和 token。

    纯读文件，不联网、不启动进程。文件不存在 / 解析失败 / 没有网络段
    都返回 None，调用方自己决定用什么默认值。
    """
    uin = str(qq).strip()
    if not uin:
        return None

    base = Path(snowluma_dir) if snowluma_dir is not None else _snowluma.snowluma_dir()
    if base is None:
        return None
    path = base / 'config' / f'onebot_{uin}.json'
    try:
        data = json.loads(path.read_text('utf-8-sig'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None

    networks = data.get('networks') or {}
    http_servers = networks.get('httpServers') or []
    ws_servers = networks.get('wsServers') or []
    if not http_servers or not ws_servers:
        return None

    try:
        http = http_servers[0] or {}
        ws = ws_servers[0] or {}
        return {
            'http_port': int(http.get('port') or 0),
            'http_token': str(http.get('accessToken') or ''),
            'ws_port': int(ws.get('port') or 0),
            'ws_token': str(ws.get('accessToken') or ''),
        }
    except (TypeError, ValueError, AttributeError):
        return None


def _url_port(url: str) -> int:
    try:
        port = urlsplit(url).port
    except ValueError:
        port = None
    if port:
        return int(port)
    # 兼容没写 scheme 的 http://127.0.0.1:3000 简写。
    match = re.search(r':(\d{2,5})(?:/|$)', url)
    return int(match.group(1)) if match else 0


def _snowluma_config_dir(root: Path) -> Path | None:
    """找 SnowLuma 的 config 目录。

    传了临时 root 的测试只认 <root>\\snowluma\\config，绝不偷看真实安装目录；
    正式运行时再走 snowluma_launcher 的查找顺序。
    """
    local = root / 'snowluma' / 'config'
    if local.is_dir():
        return local
    if root == ROOT:
        try:
            found = _snowluma.config_dir()
        except Exception:
            found = None
        if found and Path(found).is_dir():
            return Path(found)
    return None


def _json_ports(config_dir: Path) -> set[int]:
    ports: set[int] = set()
    for path in config_dir.glob('onebot_*.json'):
        try:
            data = json.loads(path.read_text('utf-8-sig'))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        networks = data.get('networks') or {}
        for kind in ('httpServers', 'wsServers'):
            for server in networks.get(kind) or []:
                try:
                    port = int((server or {}).get('port') or 0)
                except (TypeError, ValueError, AttributeError):
                    continue
                if port > 0:
                    ports.add(port)
    return ports


def suggest_ports(root: Path | None = None) -> tuple[int, int]:
    """给新账号找一对端口：从 3200 起、步进 10，HTTP 和 WS 连号。

    已占用的来源：
        ① 清单里所有账号 [onebot] url 的端口
        ② SnowLuma config 目录下 onebot_*.json 里的 http/ws 端口
    除了不在已占集合里，还会实际试绑 127.0.0.1，确保现在真能用。
    """
    root = _root(root)
    occupied: set[int] = set()

    items, _ = load(root)
    for item in items:
        if not item.exists:
            continue
        for section, values in _parse_ini(item.config):
            if section.casefold() != 'onebot':
                continue
            port = _url_port(values.get('url', ''))
            if port > 0:
                occupied.add(port)

    config_dir = _snowluma_config_dir(root)
    if config_dir is not None:
        occupied |= _json_ports(config_dir)

    for start in range(3200, 4000, 10):
        if start in occupied or start + 1 in occupied:
            continue
        if _can_bind(start) and _can_bind(start + 1):
            return start, start + 1

    raise AccountError('3200–3999 之间找不到可用的端口对，先关掉一些实例再试。')


def suggest_tulpa_port(root: Path | None = None) -> int:
    """给新账号找一个空闲的 Tulpa 端口。

    一个号一个 Tulpa 进程，所以端口必须唯一；被占的来源是所有账号
    `[scope] tulpa_url` 里的端口。从 7861 起找，被占就 +1
    （现有两个号是 7861/7862，新号会拿到 7863）。
    """
    root = _root(root)
    occupied: set[int] = set()
    items, _ = load(root)
    for item in items:
        if not item.exists:
            continue
        for section, values in _parse_ini(item.config):
            if section.casefold() != 'scope':
                continue
            port = _url_port(values.get('tulpa_url', ''))
            if port > 0:
                occupied.add(port)

    for port in range(7861, 7900):
        if port in occupied:
            continue
        if _can_bind(port):
            return port
    raise AccountError('7861–7899 之间找不到可用的 Tulpa 端口。')


def port_conflicts(root: Path | None = None) -> list[dict]:
    """找出「同一个端口被两个以上账号用」的情况。

    返回 `[{'kind': 'onebot'|'tulpa', 'port': 3000, 'names': ['甲','乙']}]`。
    账号可以随便取名，但端口不能撞——撞了就是两个号抢一个 OneBot/Tulpa，
    表现是「A 的群出现在 B 的列表里」这种最难查的故障。
    """
    root = _root(root)
    seen: dict[tuple[str, int], list[str]] = {}
    items, _ = load(root)
    for item in items:
        if not item.exists:
            continue
        for section, values in _parse_ini(item.config):
            name = section.casefold()
            if name not in ('onebot', 'scope'):
                continue
            key = 'url' if name == 'onebot' else 'tulpa_url'
            port = _url_port(values.get(key, ''))
            if port > 0:
                seen.setdefault((name, port), []).append(item.name)
    out = []
    for (kind, port), names in sorted(seen.items()):
        if len(names) > 1:
            out.append({'kind': 'onebot' if kind == 'onebot' else 'tulpa',
                        'port': port, 'names': names})
    return out


def _can_bind(port: int) -> bool:
    """本机能不能绑这个端口。不设 SO_REUSEADDR，否则 Windows 上会假装成功。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(('127.0.0.1', port))
    except OSError:
        return False
    finally:
        sock.close()
    return True
