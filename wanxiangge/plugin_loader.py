# -*- coding: utf-8 -*-
"""万象阁 插件加载器（第一版）。

设计目标
--------
- 插件是独立目录，目录里有 ``plugin.json`` 和入口文件
- 加载器负责发现、依赖排序、加载、启用/禁用、卸载、重载
- 单个插件失败不拖死其他插件
- 插件通过 ``PluginContext`` 注册工具/命令/面板/事件
- 权限、热重载、插件市场留给后续版本

插件目录结构::

    plugins/my-plugin/
        plugin.json
        plugin.py

plugin.json::

    {
      "id": "my-plugin",
      "name": "示例插件",
      "version": "0.1.0",
      "entry": "plugin.py",
      "enabled": true,
      "requires": [],
      "provides": ["tools", "commands"],
      "permissions": ["read"],
      "config": {}
    }

插件入口两种写法任选：::

    # 写法 A
    class Plugin:
        def on_load(self, ctx): ...
        def on_enable(self, ctx): ...
        def on_disable(self, ctx): ...
        def on_unload(self, ctx): ...

    # 写法 B
    def setup(ctx):
        ...
        return object()  # 可选，返回带生命周期方法的对象
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sys
import tempfile
import uuid
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from .plugin_state import (PluginPermissionStore, PluginStateError,
                           PluginStateStore)
from . import __version__ as APP_VERSION

MANIFEST_NAME = 'plugin.json'
ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,63}$')


class PluginError(Exception):
    """插件系统基础异常。"""


class PluginManifestError(PluginError):
    """plugin.json 不合法。"""


class PluginLoadError(PluginError):
    """插件加载/初始化失败。"""


class PluginDependencyError(PluginError):
    """依赖缺失或循环。"""


class PluginPermissionError(PluginError):
    """插件没有声明或没有获得所需权限。"""


class PluginConfigError(PluginError):
    """插件配置不符合 config_schema。"""


class PluginConfirmRequired(PluginError):
    """动作需要用户二次确认。"""


PLUGIN_PERMISSIONS = frozenset(('read', 'send', 'manage', 'files', 'network'))
PLACEMENTS = frozenset(('sidebar', 'toolbar', 'panel'))


def _version_tuple(text: str) -> tuple[int, ...]:
    parts = []
    for piece in str(text).split('-')[0].replace('_', '.').split('.'):
        try:
            parts.append(int(piece))
        except ValueError:
            break
    return tuple(parts)


def app_version_ok(required: str, current: str) -> bool:
    req = _version_tuple(required)
    cur = _version_tuple(current)
    if not req or not cur:
        return True
    size = max(len(req), len(cur))
    req += (0,) * (size - len(req))
    cur += (0,) * (size - len(cur))
    return cur >= req


def _as_list(value, key: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise PluginManifestError(f'{key} 必须是数组')
    return [str(x).strip() for x in value if str(x).strip()]


def _scope_base(scope: str) -> str:
    return str(scope).split(':', 1)[0].strip()


def _parse_permissions(value):
    if value is None:
        return [], []
    if not isinstance(value, list):
        raise PluginManifestError('permissions 必须是数组')
    scopes, requests = [], []
    for item in value:
        if isinstance(item, str):
            scope, reason, risk, legacy = item.strip(), '', 'low', True
        elif isinstance(item, dict):
            scope = str(item.get('scope') or '').strip()
            reason = str(item.get('reason') or '').strip()
            risk = str(item.get('risk') or 'low').strip()
            legacy = False
        else:
            raise PluginManifestError('permissions 项必须是字符串或对象')
        if not scope:
            raise PluginManifestError('permission scope 不能为空')
        if _scope_base(scope) not in PLUGIN_PERMISSIONS:
            raise PluginManifestError(
                f'未知权限 scope：{scope}（基础权限必须是 '
                f'{"/".join(sorted(PLUGIN_PERMISSIONS))}）')
        scopes.append(scope)
        requests.append({
            'scope': scope, 'reason': reason, 'risk': risk,
            'legacy': legacy,
        })
    return scopes, requests


@dataclass
class PluginManifest:
    id: str
    name: str
    version: str
    entry: Path
    path: Path
    enabled: bool = True
    system: bool = False
    requires: list[str] = field(default_factory=list)
    provides: list[str] = field(default_factory=list)
    permissions: list[str] = field(default_factory=list)
    permission_requests: list[dict] = field(default_factory=list)
    requires_app: str = ''
    config: dict = field(default_factory=dict)
    default_config: dict = field(default_factory=dict)
    ui: dict = field(default_factory=dict)
    description: str = ''
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_file(cls, manifest_path: Path) -> 'PluginManifest':
        manifest_path = manifest_path.resolve()
        try:
            raw = json.loads(manifest_path.read_text('utf-8-sig'))
        except Exception as exc:
            raise PluginManifestError(f'读不了 {manifest_path}: {exc}') from exc
        if not isinstance(raw, dict):
            raise PluginManifestError(f'{manifest_path} 根节点必须是对象')

        plugin_id = str(raw.get('id') or '').strip()
        if not ID_RE.match(plugin_id):
            raise PluginManifestError(
                f'{manifest_path}: id 无效（只能用小写字母、数字、-、_）')
        name = str(raw.get('name') or plugin_id).strip()
        version = str(raw.get('version') or '0.0.0').strip()
        entry_text = str(raw.get('entry') or 'plugin.py').strip()
        if not entry_text:
            raise PluginManifestError(f'{manifest_path}: entry 不能为空')

        plugin_dir = manifest_path.parent
        entry = (plugin_dir / entry_text).resolve()
        try:
            entry.relative_to(plugin_dir)
        except ValueError:
            raise PluginManifestError(
                f'{manifest_path}: entry 不能跑到插件目录外面') from None
        if not entry.is_file():
            raise PluginManifestError(f'{manifest_path}: 入口不存在 {entry}')

        enabled = raw.get('enabled', True)
        if not isinstance(enabled, bool):
            raise PluginManifestError(f'{manifest_path}: enabled 必须是布尔值')
        system = raw.get('system', False)
        if not isinstance(system, bool):
            raise PluginManifestError(f'{manifest_path}: system 必须是布尔值')
        config = raw.get('config') or {}
        if not isinstance(config, dict):
            raise PluginManifestError(f'{manifest_path}: config 必须是对象')
        ui = raw.get('ui') or {}
        if not isinstance(ui, dict):
            raise PluginManifestError(f'{manifest_path}: ui 必须是对象')
        permissions, permission_requests = _parse_permissions(
            raw.get('permissions'))

        return cls(
            id=plugin_id,
            name=name,
            version=version,
            entry=entry,
            path=plugin_dir,
            enabled=enabled,
            system=system,
            requires=_as_list(raw.get('requires'), 'requires'),
            provides=_as_list(raw.get('provides'), 'provides'),
            permissions=permissions,
            permission_requests=permission_requests,
            requires_app=str(raw.get('requires_app') or '').strip(),
            config=dict(config),
            default_config=dict(config),
            ui=ui,
            description=str(raw.get('description') or '').strip(),
            raw=raw,
        )


@dataclass
class PluginRecord:
    manifest: PluginManifest
    status: str = 'discovered'   # discovered/loaded/active/disabled/failed/unloaded
    error: str = ''
    module: Any = None
    instance: Any = None
    context: 'PluginContext | None' = None


class PluginContext:
    """传给插件的上下文；插件只能通过这里接触程序能力。"""

    def __init__(self, loader: 'PluginLoader', manifest: PluginManifest):
        self.loader = loader
        self.manifest = manifest
        self.plugin_id = manifest.id
        self.is_system = bool(manifest.system)
        self.config = dict(manifest.config or {})
        self.data_dir = loader.data_dir / 'plugins' / manifest.id
        self.account = loader.account
        self.tools: dict[str, dict] = {}
        self.commands: dict[str, dict] = {}
        self.actions: dict[str, dict] = {}
        self.panels: list[dict] = []
        self.hooks: dict[str, list[Callable]] = defaultdict(list)
        self._teardown: list[Callable] = []

    def _declared_permission(self, permission: str) -> bool:
        for req in self.manifest.permission_requests:
            scope = str(req.get('scope') or '')
            if (scope == permission or scope.startswith(permission + ':')
                    or permission.startswith(scope + ':')):
                return True
        return False

    def require_permission(self, permission: str,
                           target: str | None = None) -> None:
        """插件在真正执行敏感操作前调用。"""
        if not self.loader.check_permission(self.plugin_id, permission, target):
            raise PluginPermissionError(
                f'插件 {self.plugin_id} 没有权限：{permission}'
                + (f'（目标 {target}）' if target else ''))

    def call_model(self, name: str, text: str = '') -> str:
        """开发者接口：调用声明式模型模板。

        需要 system-declarative-model 插件已加载。
        """
        service = self.get_service('declarative-model')
        if service is None:
            raise PluginError('声明式模型调用系统未加载')
        return service.call(name, text)

    # ---- 基础 ----
    def log(self, message: str, *args, **kwargs) -> None:
        self.loader.log(f'[plugin:{self.plugin_id}] {message}')

    def get_service(self, name: str) -> Any:
        return self.loader.services.get(name)

    def provide_service(self, name: str, value: Any) -> None:
        self.loader.services[name] = value

    def on_teardown(self, fn: Callable) -> None:
        if callable(fn):
            self._teardown.append(fn)

    # ---- 扩展点 ----
    def register_tool(self, name: str, handler: Callable | None = None,
                      *, description: str = '', parameters: dict | None = None):
        def deco(fn: Callable):
            self.tools[name] = {
                'name': name,
                'description': description,
                'parameters': parameters or {},
                'handler': fn,
                'plugin_id': self.plugin_id,
            }
            return fn
        if handler is not None:
            return deco(handler)
        return deco

    def register_command(self, name: str, handler: Callable | None = None,
                         *, description: str = '', permission: str = 'read',
                         owner_only: bool = True):
        if permission not in PLUGIN_PERMISSIONS:
            raise PluginPermissionError(f'未知权限：{permission}')
        if permission != 'read' and not self._declared_permission(permission):
            raise PluginPermissionError(
                f'插件 {self.plugin_id} 未声明权限：{permission}')

        def deco(fn: Callable):
            self.commands[name] = {
                'name': name,
                'description': description,
                'permission': permission,
                'owner_only': bool(owner_only),
                'handler': fn,
                'plugin_id': self.plugin_id,
            }
            return fn
        if handler is not None:
            return deco(handler)
        return deco

    def register_panel(self, panel: dict) -> None:
        if not isinstance(panel, dict) or not panel.get('id'):
            raise PluginError('panel 必须是带 id 的对象')
        self.panels.append(dict(panel))

    def register_action(self, name: str, handler: Callable | None = None,
                        *, description: str = '', permission: str = 'read',
                        confirm: bool = False):
        """注册一个可被按钮/控制台调用的动作。"""
        if permission not in PLUGIN_PERMISSIONS:
            raise PluginPermissionError(f'未知权限：{permission}')
        if permission != 'read' and not self._declared_permission(permission):
            raise PluginPermissionError(
                f'插件 {self.plugin_id} 未声明权限：{permission}')

        def deco(fn: Callable):
            if not callable(fn):
                raise PluginError('action handler 必须可调用')
            self.actions[name] = {
                'name': name,
                'description': description,
                'permission': permission,
                'confirm': bool(confirm),
                'handler': fn,
                'plugin_id': self.plugin_id,
            }
            return fn
        if handler is not None:
            return deco(handler)
        return deco

    def on(self, event: str, handler: Callable) -> Callable:
        self.hooks[str(event)].append(handler)
        return handler

    def emit(self, event: str, *args, **kwargs) -> list[Any]:
        results = []
        for handler in list(self.hooks.get(event, [])):
            try:
                results.append(handler(*args, **kwargs))
            except Exception as exc:
                self.log(f'事件 {event} 处理失败：{type(exc).__name__}: {exc}')
        return results


class PluginLoader:
    """发现并管理插件。一个实例对应一个进程/账号。"""

    def __init__(self, plugin_dirs: Iterable[Path | str], data_dir: Path | str,
                 *, account: str = '', log: Callable[[str], None] = print,
                 services: dict | None = None, require_ui: bool = False):
        self.plugin_dirs = [Path(p) for p in plugin_dirs]
        self.data_dir = Path(data_dir)
        self.account = str(account or '')
        self.log = log
        self.services = dict(services or {})
        self.records: dict[str, PluginRecord] = {}
        self.discovery_errors: list[tuple[Path, str]] = []
        self._loaded_once = False
        self.state = PluginStateStore(self.data_dir)
        self.permission_store = PluginPermissionStore(self.data_dir)
        self._mtimes: dict[str, float] = {}
        # runner 用 True：没接控制台 UI 的插件不加载、不运行。
        # 控制台管理页用 False：仍然能看到它们，方便补 UI。
        self.require_ui = bool(require_ui)

    def ui_connected(self, plugin_id: str) -> bool:
        record = self.records.get(plugin_id)
        if record is None:
            return False
        ui = record.manifest.ui or {}
        # “接入插件面板”以 ui.panels 为准：只有按钮/widget、没有面板
        # 的插件仍视为未接入，不允许在 runner 中运行。
        return bool(ui.get('panels'))

    # ---- 发现 ----
    def discover(self) -> list[PluginManifest]:
        self.discovery_errors = []
        manifests: list[PluginManifest] = []
        seen: set[str] = set()
        for root in self.plugin_dirs:
            if not root.is_dir():
                continue
            for manifest_path in sorted(root.glob(f'*/{MANIFEST_NAME}')):
                try:
                    manifest = PluginManifest.from_file(manifest_path)
                except Exception as exc:
                    self.discovery_errors.append((manifest_path, str(exc)))
                    self.log(f'[plugins] 跳过 {manifest_path.parent.name}: {exc}')
                    continue
                if manifest.id in seen:
                    self.discovery_errors.append(
                        (manifest_path, f'重复插件 id: {manifest.id}'))
                    continue
                seen.add(manifest.id)
                manifests.append(manifest)
        return manifests

    def _apply_state(self, manifest: PluginManifest) -> None:
        """把 plugin-state.json 的覆盖项合并到 manifest。"""
        row = self.state.get(manifest.id)
        if manifest.system:
            manifest.enabled = True
        elif isinstance(row.get('enabled'), bool):
            manifest.enabled = row['enabled']
        saved = row.get('config')
        if isinstance(saved, dict):
            merged = dict(manifest.default_config or {})
            merged.update(saved)
            manifest.config = merged

    # ---- 加载 ----
    def _load_module(self, manifest: PluginManifest):
        module_name = f'wanxiangge_plugin_{manifest.id}_{uuid.uuid4().hex[:8]}'
        spec = importlib.util.spec_from_file_location(module_name,
                                                      manifest.entry)
        if spec is None or spec.loader is None:
            raise PluginLoadError(f'无法创建模块 spec: {manifest.entry}')
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        old_path = list(sys.path)
        sys.path.insert(0, str(manifest.path))
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(module_name, None)
            raise
        finally:
            sys.path[:] = old_path
        return module

    @staticmethod
    def _call(obj, method: str, *args) -> None:
        fn = getattr(obj, method, None)
        if callable(fn):
            fn(*args)

    def _instantiate(self, module, ctx: PluginContext):
        if hasattr(module, 'Plugin'):
            cls = getattr(module, 'Plugin')
            try:
                return cls(ctx, ctx.config)
            except TypeError:
                try:
                    return cls(ctx)
                except TypeError:
                    return cls()
        if hasattr(module, 'setup'):
            return module.setup(ctx)
        return None

    def load(self, plugin_id: str) -> PluginRecord:
        record = self.records.get(plugin_id)
        if record is None:
            raise PluginError(f'插件未发现：{plugin_id}')
        manifest = record.manifest
        if not manifest.enabled:
            record.status = 'disabled'
            return record
        if record.status == 'active':
            return record

        ctx = PluginContext(self, manifest)
        module = None
        instance = None
        try:
            module = self._load_module(manifest)
            instance = self._instantiate(module, ctx)
            self._call(instance, 'on_load', ctx)
            self._call(instance, 'on_enable', ctx)
            record.module = module
            record.instance = instance
            record.context = ctx
            record.status = 'active'
            record.error = ''
            self.log(f'[plugins] 已加载 {plugin_id} v{manifest.version}')
            return record
        except Exception as exc:
            record.status = 'failed'
            record.error = f'{type(exc).__name__}: {exc}'
            record.module = module
            record.instance = instance
            record.context = ctx
            # 尽量回收已经初始化的资源
            try:
                self._call(instance, 'on_disable', ctx)
                self._call(instance, 'on_unload', ctx)
                for fn in list(ctx._teardown):
                    fn()
            except Exception:
                pass
            self.log(f'[plugins] 加载失败 {plugin_id}: {record.error}')
            return record

    def _unload(self, record: PluginRecord) -> None:
        ctx = record.context
        if record.status == 'active':
            try:
                self._call(record.instance, 'on_disable', ctx)
            except Exception as exc:
                self.log(f'[plugins] {record.manifest.id} on_disable 失败：{exc}')
        try:
            self._call(record.instance, 'on_unload', ctx)
        except Exception as exc:
            self.log(f'[plugins] {record.manifest.id} on_unload 失败：{exc}')
        if ctx:
            for fn in reversed(ctx._teardown):
                try:
                    fn()
                except Exception as exc:
                    self.log(f'[plugins] {record.manifest.id} teardown 失败：{exc}')
            record.context = None
        record.instance = None
        record.module = None
        record.status = 'unloaded'

    def load_all(self) -> dict[str, str]:
        manifests = self.discover()
        for manifest in manifests:
            self._apply_state(manifest)
        self.records = {m.id: PluginRecord(m) for m in manifests}
        for manifest in manifests:
            if manifest.requires_app and not app_version_ok(
                    manifest.requires_app, APP_VERSION):
                self.records[manifest.id].status = 'failed'
                self.records[manifest.id].error = (
                    f'需要主程序版本 >= {manifest.requires_app}，'
                    f'当前 {APP_VERSION}')
                self.log(f'[plugins] {manifest.id}: '
                         f'{self.records[manifest.id].error}')
            elif not manifest.enabled:
                self.records[manifest.id].status = 'disabled'
            elif self.require_ui and not self.ui_connected(manifest.id):
                self.records[manifest.id].status = 'unmanaged'
                self.records[manifest.id].error = '未接入控制台 UI，未加载'
                self.log(f'[plugins] {manifest.id}: 未接入控制台 UI，跳过运行')
        by_id = {m.id: m for m in manifests}
        order: list[PluginManifest] = []
        state: dict[str, int] = {}  # 0=未访问 1=访问中 2=完成

        def visit(plugin_id: str, chain: list[str]) -> None:
            if state.get(plugin_id) == 2:
                return
            if state.get(plugin_id) == 1:
                raise PluginDependencyError(
                    '插件依赖循环：' + ' -> '.join(chain + [plugin_id]))
            state[plugin_id] = 1
            manifest = by_id[plugin_id]
            for dep in manifest.requires:
                if dep not in by_id:
                    raise PluginDependencyError(
                        f'插件 {plugin_id} 缺少依赖：{dep}')
                visit(dep, chain + [plugin_id])
            state[plugin_id] = 2
            order.append(manifest)

        for manifest in sorted(manifests,
                               key=lambda m: (not m.system, m.id)):
            if not manifest.enabled:
                continue
            try:
                visit(manifest.id, [])
            except PluginDependencyError as exc:
                # 该插件标记失败；不影响不依赖它的其他插件
                self.records[manifest.id].status = 'failed'
                self.records[manifest.id].error = str(exc)
                self.log(f'[plugins] 依赖错误 {manifest.id}: {exc}')

        for manifest in order:
            record = self.records[manifest.id]
            if record.status in ('failed', 'unmanaged', 'disabled'):
                continue
            bad = [d for d in manifest.requires
                   if self.records.get(d) is None
                   or self.records[d].status != 'active']
            if bad:
                record.status = 'failed'
                record.error = '依赖未激活：' + ', '.join(bad)
                self.log(f'[plugins] 跳过 {manifest.id}: {record.error}')
                continue
            self.load(manifest.id)

        self._loaded_once = True
        self._mtimes = self._snapshot_mtimes()
        return {pid: r.status for pid, r in self.records.items()}

    def _snapshot_mtimes(self) -> dict[str, float]:
        out = {}
        for pid, record in self.records.items():
            try:
                mtimes = [record.manifest.path.stat().st_mtime,
                          record.manifest.entry.stat().st_mtime]
                out[pid] = max(mtimes)
            except OSError:
                pass
        return out

    def reload_changed(self) -> list[str]:
        """检测插件文件修改并热重载；返回重载的插件 id。"""
        changed = []
        for pid, record in list(self.records.items()):
            if record.status != 'active':
                continue
            try:
                current = max(record.manifest.path.stat().st_mtime,
                              record.manifest.entry.stat().st_mtime)
            except OSError:
                continue
            if current > self._mtimes.get(pid, current):
                changed.append(pid)
        for pid in changed:
            try:
                self.reload(pid)
            except Exception as exc:
                record = self.records.get(pid)
                if record:
                    record.status = 'failed'
                    record.error = f'{type(exc).__name__}: {exc}'
                self.log(f'[plugins] 热重载 {pid} 失败：{exc}')
        self._mtimes = self._snapshot_mtimes()
        return changed

    # ---- 查询/生命周期 ----
    def status(self) -> dict[str, str]:
        return {pid: r.status for pid, r in sorted(self.records.items())}

    def get_context(self, plugin_id: str) -> PluginContext | None:
        record = self.records.get(plugin_id)
        return record.context if record else None

    def plugin_info(self, plugin_id: str) -> dict:
        record = self.records.get(plugin_id)
        if record is None:
            raise PluginError(f'插件未发现：{plugin_id}')
        manifest = record.manifest
        return {
            'id': manifest.id,
            'name': manifest.name,
            'version': manifest.version,
            'description': manifest.description,
            'enabled': bool(manifest.enabled),
            'system': bool(manifest.system),
            'status': record.status,
            'error': record.error,
            'connected': self.ui_connected(plugin_id),
            'requires_app': manifest.requires_app,
            'app_version': APP_VERSION,
            'config': dict(manifest.config or {}),
            'default_config': dict(manifest.default_config or {}),
            'config_schema': manifest.raw.get('config_schema') or {},
            'requires': list(manifest.requires),
            'provides': list(manifest.provides),
            'permissions': list(manifest.permissions),
            'permission_requests': self.permission_status(plugin_id),
        }

    def all_info(self) -> list[dict]:
        return [self.plugin_info(pid) for pid in sorted(self.records)]

    def _validate_value(self, value, spec: dict, path: str,
                        errors: list[str]) -> None:
        if not isinstance(spec, dict):
            return
        kind = spec.get('type')
        label = spec.get('title') or path
        if kind == 'string' and not isinstance(value, str):
            errors.append(f'{label} 必须是字符串')
        elif kind == 'boolean' and not isinstance(value, bool):
            errors.append(f'{label} 必须是布尔值')
        elif kind == 'integer':
            if isinstance(value, bool) or not isinstance(value, int):
                errors.append(f'{label} 必须是整数')
        elif kind == 'number':
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                errors.append(f'{label} 必须是数字')
        elif kind == 'array' and not isinstance(value, list):
            errors.append(f'{label} 必须是数组')
        elif kind == 'object' and not isinstance(value, dict):
            errors.append(f'{label} 必须是对象')
        if 'enum' in spec and value not in (spec.get('enum') or []):
            errors.append(f'{label} 不在可选范围内')
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if 'minimum' in spec and value < spec['minimum']:
                errors.append(f'{label} 不能小于 {spec["minimum"]}')
            if 'maximum' in spec and value > spec['maximum']:
                errors.append(f'{label} 不能大于 {spec["maximum"]}')

    def validate_config(self, plugin_id: str, config: dict) -> list[str]:
        record = self.records.get(plugin_id)
        if record is None:
            raise PluginError(f'插件未发现：{plugin_id}')
        schema = record.manifest.raw.get('config_schema') or {}
        if not isinstance(schema, dict):
            return []
        props = schema.get('properties') if schema.get('type') == 'object' else schema
        if not isinstance(props, dict):
            return []
        errors: list[str] = []
        required = schema.get('required') or []
        for key in required if isinstance(required, list) else []:
            if key not in config:
                errors.append(f'{key} 是必填项')
        for key, spec in props.items():
            if key in config:
                self._validate_value(config[key], spec, key, errors)
        return errors

    def save_config(self, plugin_id: str, config: dict) -> PluginRecord:
        if not isinstance(config, dict):
            raise PluginError('config 必须是对象')
        record = self.records.get(plugin_id)
        if record is None:
            raise PluginError(f'插件未发现：{plugin_id}')
        errors = self.validate_config(plugin_id, config)
        if errors:
            raise PluginConfigError('；'.join(errors))
        self.state.set_config(plugin_id, config)
        merged = dict(record.manifest.default_config or {})
        merged.update(config)
        record.manifest.config = merged
        if record.status == 'active':
            return self.reload(plugin_id)
        return record

    def ui_buttons(self) -> list[dict]:
        """读取 manifest.ui.buttons，供控制台渲染侧栏/工具栏按钮。"""
        out: list[dict] = []
        for record in self.records.values():
            if record.status != 'active':
                continue
            buttons = (record.manifest.ui or {}).get('buttons') or []
            if not isinstance(buttons, list):
                continue
            for button in buttons:
                if not isinstance(button, dict):
                    continue
                bid = str(button.get('id') or '').strip()
                label = str(button.get('label') or '').strip()
                placement = str(button.get('placement') or 'sidebar')
                action = str(button.get('action') or 'plugin_action')
                if not bid or not label or placement not in PLACEMENTS:
                    continue
                permission = str(button.get('permission') or 'read')
                declared = any(
                    str(r.get('scope') or '') == permission
                    or str(r.get('scope') or '').startswith(permission + ':')
                    or permission.startswith(str(r.get('scope') or '') + ':')
                    for r in record.manifest.permission_requests)
                if permission not in PLUGIN_PERMISSIONS or (
                        permission != 'read' and not declared):
                    self.log(f'[plugins] 按钮 {record.manifest.id}/{bid} '
                             f'权限未声明：{permission}')
                    continue
                if action == 'plugin_action':
                    action_name = str(button.get('plugin_action') or '')
                    if not action_name:
                        continue
                    registered = (record.context.actions
                                  if record.context else {})
                    if action_name not in registered:
                        self.log(f'[plugins] 按钮 {bid} 指向未注册 action: '
                                 f'{action_name}')
                        continue
                out.append({
                    'id': bid,
                    'label': label,
                    'icon': str(button.get('icon') or ''),
                    'placement': placement,
                    'action': action,
                    'panel_id': str(button.get('panel_id') or ''),
                    'plugin_action': str(button.get('plugin_action') or ''),
                    'confirm': bool(button.get('confirm', False)),
                    'permission': permission,
                    'plugin_id': record.manifest.id,
                })
        return out

    def check_permission(self, plugin_id: str, permission: str,
                         target: str | None = None) -> bool:
        if permission not in PLUGIN_PERMISSIONS:
            return False
        record = self.records.get(plugin_id)
        if record is None or record.status != 'active':
            return False
        if permission == 'read':
            return True
        for req in record.manifest.permission_requests:
            scope = str(req.get('scope') or '')
            base = scope.split(':', 1)[0]
            if req.get('legacy'):
                if scope == permission or base == permission:
                    return True
                continue
            if not (scope == permission or base == permission
                    or permission.startswith(scope + ':')
                    or scope.startswith(permission + ':')):
                continue
            if target:
                suffix = scope[len(permission) + 1:] if (
                    scope.startswith(permission + ':')) else ''
                if ':' in suffix and not suffix.endswith(str(target)):
                    continue
            if self.permission_store.is_granted(plugin_id, scope):
                return True
        return False

    def permission_status(self, plugin_id: str) -> list[dict]:
        record = self.records.get(plugin_id)
        if record is None:
            raise PluginError(f'插件未发现：{plugin_id}')
        grants = self.permission_store.all(plugin_id)
        rows = []
        for req in record.manifest.permission_requests:
            scope = str(req.get('scope') or '')
            row = grants.get(scope) if isinstance(grants, dict) else None
            granted = bool(req.get('legacy')) or self.permission_store.is_granted(
                plugin_id, scope)
            rows.append({
                'scope': scope,
                'reason': str(req.get('reason') or ''),
                'risk': str(req.get('risk') or 'low'),
                'legacy': bool(req.get('legacy')),
                'granted': granted,
                'expires': int((row or {}).get('expires') or 0),
            })
        return rows

    def grant_permission(self, plugin_id: str, scope: str,
                         expires: int = 0) -> dict:
        record = self.records.get(plugin_id)
        if record is None:
            raise PluginError(f'插件未发现：{plugin_id}')
        declared = {str(r.get('scope') or '')
                    for r in record.manifest.permission_requests}
        if scope not in declared:
            raise PluginPermissionError(f'插件没有申请权限：{scope}')
        self.permission_store.grant(plugin_id, scope, expires)
        return {'scope': scope, 'granted': True, 'expires': int(expires or 0)}

    def revoke_permission(self, plugin_id: str,
                          scope: str | None = None) -> None:
        self.permission_store.revoke(plugin_id, scope)

    def _audit(self, plugin_id: str, action: str, permission: str,
               ok: bool, error: str = '') -> None:
        import json
        import time
        try:
            path = self.data_dir / 'plugins' / 'plugin-audit.log'
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('a', encoding='utf-8') as fh:
                fh.write(json.dumps({
                    't': int(time.time()),
                    'plugin': plugin_id,
                    'action': action,
                    'permission': permission,
                    'ok': bool(ok),
                    'error': error[:300],
                }, ensure_ascii=False) + '\n')
        except OSError:
            pass

    def invoke_action(self, plugin_id: str, action: str,
                      args: dict | None = None, confirmed: bool = False):
        record = self.records.get(plugin_id)
        if record is None or record.status != 'active' or not record.context:
            raise PluginError(f'插件未激活：{plugin_id}')
        meta = record.context.actions.get(action)
        if meta is None:
            raise PluginError(f'插件没有动作：{action}')
        permission = str(meta.get('permission') or 'read')
        target = (args or {}).get('target')
        if not self.check_permission(plugin_id, permission, target):
            self._audit(plugin_id, action, permission, False,
                        'permission denied' + (f' target={target}' if target else ''))
            raise PluginPermissionError(
                f'插件 {plugin_id} 没有权限：{permission}'
                + (f'（目标 {target}）' if target else ''))
        if meta.get('confirm') and not confirmed:
            self._audit(plugin_id, action, permission, False, 'confirm required')
            raise PluginConfirmRequired(f'动作 {action} 需要二次确认')
        try:
            try:
                result = meta['handler'](**dict(args or {}))
            except TypeError:
                result = meta['handler'](dict(args or {}))
            self._audit(plugin_id, action, permission, True)
            return result
        except Exception as exc:
            self._audit(plugin_id, action, permission, False,
                        f'{type(exc).__name__}: {exc}')
            raise

    def invoke_command(self, name: str, args: dict | None = None):
        meta = self.commands().get(name)
        if meta is None:
            raise PluginError(f'插件没有命令：{name}')
        plugin_id = meta.get('plugin_id')
        permission = str(meta.get('permission') or 'read')
        if not self.check_permission(plugin_id, permission):
            self._audit(plugin_id, f'command:{name}', permission, False,
                        'permission denied')
            raise PluginPermissionError(
                f'插件 {plugin_id} 没有权限：{permission}')
        try:
            try:
                result = meta['handler'](**dict(args or {}))
            except TypeError:
                result = meta['handler'](dict(args or {}))
            self._audit(plugin_id, f'command:{name}', permission, True)
            return result
        except Exception as exc:
            self._audit(plugin_id, f'command:{name}', permission, False,
                        f'{type(exc).__name__}: {exc}')
            raise

    def set_enabled(self, plugin_id: str, enabled: bool) -> PluginRecord:
        if not isinstance(enabled, bool):
            raise PluginError('enabled 必须是布尔值')
        record = self.records.get(plugin_id)
        if record is None:
            raise PluginError(f'插件未发现：{plugin_id}')
        if record.manifest.system:
            raise PluginError('系统插件不能禁用')
        self.state.set_enabled(plugin_id, enabled)
        record.manifest.enabled = enabled
        if not enabled:
            self._unload(record)
            record.status = 'disabled'
            return record
        if record.status in ('active', 'loaded'):
            return record
        return self.load(plugin_id)

    def unload(self, plugin_id: str) -> bool:
        record = self.records.get(plugin_id)
        if record is None:
            return False
        self._unload(record)
        return True

    def reload(self, plugin_id: str) -> PluginRecord:
        self.unload(plugin_id)
        # 重新读取 manifest，允许开发时修改入口/配置
        record = self.records.get(plugin_id)
        if record is None:
            raise PluginError(f'插件未发现：{plugin_id}')
        manifest = PluginManifest.from_file(record.manifest.path / MANIFEST_NAME)
        self._apply_state(manifest)
        # 开发热重载时清掉插件自己的字节码缓存，避免同一秒内改文件仍加载旧版本
        shutil.rmtree(manifest.path / '__pycache__', ignore_errors=True)
        self.records[plugin_id] = PluginRecord(manifest)
        return self.load(plugin_id)

    def unload_all(self) -> None:
        for pid in list(self.records):
            try:
                self.unload(pid)
            except Exception:
                pass

    def reload_all(self) -> dict[str, str]:
        """重载所有仍启用的插件；单个失败不影响其他插件。"""
        for pid, record in list(self.records.items()):
            if not record.manifest.enabled:
                continue
            try:
                self.reload(pid)
            except Exception as exc:
                record.status = 'failed'
                record.error = f'{type(exc).__name__}: {exc}'
                self.log(f'[plugins] 重载 {pid} 失败：{record.error}')
        return self.status()

    # ---- 安装/卸载 ----
    @staticmethod
    def _safe_extract_zip(src: Path, dest: Path) -> None:
        with zipfile.ZipFile(src) as zf:
            base = dest.resolve()
            for info in zf.infolist():
                target = (dest / info.filename).resolve()
                try:
                    target.relative_to(base)
                except ValueError:
                    raise PluginError(f'压缩包路径非法：{info.filename}') from None
            zf.extractall(dest)

    def install_plugin(self, source: Path | str, *,
                       replace: bool = False) -> PluginManifest:
        """从目录或 zip 安装插件；安装到第一个插件目录。

        真实安装目录 = ``plugin_dirs[0]/<插件id>``。
        """
        source = Path(source).expanduser()
        if not source.exists():
            raise PluginError(f'安装源不存在：{source}')
        temp = None
        try:
            if source.is_dir():
                root = source
            elif source.is_file() and source.suffix.lower() == '.zip':
                temp = Path(tempfile.mkdtemp(prefix='wanxiangge-plugin-'))
                self._safe_extract_zip(source, temp)
                root = temp
            else:
                raise PluginError('只支持插件目录或 .zip 压缩包')

            manifests = sorted(root.rglob(MANIFEST_NAME))
            if not manifests:
                raise PluginError('安装包中没有 plugin.json')
            if len(manifests) > 1:
                raise PluginError('安装包中只能有一个 plugin.json')
            manifest = PluginManifest.from_file(manifests[0])
            target = self.plugin_dirs[0] / manifest.id
            old_scopes = set()
            old_record = self.records.get(manifest.id)
            if old_record:
                old_scopes = {
                    str(r.get('scope') or '')
                    for r in old_record.manifest.permission_requests
                }
            if target.exists() and not replace:
                raise PluginError(f'插件目录已存在：{target}')
            if manifest.id in self.records:
                self._unload(self.records[manifest.id])
                self.records.pop(manifest.id, None)
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(
                manifest.path, target,
                ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.git'))
            new_manifest = PluginManifest.from_file(target / MANIFEST_NAME)
            new_scopes = {
                str(r.get('scope') or '')
                for r in new_manifest.permission_requests
            }
            # 删除的权限自动清理；新增权限保持未授权，必须重新审批。
            for scope in old_scopes - new_scopes:
                self.permission_store.revoke(manifest.id, scope)
            self.discover()
            return new_manifest
        finally:
            if temp is not None:
                shutil.rmtree(temp, ignore_errors=True)

    def uninstall_plugin(self, plugin_id: str, *,
                         delete_files: bool = True) -> bool:
        record = self.records.get(plugin_id)
        if record is None:
            raise PluginError(f'插件未发现：{plugin_id}')
        if record.manifest.system:
            raise PluginError('系统插件不能卸载')
        path = record.manifest.path
        self._unload(record)
        self.records.pop(plugin_id, None)
        self.state.clear(plugin_id)
        if delete_files:
            try:
                path.relative_to(self.plugin_dirs[0].resolve())
                shutil.rmtree(path)
            except ValueError:
                raise PluginError('拒绝删除插件目录之外的路径') from None
        return True

    def audit_log(self, plugin_id: str | None = None,
                  limit: int = 100) -> list[dict]:
        path = self.data_dir / 'plugins' / 'plugin-audit.log'
        try:
            lines = path.read_text('utf-8').splitlines()
        except OSError:
            return []
        rows = []
        for line in lines[-max(1, limit):]:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if plugin_id and row.get('plugin') != plugin_id:
                continue
            rows.append(row)
        return rows

    # ---- 扩展点汇总 ----
    def tools(self) -> dict[str, dict]:
        out = {}
        for record in self.records.values():
            if record.context:
                out.update(record.context.tools)
        return out

    def commands(self) -> dict[str, dict]:
        out = {}
        for record in self.records.values():
            if record.context:
                out.update(record.context.commands)
        return out

    def panels(self) -> list[dict]:
        out = []
        for record in self.records.values():
            if record.context:
                out.extend(record.context.panels)
        return out

    def ui_panels(self) -> list[dict]:
        """读取 manifest.ui.panels 里的 HTML/CSS 资产。

        UI 插件采用扩展式：控制台壳不换，只把面板内容装进隔离 iframe。
        """
        out = []
        seen: set[str] = set()
        for record in self.records.values():
            if record.status != 'active':
                continue
            ui_spec = record.manifest.ui or {}
            global_scripts = self._read_ui_scripts(
                record.manifest, ui_spec.get('scripts'))
            spec = ui_spec.get('panels') or []
            if not isinstance(spec, list):
                continue
            for panel in spec:
                if not isinstance(panel, dict):
                    continue
                panel_id = str(panel.get('id') or '').strip()
                if not panel_id or panel_id in seen:
                    continue
                layout = panel.get('layout')
                if layout is not None and not isinstance(layout, list):
                    continue
                html_name = str(panel.get('html') or '').strip()
                if not html_name and not layout:
                    continue
                html = ''
                css = ''
                scripts = list(global_scripts)
                if html_name:
                    try:
                        html = self._read_ui_asset(record.manifest, html_name)
                        css_name = str(panel.get('css') or '').strip()
                        if css_name:
                            css = self._read_ui_asset(record.manifest, css_name)
                        script_name = str(panel.get('script') or '').strip()
                        if script_name:
                            scripts.extend(self._read_ui_scripts(
                                record.manifest, [script_name]))
                    except Exception as exc:
                        self.log(f'[plugins] UI 面板 {panel_id} 读取失败：{exc}')
                        continue
                seen.add(panel_id)
                out.append({
                    'id': panel_id,
                    'title': str(panel.get('title') or record.manifest.name),
                    'description': str(panel.get('description') or ''),
                    'html': html,
                    'css': css,
                    'layout': layout or [],
                    'scripts': scripts,
                    'plugin_id': record.manifest.id,
                })
        return out

    @staticmethod
    def _read_ui_asset(manifest: PluginManifest, name: str) -> str:
        base = manifest.path.resolve()
        path = (base / name).resolve()
        try:
            path.relative_to(base)
        except ValueError:
            raise PluginError('UI 资产不能跑到插件目录外面') from None
        if not path.is_file():
            raise PluginError(f'UI 资产不存在：{name}')
        return path.read_text('utf-8-sig')

    def _read_ui_scripts(self, manifest: PluginManifest,
                         names) -> list[str]:
        if not isinstance(names, list):
            return []
        out = []
        for name in names:
            name = str(name or '').strip()
            if not name:
                continue
            try:
                out.append(self._read_ui_asset(manifest, name))
            except Exception as exc:
                self.log(f'[plugins] 脚本 {name} 读取失败：{exc}')
        return out

    def ui_theme(self) -> dict:
        """读取 manifest.ui.theme.vars，返回最后一个启用插件的主题。"""
        out = {'plugin_id': '', 'vars': {}}
        for record in self.records.values():
            if record.status != 'active':
                continue
            theme = (record.manifest.ui or {}).get('theme') or {}
            if not isinstance(theme, dict):
                continue
            variables = theme.get('vars') or {}
            if not isinstance(variables, dict):
                continue
            clean = {str(k): str(v) for k, v in variables.items()
                     if str(k).startswith('--')}
            if clean:
                out = {'plugin_id': record.manifest.id, 'vars': clean}
        return out

    def ui_tabs(self) -> list[dict]:
        """读取 manifest.ui.tabs，供控制台主导航生成插件标签页。"""
        out = []
        seen: set[str] = set()
        for record in self.records.values():
            if record.status != 'active':
                continue
            spec = (record.manifest.ui or {}).get('tabs') or []
            if not isinstance(spec, list):
                continue
            for tab in spec:
                if not isinstance(tab, dict):
                    continue
                tid = str(tab.get('id') or '').strip()
                if not tid or tid in seen:
                    continue
                seen.add(tid)
                out.append({
                    'id': tid,
                    'title': str(tab.get('title') or tid),
                    'icon': str(tab.get('icon') or '🧩'),
                    'panel': str(tab.get('panel') or ''),
                    'plugin_id': record.manifest.id,
                })
        return out

    def ui_widgets(self) -> list[dict]:
        """读取 manifest.ui.widgets，供主页面插入卡片/区块。"""
        out: list[dict] = []
        seen: set[str] = set()
        placements = {'main', 'left', 'right', 'main-bottom',
                      'left-bottom', 'right-bottom'}
        for record in self.records.values():
            if record.status != 'active':
                continue
            ui_spec = record.manifest.ui or {}
            global_scripts = self._read_ui_scripts(
                record.manifest, ui_spec.get('scripts'))
            spec = ui_spec.get('widgets') or []
            if not isinstance(spec, list):
                continue
            for widget in spec:
                if not isinstance(widget, dict):
                    continue
                wid = str(widget.get('id') or '').strip()
                if not wid or wid in seen:
                    continue
                placement = str(widget.get('placement') or 'main')
                if placement not in placements:
                    continue
                layout = widget.get('layout')
                if layout is not None and not isinstance(layout, list):
                    continue
                html_name = str(widget.get('html') or '').strip()
                if not html_name and not layout:
                    continue
                html = ''
                css = ''
                scripts = list(global_scripts)
                if html_name:
                    try:
                        html = self._read_ui_asset(record.manifest, html_name)
                        css_name = str(widget.get('css') or '').strip()
                        if css_name:
                            css = self._read_ui_asset(record.manifest, css_name)
                        script_name = str(widget.get('script') or '').strip()
                        if script_name:
                            scripts.extend(self._read_ui_scripts(
                                record.manifest, [script_name]))
                    except Exception as exc:
                        self.log(f'[plugins] 主页面组件 {wid} 读取失败：{exc}')
                        continue
                seen.add(wid)
                out.append({
                    'id': wid,
                    'title': str(widget.get('title') or record.manifest.name),
                    'description': str(widget.get('description') or ''),
                    'placement': placement,
                    'html': html,
                    'css': css,
                    'layout': layout or [],
                    'scripts': scripts,
                    'plugin_id': record.manifest.id,
                })
        return out

    def emit(self, event: str, *args, **kwargs) -> list[Any]:
        out = []
        for record in self.records.values():
            if record.context:
                out.extend(record.context.emit(event, *args, **kwargs))
        return out
