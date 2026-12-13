"""Human-friendly software ownership & purpose recognition for C: space lens.

Maps folders, dotfiles, AppData directories, and common large file extensions
into plain-Chinese descriptions answering three questions for everyday users:
  1. 归属（谁的）— which app, tool, or system component owns this path
  2. 是什么     — what is inside (plus optional top-children breakdown)
  3. 删了会怎样 — clear impact & advice before the user decides whether to act

This module is strictly read-only and never touches the filesystem for writes.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable, Optional

from .paths import normalize_path, normcase

# Actionability levels (plain-Chinese UX, zero traffic-light jargon)
ACTION_SAFE_CACHE = "safe_cache"
ACTION_REVIEW = "review_delete"
ACTION_PERSONAL = "personal_caution"
ACTION_LOCKED = "system_locked"

ACTION_LABELS: dict[str, str] = {
    ACTION_SAFE_CACHE: "可安全清理",
    ACTION_REVIEW: "按需自选",
    ACTION_PERSONAL: "重要数据 · 慎删",
    ACTION_LOCKED: "系统关键 · 已保护",
}


def _fmt_short_size(size: int) -> str:
    val = max(0.0, float(size or 0))
    if val >= 1024**3:
        return f"{val / (1024**3):.1f}G"
    if val >= 1024**2:
        return f"{val / (1024**2):.0f}M"
    if val >= 1024:
        return f"{val / 1024:.0f}K"
    return f"{int(val)}B"


# Known folder names (case-insensitive) -> (owner, what, impact, action_level)
_KNOWN_FOLDERS: dict[str, tuple[str, str, str, str]] = {
    # --- AI & Agent tools ---
    ".workbuddy": (
        "WorkBuddy",
        "WorkBuddy 工作区 / 本地数据",
        "删除会清除 WorkBuddy 本地工作区与缓存；如仍在用请勿整目录删除，建议先放暂存箱确认。",
        ACTION_REVIEW,
    ),
    ".workbuddy-ai": (
        "WorkBuddy AI",
        "WorkBuddy AI 本地数据与模型配置",
        "删除会清除 WorkBuddy AI 的本地数据与配置；不再使用该软件时可清理。",
        ACTION_REVIEW,
    ),
    "workbuddyai": (
        "WorkBuddy AI",
        "WorkBuddy AI 客户端数据或程序文件",
        "删除可能导致 WorkBuddy AI 无法启动或丢失本地数据，请先确认是否还在使用。",
        ACTION_REVIEW,
    ),
    ".coze": (
        "扣子 Coze",
        "Coze 本地工具数据与依赖缓存",
        "删除会清空 Coze 本地工作缓存和依赖包，下次使用可能需要重新下载。",
        ACTION_REVIEW,
    ),
    ".agents": (
        "AI Agent 工具",
        "Agent 技能、工具配置与本地数据",
        "包含你安装的 AI Agent 技能和本地缓存；不再需要时可清理，建议先放暂存箱。",
        ACTION_REVIEW,
    ),
    ".codex": (
        "OpenAI Codex",
        "Codex 会话记录、沙箱与工具数据",
        "删除会清除 Codex 本地会话历史和沙箱缓存，不影响云端账号。",
        ACTION_REVIEW,
    ),
    "openai": (
        "OpenAI / Codex",
        "OpenAI / Codex 桌面端应用数据",
        "删除会清除客户端本地缓存与登录态，重新登录即可恢复云端数据。",
        ACTION_REVIEW,
    ),
    ".gemini": (
        "Google Gemini / Antigravity",
        "Gemini / Antigravity 本地会话、技能与插件数据",
        "包含本地对话记录、插件与配置；如正在使用请勿整目录删除。",
        ACTION_PERSONAL,
    ),
    ".claude": (
        "Anthropic Claude",
        "Claude Code 本地配置与会话数据",
        "删除会清除 Claude 本地会话与配置，不影响账号本身。",
        ACTION_REVIEW,
    ),
    "claude": (
        "Anthropic Claude",
        "Claude 桌面端运行数据与缓存",
        "删除会重置桌面端本地缓存与登录状态。",
        ACTION_REVIEW,
    ),
    "claude-data": (
        "Anthropic Claude",
        "Claude 本地数据目录",
        "包含 Claude 桌面端或工具产生的本地数据，不再使用时可清理。",
        ACTION_REVIEW,
    ),
    "doubao": (
        "豆包",
        "豆包客户端运行数据（沙箱 / 更新包 / 配置）",
        "删除会清除豆包本地运行缓存、更新残留及登录态，重新登录可恢复云端对话。",
        ACTION_REVIEW,
    ),
    "qoder-cn": (
        "Qoder",
        "Qoder 本地数据与索引缓存",
        "删除会清除 Qoder 本地缓存与配置；不再使用该工具时可安全清理。",
        ACTION_REVIEW,
    ),
    ".qoder": (
        "Qoder",
        "Qoder 配置与本地缓存",
        "删除会重置 Qoder 本地配置与缓存。",
        ACTION_REVIEW,
    ),
    ".trae": (
        "Trae",
        "Trae 编辑器插件与本地数据",
        "删除会清除 Trae 本地插件与缓存。",
        ACTION_REVIEW,
    ),
    "trae": (
        "Trae",
        "Trae 编辑器数据与缓存",
        "删除会重置 Trae 本地缓存与设置。",
        ACTION_REVIEW,
    ),
    ".cursor": (
        "Cursor",
        "Cursor 编辑器插件与配置数据",
        "删除会清除 Cursor 已装插件和本地配置。",
        ACTION_REVIEW,
    ),
    "cursor": (
        "Cursor",
        "Cursor 编辑器运行数据与缓存",
        "包含 Cursor 的配置、缓存和扩展数据；如还在使用建议只进子目录清 Cache。",
        ACTION_REVIEW,
    ),
    ".ollama": (
        "Ollama",
        "Ollama 本地大模型权重文件",
        "体积通常很大（数 GB～数十 GB）；删除会移除已下载的本地模型，以后需要时可重新 ollama pull。",
        ACTION_REVIEW,
    ),
    "lmstudio": (
        "LM Studio",
        "LM Studio 本地模型与运行数据",
        "删除会清除本地下载的模型和运行环境。",
        ACTION_REVIEW,
    ),
    "huggingface": (
        "Hugging Face",
        "AI 模型与数据集本地下载缓存",
        "删除会释放大量空间，下次运行 AI 程序时会按需重新下载模型。",
        ACTION_REVIEW,
    ),
    "cherry-studio": (
        "Cherry Studio",
        "Cherry Studio 客户端数据与聊天记录",
        "包含本地对话和知识库配置，删除前请确认是否已备份。",
        ACTION_PERSONAL,
    ),

    # --- Chinese office / chat / media / cloud ---
    "wpsdrive": (
        "WPS Office",
        "WPS 云盘本地同步缓存",
        "主要存放 WPS 云文档本地缓存副本；云端文档不会丢，但请先确认本地未同步文档已上传。",
        ACTION_REVIEW,
    ),
    "kingsoft": (
        "金山 / WPS",
        "WPS Office 配置、模板与缓存数据",
        "删除可能重置 WPS 个人设置与最近文档记录，建议进入子目录仅清理缓存。",
        ACTION_REVIEW,
    ),
    "wechat": (
        "微信",
        "微信客户端程序或缓存数据",
        "可能包含聊天记录、图片与接收的文件！请务必核对后再处理，不要盲目整目录删。",
        ACTION_PERSONAL,
    ),
    "wechat files": (
        "微信",
        "微信聊天记录、图片、视频与接收的文件",
        "包含你的重要聊天记录和接收文件！建议在微信设置里管理存储空间，勿整目录删除。",
        ACTION_PERSONAL,
    ),
    "xwechat_files": (
        "微信 4.0",
        "新版微信聊天记录、图片与接收文件",
        "包含重要聊天记录与收发文件，请务必核对后再决定是否清理子目录。",
        ACTION_PERSONAL,
    ),
    "tencent": (
        "腾讯软件",
        "腾讯系软件（QQ / 微信 / 腾讯会议等）数据",
        "可能包含聊天文件或会议录制，建议双击进入下一层看具体子软件再决定。",
        ACTION_PERSONAL,
    ),
    "tencent files": (
        "QQ",
        "QQ 聊天记录、图片与接收的文件",
        "包含重要聊天记录和接收文件，建议只清理子目录中的图片/视频缓存。",
        ACTION_PERSONAL,
    ),
    "qq": (
        "QQ",
        "QQ 客户端运行数据与缓存",
        "可能包含本地聊天缓存与登录信息，建议下钻查看后再清理。",
        ACTION_PERSONAL,
    ),
    "dingtalk": (
        "钉钉",
        "钉钉办公聊天缓存与接收文件",
        "删除会清除本地缓存与已下载附件，云端消息不受影响。",
        ACTION_REVIEW,
    ),
    "feishu": (
        "飞书",
        "飞书客户端缓存与离线数据",
        "删除会清除飞书本地缓存与登录状态，云端文档不受影响。",
        ACTION_REVIEW,
    ),
    "lark": (
        "飞书 / Lark",
        "Lark 客户端缓存与本地数据",
        "删除会清除本地缓存与登录状态。",
        ACTION_REVIEW,
    ),
    "netease": (
        "网易 / 网易云音乐",
        "网易云音乐等应用数据（含缓存与下载歌曲）",
        "可能包含已下载歌曲与听歌缓存；如不想丢歌单下载文件，建议双击进入仅清 Cache。",
        ACTION_PERSONAL,
    ),
    "cloudmusic": (
        "网易云音乐",
        "网易云音乐缓存与本地音乐数据",
        "建议进入子目录清理缓存文件，保留你主动下载的歌曲。",
        ACTION_REVIEW,
    ),
    "baidunetdisk": (
        "百度网盘",
        "百度网盘客户端缓存与下载配置",
        "清理缓存不影响网盘云端文件，请确认下载目录里没有未移走的重要文件。",
        ACTION_REVIEW,
    ),
    "aliyundrive": (
        "阿里云盘",
        "阿里云盘客户端缓存",
        "清理不影响云端文件，仅需重新登录客户端。",
        ACTION_REVIEW,
    ),
    "bytedance": (
        "字节跳动软件",
        "剪映 / 抖音 / 豆包等软件本地数据",
        "可能包含剪映草稿或素材缓存，建议双击下钻查看具体子目录。",
        ACTION_PERSONAL,
    ),
    "jianyingpro": (
        "剪映专业版",
        "剪映工程草稿、代理视频与素材缓存",
        "可能包含未导出的视频工程草稿！删除前务必确认草稿不再需要。",
        ACTION_PERSONAL,
    ),
    "bilibili": (
        "哔哩哔哩",
        "B 站客户端缓存与离线视频",
        "删除会清除离线缓存视频和登录状态。",
        ACTION_REVIEW,
    ),
    "steam": (
        "Steam",
        "Steam 游戏平台与游戏安装/着色器缓存",
        "可能包含已下载游戏本体！建议下钻查看或通过 Steam 卸载游戏。",
        ACTION_PERSONAL,
    ),

    # --- Microsoft / Windows / Browsers ---
    "programs": (
        "本机已安装软件",
        "当前用户安装的软件程序目录（如 VS Code、Python 等）",
        "这里装的是软件本体！直接删整个 Programs 会导致多个软件无法打开，建议双击进入查看具体软件。",
        ACTION_PERSONAL,
    ),
    "packages": (
        "微软商店应用 (UWP)",
        "Microsoft Store 应用数据与配置（如 Codex、照片、终端等）",
        "系统内置与商店应用共用此目录；建议双击进入查看具体应用，不要整目录删除。",
        ACTION_PERSONAL,
    ),
    "wsl": (
        "WSL 子系统",
        "Windows Subsystem for Linux 虚拟磁盘与数据",
        "包含 Linux 子系统全部文件与环境！删除将丢失 WSL 里所有代码和数据，如需释放空间请用 WSL 官方压缩命令。",
        ACTION_PERSONAL,
    ),
    "google": (
        "Google / Chrome",
        "Chrome 浏览器配置、书签与网页缓存",
        "包含书签、密码和扩展！请勿整目录删，建议用「一键清缓存」只清理网页缓存。",
        ACTION_PERSONAL,
    ),
    "microsoft": (
        "Microsoft",
        "Edge 浏览器 / Office / WinGet / Copilot 等微软组件数据",
        "包含 Edge 书签及微软服务数据，建议双击进入下一层查看，或用「一键清缓存」。",
        ACTION_PERSONAL,
    ),
    "mozilla": (
        "Mozilla Firefox",
        "Firefox 浏览器配置与缓存",
        "包含书签与配置，建议仅清理缓存子目录。",
        ACTION_PERSONAL,
    ),
    "nvidia": (
        "NVIDIA 显卡",
        "NVIDIA 驱动着色器缓存与安装日志",
        "显卡缓存清理后游戏首次加载会重新编译着色器，不影响驱动正常运行。",
        ACTION_SAFE_CACHE,
    ),
    "nvidia corporation": (
        "NVIDIA 显卡",
        "NVIDIA 驱动组件与着色器缓存",
        "缓存类文件可安全清理，驱动组件会自动按需重建。",
        ACTION_REVIEW,
    ),
    "amd": (
        "AMD 显卡",
        "AMD 驱动缓存与安装包残留",
        "安装包和着色器缓存通常可清理，不影响已装好的显卡驱动。",
        ACTION_REVIEW,
    ),
    "intel": (
        "Intel 驱动",
        "Intel 核显着色器缓存与日志",
        "缓存文件可安全清理，下次运行图形程序会自动重建。",
        ACTION_REVIEW,
    ),
    "cleantool": (
        "C 盘清理助手（本工具）",
        "清理工具的扫描索引、日志与暂存箱",
        "包含本工具暂存箱文件（请到「恢复区」管理）及历史扫描索引（可在「设置 → 常规设置」一键清理旧索引）。",
        ACTION_LOCKED,
    ),

    # --- Dev tools ---
    "jetbrains": (
        "JetBrains",
        "PyCharm / IntelliJ IDEA 等 IDE 的索引、缓存与插件",
        "缓存与索引删除后重新打开项目会自动重建（首次索引略慢），配置保留在 Roaming 目录。",
        ACTION_REVIEW,
    ),
    "code": (
        "VS Code",
        "VS Code 编辑器配置、工作区状态与缓存",
        "包含扩展配置与历史记录，建议进入子目录只清 Cache / CachedData。",
        ACTION_REVIEW,
    ),
    ".vscode": (
        "VS Code",
        "VS Code 已安装的扩展插件目录",
        "删除会卸载所有 VS Code 插件，重新打开需重新安装。",
        ACTION_REVIEW,
    ),
    "docker": (
        "Docker",
        "Docker Desktop 镜像、容器与虚拟磁盘",
        "可能包含本地镜像与数据库卷，建议通过 Docker Desktop 清理无用镜像。",
        ACTION_PERSONAL,
    ),
    "pip": (
        "Python pip",
        "pip 下载过的 Python 安装包缓存",
        "可安全清理，不影响已经安装好的 Python 库，只是下次安装需要重新下载。",
        ACTION_SAFE_CACHE,
    ),
    "npm-cache": (
        "Node.js npm",
        "npm 下载过的依赖包缓存",
        "可安全清理，不影响已有项目，下次 npm install 会重新下载。",
        ACTION_SAFE_CACHE,
    ),
    ".npm": (
        "Node.js npm",
        "npm 本地缓存与临时文件",
        "可安全清理，不影响现有项目。",
        ACTION_SAFE_CACHE,
    ),
    ".gradle": (
        "Gradle (Java/Android)",
        "Gradle 构建工具与依赖包缓存",
        "清理后下次构建 Java/Android 项目会重新下载依赖，不影响源码。",
        ACTION_REVIEW,
    ),
    ".m2": (
        "Maven (Java)",
        "Maven 本地仓库依赖包",
        "清理后下次编译会重新拉取依赖，不影响项目源码。",
        ACTION_REVIEW,
    ),
    ".cargo": (
        "Rust Cargo",
        "Rust 工具链与 Crate 依赖缓存",
        "清理缓存后下次编译 Rust 项目会重新下载依赖。",
        ACTION_REVIEW,
    ),
    ".rustup": (
        "Rustup",
        "Rust 编译器工具链安装目录",
        "删除会移除已安装的 Rust 编译器，不再开发 Rust 时可清理。",
        ACTION_REVIEW,
    ),
    ".conda": (
        "Conda / Anaconda",
        "Conda Python 虚拟环境与包缓存",
        "可能包含你配置好的 Python 环境！建议下钻查看只清 pkgs 缓存。",
        ACTION_PERSONAL,
    ),
    "anaconda3": (
        "Anaconda",
        "Anaconda Python 发行版与环境",
        "这是完整 Python 环境安装目录，如需卸载建议走 Windows 卸载程序。",
        ACTION_PERSONAL,
    ),
    "miniconda3": (
        "Miniconda",
        "Miniconda Python 环境安装目录",
        "包含 Python 虚拟环境，删除会导致依赖它的项目无法运行。",
        ACTION_PERSONAL,
    ),
    "go": (
        "Go 语言",
        "Go 模块缓存 (GOPATH / pkg)",
        "清理 pkg/mod 缓存不影响项目代码，下次构建会自动重新拉取。",
        ACTION_REVIEW,
    ),
    "scoop": (
        "Scoop",
        "Scoop 命令行安装的软件与安装包缓存",
        "apps 里是已装软件，cache 里是可清理的历史安装包；建议下钻只清 cache。",
        ACTION_PERSONAL,
    ),
    "pnpm": (
        "pnpm",
        "pnpm 前端包管理器全局存储",
        "删除会影响使用硬链接的前端项目，建议用「设置 → 高级工具 → pnpm」安全裁剪。",
        ACTION_REVIEW,
    ),
    "yarn": (
        "Yarn",
        "Yarn 前端包管理器离线缓存",
        "可安全清理，不影响已有项目。",
        ACTION_SAFE_CACHE,
    ),
    "temp": (
        "Windows / 软件临时目录",
        "系统与各类软件运行时留下的临时文件",
        "绝大多数可安全清理（正在被程序占用的文件会自动跳过）。",
        ACTION_SAFE_CACHE,
    ),
    ".cache": (
        "通用软件缓存",
        "各类开源工具、Python/AI 库存放的通用下载缓存",
        "通常是可重新下载的缓存（如模型/包/缩略图），建议双击进入按软件选择清理。",
        ACTION_REVIEW,
    ),
    ".local": (
        "本地程序数据",
        "跨平台命令行工具与脚本存放在本地的数据/环境",
        "可能包含 uv / pipx / 各类工具的本地运行环境，建议双击进入看具体工具后再决定。",
        ACTION_REVIEW,
    ),
    ".config": (
        "软件配置目录",
        "命令行与跨平台软件的个人配置文件",
        "通常体积不大，删除会重置对应工具的个性化配置。",
        ACTION_REVIEW,
    ),

    # --- Standard user personal folders ---
    "documents": (
        "你的个人文档",
        "Word/Excel、项目资料、部分软件保存的个人文档",
        "重要个人文件目录！不要整目录删除，建议双击进入只挑选确认不要的旧文件。",
        ACTION_PERSONAL,
    ),
    "downloads": (
        "浏览器下载目录",
        "你从浏览器下载的安装包、压缩包与文档",
        "经常堆积大量用完就忘的大安装包（.exe/.zip/.iso），建议双击进入逐个勾选清理。",
        ACTION_REVIEW,
    ),
    "desktop": (
        "桌面文件",
        "你摆放在电脑桌面上的文件和文件夹",
        "重要个人文件！不要整目录删除，建议双击进入只清理不需要的大文件。",
        ACTION_PERSONAL,
    ),
    "pictures": (
        "你的图片",
        "相册、截图与保存的图片文件",
        "重要个人文件！建议双击进入挑选不需要的大图或旧截图。",
        ACTION_PERSONAL,
    ),
    "videos": (
        "你的视频",
        "录屏、剪辑成品与下载的视频文件",
        "体积通常很大，建议双击进入逐个确认哪些视频不再需要。",
        ACTION_PERSONAL,
    ),
    "music": (
        "你的音乐",
        "本地保存的音频与歌曲文件",
        "个人媒体文件，建议双击进入按需清理。",
        ACTION_PERSONAL,
    ),
    "onedrive": (
        "OneDrive 云盘",
        "微软 OneDrive 本地同步文件夹",
        "删除本地文件可能会同步删除云端文件！请勿直接删除，建议在 OneDrive 里开启“释放空间”。",
        ACTION_PERSONAL,
    ),
    "saved games": (
        "游戏存档",
        "单机游戏的本地进度存档",
        "删除会丢失游戏进度，请先确认对应游戏不再游玩。",
        ACTION_PERSONAL,
    ),
    "contacts": ("Windows 个人目录", "系统联系人目录", "个人数据目录，通常几乎不占空间。", ACTION_PERSONAL),
    "favorites": ("Windows 个人目录", "收藏夹目录", "个人数据目录，通常几乎不占空间。", ACTION_PERSONAL),
    "links": ("Windows 个人目录", "资源管理器快捷链接", "个人目录快捷方式，勿删。", ACTION_PERSONAL),

    # --- System protected roots ---
    "windows": (
        "Windows 操作系统",
        "Windows 系统核心文件与驱动",
        "系统运行命脉，绝对禁止删除！如需清理旧系统更新请到「设置 → 高级工具 → DISM」。",
        ACTION_LOCKED,
    ),
    "program files": (
        "已安装程序 (64位)",
        "Windows 64 位软件主安装目录",
        "包含已安装软件程序本体，绝对禁止直接删除文件夹；请通过 Windows 设置正常卸载软件。",
        ACTION_LOCKED,
    ),
    "program files (x86)": (
        "已安装程序 (32位)",
        "Windows 32 位软件主安装目录",
        "包含已安装软件程序本体，绝对禁止直接删除文件夹；请通过 Windows 设置正常卸载软件。",
        ACTION_LOCKED,
    ),
    "programdata": (
        "Windows 全局应用数据",
        "所有用户共享的系统服务、杀软与软件配置数据",
        "含系统服务与安全软件核心数据，已锁定保护，禁止直接删除。",
        ACTION_LOCKED,
    ),
    "users": (
        "Windows 用户总目录",
        "包含本机所有账号的桌面、文档与软件数据",
        "不能删除 Users 总目录；请切换到「用户主目录」或双击进入具体子文件夹查看。",
        ACTION_LOCKED,
    ),
    "recovery": ("Windows 恢复环境", "系统故障恢复分区文件", "系统关键保护目录，禁止删除。", ACTION_LOCKED),
    "system volume information": ("Windows 系统还原", "卷影复制与还原点数据", "系统关键保护目录，禁止删除。", ACTION_LOCKED),
    "$recycle.bin": ("Windows 回收站", "系统回收站存储区", "请右键桌面回收站图标清空，不在此直接删目录。", ACTION_LOCKED),
    "perflogs": ("Windows 性能日志", "系统性能监视日志目录", "系统目录，默认保护。", ACTION_LOCKED),
    "appdata": (
        "应用数据总目录",
        "包含 Local / Roaming / LocalLow 全部软件数据",
        "不能整目录删除 AppData！请点击上方「AppData\\Local」或「AppData\\Roaming」标签逐项查看。",
        ACTION_LOCKED,
    ),
    "local": (
        "AppData\\Local 容器",
        "存放各软件本地缓存与运行数据",
        "不能整目录删除 Local，请进入下一层按单个软件决定。",
        ACTION_LOCKED,
    ),
    "roaming": (
        "AppData\\Roaming 容器",
        "存放各软件漫游配置与用户数据",
        "不能整目录删除 Roaming，请进入下一层按单个软件决定。",
        ACTION_LOCKED,
    ),
    "locallow": (
        "AppData\\LocalLow 容器",
        "存放低权限应用与游戏数据",
        "不能整目录删除 LocalLow，请进入下一层按单个软件决定。",
        ACTION_LOCKED,
    ),
}

# Common file extensions -> (owner_type, what, impact, action_level)
_KNOWN_EXTENSIONS: dict[str, tuple[str, str, str, str]] = {
    ".iso": ("系统 / 光盘镜像", "大型系统或软件光盘镜像文件 (.iso)", "装完系统或软件后通常不再需要，确认不用后可释放大量空间。", ACTION_REVIEW),
    ".img": ("磁盘镜像", "磁盘镜像文件 (.img)", "确认不再需要后可清理释放空间。", ACTION_REVIEW),
    ".vhdx": ("虚拟磁盘 (WSL / 虚拟机)", "Hyper-V / WSL / Docker 虚拟硬盘文件 (.vhdx)", "里面存着整个虚拟系统或 Linux 环境数据！切勿盲目删除。", ACTION_PERSONAL),
    ".vhd": ("虚拟磁盘", "虚拟硬盘文件 (.vhd)", "包含虚拟机或系统备份磁盘数据，请先确认对应虚拟机不再使用。", ACTION_PERSONAL),
    ".vmdk": ("VMware 虚拟机", "VMware 虚拟磁盘文件 (.vmdk)", "删除会导致对应虚拟机数据丢失，请确认已不再使用。", ACTION_PERSONAL),
    ".gguf": ("AI 本地大模型", "量化后的本地 AI 大模型权重文件 (.gguf)", "体积很大，删除可释放数 GB 空间，以后需要可重新下载。", ACTION_REVIEW),
    ".safetensors": ("AI 模型权重", "AI 绘图 / 大模型权重文件 (.safetensors)", "体积较大，如不再跑该模型可清理释放空间。", ACTION_REVIEW),
    ".ckpt": ("AI 模型权重", "深度学习模型权重文件 (.ckpt)", "不再使用该模型时可清理。", ACTION_REVIEW),
    ".pt": ("PyTorch 模型", "PyTorch 模型权重文件 (.pt)", "不再使用该模型时可清理。", ACTION_REVIEW),
    ".onnx": ("AI 推理模型", "ONNX 模型文件 (.onnx)", "如属于某软件程序内部文件请勿单删；自己下载的模型可按需清理。", ACTION_REVIEW),
    ".exe": ("安装包 / 可执行程序", "Windows 安装包或程序文件 (.exe)", "如果是在「下载」目录里的旧软件安装包，装完后通常可以放心删；如果在程序安装目录里请勿乱删。", ACTION_REVIEW),
    ".msi": ("软件安装包", "Windows 安装程序包 (.msi)", "软件安装完成后通常可清理。", ACTION_REVIEW),
    ".zip": ("压缩包", "ZIP 压缩归档文件 (.zip)", "请先确认里面的内容已经解压或不再需要，再决定是否删除。", ACTION_REVIEW),
    ".rar": ("压缩包", "RAR 压缩归档文件 (.rar)", "请先确认里面的内容已经解压或不再需要。", ACTION_REVIEW),
    ".7z": ("压缩包", "7-Zip 压缩归档文件 (.7z)", "请先确认里面的内容已经解压或不再需要。", ACTION_REVIEW),
    ".mp4": ("视频文件", "MP4 视频文件", "个人或下载的视频文件，确认看完或已备份后可清理。", ACTION_REVIEW),
    ".mkv": ("高清视频", "MKV 高清视频文件", "体积通常较大，确认不再观看后可释放空间。", ACTION_REVIEW),
    ".mov": ("视频素材", "MOV 视频文件", "可能是相机/手机拍摄或剪辑素材，删除前请确认已备份。", ACTION_PERSONAL),
    ".avi": ("视频文件", "AVI 视频文件", "确认不再需要后可清理。", ACTION_REVIEW),
    ".psd": ("Photoshop 工程", "PS 设计源稿文件 (.psd)", "设计源文件，删除前务必确认已备份！", ACTION_PERSONAL),
    ".prproj": ("Premiere 工程", "视频剪辑工程文件 (.prproj)", "重要创作工程，删除前请确认已备份。", ACTION_PERSONAL),
    ".blend": ("Blender 3D 工程", "Blender 3D 模型工程文件 (.blend)", "3D 创作工程，删除前请确认已备份。", ACTION_PERSONAL),
    ".dmp": ("崩溃转储日志", "程序或系统崩溃时生成的诊断转储文件 (.dmp)", "普通用户无需留存，通常可以安全清理。", ACTION_SAFE_CACHE),
    ".log": ("运行日志", "软件运行日志文件 (.log)", "普通日志通常可安全清理，不影响软件使用。", ACTION_SAFE_CACHE),
    ".tmp": ("临时文件", "程序生成的临时文件 (.tmp)", "临时缓存文件，通常可安全清理。", ACTION_SAFE_CACHE),
    ".bak": ("旧备份文件", "软件生成的旧版备份文件 (.bak)", "确认原文件正常后通常可清理。", ACTION_REVIEW),
    ".sqlite": ("软件数据库", "软件本地 SQLite 数据库或索引文件", "可能保存软件记录或索引，删除前请确认所属软件。", ACTION_REVIEW),
    ".db": ("数据库 / 缓存库", "软件本地数据库或缩略图库 (.db)", "请先确认所属软件，不要盲目删除正在使用的数据库。", ACTION_REVIEW),
    ".sys": ("Windows 系统文件", "系统驱动或内核文件 (.sys)", "系统核心文件，绝对禁止删除！", ACTION_LOCKED),
    ".dll": ("程序运行库", "动态链接库 (.dll)", "软件或系统运行依赖文件，不要单独删除！", ACTION_LOCKED),
}


def _protected_container_paths() -> set[str]:
    """Paths that are structural containers and must NEVER be deleted as a whole."""
    protected: set[str] = set()
    sys_drive = os.environ.get("SystemDrive", "C:").rstrip("\\/") + "\\"
    for raw in (
        sys_drive,
        os.path.join(sys_drive, "Users"),
        os.environ.get("USERPROFILE", ""),
        os.environ.get("APPDATA", ""),
        os.environ.get("LOCALAPPDATA", ""),
        os.path.join(os.environ.get("USERPROFILE", ""), "AppData") if os.environ.get("USERPROFILE") else "",
        os.path.join(os.environ.get("USERPROFILE", ""), "AppData", "LocalLow") if os.environ.get("USERPROFILE") else "",
    ):
        if raw:
            try:
                protected.add(normcase(normalize_path(raw)))
            except Exception:
                pass
    return protected


def _infer_owner_from_ancestors(path: Path) -> Optional[tuple[str, str]]:
    """Walk parent folder names to infer which app owns a nested file/subdir."""
    skip = {
        "c:", "users", "appdata", "local", "roaming", "locallow",
        "programs", "packages", "temp", "cache", "caches", "data",
        "default", "user data", "application data",
    }
    user_name = Path(os.environ.get("USERPROFILE", "")).name.lower() if os.environ.get("USERPROFILE") else ""
    if user_name:
        skip.add(user_name)

    parts = list(path.parts)
    # Check from nearest parent upwards
    for part in reversed(parts[:-1]):
        low = part.strip("\\/").lower()
        if not low or low in skip:
            continue
        if low in _KNOWN_FOLDERS:
            owner, what, _imp, _act = _KNOWN_FOLDERS[low]
            return owner, what
        # Friendly fallback: top-level folder right under AppData\Local or AppData\Roaming or Programs
    for idx, part in enumerate(parts[:-1]):
        low = part.strip("\\/").lower()
        if low in ("local", "roaming", "locallow", "programs", "packages") and idx + 1 < len(parts) - 1:
            app_folder = parts[idx + 1]
            if app_folder.lower() in _KNOWN_FOLDERS:
                return _KNOWN_FOLDERS[app_folder.lower()][0], _KNOWN_FOLDERS[app_folder.lower()][1]
            return app_folder, f"{app_folder} 的程序或数据目录"
    return None


def describe_space_item(
    path: str,
    *,
    is_dir: bool,
    size: int = 0,
    tier: str = "unknown",
    rule: Optional[dict[str, Any]] = None,
    top_children: Optional[Iterable[tuple[str, int]]] = None,
) -> dict[str, Any]:
    """Return owner, plain-Chinese description, deletion impact, and action level."""
    raw_path = str(path or "").strip()
    p = Path(raw_path)
    name = p.name or raw_path
    low_name = name.lower()
    norm_key = ""
    try:
        norm_key = normcase(normalize_path(raw_path))
    except Exception:
        norm_key = raw_path.lower()

    protected_containers = _protected_container_paths()
    tier_low = str(tier or "unknown").lower()

    # 1. Hard system / container lock always wins
    if tier_low == "red" or norm_key in protected_containers or (len(p.parts) <= 1 and raw_path.endswith("\\")):
        known = _KNOWN_FOLDERS.get(low_name)
        owner = known[0] if known else (str((rule or {}).get("title") or "Windows 系统核心"))
        what = (
            known[1]
            if known
            else str((rule or {}).get("explain") or "Windows 系统运行或关键用户保护目录")
        )
        impact = (
            known[2]
            if known
            else str((rule or {}).get("why") or "删除可能导致系统异常或重要数据丢失，已强制锁定保护。")
        )
        action = ACTION_LOCKED
    elif is_dir:
        # 2. Directory lookup: explicit catalog -> rule -> ancestor inference -> generic
        known = _KNOWN_FOLDERS.get(low_name)
        if known:
            owner, what, impact, action = known
        elif rule and tier_low == "green":
            owner = str(rule.get("title") or name)
            what = str(rule.get("explain") or f"{owner} 的缓存或临时目录")
            impact = str(rule.get("why") or "清理后对应软件下次启动会自动重新生成，不影响个人数据。")
            action = ACTION_SAFE_CACHE
        else:
            anc = _infer_owner_from_ancestors(p)
            if anc:
                owner = anc[0]
                if any(k in low_name for k in ("cache", "tmp", "temp", "log", "crash", "gpucache", "code cache")):
                    what = f"{owner} 的缓存或日志目录（{name}）"
                    impact = "通常是软件生成的缓存或运行日志，清理后一般会自动重建；建议先放暂存箱确认。"
                    action = ACTION_SAFE_CACHE if tier_low == "green" else ACTION_REVIEW
                else:
                    what = f"{owner} 的子目录（{name}）"
                    impact = f"属于 {owner} 的本地数据或程序组件；如不确定是否重要，建议先放入暂存箱保留几天。"
                    action = ACTION_REVIEW
            else:
                owner = name
                if low_name.startswith("."):
                    what = f"{name.lstrip('.')} 工具配置或本地数据目录"
                    impact = "通常是某款命令行/开发/AI 工具在主目录生成的数据；不再使用该工具时可移入暂存箱清理。"
                else:
                    what = f"文件夹「{name}」"
                    impact = "未登记的个人或第三方软件文件夹；请先确认里面内容不再需要，不确定时建议先放入暂存箱。"
                action = ACTION_REVIEW
    else:
        # 3. File lookup: rule -> extension + ancestor owner
        ext = p.suffix.lower()
        anc = _infer_owner_from_ancestors(p)
        if rule and tier_low == "green":
            owner = anc[0] if anc else str(rule.get("title") or "已知软件缓存")
            what = str(rule.get("explain") or f"{owner} 生成的缓存或临时文件")
            impact = str(rule.get("why") or "清理后对应软件会按需重新生成，不影响个人文档与账号。")
            action = ACTION_SAFE_CACHE
        elif ext in _KNOWN_EXTENSIONS:
            ext_owner, ext_what, ext_impact, ext_action = _KNOWN_EXTENSIONS[ext]
            owner = f"{anc[0]} ({ext_owner})" if anc else ext_owner
            what = ext_what
            impact = ext_impact
            action = ext_action
        elif anc:
            owner = anc[0]
            what = f"{owner} 目录下的数据文件（{name}）"
            impact = f"属于 {owner} 的本地文件；不确定是否影响运行前，建议先放入暂存箱保留几天。"
            action = ACTION_REVIEW
        else:
            owner = "个人 / 第三方文件"
            what = f"文件「{name}」"
            impact = "未识别为系统缓存，可能是你的个人文件或第三方软件数据；删除前请确认不再需要。"
            action = ACTION_REVIEW

    # Append concise top-children breakdown (e.g. "VS Code 2.0G / WorkBuddy 1.3G")
    breakdown = ""
    if is_dir and top_children:
        parts_txt = [
            f"{cname} {_fmt_short_size(csize)}"
            for cname, csize in list(top_children)[:3]
            if cname and csize > 0
        ]
        if parts_txt:
            breakdown = " / ".join(parts_txt)
            what = f"{what}（含：{breakdown}）"

    locked = action == ACTION_LOCKED
    return {
        "path": raw_path,
        "name": name,
        "is_dir": bool(is_dir),
        "size": max(0, int(size or 0)),
        "owner": owner,
        "what": what,
        "impact": impact,
        "breakdown": breakdown,
        "action_level": action,
        "action_label": ACTION_LABELS.get(action, "按需自选"),
        "locked": locked,
        "can_select": not locked,
    }


__all__ = [
    "ACTION_LABELS",
    "ACTION_LOCKED",
    "ACTION_PERSONAL",
    "ACTION_REVIEW",
    "ACTION_SAFE_CACHE",
    "describe_space_item",
]
