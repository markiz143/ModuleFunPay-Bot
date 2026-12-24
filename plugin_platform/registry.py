from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import logging
import os
import sys
import threading
import types
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plugin_platform.manifest import PluginError, PluginManifest
from plugin_platform.spec import AssistantChat, NewOrder, PluginSpec, RefundedOrder, Review

logger = logging.getLogger("plugin_platform.registry")

NAMESPACE = "bot_plugins"
FORMER_BUILT_IN = frozenset({
    "auto_smm", "auto_rental_kosell", "steam_smm", "gpt_consultant", "auto_rent_nft",
})


@dataclass(frozen=True)
class LoadedPlugin:
    manifest: PluginManifest
    spec: PluginSpec
    path: Path

    @property
    def slug(self) -> str:
        return self.manifest.slug

    @property
    def name(self) -> str:
        return self.manifest.name


_lock = threading.RLock()
_loaded: tuple[LoadedPlugin, ...] | None = None
_loading = False
_errors: dict[str, str] = {}
_licence_problems: dict[str, str | None] = {}


def _namespace() -> types.ModuleType:
    module = sys.modules.get(NAMESPACE)
    if module is None:
        module = types.ModuleType(NAMESPACE)
        module.__path__ = []  # type: ignore[attr-defined]
        sys.modules[NAMESPACE] = module
    return module


class _MemoryModules(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    # Открытый код купленного плагина не пишем на диск.

    def __init__(self, package: str, files: Mapping[str, bytes]) -> None:
        self.package, self.files = package, files

    def _name(self, module: str) -> str | None:
        base = "/".join(module.split(".")[len(self.package.split(".")):])
        for name in ((f"{base}/__init__.py", f"{base}.py") if base else ("__init__.py",)):
            if name in self.files:
                return name
        return None

    def find_spec(self, fullname, path=None, target=None):
        if fullname != self.package and not fullname.startswith(f"{self.package}."):
            return None
        name = self._name(fullname)
        if name is None:
            return None
        return importlib.util.spec_from_loader(fullname, self, origin=f"<{self.package}>/{name}",
                                               is_package=name.endswith("__init__.py"))

    def exec_module(self, module: types.ModuleType) -> None:
        name = self._name(module.__name__)
        if name is None:
            raise ImportError(module.__name__)
        source = self.files[name]
        exec(compile(source, f"<{self.package}>/{name}", "exec", dont_inherit=True), module.__dict__)


def read_file(package: str, name: str) -> bytes:
    module = sys.modules[package]
    loader = module.__spec__.loader if module.__spec__ else None
    if isinstance(loader, _MemoryModules):
        return loader.files[name]
    return (Path(module.__path__[0]) / name).read_bytes()


def _import_plugin(path: Path, expected_slug: str | None = None,
                   files: Mapping[str, bytes] | None = None) -> LoadedPlugin:
    raw = files["plugin.json"] if files is not None else (path / "plugin.json").read_bytes()
    manifest = PluginManifest.from_json(raw)
    if expected_slug is not None and manifest.slug != expected_slug:
        raise PluginError("Папка плагина содержит другой плагин.")
    manifest.check_compatible()
    package = f"{NAMESPACE}.{manifest.slug}"
    finder = _MemoryModules(package, files) if files is not None else None
    module_spec = finder.find_spec(package) if finder else importlib.util.spec_from_file_location(
        package, path / "__init__.py", submodule_search_locations=[str(path)],
    )
    if module_spec is None or module_spec.loader is None:
        raise PluginError("Плагин повреждён.")
    parent = _namespace()
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[package] = module
    if finder:
        sys.meta_path.append(finder)
    try:
        module_spec.loader.exec_module(module)
        setattr(parent, manifest.slug, module)
        spec = importlib.import_module(f"{package}.plugin").get_spec()
        if not isinstance(spec, PluginSpec):
            raise PluginError("Плагин повреждён.")
    except BaseException:
        for name in [name for name in sys.modules if name == package or name.startswith(f"{package}.")]:
            del sys.modules[name]
        if finder:
            sys.meta_path.remove(finder)
        raise
    return LoadedPlugin(manifest=manifest, spec=spec, path=path)


def _load(slug: str, path: Path) -> LoadedPlugin:
    from plugin_platform import installer, licensing

    if slug in installer.sealed_entries():
        _licence_problems[slug] = licensing.problem(slug)
        return _import_plugin(path, slug, licensing.open_installed(slug))
    if path.is_relative_to(installer.plugins_dir()) and not installer.files_allowed():
        raise PluginError("Добавьте загрузчик с сайта.")
    return _import_plugin(path, slug)


def _plugin_dirs() -> list[tuple[str, Path]]:
    from plugin_platform import installer

    found: dict[str, Path] = {}
    source_dir = os.getenv("PLUGIN_SOURCE_DIR", "").strip()
    if source_dir:
        for manifest in sorted(Path(source_dir).glob("*/plugin.json")):
            found[manifest.parent.name] = manifest.parent
    found.update(installer.active_plugin_dirs())
    return sorted(found.items())


def plugins() -> tuple[LoadedPlugin, ...]:
    global _loaded, _loading
    if _loaded is not None:
        return _loaded
    with _lock:
        if _loaded is not None:
            return _loaded
        if _loading:
            raise RuntimeError("plugin.py imported a core module that needs the plugin list")
        _loading = True
        try:
            result: list[LoadedPlugin] = []
            for slug, path in _plugin_dirs():
                try:
                    result.append(_load(slug, path))
                except Exception as error:
                    _errors[slug] = str(error) if isinstance(error, PluginError) else type(error).__name__
                    logger.exception("Plugin %s was not loaded", slug)
                else:
                    logger.info("Plugin %s %s loaded", slug, result[-1].manifest.version)
            _loaded = tuple(sorted(result, key=lambda plugin: (plugin.spec.order, plugin.slug)))
        finally:
            _loading = False
        return _loaded


def disable(slug: str, reason: str) -> None:
    global _loaded
    with _lock:
        _loaded = tuple(plugin for plugin in plugins() if plugin.slug != slug)
        _errors[slug] = reason


def get(slug: str) -> LoadedPlugin | None:
    return next((plugin for plugin in plugins() if plugin.slug == slug), None)


def feature_open(slug: str, code: str) -> bool:
    from plugin_platform import installer, licensing

    return slug not in installer.sealed_entries() or licensing.feature_open(slug, code)


def load_errors() -> dict[str, str]:
    plugins()
    return dict(_errors)


def licence_problems() -> dict[str, str | None]:
    plugins()
    return dict(_licence_problems)


def missing_slugs() -> frozenset[str]:
    from plugin_platform import installer

    return frozenset((FORMER_BUILT_IN | installer.known_slugs()) - {plugin.slug for plugin in plugins()})


def _failed(plugin: LoadedPlugin, hook: str, account_id: int) -> None:
    logger.exception("[%s] %s: %s failed", account_id, plugin.name, hook)


def resolve_lot(session, account_id: int, title: str | None) -> int | None:
    for plugin in plugins():
        if plugin.spec.resolve_lot is None:
            continue
        try:
            lot_id = plugin.spec.resolve_lot(session, account_id, title)
        except Exception:
            _failed(plugin, "resolve_lot", account_id)
            continue
        if lot_id is not None:
            return lot_id
    return None


def background_plugin(session, account_id: int, lot_id: int | None) -> LoadedPlugin | None:
    if lot_id is None:
        return None
    for plugin in plugins():
        if plugin.spec.runs_in_background is None:
            continue
        try:
            if plugin.spec.runs_in_background(session, account_id, lot_id):
                return plugin
        except Exception:
            _failed(plugin, "runs_in_background", account_id)
    return None


def new_order(order: NewOrder) -> bool:
    for plugin in plugins():
        if plugin.spec.on_new_order is None:
            continue
        try:
            if plugin.spec.on_new_order(order):
                return True
        except Exception:
            _failed(plugin, "on_new_order", order.account_id)
    return False


def after_new_order(bot, account_id, user_id, fp_account, event, chat_id, *, seller_amount) -> None:
    for plugin in plugins():
        if plugin.spec.after_new_order is None:
            continue
        try:
            plugin.spec.after_new_order(bot, account_id, user_id, fp_account, event, chat_id,
                                        seller_amount=seller_amount)
        except Exception:
            _failed(plugin, "after_new_order", account_id)


def _first_handler(hook: str, account_id: int, *args: Any) -> bool:
    for plugin in plugins():
        function = getattr(plugin.spec, hook)
        if function is None:
            continue
        try:
            if function(*args):
                return True
        except Exception:
            _failed(plugin, hook, account_id)
    return False


def priority_message(bot, account_id, user_id, fp_account, event) -> bool:
    return _first_handler("on_priority_message", account_id, bot, account_id, user_id, fp_account, event)


def message(bot, account_id, user_id, fp_account, event) -> bool:
    return _first_handler("on_message", account_id, bot, account_id, user_id, fp_account, event)


def refund(order: RefundedOrder) -> bool:
    owned = False
    for plugin in plugins():
        if plugin.spec.on_refund is None:
            continue
        try:
            owned = bool(plugin.spec.on_refund(order)) or owned
        except Exception:
            _failed(plugin, "on_refund", order.account_id)
    return owned


def review(item: Review) -> None:
    for plugin in plugins():
        if plugin.spec.on_review is None:
            continue
        try:
            plugin.spec.on_review(item)
        except Exception:
            _failed(plugin, "on_review", item.account_id)


def _assistant():
    return next(((plugin, plugin.spec.assistant) for plugin in plugins() if plugin.spec.assistant), None)


def _ask_assistant(function: str, account_id: int, *args: Any, default: Any = None, **kwargs: Any) -> Any:
    found = _assistant()
    if found is None:
        return default
    plugin, assistant = found
    try:
        return getattr(assistant, function)(*args, **kwargs)
    except Exception:
        _failed(plugin, f"assistant.{function}", account_id)
        return default


def assistant_chat(session, account_id: int) -> AssistantChat | None:
    return _ask_assistant("chat", account_id, session, account_id)


def assistant_answer(account_id: int, *args: Any, **kwargs: Any) -> None:
    _ask_assistant("answer", account_id, account_id, *args, **kwargs)


def staff_joined(account_id: int, chat_id, kind: str, *, buyer: str | None) -> None:
    _ask_assistant("staff_joined", account_id, account_id, chat_id, kind, buyer=buyer)


def seller_wrote(account_id: int, chat_id, chat_name: str | None) -> None:
    _ask_assistant("seller_wrote", account_id, account_id, chat_id, chat_name)


def assistant_wants_review(account_id: int, user_id: int, stars: int | None) -> bool:
    return bool(_ask_assistant("wants_review", account_id, account_id, user_id, stars, default=False))


def assistant_review_reply(account_id: int, user_id: int, fp_account, order: dict, stars: int, *, bot):
    return _ask_assistant("review_reply", account_id, account_id, user_id, fp_account, order, stars, bot=bot)


def assistant_review_delay(account_id: int, user_id: int) -> float:
    return float(_ask_assistant("review_delay", account_id, account_id, user_id, default=0.0) or 0.0)


def assistant_review_sent(bot, user_id: int, account_id: int, order_id: str, account_name: str | None) -> bool:
    return bool(_ask_assistant("review_sent", account_id, bot, user_id, account_id, order_id, account_name,
                               default=False))


def assistant_review_failed(bot, user_id: int, account_id: int, *, buyer: str | None, order_id: str) -> None:
    _ask_assistant("review_failed", account_id, bot, user_id, account_id, buyer=buyer, order_id=order_id)


def hidden_lots(session, account_id: int) -> set[int]:
    result: set[int] = set()
    for plugin in plugins():
        if plugin.spec.hidden_lots is not None:
            result |= plugin.spec.hidden_lots(session, account_id)
    return result


def lots_switched(session, account_id: int, lot_ids: list[int], hidden: bool) -> None:
    for plugin in plugins():
        if plugin.spec.on_lots_switched is not None:
            plugin.spec.on_lots_switched(session, account_id, lot_ids, hidden)


def notification_allowed(session, account_id: int, event_type: str) -> bool:
    return all(
        plugin.spec.notification_allowed(session, account_id, event_type) is not False
        for plugin in plugins() if plugin.spec.notification_allowed is not None
    )


async def unfinished_orders(account_id: int, order_ids: list[str], now=None) -> set[str]:
    result: set[str] = set()
    for plugin in plugins():
        if plugin.spec.unfinished_orders is not None:
            result |= await plugin.spec.unfinished_orders(account_id, order_ids, now)
    return result
