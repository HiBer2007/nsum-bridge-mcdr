"""MCDReforged 配置同步：核心/服务端变化时更新 `handler`（日志解析与命令输入方式）。"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from . import cores

Log = Callable[[str], None]

DEFAULT_START_COMMANDS = {"", "echo Hello world from MCDReforged"}

# MCDR 的 handler 决定「如何解析服务端日志、如何向服务端输入命令」。
# 不同核心必须匹配不同 handler，否则控制台命令与日志事件都会失效。
HANDLER_BY_CORE = {
    "vanilla": "vanilla_handler",
    "paper": "bukkit_handler",
    "purpur": "bukkit_handler",
    "folia": "bukkit_handler",
    "spigot": "bukkit_handler",
    "pufferfish": "bukkit_handler",
    "fabric": "fabric_handler",
    "quilt": "fabric_handler",
    "forge": "forge_handler",
    "neoforge": "forge_handler",
    "mohist": "forge_handler",
    "arclight": "forge_handler",
    "cardboard": "fabric_handler",
    "velocity": "velocity_handler",
    "bungeecord": "bungeecord_handler",
    "waterfall": "bungeecord_handler",
    "geyser": "vanilla_handler",
}


def handler_for(core_id: str, modloader: str = "") -> str:
    core = cores.effective(core_id, modloader)
    if core in HANDLER_BY_CORE:
        return HANDLER_BY_CORE[core]
    loader = (modloader or "").strip().lower()
    if loader in HANDLER_BY_CORE:
        return HANDLER_BY_CORE[loader]
    return "vanilla_handler"


def start_command_for(core_id: str, modloader: str = "", java: str = "java",
                      server_dir: Optional[Path] = None) -> str:
    """返回与核心匹配的 MCDR `start_command`。

    Forge/NeoForge 安装器会生成 `run.sh`，优先使用它；其余核心使用
    `java -jar <launcher>.jar [nogui]`。
    """
    core = cores.effective(core_id, modloader)
    java_cmd = shlex.quote((java or "java").strip() or "java")
    server = Path(server_dir) if server_dir is not None else Path(".")
    if core in ("forge", "neoforge") and (server / "run.sh").is_file():
        return "bash run.sh nogui"
    if core == "fabric":
        return f"{java_cmd} -jar fabric-server-launch.jar nogui"
    if core == "quilt":
        return f"{java_cmd} -jar quilt-server-launch.jar nogui"
    if core in ("velocity", "bungeecord", "waterfall"):
        return f"{java_cmd} -jar server.jar"
    return f"{java_cmd} -jar server.jar nogui"


def sync_mcdr_config(server, core_id: str, modloader: str = "", java: str = "java",
                     server_dir: Optional[Path] = None, log: Log = print) -> Optional[str]:
    """同步 MCDR 的 handler，并在仍为模板时写入正确的 start_command。

    自定义过的 start_command 保留不动（避免覆盖用户的启动参数）。
    返回实际写入的 handler；无法访问配置时返回 None。
    """
    wanted_handler = handler_for(core_id, modloader)
    wanted_start = start_command_for(core_id, modloader, java, server_dir)
    try:
        config = server.get_mcdr_config()
    except Exception:  # noqa: BLE001
        log("[NSUM] 无法读取 MCDR 配置，跳过 handler/start_command 同步")
        return None
    if not isinstance(config, dict):
        log("[NSUM] MCDR 配置格式异常，跳过 handler/start_command 同步")
        return None

    changes = {}
    current_handler = str(config.get("handler") or "")
    if current_handler != wanted_handler:
        changes["handler"] = wanted_handler
        log(f"[NSUM] MCDR handler 已更新：{current_handler or '(空)'} → {wanted_handler}")

    current_start = str(config.get("start_command") or "")
    if wanted_start and current_start.strip() in DEFAULT_START_COMMANDS:
        if current_start != wanted_start:
            changes["start_command"] = wanted_start
            log(f"[NSUM] MCDR start_command 已写入：{wanted_start}")
    elif current_start.strip():
        log(f"[NSUM] 保留自定义 MCDR start_command：{current_start}")

    if not changes:
        return wanted_handler
    config.update(changes)
    modify = getattr(server, "modify_mcdr_config", None)
    if callable(modify):
        try:
            modify(changes)
            log("[NSUM] MCDR 配置已保存")
            return wanted_handler
        except Exception as exc:  # noqa: BLE001
            log(f"[NSUM] 保存 MCDR 配置失败：{exc}")
    save = getattr(server, "save_config", None)
    if callable(save):
        try:
            save()
            log("[NSUM] MCDR 配置已保存")
        except Exception as exc:  # noqa: BLE001
            log(f"[NSUM] 保存 MCDR 配置失败：{exc}")
    else:
        log("[NSUM] 当前 MCDR 版本不支持自动保存，请手动确认 handler/start_command")
    return wanted_handler


def sync_handler(server, core_id: str, modloader: str = "", log: Log = print) -> Optional[str]:
    """把 MCDR 配置里的 handler 改成与当前核心匹配的值。

    返回实际写入的 handler；无法访问配置时返回 None（不阻断启动）。
    """
    wanted = handler_for(core_id, modloader)
    try:
        config = server.get_mcdr_config()
    except Exception:  # noqa: BLE001
        log("[NSUM] 无法读取 MCDR 配置，跳过 handler 同步")
        return None
    if not isinstance(config, dict):
        log("[NSUM] MCDR 配置格式异常，跳过 handler 同步")
        return None
    current = str(config.get("handler") or "")
    if current == wanted:
        return wanted
    config["handler"] = wanted
    save = getattr(server, "save_config", None)
    if callable(save):
        try:
            save()
            log(f"[NSUM] MCDR handler 已更新：{current or '(空)'} → {wanted}")
        except Exception as exc:  # noqa: BLE001
            log(f"[NSUM] 保存 MCDR 配置失败：{exc}")
            return None
    else:
        log(f"[NSUM] 已将 handler 设为 {wanted}（当前 MCDR 版本不支持自动保存，请手动确认）")
    return wanted
