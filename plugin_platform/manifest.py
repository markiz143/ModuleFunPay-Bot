from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

PLATFORM_API = 1

_SLUG = re.compile(r"[a-z][a-z0-9_]{1,39}")
_VERSION = re.compile(r"\d{1,5}(\.\d{1,5}){1,3}")


class PluginError(Exception):
    pass


def version_key(version: str) -> tuple[int, ...]:
    parts = [int(part) for part in version.split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


@dataclass(frozen=True)
class PluginManifest:
    slug: str
    name: str
    version: str
    description: str
    api: int
    min_core: str
    beta: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: Any) -> "PluginManifest":
        if not isinstance(data, dict):
            raise PluginError("В файле нет описания плагина.")
        slug, version = data.get("slug"), data.get("version")
        name, min_core = data.get("name"), data.get("min_core", "0.0")
        description, api = data.get("description", ""), data.get("api")
        if not isinstance(slug, str) or not _SLUG.fullmatch(slug):
            raise PluginError("В описании плагина неверный код.")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
            raise PluginError("В описании плагина неверное название.")
        if not isinstance(description, str) or len(description) > 500:
            raise PluginError("В описании плагина неверный текст.")
        for value in (version, min_core):
            if not isinstance(value, str) or not _VERSION.fullmatch(value):
                raise PluginError("В описании плагина неверная версия.")
        if type(api) is not int or api < 1:
            raise PluginError("В описании плагина неверная версия платформы.")
        beta = data.get("beta", [])
        if not isinstance(beta, list) or not all(isinstance(code, str) and _SLUG.fullmatch(code) for code in beta):
            raise PluginError("В описании плагина неверный список новых функций.")
        return cls(slug=slug, name=name.strip(), version=str(version), description=description,
                   api=api, min_core=str(min_core), beta=tuple(beta))

    @classmethod
    def from_json(cls, raw: bytes | str) -> "PluginManifest":
        try:
            return cls.from_dict(json.loads(raw))
        except (ValueError, RecursionError) as error:
            raise PluginError("Описание плагина повреждено.") from error

    def to_dict(self) -> dict[str, Any]:
        return {"slug": self.slug, "name": self.name, "version": self.version,
                "description": self.description, "api": self.api, "min_core": self.min_core,
                **({"beta": list(self.beta)} if self.beta else {})}

    def check_compatible(self) -> None:
        from bot import __version__

        if self.api > PLATFORM_API or version_key(self.min_core) > version_key(__version__):
            raise PluginError("Плагину нужна более новая версия бота. Обновите бота и пришлите файл ещё раз.")
        if self.api < PLATFORM_API:
            raise PluginError("Плагин сделан для старой версии бота. Скачайте свежий файл плагина.")
