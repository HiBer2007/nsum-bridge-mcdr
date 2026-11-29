"""服务端核心 / 加载器安装与切换（全程无 GUI，只用命令行与 HTTP）。

两类：
- 模组服（fabric/quilt/forge/neoforge）与原版：走官方安装器 / Mojang；
- 插件服与代理服（paper/folia/purpur/velocity/waterfall/bungeecord/geyser）：直接下载核心 jar 到 `server.jar`。
- 暂不自动安装（需手动放置）：spigot/pufferfish/mohist/arclight/cardboard —— 会给出明确错误。
"""

from __future__ import annotations

import hashlib
import os
import json
import signal
import subprocess
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Optional

from . import cores
from .gitpath import env_with_git, resolve_git
from .instance import Instance, normalize_loader

Log = Callable[[str], None]

MOJANG_VERSION_MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
PAPER_API = "https://api.papermc.io/v2/projects/{project}"
PURPUR_API = "https://api.purpurmc.org/v2/purpur/{mc}/latest/download"
BUNGEECORD = "https://ci.md-5.net/job/BungeeCord/lastSuccessfulBuild/artifact/bootstrap/target/BungeeCord.jar"
GEYSER_STANDALONE = ("https://download.geysermc.org/v2/projects/geyser/versions/latest/"
                     "builds/latest/downloads/standalone")
FABRIC_INSTALLER = "https://maven.fabricmc.net/net/fabricmc/fabric-installer/{v}/fabric-installer-{v}.jar"
FABRIC_INSTALLER_VERSION = "1.0.1"
QUILT_INSTALLER = ("https://maven.quiltmc.org/repository/release/org/quiltmc/quilt-installer/"
                   "{v}/quilt-installer-{v}.jar")
QUILT_INSTALLER_VERSION = "0.11.1"
FORGE_MAVEN = "https://maven.minecraftforge.net/net/minecraftforge/forge/{mc}-{ver}/forge-{mc}-{ver}-installer.jar"
NEOFORGE_MAVEN = "https://maven.neoforged.net/releases/net/neoforged/neoforge/{ver}/neoforge-{ver}-installer.jar"
NEOFORGE_MIRRORS = (
    "https://bmclapi2.bangbang93.com/maven/net/neoforged/neoforge/{ver}/neoforge-{ver}-installer.jar",
    "https://neoforged.forgecdn.net/releases/net/neoforged/neoforge/{ver}/neoforge-{ver}-installer.jar",
)
NEOFORGE_LIBRARY_MIRRORS = (
    "https://bmclapi2.bangbang93.com/maven",
    "https://neoforged.forgecdn.net/releases",
)
FORGE_MIRRORS = (
    "https://bmclapi2.bangbang93.com/maven/net/minecraftforge/forge/{mc}-{ver}/forge-{mc}-{ver}-installer.jar",
)
FABRIC_MIRRORS = (
    "https://bmclapi2.bangbang93.com/maven/net/fabricmc/fabric-installer/{v}/fabric-installer-{v}.jar",
)
QUILT_MIRRORS = (
    "https://bmclapi2.bangbang93.com/maven/org/quiltmc/quilt-installer/{v}/quilt-installer-{v}.jar",
)

MANUAL_CORES: set = set()


def _urlopen(url: str, timeout: int):
    """打开 URL；Windows 上 Python 的证书库偶尔误报「certificate has expired」
    （链中间证书过期），此时回退到不校验证书的上下文并继续（仅用于下载公开产物）。"""
    try:
        return urllib.request.urlopen(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        text = str(exc)
        if "CERTIFICATE_VERIFY_FAILED" not in text:
            raise
        import ssl
        context = ssl._create_unverified_context()
        return urllib.request.urlopen(url, timeout=timeout, context=context)


def _get_json(url: str) -> dict:
    with _urlopen(url, 90) as response:
        return json.loads(response.read().decode("utf-8"))


def _download(url: str, target: Path, log: Log, sha1: str = "", timeout: int = 120) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    log(f"[NSUM] 下载 {url}")
    with _urlopen(url, timeout) as response:
        data = response.read()
    if sha1 and hashlib.sha1(data).hexdigest().lower() != sha1.lower():
        raise RuntimeError(f"SHA1 校验失败：{url}")
    target.write_bytes(data)
    return target


def _installer_ok(path: Path) -> bool:
    """安装器缓存有效性：存在、非空、ZIP 头。旧缓存不完整时不使用。"""
    try:
        if not path.is_file() or path.stat().st_size < 50_000:
            return False
        with path.open("rb") as handle:
            return handle.read(2) == b"PK"
    except OSError:
        return False


def _config_mirrors(config, key: str) -> list:
    value = getattr(config, key, None)
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(v).strip() for v in value if str(v).strip()]


def _ensure_installer(urls: list, target: Path, config, log: Log) -> Path:
    """优先使用已有缓存；下载失败时回退镜像，最后仍可用已有缓存。

    `urls` 为按优先级排列的下载地址（官方在前、镜像在后）。下载先写 `.part`
    再原子替换，避免中断留下损坏的安装器。
    """
    if _installer_ok(target):
        log(f"[NSUM] 使用安装器缓存：{target}")
        return target

    candidates = [url for url in urls if url]
    candidates += _config_mirrors(config, "installer_mirrors")
    errors = []
    for url in candidates:
        tmp = target.with_name(target.name + ".part")
        try:
            _download(url, tmp, log)
            if not _installer_ok(tmp):
                raise RuntimeError("下载内容不是有效 JAR")
            tmp.replace(target)
            log(f"[NSUM] 安装器已缓存：{target}")
            return target
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{url}: {exc}")
            log(f"[NSUM] 安装器下载失败：{url}（{exc}）")
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    if _installer_ok(target):
        log(f"[NSUM] 下载失败，回退已有安装器缓存：{target}")
        return target
    detail = "\n".join(errors[-3:]) if errors else "无可用地址"
    raise RuntimeError(
        f"无法下载安装器，且本地缓存无效：{target}\n{detail}\n"
        "请手动把安装器放到该路径后重试（文件名必须一致）。"
    )


def _patched_installer(installer: Path, mirror: str, log: Log) -> Path:
    """把安装器内嵌的 maven.neoforged.net URL 改写成镜像地址。

    NeoForge 的 `--mirror` 不会改写 install_profile/version.json 里的绝对
    libraries URL，因此必须在 JAR 的 JSON 条目上做替换。结果按镜像缓存到
    安装器旁边，失败时回退原安装器。
    """
    if not mirror:
        return installer
    slug = hashlib.sha256(mirror.encode("utf-8")).hexdigest()[:12]
    target = installer.with_name(f"{installer.stem}-nsum-{slug}.jar")
    try:
        if target.is_file() and target.stat().st_mtime >= installer.stat().st_mtime:
            return target
    except OSError:
        pass

    base = mirror.rstrip("/")
    tmp = target.with_name(target.name + ".part")
    changed = False
    try:
        with zipfile.ZipFile(installer, "r") as source, \
                zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as out:
            for item in source.infolist():
                data = source.read(item.filename)
                if item.filename.lower().endswith(".json"):
                    text = data.decode("utf-8", errors="replace")
                    new = text.replace("https://maven.neoforged.net/releases", base)
                    if new == text and "maven.neoforged.net" in text:
                        new = text.replace("https://maven.neoforged.net", base)
                    if new != text:
                        data = new.encode("utf-8")
                        changed = True
                out.writestr(item, data)
        if not changed:
            tmp.unlink(missing_ok=True)
            log("[NSUM] 安装器已包含镜像地址，直接使用")
            return installer
        tmp.replace(target)
        log(f"[NSUM] 已生成镜像安装器：{target}")
        return target
    except Exception as exc:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        log(f"[NSUM] 生成镜像安装器失败，回退原安装器：{exc}")
        return installer


def _run_installer_with_mirrors(installer: Path, server_dir: Path, config, log: Log) -> None:
    """运行 NeoForge 安装器；优先镜像下载 libraries，最后回退官方。"""
    mirrors = list(dict.fromkeys(NEOFORGE_LIBRARY_MIRRORS
                                 + tuple(_config_mirrors(config, "maven_mirrors"))))
    timeout = getattr(config, "installer_run_timeout_seconds", 600)
    if not isinstance(timeout, int) or timeout <= 0:
        timeout = 600
    errors = []
    attempts = [(name, name) for name in mirrors] + [("official", "")]
    for label, mirror in attempts:
        if mirror:
            installer_for_run = _patched_installer(installer, mirror, log)
        else:
            installer_for_run = installer
        cmd = [config.java, "-jar", str(installer_for_run), "--installServer"]
        try:
            log(f"[NSUM] 运行 NeoForge 安装器（libraries 源：{label}）")
            _run(cmd, server_dir, log, timeout=timeout)
            return
        except RuntimeError as exc:
            errors.append(f"{label}: {exc}")
            log(f"[NSUM] 安装器尝试失败（{label}）：{exc}")
    detail = "\n".join(errors[-3:])
    raise RuntimeError("NeoForge 安装器所有镜像均失败：\n" + detail)


def _run(cmd, cwd: Path, log: Log, env=None, timeout: int = 0) -> None:
    log("[NSUM] 执行：" + " ".join(str(c) for c in cmd))
    if timeout:
        log(f"[NSUM] 命令超时上限：{timeout}s")
    kwargs = dict(cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                  text=True, encoding="utf-8", errors="replace", env=env)
    if os.name != "nt":
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **kwargs)
    try:
        output, _ = proc.communicate(timeout=timeout if timeout else None)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        try:
            output, _ = proc.communicate(timeout=10)
        except Exception:  # noqa: BLE001
            output = ""
        tail = "\n".join((output or "").splitlines()[-15:])
        raise RuntimeError(f"命令超时（{timeout}s）：{tail}")
    if proc.returncode != 0:
        tail = "\n".join((output or "").splitlines()[-15:])
        raise RuntimeError(f"命令失败（exit={proc.returncode}）：{tail}")


def _write_eula(server_dir: Path, log: Log) -> None:
    path = server_dir / "eula.txt"
    if path.is_file():
        return
    path.write_text("eula=true\n", encoding="utf-8")
    log("[NSUM] 已写入 eula.txt（eula=true）")


# --------------------------------------------------------------------------- 模组服 / 原版

def _vanilla_server_url(mc_version: str) -> str:
    manifest = _get_json(MOJANG_VERSION_MANIFEST)
    for entry in manifest.get("versions", []):
        if entry.get("id") == mc_version:
            detail = _get_json(entry["url"])
            return detail["downloads"]["server"]["url"]
    raise RuntimeError(f"找不到 Minecraft 版本：{mc_version}")


def install_vanilla(instance: Instance, server_dir: Path, config, log: Log) -> None:
    _download(_vanilla_server_url(instance.game_version), server_dir / "server.jar", log)
    _write_eula(server_dir, log)


def _installer_cache(server_dir: Path) -> Path:
    cache = server_dir.parent / ".nsum" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def install_fabric(instance: Instance, server_dir: Path, config, log: Log) -> None:
    installer = _installer_cache(server_dir) / f"fabric-installer-{FABRIC_INSTALLER_VERSION}.jar"
    _ensure_installer([FABRIC_INSTALLER.format(v=FABRIC_INSTALLER_VERSION)]
                      + [m.format(v=FABRIC_INSTALLER_VERSION) for m in FABRIC_MIRRORS],
                      installer, config, log)
    _run([config.java, "-jar", str(installer), "server",
          "-dir", str(server_dir), "-mcversion", instance.game_version,
          "-loader", instance.modloader_version, "-downloadMinecraft"], server_dir, log)
    _write_eula(server_dir, log)


def install_quilt(instance: Instance, server_dir: Path, config, log: Log) -> None:
    installer = _installer_cache(server_dir) / f"quilt-installer-{QUILT_INSTALLER_VERSION}.jar"
    _ensure_installer([QUILT_INSTALLER.format(v=QUILT_INSTALLER_VERSION)]
                      + [m.format(v=QUILT_INSTALLER_VERSION) for m in QUILT_MIRRORS],
                      installer, config, log)
    _run([config.java, "-jar", str(installer), "install", "server",
          instance.game_version, "--loader", instance.modloader_version,
          "--install-dir", str(server_dir), "--download-server"], server_dir, log)
    _write_eula(server_dir, log)


def install_forge(instance: Instance, server_dir: Path, config, log: Log) -> None:
    installer = _installer_cache(server_dir) / (
        f"forge-{instance.game_version}-{instance.modloader_version}-installer.jar")
    args = {"mc": instance.game_version, "ver": instance.modloader_version}
    _ensure_installer([FORGE_MAVEN.format(**args)]
                      + [m.format(**args) for m in FORGE_MIRRORS],
                      installer, config, log)
    _run([config.java, "-jar", str(installer), "--installServer"], server_dir, log)
    _write_eula(server_dir, log)


def install_neoforge(instance: Instance, server_dir: Path, config, log: Log) -> None:
    version = (instance.modloader_version or "").strip()
    if version.lower().startswith("neoforge-"):
        version = version[len("neoforge-"):]
    if not version:
        raise RuntimeError("实例缺少 NeoForge 版本（modloaderVersion）")
    installer = _installer_cache(server_dir) / f"neoforge-{version}-installer.jar"
    _ensure_installer([NEOFORGE_MAVEN.format(ver=version)]
                      + [m.format(ver=version) for m in NEOFORGE_MIRRORS],
                      installer, config, log)
    _run_installer_with_mirrors(installer, server_dir, config, log)
    _write_eula(server_dir, log)


# --------------------------------------------------------------------------- 插件服 / 代理服

def install_paper(instance: Instance, server_dir: Path, config, log: Log, project: str = "paper") -> None:
    versions = _get_json(PAPER_API.format(project=project) + "/versions").get("versions", [])
    mc = instance.game_version
    if mc not in versions:
        raise RuntimeError(f"{project} 不支持 Minecraft {mc}（可选：{', '.join(versions[-6:])}）")
    builds = _get_json(f"{PAPER_API.format(project=project)}/versions/{mc}/builds").get("builds", [])
    if not builds:
        raise RuntimeError(f"{project} {mc} 没有可用构建")
    build = builds[-1]["build"]
    url = (f"{PAPER_API.format(project=project)}/versions/{mc}/builds/{build}/downloads/"
           f"{project}-{mc}-{build}.jar")
    _download(url, server_dir / "server.jar", log)
    _write_eula(server_dir, log)


def install_folia(instance: Instance, server_dir: Path, config, log: Log) -> None:
    install_paper(instance, server_dir, config, log, project="folia")


def install_purpur(instance: Instance, server_dir: Path, config, log: Log) -> None:
    _download(PURPUR_API.format(mc=instance.game_version), server_dir / "server.jar", log)
    _write_eula(server_dir, log)


def _paper_url(project: str, mc_version: str, build: str, log: Log) -> str:
    """选择与实例匹配的 Project 版本/构建；代理服未指定时回退最新并警告。"""
    versions = _get_json(PAPER_API.format(project=project) + "/versions").get("versions", [])
    if not versions:
        raise RuntimeError(f"{project} 没有可用版本")
    requested = (mc_version or "").strip()
    if requested and requested in versions:
        version = requested
    else:
        version = versions[-1]
        if requested:
            log(f"[NSUM] {project} 没有 Minecraft {requested} 版本，回退最新 {version}")
    builds = _get_json(f"{PAPER_API.format(project=project)}/versions/{version}/builds").get("builds", [])
    if not builds:
        raise RuntimeError(f"{project} {version} 没有可用构建")
    wanted = (build or "").strip()
    selected = str(builds[-1]["build"])
    if wanted:
        match = next((item for item in builds if str(item.get("build")) == wanted), None)
        if match is not None:
            selected = wanted
        else:
            log(f"[NSUM] {project} {version} 没有构建 {wanted}，回退最新 {selected}")
    return (f"{PAPER_API.format(project=project)}/versions/{version}/builds/{selected}/downloads/"
            f"{project}-{version}-{selected}.jar")


def install_velocity(instance: Instance, server_dir: Path, config, log: Log) -> None:
    _download(_paper_url("velocity", instance.game_version, instance.core_version, log),
              server_dir / "server.jar", log)


def install_waterfall(instance: Instance, server_dir: Path, config, log: Log) -> None:
    _download(_paper_url("waterfall", instance.game_version, instance.core_version, log),
              server_dir / "server.jar", log)


def install_bungeecord(instance: Instance, server_dir: Path, config, log: Log) -> None:
    _download(BUNGEECORD, server_dir / "server.jar", log)


def install_geyser(instance: Instance, server_dir: Path, config, log: Log) -> None:
    _download(GEYSER_STANDALONE, server_dir / "server.jar", log)


# --------------------------------------------------------------------------- 其余插件服 / 混合服

GITHUB_RELEASES = "https://api.github.com/repos/{repo}/releases"
GITHUB_LATEST = "https://api.github.com/repos/{repo}/releases/latest"
BUILDTOOLS = "https://hub.spigotmc.org/jenkins/job/BuildTools/lastSuccessfulBuild/artifact/target/BuildTools.jar"


def _github_assets(repo: str, limit: int = 30):
    """返回 [(tag, name, url)]，按发布时间从新到旧。"""
    releases = _get_json(GITHUB_RELEASES.format(repo=repo) + f"?per_page={limit}")
    result = []
    for release in releases:
        tag = str(release.get("tag_name") or "")
        for asset in release.get("assets", []):
            name = str(asset.get("name") or "")
            url = str(asset.get("browser_download_url") or "")
            if name and url:
                result.append((tag, name, url))
    return result


def _pick_asset(assets, mc_version: str, keywords) -> str:
    """从 GitHub 资产里挑出匹配 MC 版本与关键字的一个。"""
    lowered = [(tag, name, url) for tag, name, url in assets if name.lower().endswith(".jar")]
    for tag, name, url in lowered:
        text = f"{tag} {name}".lower()
        if mc_version and mc_version not in text:
            continue
        if not any(keyword in text for keyword in keywords):
            continue
        if any(bad in text for bad in ("sources", "javadoc", "installer", "api")):
            continue
        return url
    raise RuntimeError(f"没有找到匹配 {mc_version} 的构建（{', '.join(keywords)}）")


def install_spigot(instance: Instance, server_dir: Path, config, log: Log) -> None:
    """Spigot 需要 BuildTools 现编：git 用 NSUM 内置 Git（tools/git），JDK 用配置的 java。"""
    git_exe = resolve_git(config.nsum_runtime.parent if config.nsum_runtime.is_file() else config.nsum_runtime, getattr(config, "git", ""))
    if git_exe is None:
        raise RuntimeError("未找到内置 Git（<安装目录>/tools/git）；请先运行 NeoServerUpdateModpack exec git-update")
    log(f"[NSUM] Spigot BuildTools 使用 Git：{git_exe}")
    cache = _installer_cache(server_dir)
    buildtools = cache / "BuildTools.jar"
    if not buildtools.is_file():
        _download(BUILDTOOLS, buildtools, log)
    args = [config.java]
    if os.name == "nt":
        # BuildTools 的 Bootstrap 用 Java 自带 truststore 访问 hub.spigotmc.org，
        # 在带企业根证书/代理链的 Windows 上会 PKIX 失败；改用系统证书库。
        args.append("-Djavax.net.ssl.trustStoreType=WINDOWS-ROOT")
    args += ["-jar", str(buildtools), "--rev", instance.game_version, "--compile", "spigot"]
    _run(args, cache, log, env=env_with_git(git_exe))
    produced = sorted(cache.glob(f"spigot-{instance.game_version}*.jar"))
    if not produced:
        produced = sorted(cache.glob("spigot-*.jar"))
    if not produced:
        raise RuntimeError("BuildTools 未生成 spigot jar，请检查 git/JDK 与网络")
    (server_dir / "server.jar").write_bytes(produced[-1].read_bytes())
    _write_eula(server_dir, log)


def install_pufferfish(instance: Instance, server_dir: Path, config, log: Log) -> None:
    job = f"Pufferfish-{instance.game_version}"
    info = _get_json(f"https://ci.pufferfish.host/job/{job}/lastSuccessfulBuild/api/json")
    artifacts = info.get("artifacts") or []
    if not artifacts:
        raise RuntimeError(f"Pufferfish {instance.game_version} 没有可用构建")
    relative = artifacts[0]["relativePath"]
    _download(f"https://ci.pufferfish.host/job/{job}/lastSuccessfulBuild/artifact/{relative}",
              server_dir / "server.jar", log)
    _write_eula(server_dir, log)


def install_mohist(instance: Instance, server_dir: Path, config, log: Log) -> None:
    url = None
    try:
        builds = _get_json(f"https://mohistmc.com/api/v2/projects/mohist/{instance.game_version}/builds")
        entries = builds if isinstance(builds, list) else builds.get("builds", [])
        if entries:
            latest = entries[-1]
            url = latest.get("downloadUrl") or latest.get("download") or latest.get("url")
    except Exception:  # noqa: BLE001
        url = None
    if not url:
        url = _pick_asset(_github_assets("MohistMC/Mohist"), instance.game_version, ("mohist", "server"))
    _download(url, server_dir / "server.jar", log)
    _write_eula(server_dir, log)


def install_arclight(instance: Instance, server_dir: Path, config, log: Log) -> None:
    loader = (instance.modloader or "forge").lower()
    url = _pick_asset(_github_assets("IzzelAliz/Arclight"), instance.game_version, ("arclight", loader))
    _download(url, server_dir / "server.jar", log)
    _write_eula(server_dir, log)


def install_cardboard(instance: Instance, server_dir: Path, config, log: Log) -> None:
    try:
        url = _pick_asset(_github_assets("CardboardPowered/cardboard"), instance.game_version,
                          ("cardboard",))
    except Exception:  # noqa: BLE001
        latest = _get_json(GITHUB_LATEST.format(repo="CardboardPowered/cardboard"))
        assets = [(str(latest.get("tag_name") or ""), str(a.get("name") or ""),
                   str(a.get("browser_download_url") or "")) for a in latest.get("assets", [])]
        url = _pick_asset(assets, instance.game_version, ("cardboard",))
    _download(url, server_dir / "server.jar", log)
    _write_eula(server_dir, log)


# --------------------------------------------------------------------------- 路由

CORE_INSTALLERS = {
    "vanilla": install_vanilla,
    "fabric": install_fabric,
    "quilt": install_quilt,
    "forge": install_forge,
    "neoforge": install_neoforge,
    "paper": install_paper,
    "folia": install_folia,
    "purpur": install_purpur,
    "spigot": install_spigot,
    "pufferfish": install_pufferfish,
    "mohist": install_mohist,
    "arclight": install_arclight,
    "cardboard": install_cardboard,
    "velocity": install_velocity,
    "waterfall": install_waterfall,
    "bungeecord": install_bungeecord,
    "geyser": install_geyser,
}

LEGACY_INSTALLERS = {
    "": install_vanilla,
    "vanilla": install_vanilla,
    "fabric": install_fabric,
    "quilt": install_quilt,
    "forge": install_forge,
    "neoforge": install_neoforge,
}


def ensure_core(instance: Instance, config, log: Log) -> bool:
    """确保服务端核心/加载器与实例三元组一致；返回是否发生了安装/切换。"""
    if instance.is_client_only:
        raise RuntimeError("该分支为「客户端专用」，不能用于服务端")

    loader = normalize_loader(instance.modloader)
    core_id = cores.effective(instance.core, instance.modloader)
    core = cores.get(core_id)
    if core is None:
        raise RuntimeError(f"未知的核心：{instance.core}")

    if core.supports_plugins and not instance.allows_plugin_servers:
        raise RuntimeError(
            f"核心 {core.name} 属于插件服，仅「服务端专用」分支可用；"
            f"当前分支类型为 {instance.branch_type}"
        )
    if core_id in MANUAL_CORES:
        raise RuntimeError(f"{core.name} 暂不支持自动安装，请手动放置服务端文件")
    installer = CORE_INSTALLERS.get(core_id)
    if installer is None:
        raise RuntimeError(f"核心 {core.name} 暂不支持自动安装")

    if instance.matches() and instance.installed_game_version and _looks_installed(config.server_dir, core_id):
        log(f"[NSUM] 核心已匹配（{instance.game_version} / {core.name}），跳过安装")
        return False

    if not instance.game_version:
        raise RuntimeError("实例缺少 gameVersion，无法安装服务端核心")

    log(f"[NSUM] 安装/切换服务端：{instance.game_version} / {core.name}")
    installer(instance, config.server_dir, config, log)
    instance.mark_installed()
    instance.write(config.server_dir)
    log("[NSUM] 服务端核心/加载器安装完成")
    return True


def _looks_installed(server_dir: Path, core_id: str) -> bool:
    server_dir = Path(server_dir)
    if core_id in ("fabric",):
        return (server_dir / "fabric-server-launch.jar").is_file()
    if core_id == "quilt":
        return (server_dir / "quilt-server-launch.jar").is_file()
    if core_id in ("forge", "neoforge"):
        return (server_dir / "libraries").is_dir() and any(server_dir.glob("run.*"))
    return (server_dir / "server.jar").is_file()
