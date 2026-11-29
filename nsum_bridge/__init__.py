"""NSUM Bridge for MCDReforged.

在服务器启动之前完成：
1. 读取 `.NSUM/instance.json`（游戏版本 / 加载器 / 加载器版本 / 仓库 / 分支）；
2. 三元组不一致时安装或切换服务端核心与加载器（原版 / Fabric / Quilt / Forge / NeoForge）；
3. 调用 NSUM Runtime CLI 同步整合包内容（mods/config/...，含指针下载与覆盖规则）；
4. 任一步失败则中止启动（抛异常，MCDR 会记录错误；也可用 CLI 包装脚本让启动直接失败）。

无 GUI：全部通过配置文件 + MCDR 日志，适合 Linux 无桌面服务器。
"""

from __future__ import annotations

import os
import pathlib
from typing import Optional

from .config import config_dir, load_config
from .instance import Instance
from .prepare import PrepareResult, prepare

PLUGIN_VERSION = "0.5.0"

_server = None
_logger = None


def _log(message: str):
    if _logger is not None:
        _logger.info(message)
    else:
        print(message, flush=True)


def on_load(server, old_module):
    global _server, _logger
    _server = server
    _logger = server.logger
    config = load_config(server)
    _log(f"[NSUM] NSUM Bridge (server) {PLUGIN_VERSION} 已加载；server_dir={config.server_dir}")
    _register_commands(server)
    if config.prepare_on_load:
        _log("[NSUM] 配置要求在加载时预同步…")
        try:
            result = prepare(config, log=_log, server=server)
            _log(f"[NSUM] 预同步完成：{result.summary()}")
        except Exception as exc:  # noqa: BLE001
            _log(f"[NSUM] 预同步失败：{exc}")


def _register_commands(server) -> None:
    """注册 !!nsum 命令（需 MCDR 2.10+）。导入失败时只记录日志。"""
    try:
        from mcdreforged.api.all import GreedyText, Literal
    except Exception as exc:  # noqa: BLE001
        _log(f"[NSUM] MCDR 命令不可用（未找到 mcdreforged API）：{exc}")
        return

    def _require_admin(source) -> bool:
        try:
            if source.is_player and not source.has_permission(3):
                source.reply("[NSUM] 需要管理员权限")
                return False
        except Exception:  # noqa: BLE001
            pass
        return True

    def cmd_status(source, context) -> None:
        config = load_config(server)
        instance = Instance.read(config.server_dir)
        if instance is None:
            source.reply(f"[NSUM] 未找到实例：{config.server_dir}；运行 !!nsum install <包>")
            return
        source.reply(
            f"[NSUM] {instance.name} | 仓库 {instance.repo or '（无）'} | 分支 {instance.branch}"
            f" | 游戏 {instance.game_version or '?'} | 加载器 {instance.modloader or 'vanilla'}"
            f" {instance.modloader_version} | 核心 {cores.effective(instance.core, instance.modloader)}"
        )

    def cmd_install(source, context) -> None:
        if not _require_admin(source):
            return
        path = pathlib.Path(context["path"]).expanduser()
        if not path.is_absolute():
            path = (pathlib.Path(config_dir(server)) / path).resolve()
        try:
            config = load_config(server)
            config.raw["nsumpack"] = str(path)
            config.raw["nsumpack_install"] = "always"
            config.save()
            source.reply(f"[NSUM] 正在安装整合包：{path}")
            result = prepare(config, log=source.get_server().logger.info, server=server)
            source.reply(f"[NSUM] 安装完成：{result.summary()}")
        except Exception as exc:  # noqa: BLE001
            source.reply(f"[NSUM] 安装失败：{exc}")

    def cmd_sync(source, context) -> None:
        if not _require_admin(source):
            return
        try:
            result = prepare(load_config(server), log=source.get_server().logger.info, server=server)
            source.reply(f"[NSUM] 同步完成：{result.summary()}")
        except Exception as exc:  # noqa: BLE001
            source.reply(f"[NSUM] 同步失败：{exc}")

    root = (
        Literal("!!nsum")
        .then(Literal("status").runs(cmd_status))
        .then(Literal("sync").runs(cmd_sync))
        .then(Literal("install").then(GreedyText("path").runs(cmd_install)))
    )
    server.register_command(root)
    try:
        server.register_help_message("!!nsum", "NSUM 状态/同步/安装 .nsumpack")
    except Exception:  # noqa: BLE001
        pass
    _log("[NSUM] 已注册命令：!!nsum status|sync|install <包>")


def on_server_start_pre(server):
    """服务器进程启动前执行（MCDR 2.12+）。失败时抛出异常阻止后续流程。"""
    config = load_config(server)
    if not config.enabled:
        server.logger.info("[NSUM] 已在配置中关闭，跳过启动前同步")
        return
    server.logger.info("[NSUM] 启动前同步开始…")
    result = prepare(config, log=server.logger.info, server=server)
    server.logger.info(f"[NSUM] 启动前同步完成：{result.summary()}")


def on_unload(server):
    server.logger.info("[NSUM] NSUM Bridge 已卸载")
