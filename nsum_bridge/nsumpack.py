"""`.nsumpack` 读取与安装（服务端侧，与 FLFHMCL bridge 的导入语义一致）。

支持：
- `nsum.index.json`（pack_format 2/3）与旧 `nsum.modpack.json`；
- `repository.urls[]` / `repository.url` / `instance.repo` 多地址；
- `embedded[]` 按 SHA-256 安装并写入共享缓存；旧包回退解压全部 `overrides/`；
- 路径越界、哈希不匹配、缺失条目只记录 warning，不中断其他文件；
- `runtime.minVersion` 检查（可选，仅警告）。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional

from .instance import Instance

Log = Callable[[str], None]

MANIFEST = "nsum.index.json"
LEGACY_MANIFEST = "nsum.modpack.json"
INSTALL_MARKER = Path(".NSUM") / "nsumpack.json"


@dataclass
class PackManifest:
    raw: dict
    name: str = "NSUM"
    version: str = ""
    game_version: str = ""
    modloader: str = ""
    modloader_version: str = ""
    core: str = ""
    branch: str = "base"
    branch_type: str = "universal"
    git_branch: str = ""
    repo: str = ""
    repo_urls: List[str] = field(default_factory=list)
    pack_format: int = 1
    schema: int = 1
    min_runtime: str = ""
    source_commit: str = ""
    source_git_branch: str = ""
    default_branch: str = ""


@dataclass
class InstallResult:
    manifest: PackManifest
    instance: Instance
    files: int = 0
    cache_hits: int = 0
    warnings: List[str] = field(default_factory=list)


def _opt(obj: dict, key: str, fallback=""):
    value = obj.get(key)
    return fallback if value is None else value


def _repo_urls(raw: dict, instance: dict) -> List[str]:
    repository = raw.get("repository") if isinstance(raw.get("repository"), dict) else {}
    result: List[str] = []

    def add(value: str) -> None:
        value = (value or "").strip()
        if value and value not in result:
            result.append(value)

    urls = repository.get("urls")
    if isinstance(urls, list):
        for entry in urls:
            if isinstance(entry, dict):
                add(str(entry.get("url") or ""))
            else:
                add(str(entry or ""))
    add(str(repository.get("url") or ""))
    add(str(instance.get("repo") or ""))
    return result


def read_manifest(archive: Path) -> PackManifest:
    """读取 `.nsumpack` 清单；缺少清单或 JSON 非法时抛 ValueError。"""
    archive = Path(archive)
    if not archive.is_file():
        raise ValueError(f"整合包不存在：{archive}")
    try:
        with zipfile.ZipFile(archive) as zf:
            name = MANIFEST if MANIFEST in zf.namelist() else LEGACY_MANIFEST
            if name not in zf.namelist():
                raise ValueError(f"不是 NSUM 整合包（缺少 {MANIFEST}）：{archive}")
            raw = json.loads(zf.read(name).decode("utf-8"))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"无效的 zip：{archive}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"清单格式无效：{archive}")

    instance = raw.get("instance") if isinstance(raw.get("instance"), dict) else {}
    repository = raw.get("repository") if isinstance(raw.get("repository"), dict) else {}
    runtime = raw.get("runtime") if isinstance(raw.get("runtime"), dict) else {}
    urls = _repo_urls(raw, instance)
    return PackManifest(
        raw=raw,
        name=str(_opt(raw, "name", "NSUM")),
        version=str(_opt(raw, "version", "")),
        game_version=str(_opt(raw, "gameVersion", "")),
        modloader=str(_opt(raw, "modloader", "")),
        modloader_version=str(_opt(raw, "modloaderVersion", "")),
        core=str(_opt(raw, "core", "")),
        branch=str(_opt(instance, "branch", "base")),
        branch_type=str(_opt(instance, "branchType", "universal")),
        git_branch=str(_opt(instance, "gitBranch", "")),
        repo=urls[0] if urls else "",
        repo_urls=urls,
        pack_format=int(_opt(raw, "pack_format", 1) or 1),
        schema=int(_opt(raw, "schema", 1) or 1),
        min_runtime=str(_opt(runtime, "minVersion", "")),
        source_commit=str(_opt(repository, "commit", "")),
        source_git_branch=str(_opt(repository, "git_branch", "")),
        default_branch=str(_opt(repository, "default_branch", "")),
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(64 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_target(root: Path, relative: str) -> Optional[Path]:
    target = (root / relative).resolve()
    root = root.resolve()
    try:
        if os.path.commonpath([str(target), str(root)]) != str(root):
            return None
    except ValueError:
        return None
    return target


def _cache_dir(server_dir: Path) -> Path:
    return server_dir.parent / ".nsum" / "cache" / "files"


def _install_embedded(zf: zipfile.ZipFile, manifest: PackManifest, server_dir: Path,
                      log: Log, result: InstallResult) -> None:
    embedded = manifest.raw.get("embedded")
    if not isinstance(embedded, list) or not embedded:
        _extract_overrides(zf, server_dir, log, result)
        return
    cache = _cache_dir(server_dir)
    for entry in embedded:
        if not isinstance(entry, dict):
            continue
        relative = str(entry.get("path") or "").strip()
        expected = str(entry.get("sha256") or "").strip().lower()
        if not relative:
            continue
        target = _safe_target(server_dir, relative)
        if target is None:
            result.warnings.append(f"embedded 路径越界，已跳过：{relative}")
            log(f"[NSUM] embedded 路径越界，已跳过：{relative}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        cached = cache / expected if len(expected) == 64 else None
        if cached is not None and cached.is_file() and _sha256_file(cached) == expected:
            shutil.copy2(cached, target)
            result.files += 1
            result.cache_hits += 1
            continue
        zip_entry = f"overrides/{relative}"
        if zip_entry not in zf.namelist():
            result.warnings.append(f"缺少附带文件：{relative}")
            log(f"[NSUM] 整合包缺少附带文件：{relative}")
            continue
        with zf.open(zip_entry) as source, target.open("wb") as destination:
            shutil.copyfileobj(source, destination)
        if len(expected) == 64:
            actual = _sha256_file(target)
            if actual != expected:
                result.warnings.append(f"SHA-256 不匹配：{relative}")
                log(f"[NSUM] 附带文件 SHA-256 不匹配：{relative}（期望 {expected}，实际 {actual}）")
            else:
                cache.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, cached)
        result.files += 1


def _extract_overrides(zf: zipfile.ZipFile, server_dir: Path, log: Log,
                       result: InstallResult) -> None:
    for info in zf.infolist():
        name = info.filename
        if not name.startswith("overrides/") or info.is_dir():
            continue
        relative = name[len("overrides/"):]
        if not relative:
            continue
        target = _safe_target(server_dir, relative)
        if target is None:
            result.warnings.append(f"overrides 路径越界，已跳过：{relative}")
            log(f"[NSUM] overrides 路径越界，已跳过：{relative}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as source, target.open("wb") as destination:
            shutil.copyfileobj(source, destination)
        result.files += 1


def install(archive: Path, server_dir: Path, log: Log = print) -> InstallResult:
    """把 `.nsumpack` 安装到服务端目录，并写入/更新 `.NSUM/instance.json`。"""
    archive = Path(archive).resolve()
    server_dir = Path(server_dir)
    server_dir.mkdir(parents=True, exist_ok=True)
    manifest = read_manifest(archive)
    if manifest.branch_type.strip().lower() == "client":
        raise ValueError("该 .nsumpack 是客户端专用分支，不能安装到服务端")

    instance = Instance(
        repo=manifest.repo,
        repo_urls=list(manifest.repo_urls),
        branch=manifest.branch,
        git_branch=manifest.git_branch,
        branch_type=manifest.branch_type,
        game_version=manifest.game_version,
        modloader=manifest.modloader,
        modloader_version=manifest.modloader_version,
        core=manifest.core,
        name=manifest.name,
        pack_format=manifest.pack_format,
        source_commit=manifest.source_commit,
        source_git_branch=manifest.source_git_branch or manifest.git_branch,
        default_branch=manifest.default_branch,
    )
    instance.write(server_dir)

    result = InstallResult(manifest=manifest, instance=instance)
    with zipfile.ZipFile(archive) as zf:
        _install_embedded(zf, manifest, server_dir, log, result)

    marker = server_dir / INSTALL_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({
        "name": manifest.name,
        "version": manifest.version,
        "pack_format": manifest.pack_format,
        "source": str(archive),
        "sha256": _sha256_file(archive),
        "installed_at": datetime.now(timezone.utc).isoformat(),
        "files": result.files,
        "cache_hits": result.cache_hits,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    if manifest.min_runtime:
        log(f"[NSUM] 该整合包要求 NSUM Runtime >= {manifest.min_runtime}，请确认当前版本")
    log(f"[NSUM] 已安装整合包 {manifest.name} {manifest.version}"
        f"（pack_format={manifest.pack_format}，文件 {result.files}，缓存命中 {result.cache_hits}）")
    return result
