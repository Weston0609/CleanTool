from __future__ import annotations

from typing import Iterable

from .models import Operation, Rule, Tier
from .paths import is_under, prepare_pattern

SOURCE_MS = "Microsoft 官方文档 / Windows 组件存储说明"
SOURCE_CHROMIUM = "Chromium 源码与浏览器缓存目录约定"
SOURCE_ELECTRON = "Electron/应用官方缓存目录约定"
SOURCE_NVIDIA = "NVIDIA 官方着色器缓存说明"


def _rule(
    rule_id: str,
    tier: Tier,
    pattern: str,
    match: str,
    category: str,
    title: str,
    explain: str,
    why: str,
    *,
    auto_select: bool = False,
    deletable: bool = False,
    requires_admin: bool = False,
    requires_closed: tuple[str, ...] = (),
    source: str = "",
    confidence: str = "high",
    official_only: bool = False,
    official_route: str = "",
    p0_actionable: bool = False,
    excludes: tuple[str, ...] = (),
) -> Rule:
    return Rule(
        id=rule_id,
        tier=tier,
        pattern=pattern,
        match=match,
        category=category,
        title=title,
        explain=explain,
        why=why,
        auto_select=auto_select,
        deletable=deletable,
        requires_admin=requires_admin,
        requires_closed=requires_closed,
        source=source,
        confidence=confidence,
        official_only=official_only,
        official_route=official_route,
        p0_actionable=p0_actionable,
        excludes=excludes,
    )


def _red(rule_id: str, pattern: str, match: str, category: str, title: str, explain: str, why: str) -> Rule:
    return _rule(
        rule_id,
        Tier.RED,
        pattern,
        match,
        category,
        title,
        explain,
        why,
        auto_select=False,
        deletable=False,
        source=SOURCE_MS,
        confidence="high",
        p0_actionable=False,
    )


def _green(
    rule_id: str,
    pattern: str,
    category: str,
    title: str,
    explain: str,
    why: str,
    *,
    match: str = "subtree",
    requires_closed: tuple[str, ...] = (),
    source: str = "",
) -> Rule:
    return _rule(
        rule_id,
        Tier.GREEN,
        pattern,
        match,
        category,
        title,
        explain,
        why,
        auto_select=True,
        deletable=True,
        requires_admin=False,
        requires_closed=requires_closed,
        source=source,
        confidence="high",
        p0_actionable=True,
    )


def _yellow(
    rule_id: str,
    pattern: str,
    category: str,
    title: str,
    explain: str,
    why: str,
    *,
    match: str = "subtree",
    requires_admin: bool = False,
    requires_closed: tuple[str, ...] = (),
    source: str = "",
    official_only: bool = False,
    official_route: str = "",
) -> Rule:
    return _rule(
        rule_id,
        Tier.YELLOW,
        pattern,
        match,
        category,
        title,
        explain,
        why,
        auto_select=False,
        deletable=False,
        requires_admin=requires_admin,
        requires_closed=requires_closed,
        source=source,
        confidence="medium",
        official_only=official_only,
        official_route=official_route,
        p0_actionable=False,
    )


def build_red_rules() -> list[Rule]:
    rules: list[Rule] = []

    # Windows 系统核心：硬保护，不提供直接删除入口。
    rules += [
        _red("RED-SYSTEM32", r"%SystemRoot%\System32", "subtree", "windows_core", "System32", "Windows 核心系统目录，包含内核、驱动与服务宿主。", "任何直接删除都可能使系统无法启动或无法登录。"),
        _red("RED-SYSWOW64", r"%SystemRoot%\SysWOW64", "subtree", "windows_core", "SysWOW64", "32 位兼容系统目录。", "与 System32 同属系统核心，禁止直接删除。"),
        _red("RED-WINSXS", r"%SystemRoot%\WinSxS", "subtree", "windows_core", "WinSxS 组件存储", "Windows 组件存储，只能用 DISM 官方接口清理。", "直接删除会破坏系统更新与组件修复能力。"),
        _red("RED-INSTALLER", r"%SystemRoot%\Installer", "subtree", "windows_core", "Windows Installer 缓存", "MSI/MSP 安装包缓存，卸载与修复依赖它。", "直接删除会导致软件无法卸载、修复或更新。"),
        _red("RED-CONFIG", r"%SystemRoot%\System32\config", "subtree", "windows_core", "系统注册表配置", "SAM、SECURITY、SYSTEM、SOFTWARE 等注册表 hive。", "删除会直接破坏系统账户与启动配置。"),
        _red("RED-DRIVERSTORE", r"%SystemRoot%\System32\DriverStore", "subtree", "windows_core", "DriverStore 驱动仓库", "系统驱动包仓库，含 FileRepository。", "直接删除会导致设备驱动丢失，只能用 pnputil/DISM 管理。"),
        _red("RED-SERVICING", r"%SystemRoot%\servicing", "subtree", "windows_core", "Servicing 组件服务目录", "Windows 组件服务与更新维护目录。", "属于系统维护链路，禁止直接删除。"),
        _red("RED-ASSEMBLY", r"%SystemRoot%\assembly", "subtree", "windows_core", ".NET 程序集缓存", "全局程序集缓存（GAC）目录。", "删除会破坏依赖 .NET 的程序。"),
        _red("RED-FONTS", r"%SystemRoot%\Fonts", "subtree", "windows_core", "系统字体", "系统与已安装字体。", "删除会导致界面与文档字体缺失。"),
        _red("RED-INF", r"%SystemRoot%\INF", "subtree", "windows_core", "系统 INF 驱动信息", "驱动安装信息文件。", "删除会影响设备安装与驱动更新。"),
        _red("RED-PAGEFILE", r"%SystemDrive%\pagefile.sys", "exact", "system_file", "pagefile.sys 页面文件", "虚拟内存页面文件。", "删除会改变内存管理，必须由系统设置管理。"),
        _red("RED-SWAPFILE", r"%SystemDrive%\swapfile.sys", "exact", "system_file", "swapfile.sys 交换文件", "UWP 应用交换文件。", "属于系统管理文件，禁止直接删除。"),
        _red("RED-HIBERFIL", r"%SystemDrive%\hiberfil.sys", "exact", "system_file", "hiberfil.sys 休眠文件", "休眠与快速启动使用的文件。", "只能通过 powercfg /h 关闭休眠，不能直接删除。"),
        _red("RED-SVI", r"%SystemDrive%\System Volume Information", "subtree", "system_meta", "System Volume Information", "系统还原、卷影副本与索引元数据。", "直接删除会破坏还原点与卷影副本。"),
        _red("RED-MFT", r"%SystemDrive%\$MFT", "exact", "system_meta", "$MFT 主文件表", "NTFS 主文件表。", "删除会破坏整个卷。"),
        _red("RED-EXTEND", r"%SystemDrive%\$Extend", "subtree", "system_meta", "$Extend 元数据", "NTFS 扩展元数据目录。", "属于文件系统结构，禁止直接删除。"),
        _red("RED-RECYCLE-BIN", r"%SystemDrive%\$Recycle.Bin", "subtree", "system_meta", "回收站结构", "回收站内部结构，不是普通文件夹。", "只能通过回收站/Shell 接口清空，不能直接删目录。"),
        _red("RED-RECOVERY", r"%SystemDrive%\Recovery", "subtree", "system_meta", "Recovery 恢复分区目录", "Windows 恢复环境与重置镜像。", "删除会导致恢复环境不可用。"),
        _red("RED-BOOT", r"%SystemDrive%\Boot", "subtree", "system_meta", "Boot 启动目录", "启动配置与引导文件。", "删除会导致系统无法启动。"),
        _red("RED-EFI", r"%SystemDrive%\EFI", "subtree", "system_meta", "EFI 引导分区", "UEFI 引导文件所在分区。", "禁止直接删除；引导修复必须走官方工具。"),
    ]

    # 软件目录：整个 Program Files 视为禁碰，避免误删已安装程序。
    rules += [
        _red("RED-PROGRAM-FILES", r"%ProgramFiles%", "subtree", "program_files", "Program Files", "64 位已安装软件目录。", "软件目录不是缓存；卸载必须走应用自己的卸载程序。"),
        _red("RED-PROGRAM-FILES-X86", r"%ProgramFiles(x86)%", "subtree", "program_files", "Program Files (x86)", "32 位已安装软件目录。", "软件目录不是缓存；卸载必须走应用自己的卸载程序。"),
    ]

    rules += [
        _red("RED-PACKAGE-CACHE", r"%ProgramData%\Package Cache", "subtree", "installer_cache", "Package Cache", "Visual Studio 等安装器的包缓存。", "删除会导致修复/卸载失败，应由安装器管理。"),
        _red("RED-INSTALLERCACHE", r"%ProgramData%\*\InstallerCache", "glob_subtree", "installer_cache", "各软件 InstallerCache", "第三方安装器缓存目录。", "属于安装/卸载依赖，禁止直接删除。"),
        _red("RED-VS-PACKAGES", r"%ProgramData%\Microsoft\VisualStudio\Packages", "subtree", "installer_cache", "Visual Studio 包缓存", "VS 安装器包缓存。", "删除会导致 VS 修复/卸载失败。"),
    ]

    # 用户个人目录：文档、桌面、图片、下载、聊天记录、密钥与凭据。
    rules += [
        _red("RED-USER-DOCUMENTS", r"%USERPROFILE%\Documents", "subtree", "user_data", "Documents 文档", "用户文档目录。", "个人文件不属于缓存，禁止工具直接删除。"),
        _red("RED-USER-DESKTOP", r"%USERPROFILE%\Desktop", "subtree", "user_data", "Desktop 桌面", "用户桌面目录。", "个人文件不属于缓存，禁止工具直接删除。"),
        _red("RED-USER-PICTURES", r"%USERPROFILE%\Pictures", "subtree", "user_data", "Pictures 图片", "用户图片目录。", "个人文件不属于缓存，禁止工具直接删除。"),
        _red("RED-USER-DOWNLOADS", r"%USERPROFILE%\Downloads", "subtree", "user_data", "Downloads 下载", "用户下载目录。", "下载内容可能包含安装包与个人文件，禁止直接删除。"),
        _red("RED-ONEDRIVE", r"%USERPROFILE%\OneDrive", "subtree", "user_data", "OneDrive 同步目录", "OneDrive 本地同步目录。", "可能包含用户个人文件；重定向目录尤其危险。"),
        _red("RED-TENCENT-FILES", r"%USERPROFILE%\Documents\Tencent Files", "subtree", "chat_data", "Tencent Files 聊天记录", "QQ/TIM 聊天记录与文件。", "聊天记录属于用户数据，不是缓存。"),
        _red("RED-XWECHAT", r"%USERPROFILE%\Documents\xwechat_files", "subtree", "chat_data", "xwechat_files 微信聊天记录", "微信 4.x 聊天数据目录。", "聊天记录属于用户数据，不是缓存。"),
        _red("RED-WECHAT-OLD", r"%USERPROFILE%\Documents\WeChat Files", "subtree", "chat_data", "WeChat Files 微信聊天记录", "微信 3.x 聊天数据目录。", "聊天记录属于用户数据，不是缓存。"),
        _red("RED-XWECHAT-HOME", r"%USERPROFILE%\xwechat_files", "subtree", "chat_data", "xwechat_files（用户根目录）", "微信 4.x 也可能把聊天数据放在用户根目录。", "聊天记录属于用户数据，不是缓存。"),
        _red("RED-SSH", r"%USERPROFILE%\.ssh", "subtree", "credentials", ".ssh 密钥目录", "SSH 私钥与 known_hosts。", "删除会导致远程登录与 Git 认证失效。"),
        _red("RED-GNUPG", r"%USERPROFILE%\.gnupg", "subtree", "credentials", ".gnupg 密钥目录", "GPG 密钥环。", "删除会导致签名与解密能力丢失。"),
        _red("RED-CRYPTO", r"%APPDATA%\Microsoft\Crypto", "subtree", "credentials", "Microsoft Crypto 证书密钥", "Windows 证书与加密密钥存储。", "删除会破坏证书、EFS 与登录凭据。"),
        _red("RED-PROTECT", r"%APPDATA%\Microsoft\Protect", "subtree", "credentials", "Microsoft Protect 密钥", "DPAPI 主密钥目录。", "删除会导致已保存凭据无法解密。"),
        _red("RED-CREDENTIALS", r"%LOCALAPPDATA%\Microsoft\Credentials", "subtree", "credentials", "Windows Credentials", "凭据管理器数据。", "删除会导致保存的登录凭据丢失。"),
        _red("RED-CREDENTIALS-ROAM", r"%APPDATA%\Microsoft\Credentials", "subtree", "credentials", "Roaming Credentials", "漫游凭据数据。", "删除会导致保存的登录凭据丢失。"),
        _red("RED-VAULT", r"%APPDATA%\Microsoft\Vault", "subtree", "credentials", "Windows Vault", "Windows 凭据保管库。", "删除会导致应用登录信息丢失。"),
        _red("RED-VAULT-LOCAL", r"%LOCALAPPDATA%\Microsoft\Vault", "subtree", "credentials", "Windows Vault（Local）", "本机凭据保管库。", "删除会导致应用登录信息丢失。"),
        _red("RED-CRYPTO-PROGRAMDATA", r"%ProgramData%\Microsoft\Crypto", "subtree", "credentials", "ProgramData Crypto 密钥", "系统级证书与加密密钥存储。", "删除会破坏证书与加密能力。"),
        _red("RED-PROTECT-PROGRAMDATA", r"%ProgramData%\Microsoft\Protect", "subtree", "credentials", "ProgramData Protect 密钥", "系统级 DPAPI 主密钥。", "删除会导致已保存凭据无法解密。"),
    ]

    # 安全软件 / OEM 工具：ProgramData 下已知目录硬保护。
    security = [
        ("RED-DEFENDER", r"%ProgramData%\Microsoft\Windows Defender", "Windows Defender", "微软安全中心数据。"),
        ("RED-SECURITY-CENTER", r"%ProgramData%\Microsoft\Security Center", "Windows Security Center", "Windows 安全中心数据。"),
        ("RED-MCAFEE", r"%ProgramData%\McAfee", "McAfee", "McAfee 安全软件数据。"),
        ("RED-NORTON", r"%ProgramData%\Norton", "Norton", "Norton 安全软件数据。"),
        ("RED-KASPERSKY", r"%ProgramData%\Kaspersky Lab", "Kaspersky", "卡巴斯基安全软件数据。"),
        ("RED-AVAST", r"%ProgramData%\Avast", "Avast", "Avast 安全软件数据。"),
        ("RED-AVG", r"%ProgramData%\AVG", "AVG", "AVG 安全软件数据。"),
        ("RED-BITDEFENDER", r"%ProgramData%\Bitdefender", "Bitdefender", "Bitdefender 安全软件数据。"),
        ("RED-TRENDMICRO", r"%ProgramData%\Trend Micro", "Trend Micro", "Trend Micro 安全软件数据。"),
        ("RED-SOPHOS", r"%ProgramData%\Sophos", "Sophos", "Sophos 安全软件数据。"),
        ("RED-CROWDSTRIKE", r"%ProgramData%\CrowdStrike", "CrowdStrike", "CrowdStrike 安全代理数据。"),
        ("RED-SENTINELONE", r"%ProgramData%\SentinelOne", "SentinelOne", "SentinelOne 安全代理数据。"),
        ("RED-CARBONBLACK", r"%ProgramData%\Carbon Black", "Carbon Black", "Carbon Black 安全代理数据。"),
        ("RED-CORTEX", r"%ProgramData%\Cortex XDR", "Cortex XDR", "Palo Alto Cortex XDR 安全代理数据。"),
        ("RED-ESET", r"%ProgramData%\ESET", "ESET", "ESET 安全软件数据。"),
        ("RED-DELL", r"%ProgramData%\Dell", "Dell OEM", "Dell 预装工具与支持数据。"),
        ("RED-HP", r"%ProgramData%\HP", "HP OEM", "HP 预装工具与支持数据。"),
        ("RED-LENOVO", r"%ProgramData%\Lenovo", "Lenovo OEM", "Lenovo 预装工具与支持数据。"),
        ("RED-ASUS", r"%ProgramData%\ASUS", "ASUS OEM", "ASUS 预装工具与支持数据。"),
        ("RED-ACER", r"%ProgramData%\Acer", "Acer OEM", "Acer 预装工具与支持数据。"),
        ("RED-MSI", r"%ProgramData%\MSI", "MSI OEM", "MSI 预装工具与支持数据。"),
        ("RED-SAMSUNG", r"%ProgramData%\Samsung", "Samsung OEM", "Samsung 预装工具与支持数据。"),
    ]
    for rid, pat, name, desc in security:
        rules.append(_red(rid, pat, "subtree", "security_oem", name, desc, "安全软件/OEM 工具目录可能包含驱动、证书与恢复组件，禁止直接删除。"))

    return rules


_BROWSER_CACHE_SPECS: list[tuple[str, str, str, bool, list[str], str]] = [
    (
        "chrome",
        "Chrome",
        r"%LOCALAPPDATA%\Google\Chrome\User Data",
        True,
        ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage", "GrShaderCache", "ShaderCache", "DawnGraphiteCache", "DawnWebGPUCache", "Media Cache", "Application Cache"],
        SOURCE_CHROMIUM,
    ),
    (
        "edge",
        "Edge",
        r"%LOCALAPPDATA%\Microsoft\Edge\User Data",
        True,
        ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage", "GrShaderCache", "ShaderCache", "DawnGraphiteCache", "DawnWebGPUCache", "Media Cache", "Application Cache"],
        SOURCE_CHROMIUM,
    ),
    (
        "brave",
        "Brave",
        r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data",
        True,
        ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage", "GrShaderCache"],
        SOURCE_CHROMIUM,
    ),
    (
        "vivaldi",
        "Vivaldi",
        r"%LOCALAPPDATA%\Vivaldi\User Data",
        True,
        ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage"],
        SOURCE_CHROMIUM,
    ),
    (
        "opera",
        "Opera",
        r"%APPDATA%\Opera Software\Opera Stable",
        False,
        ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage"],
        SOURCE_CHROMIUM,
    ),
    (
        "opera-local",
        "Opera（Local）",
        r"%LOCALAPPDATA%\Opera Software\Opera Stable",
        False,
        ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage"],
        SOURCE_CHROMIUM,
    ),
]

_ELECTRON_CACHE_SPECS: list[tuple[str, str, str, list[str], str]] = [
    ("slack", "Slack", r"%APPDATA%\Slack", ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage"], SOURCE_ELECTRON),
    ("discord", "Discord", r"%APPDATA%\discord", ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage"], SOURCE_ELECTRON),
    ("notion", "Notion", r"%APPDATA%\Notion", ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage"], SOURCE_ELECTRON),
    ("vscode", "VS Code", r"%APPDATA%\Code", ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage"], SOURCE_ELECTRON),
    ("teams", "Teams", r"%APPDATA%\Microsoft\Teams", ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage"], SOURCE_ELECTRON),
    ("postman", "Postman", r"%APPDATA%\Postman", ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage"], SOURCE_ELECTRON),
    ("obsidian", "Obsidian", r"%APPDATA%\obsidian", ["Cache", "Code Cache"], SOURCE_ELECTRON),
    ("figma", "Figma", r"%APPDATA%\Figma", ["Cache", "Code Cache"], SOURCE_ELECTRON),
    ("signal", "Signal", r"%APPDATA%\Signal", ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage"], SOURCE_ELECTRON),
    ("element", "Element", r"%APPDATA%\Element", ["Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage"], SOURCE_ELECTRON),
]


def _slug(text: str) -> str:
    return (
        text.replace("\\", "-")
        .replace(" ", "-")
        .replace("/", "-")
        .replace("(", "")
        .replace(")", "")
        .replace("（", "")
        .replace("）", "")
        .upper()
    )


# Rules that only exist because of the current process environment.  They are
# appended for scanning, but they are never mandatory anchors of a static rule
# package: the package is generated in a standard environment and must load on
# machines whose TEMP differs.
ENV_DERIVED_RULE_IDS = frozenset({"GREEN-USER-TEMP-ENV"})


def build_green_rules() -> list[Rule]:
    rules: list[Rule] = []

    # 临时目录 -----------------------------------------------------------------
    # %TEMP% 在某些沙箱/启动器下会被重定向到子目录；用 %LOCALAPPDATA%\Temp
    # 作为用户临时根。主规则 pattern 必须恒为 %LOCALAPPDATA%\Temp：如果它也随
    # 当前环境变化，同一份静态规则包在不同机器上就会得到不同的锚点。
    local_temp = r"%LOCALAPPDATA%\Temp"
    env_temp = r"%TEMP%"
    local_prepared = prepare_pattern(local_temp)
    env_prepared = prepare_pattern(env_temp)
    temp_patterns = [(local_temp, "用户临时目录（%LOCALAPPDATA%\\Temp）", "当前用户的临时文件根目录。")]
    # 只在 %TEMP% 与用户临时根互不包含时追加自定义 %TEMP%。如果 %TEMP% 是
    # %LOCALAPPDATA%\Temp 的祖先（例如 TEMP 被设为 LocalAppData），把它整体标绿
    # 会覆盖远超临时目录的内容；此时只保留更窄的主规则。
    if not is_under(env_prepared, local_prepared) and not is_under(local_prepared, env_prepared):
        temp_patterns.append((env_temp, "自定义 %TEMP% 临时目录", "当前进程的 %TEMP% 临时文件目录。"))
    for idx, (pattern, title, explain) in enumerate(temp_patterns):
        rid = "GREEN-USER-TEMP" if idx == 0 else "GREEN-USER-TEMP-ENV"
        rules.append(
            _green(
                rid,
                pattern,
                "temp",
                title,
                explain,
                "程序退出后通常可重建；占用中的文件由扫描器/删除器自动跳过，P0 只读展示。",
                source="Windows 临时目录约定",
            )
        )
    rules += [
        _green("GREEN-WINDOWS-TEMP", r"%SystemRoot%\Temp", "temp", "Windows 临时目录", "系统级临时文件目录。", "系统与安装程序会重建；需要管理员权限的条目会单独标记。", source=SOURCE_MS),
        _green("GREEN-WINDOWS-SYSTEMTEMP", r"%SystemRoot%\SystemTemp", "temp", "Windows SystemTemp", "Windows 10/11 的系统临时目录。", "可重建；无权限时只记录 denied，不显示为 0 字节。", source=SOURCE_MS),
    ]

    # 浏览器缓存 ---------------------------------------------------------------
    for key, app, base, has_profiles, subs, source in _BROWSER_CACHE_SPECS:
        for sub in subs:
            pattern = base + (r"\*" if has_profiles else "") + "\\" + sub
            rid = f"GREEN-{key.upper()}-{_slug(sub)}"
            rules.append(
                _green(
                    rid,
                    pattern,
                    "browser_cache",
                    f"{app} 缓存：{sub}",
                    f"{app} 的 {sub} 是可重建缓存；清理后首次打开可能变慢。",
                    "浏览器会按需重新下载或重建缓存。建议关闭浏览器后清理。",
                    match="glob_subtree" if has_profiles else "subtree",
                    requires_closed=(app,),
                    source=source,
                )
            )

    # Firefox 缓存 -------------------------------------------------------------
    firefox_base = r"%LOCALAPPDATA%\Mozilla\Firefox\Profiles\*"
    for sub, title in (
        ("cache2", "Firefox 缓存 cache2"),
        ("startupCache", "Firefox 启动缓存 startupCache"),
        ("shader-cache", "Firefox 着色器缓存 shader-cache"),
    ):
        rules.append(
            _green(
                f"GREEN-FIREFOX-{_slug(sub)}",
                firefox_base + "\\" + sub,
                "browser_cache",
                title,
                f"{title} 是可重建缓存。",
                "Firefox 会在需要时重新生成缓存。建议关闭 Firefox 后清理。",
                match="glob_subtree",
                requires_closed=("Firefox",),
                source="Mozilla 官方配置目录说明",
            )
        )

    # Electron 应用缓存 --------------------------------------------------------
    for key, app, base, subs, source in _ELECTRON_CACHE_SPECS:
        for sub in subs:
            rid = f"GREEN-{key.upper()}-{_slug(sub)}"
            rules.append(
                _green(
                    rid,
                    base + "\\" + sub,
                    "electron_cache",
                    f"{app} 缓存：{sub}",
                    f"{app} 的 {sub} 是 Electron/Chromium 可重建缓存。",
                    "应用会按需重建；清理前应先退出应用，避免占用文件被跳过。",
                    match="subtree",
                    requires_closed=(app,),
                    source=source,
                )
            )

    # 崩溃转储与 WER -----------------------------------------------------------
    crash_specs = [
        ("GREEN-CRASHDUMPS", r"%LOCALAPPDATA%\CrashDumps", "crash_dumps", "用户崩溃转储 CrashDumps", "应用崩溃时生成的 .dmp 文件。", "仅用于诊断；删除不影响系统运行。"),
        ("GREEN-MINIDUMP", r"%SystemRoot%\Minidump", "crash_dumps", "Windows Minidump", "系统蓝屏小型转储。", "仅用于诊断；删除不影响系统启动。"),
        ("GREEN-MEMORY-DMP", r"%SystemRoot%\MEMORY.DMP", "crash_dumps", "MEMORY.DMP 完整转储", "系统蓝屏完整内存转储。", "文件可能很大，仅用于诊断；删除不影响系统运行。"),
        ("GREEN-WER-LOCAL-ARCHIVE", r"%LOCALAPPDATA%\Microsoft\Windows\WER\ReportArchive", "crash_dumps", "用户 WER 报告归档", "Windows 错误报告归档。", "可重建；仅用于问题诊断。"),
        ("GREEN-WER-LOCAL-QUEUE", r"%LOCALAPPDATA%\Microsoft\Windows\WER\ReportQueue", "crash_dumps", "用户 WER 报告队列", "Windows 错误报告待上传队列。", "可重建；仅用于问题诊断。"),
        ("GREEN-WER-PROGRAMDATA-ARCHIVE", r"%ProgramData%\Microsoft\Windows\WER\ReportArchive", "crash_dumps", "系统 WER 报告归档", "系统级 Windows 错误报告归档。", "可重建；仅用于问题诊断。"),
        ("GREEN-WER-PROGRAMDATA-QUEUE", r"%ProgramData%\Microsoft\Windows\WER\ReportQueue", "crash_dumps", "系统 WER 报告队列", "系统级 Windows 错误报告队列。", "可重建；仅用于问题诊断。"),
        ("GREEN-LIVEKERNEL", r"%SystemRoot%\LiveKernelReports", "crash_dumps", "LiveKernelReports 转储", "内核实时转储。", "仅用于诊断；删除不影响系统运行。"),
    ]
    for rid, pattern, category, title, explain, why in crash_specs:
        match = "exact" if pattern.endswith("MEMORY.DMP") else "subtree"
        rules.append(_green(rid, pattern, category, title, explain, why, match=match, source=SOURCE_MS))

    # 缩略图 / 图标缓存 --------------------------------------------------------
    explorer = r"%LOCALAPPDATA%\Microsoft\Windows\Explorer"
    rules += [
        _green("GREEN-THUMBCACHE", explorer + r"\thumbcache_*.db", "thumbnail_cache", "缩略图缓存 thumbcache_*.db", "资源管理器缩略图数据库。", "删除后资源管理器会按需重建缩略图。", match="glob", source=SOURCE_MS),
        _green("GREEN-ICONCACHE", explorer + r"\iconcache_*.db", "thumbnail_cache", "图标缓存 iconcache_*.db", "资源管理器图标数据库。", "删除后资源管理器会按需重建图标。", match="glob", source=SOURCE_MS),
    ]

    # 着色器缓存 ---------------------------------------------------------------
    shader_specs = [
        ("GREEN-NVIDIA-DXCACHE", r"%LOCALAPPDATA%\NVIDIA\DXCache", "NVIDIA DXCache 着色器缓存"),
        ("GREEN-NVIDIA-GLCACHE", r"%LOCALAPPDATA%\NVIDIA\GLCache", "NVIDIA GLCache 着色器缓存"),
        ("GREEN-NVIDIA-COMPUTE", r"%LOCALAPPDATA%\NVIDIA\ComputeCache", "NVIDIA ComputeCache 计算缓存"),
        ("GREEN-D3DSCACHE", r"%LOCALAPPDATA%\D3DSCache", "DirectX D3DSCache 着色器缓存"),
        ("GREEN-AMD-DXCACHE", r"%LOCALAPPDATA%\AMD\DxCache", "AMD DxCache 着色器缓存"),
        ("GREEN-AMD-GLCACHE", r"%LOCALAPPDATA%\AMD\GLCache", "AMD GLCache 着色器缓存"),
        ("GREEN-INTEL-SHADER", r"%LOCALAPPDATA%\Intel\ShaderCache", "Intel 着色器缓存"),
    ]
    for rid, pattern, title in shader_specs:
        rules.append(
            _green(
                rid,
                pattern,
                "shader_cache",
                title,
                f"{title}，可由驱动/游戏重新生成。",
                "游戏或应用下次启动可能重新编译着色器，首次加载会变慢，但不会损坏游戏数据。",
                source=SOURCE_NVIDIA,
            )
        )

    # 其他低风险缓存 -----------------------------------------------------------
    rules += [
        _green("GREEN-INETCACHE", r"%LOCALAPPDATA%\Microsoft\Windows\INetCache", "browser_cache", "IE/系统网络缓存 INetCache", "旧版 IE/系统组件的网络缓存。", "可重建；不包含用户文档。", source=SOURCE_MS),
    ]

    # 去重：同一规范化路径只保留第一条；并保证 50–100 条绿规则目标。
    seen: set[str] = set()
    unique: list[Rule] = []
    for rule in rules:
        try:
            key = prepare_pattern(rule.pattern).lower()
        except Exception:
            key = rule.pattern.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(rule)
    return unique


def build_yellow_rules() -> list[Rule]:
    rules: list[Rule] = []

    chrome_ai = [
        ("YELLOW-CHROME-AI-1", r"%LOCALAPPDATA%\Google\Chrome\User Data\OptGuideOnDeviceModel", "Chrome 端侧 AI 模型缓存（OptGuideOnDeviceModel）"),
        ("YELLOW-CHROME-AI-2", r"%LOCALAPPDATA%\Google\Chrome\User Data\optimization_guide_model_store", "Chrome 端侧 AI 模型缓存（optimization_guide_model_store）"),
        ("YELLOW-CHROME-AI-3", r"%LOCALAPPDATA%\Google\Chrome\User Data\*\optimization_guide_model_store", "Chrome 端侧 AI 模型缓存（按配置文件）"),
    ]
    for rid, pattern, title in chrome_ai:
        rules.append(
            _yellow(
                rid,
                pattern,
                "chrome_ai",
                title,
                "Chrome 端侧 AI 模型缓存，体积可达数 GB；删除后 Chrome 可能重新下载。",
                "不是系统缓存，P0 不执行；需要用户逐项确认，并接受重新下载。",
                match="glob_subtree" if "\\*\\" in pattern else "subtree",
                requires_closed=("Google Chrome",),
                source="Chromium optimization guide 目录约定",
            )
        )

    rules += [
        _yellow("YELLOW-VSCODE-CACHEDDATA", r"%APPDATA%\Code\CachedData", "vscode", "VS Code CachedData", "VS Code 扩展宿主缓存，约 1–2 GB。", "需关闭 VS Code 后清理，P0 只定义不执行。", requires_closed=("Visual Studio Code",), source=SOURCE_ELECTRON),
        _yellow("YELLOW-VSCODE-LOGS", r"%APPDATA%\Code\logs", "vscode", "VS Code 日志", "VS Code 运行日志。", "可用于排障；P0 不执行，需用户确认。", requires_closed=("Visual Studio Code",), source=SOURCE_ELECTRON),
        _yellow("YELLOW-VSCODE-CRASHPAD", r"%APPDATA%\Code\Crashpad", "vscode", "VS Code Crashpad 转储", "VS Code 崩溃转储。", "仅用于诊断；P0 不执行。", requires_closed=("Visual Studio Code",), source=SOURCE_ELECTRON),
    ]

    rules += [
        _yellow("YELLOW-WU-DOWNLOAD", r"%SystemRoot%\SoftwareDistribution\Download", "windows_update", "Windows 更新下载缓存", "Windows Update 下载的更新包。", "需停止 Windows Update 服务或使用磁盘清理/DISM 官方流程；P0 不执行。", requires_admin=True, source=SOURCE_MS),
        _yellow("YELLOW-DELIVERY-OPT", r"%SystemRoot%\SoftwareDistribution\DeliveryOptimization", "windows_update", "Delivery Optimization 缓存", "Windows 更新分发缓存。", "建议用官方 Delivery Optimization 清理接口；P0 不执行。", requires_admin=True, source=SOURCE_MS),
        _yellow("YELLOW-DELIVERY-OPT-NET", r"%SystemRoot%\ServiceProfiles\NetworkService\AppData\Local\Microsoft\Windows\DeliveryOptimization", "windows_update", "Delivery Optimization 网络服务缓存", "网络服务账户下的分发缓存。", "建议用官方接口；P0 不执行。", requires_admin=True, source=SOURCE_MS),
        _yellow("YELLOW-WINDOWS-OLD", r"%SystemDrive%\Windows.old", "windows_upgrade", "Windows.old 旧系统", "升级前的旧系统备份，通常 10–20 GB。", "应通过磁盘清理/设置中的官方流程删除，不能直接删目录；P0 不执行。", requires_admin=True, source=SOURCE_MS),
    ]

    package_specs = [
        ("YELLOW-NPM-CACHE", r"%LOCALAPPDATA%\npm-cache", "npm 缓存", "npm 缓存目录。", "优先使用 npm cache clean --force；P0 不执行。"),
        ("YELLOW-PIP-CACHE", r"%LOCALAPPDATA%\pip\Cache", "pip 缓存", "pip 下载与构建缓存。", "优先使用 pip cache purge；P0 不执行。"),
        ("YELLOW-SCOOP-CACHE", r"%USERPROFILE%\scoop\cache", "Scoop 缓存", "Scoop 安装包缓存。", "优先使用 scoop cache rm *；P0 不执行。"),
        ("YELLOW-YARN-CACHE", r"%LOCALAPPDATA%\Yarn\Cache", "Yarn 缓存", "Yarn 包缓存。", "优先使用 yarn cache clean；P0 不执行。"),
        ("YELLOW-PNPM-STORE", r"%LOCALAPPDATA%\pnpm\store", "pnpm 存储", "pnpm 内容寻址存储。", "优先使用 pnpm store prune；P0 不执行。"),
    ]
    for rid, pattern, title, explain, why in package_specs:
        rules.append(_yellow(rid, pattern, "package_manager", title, explain, why, requires_admin=False, source="包管理器官方文档"))

    rules += [
        _yellow("YELLOW-CBS-LOG", r"%SystemRoot%\Logs\CBS", "windows_logs", "CBS 组件服务日志", "组件服务日志，可能较大。", "排障需要；P0 只展示，建议保留最近日志。", requires_admin=True, source=SOURCE_MS),
        _yellow("YELLOW-DISM-LOG", r"%SystemRoot%\Logs\DISM", "windows_logs", "DISM 日志", "DISM 组件清理日志。", "排障需要；P0 只展示。", requires_admin=True, source=SOURCE_MS),
        _yellow("YELLOW-WU-LOG", r"%SystemRoot%\Logs\WindowsUpdate", "windows_logs", "Windows Update 日志", "Windows 更新日志。", "排障需要；P0 只展示。", requires_admin=True, source=SOURCE_MS),
    ]

    # 旧版本残留：只做黄色提示，绝不由 P0 自动勾选。
    rules += [
        _yellow("YELLOW-OLD-APP-LOCAL", r"%LOCALAPPDATA%\Programs\*\app-*", "old_app", "旧版本软件残留（app-x.y.z）", "部分 Electron 更新器会保留 app-旧版本 目录。", "需要逐项确认版本与所属应用；P0 不执行。", match="glob_subtree", source="Electron 更新器目录约定"),
        _yellow("YELLOW-OLD-APP-ROAMING", r"%APPDATA%\*\app-*", "old_app", "旧版本软件残留（Roaming app-x.y.z）", "漫游目录下可能存在的旧版本残留。", "需要逐项确认；P0 不执行。", match="glob_subtree", source="Electron 更新器目录约定"),
    ]

    # P6 扩充：常见桌面应用的缓存/日志只做只读路线，不进入可执行集合。
    rules += [
        _yellow("YELLOW-SPOTIFY-STORAGE", r"%LOCALAPPDATA%\Spotify\Storage", "app_cache", "Spotify 离线与音频缓存", "Spotify 下载的离线歌曲分片与音频缓存。", "不做直接删除；在 Spotify 设置里清理缓存或取消离线下载，避免破坏离线播放。P0 不执行。", requires_closed=("Spotify.exe",), source="Spotify 桌面客户端存储目录约定", official_route="Spotify 设置 → 存储 → 清除缓存"),
    ]

    return rules


def build_operations() -> list[Operation]:
    return [
        Operation(
            id="OP-DISM-COMPONENT-CLEANUP",
            category="windows_component",
            title="DISM 组件清理",
            command="Dism.exe /Online /Cleanup-Image /StartComponentCleanup",
            explain="使用 Windows 官方组件服务清理 WinSxS 中的旧组件，不直接删除 WinSxS。",
            estimated="2–4 GB",
            duration="通常几分钟，最长可到 30 分钟",
            requires_admin=True,
            official_route="DISM /Online /Cleanup-Image /StartComponentCleanup",
            p0_actionable=False,
        ),
        Operation(
            id="OP-DISM-RESETBASE",
            category="windows_component",
            title="DISM ResetBase（更激进）",
            command="Dism.exe /Online /Cleanup-Image /StartComponentCleanup /ResetBase",
            explain="清理后无法卸载已安装更新；P0 只说明，不执行。",
            estimated="额外 1–3 GB",
            duration="15–40 分钟",
            requires_admin=True,
            official_route="DISM /Online /Cleanup-Image /StartComponentCleanup /ResetBase",
            p0_actionable=False,
        ),
        Operation(
            id="OP-WU-CLEANUP",
            category="windows_update",
            title="Windows Update 缓存清理",
            command="cleanmgr /sageset:1 && cleanmgr /sagerun:1",
            explain="通过磁盘清理官方界面选择 Windows Update Cleanup，不直接删 SoftwareDistribution。",
            estimated="1–10 GB",
            duration="5–20 分钟",
            requires_admin=True,
            official_route="cleanmgr /sageset /sagerun",
            p0_actionable=False,
        ),
        Operation(
            id="OP-NPM-CACHE",
            category="package_manager",
            title="npm 缓存清理",
            command="npm cache clean --force",
            explain="使用 npm 官方命令清理缓存。",
            estimated="数百 MB–数 GB",
            duration="1–5 分钟",
            requires_admin=False,
            official_route="npm cache clean --force",
            p0_actionable=False,
        ),
        Operation(
            id="OP-PIP-CACHE",
            category="package_manager",
            title="pip 缓存清理",
            command="python -m pip cache purge",
            explain="使用 pip 官方命令清理下载与构建缓存。",
            estimated="数百 MB–数 GB",
            duration="1–5 分钟",
            requires_admin=False,
            official_route="pip cache purge",
            p0_actionable=False,
        ),
        Operation(
            id="OP-SCOOP-CACHE",
            category="package_manager",
            title="Scoop 缓存清理",
            command="scoop cache rm *",
            explain="使用 Scoop 官方命令清理安装包缓存。",
            estimated="数百 MB",
            duration="1–3 分钟",
            requires_admin=False,
            official_route="scoop cache rm *",
            p0_actionable=False,
        ),
    ]


RED_RULES = build_red_rules()
GREEN_RULES = build_green_rules()
YELLOW_RULES = build_yellow_rules()
OPERATIONS = build_operations()
RULES: list[Rule] = RED_RULES + YELLOW_RULES + GREEN_RULES


def validate_catalog(rules: Iterable[Rule] | None = None) -> list[str]:
    rules = list(RULES if rules is None else rules)
    errors: list[str] = []
    ids: set[str] = set()
    for rule in rules:
        if rule.id in ids:
            errors.append(f"duplicate rule id: {rule.id}")
        ids.add(rule.id)
        if rule.match not in {"exact", "subtree", "glob", "glob_subtree"}:
            errors.append(f"{rule.id}: invalid match kind {rule.match!r}")
        try:
            pattern = prepare_pattern(rule.pattern)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{rule.id}: bad pattern: {exc}")
            continue
        if not (pattern.startswith("\\\\") or (len(pattern) >= 3 and pattern[1] == ":")):
            errors.append(f"{rule.id}: pattern is not absolute: {pattern}")
        if rule.tier == Tier.GREEN and not (rule.deletable and rule.p0_actionable and rule.auto_select):
            errors.append(f"{rule.id}: green rule must be P0-actionable, deletable, auto-select")
        if rule.tier == Tier.RED and rule.deletable:
            errors.append(f"{rule.id}: red rule must not be deletable")
        if rule.tier == Tier.YELLOW and rule.p0_actionable:
            errors.append(f"{rule.id}: yellow rule must not be P0-actionable")

    # A green rule fully under a red rule is unreachable; flag it so the catalog
    # does not advertise a clean that can never happen.
    for green in (r for r in rules if r.tier == Tier.GREEN):
        try:
            gpat = prepare_pattern(green.pattern)
        except Exception:
            continue
        for red in (r for r in rules if r.tier == Tier.RED):
            try:
                rpat = prepare_pattern(red.pattern)
            except Exception:
                continue
            if red.match in ("subtree", "exact") and is_under(gpat, rpat):
                errors.append(f"{green.id}: green rule is under red rule {red.id} ({rpat})")
    return errors


def assert_catalog() -> None:
    errors = validate_catalog()
    if errors:
        raise AssertionError("rule catalog invalid:\n" + "\n".join(errors))
    if not (50 <= len(GREEN_RULES) <= 100):
        raise AssertionError(f"green rule count out of range: {len(GREEN_RULES)}")
