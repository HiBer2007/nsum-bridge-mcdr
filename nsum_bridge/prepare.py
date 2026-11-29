"""启动前准备流程：读实例 → 安装/切换核心 → 同步内容 → 同步 MCDR 配置。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Optional

import os
import subprocess

from . import cores
from .config import Config
from .gitpath import env_with_git, resolve_git
from .instance import Instance, normalize_branch_type
from .installer import ensure_core
from .mcdr_config import sync_mcdr_config
from . import nsumpack
from .pluginsync import apply_plugin_folders
from .sync import sync

Log = Callable[[str], None]


@dataclass
class PrepareResult:
    instance: Optional[Instance] = None
    installed: bool = False
    synced: bool = False
    core: str = ""
    handler: str = ""
    plugin_folders: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f"核心：{cores.describe(self.core) or '（未指定）'}"]
        parts.append("核心已切换" if self.installed else "核心无变化")
        parts.append("内容已同步" if self.synced else "内容未同步")
        if self.handler:
            parts.append(f"MCDR handler：{self.handler}")
        if self.plugin_folders:
            parts.append("插件配置：" + ", ".join(self.plugin_folders))
        if self.notes:
            parts.append("；".join(self.notes))
        return "，".join(parts)


def _remote_commit(config: Config, repo: str, git_branch: str) -> str:
    """同步后用 `git ls-remote` 解析远端 HEAD，写回 sourceCommit。"""
    if not repo:
        return ""
    git = resolve_git(config.nsum_runtime, config.git)
    if git is None:
        return ""
    ref = f"refs/heads/{git_branch}" if git_branch else "HEAD"
    try:
        proc = subprocess.run(
            [str(git), "ls-remote", repo, ref],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            encoding="utf-8", errors="replace", timeout=45,
            env=env_with_git(git),
        )
    except Exception:  # noqa: BLE001
        return ""
    if proc.returncode != 0:
        return ""
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        if parts and len(parts[0]) == 40 and all(c in "0123456789abcdefABCDEF" for c in parts[0]):
            return parts[0].lower()
    return ""


def prepare(config: Config, log: Log = print, server=None) -> PrepareResult:
    """执行启动前准备；错误会抛出 RuntimeError（由调用方决定是否阻止启动）。"""
    server_dir = config.server_dir
    server_dir.mkdir(parents=True, exist_ok=True)

    pack_name = ""
    if config.nsumpack and config.nsumpack_install != "never":
        pack_path = config.nsumpack
        marker = server_dir / ".NSUM" / "instance.json"
        if config.nsumpack_install == "always" or not marker.is_file():
            try:
                installed = nsumpack.install(pack_path, server_dir, log)
                pack_name = installed.manifest.name
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"安装 .nsumpack 失败：{exc}") from exc
        elif not pack_path.is_file():
            raise RuntimeError(f"配置的 .nsumpack 不存在：{pack_path}")
    instance = Instance.read(server_dir)
    if instance is None:
        if not config.repo:
            raise RuntimeError(
                f"{server_dir} 下没有 .NSUM/instance.json，且配置未提供 repo；"
                "请先放置实例标记或填写 repo/branch"
            )
        instance = Instance(repo=config.repo, branch=config.branch,
                            git_branch=config.git_branch, name="NSUM")
        log("[NSUM] 未找到实例标记，已按配置创建（仅同步，不安装核心）")
        instance.write(server_dir)
    else:
        if config.repo and not instance.repo:
            instance.repo = config.repo
            instance.branch = config.branch or instance.branch
            instance.write(server_dir)

    if instance.is_client_only:
        raise RuntimeError("该分支为「客户端专用」，不能用于服务端启动")

    core_id = cores.effective(instance.core, instance.modloader)
    if core_id != instance.core:
        instance.core = core_id
        instance.write(server_dir)
        log(f"[NSUM] 已按加载器修正服务端核心：{core_id}")
    result = PrepareResult(instance=instance, core=core_id)
    if pack_name:
        result.notes.append(f"整合包：{pack_name}")

    if config.auto_install_core and instance.game_version:
        result.installed = ensure_core(instance, config, log)
    elif config.auto_install_core:
        log("[NSUM] 实例未提供 gameVersion，跳过核心安装")

    if instance.repo:
        # 实例（尤其是 .nsumpack 导入的）是仓库/分支的权威来源；配置只做兜底。
        config.raw["repo"] = instance.repo
        config.raw["branch"] = instance.branch or config.branch
        config.raw["git_branch"] = instance.git_branch or config.git_branch
        try:
            sync(config, log)
            result.synced = True
            commit = _remote_commit(config, instance.repo,
                                    instance.git_branch or config.git_branch)
            if commit:
                instance.source_commit = commit
                instance.source_git_branch = instance.git_branch or config.git_branch
                instance.write(server_dir)
                log(f"[NSUM] sourceCommit 已更新：{commit}")
        except Exception as exc:  # noqa: BLE001
            if config.launch_on_sync_failure:
                log(f"[NSUM] 同步失败但配置允许继续启动：{exc}")
                result.notes.append("同步失败")
            else:
                raise
    else:
        log("[NSUM] 未配置仓库地址，跳过内容同步")
        result.notes.append("无仓库地址")

    result.plugin_folders = apply_plugin_folders(server_dir, log)

    if server is not None:
        handler = sync_mcdr_config(server, core_id, instance.modloader,
                                   config.java, config.server_dir, log)
        if handler:
            result.handler = handler

    return result
