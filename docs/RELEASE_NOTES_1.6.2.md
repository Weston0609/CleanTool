## CleanTool 1.6.2 更新说明 / Release Notes

CleanTool `1.6.2` 完整保留 `1.6.1` 全部 11 项安全与恢复修复，并重点完成了**开源合规治理、代码签名安全收口、云端自动化构建与跨语言 Windows 兼容性改进**。

### 主要更新内容 / Highlights

1. **开源许可与项目治理文档补齐**
   - 正式采用 **MIT License**（根目录 [`LICENSE`](https://github.com/Weston0609/CleanTool/blob/main/LICENSE)，并随便携包一并分发，无商业双许可）。
   - 新增 [`README.en.md`](https://github.com/Weston0609/CleanTool/blob/main/README.en.md)（英文主页）、[`CODE_SIGNING.md`](https://github.com/Weston0609/CleanTool/blob/main/CODE_SIGNING.md)（代码签名政策，准备接入 SignPath Foundation 免费开源代码签名）、[`SECURITY.md`](https://github.com/Weston0609/CleanTool/blob/main/SECURITY.md)（安全披露与响应政策），并完善 [`docs/PRIVACY.md`](https://github.com/Weston0609/CleanTool/blob/main/docs/PRIVACY.md)（补充 `user-stash` 说明与英文隐私摘要）。
2. **严格签名范围收口与云端零私钥 CI 流水线**
   - `tools/sign_release.py` 与 `tools/build_embeddable.py` 强制限制**仅允许对自有启动器 `CleanTool.exe` 签名**，严禁对 `_internal/` 中的 Python Software Foundation / Microsoft / 第三方 Tcl 二进制重签；打包时移除构建期冗余辅助文件 `x86_64-w64-mingw32-nmakehlp.exe`，并对齐 `CleanTool.exe` PE 文件版本号为 `1.6.2.0`。
   - `.github/workflows/release.yml` 彻底移除旧版 `.pfx` 私钥方案，升级为 GitHub-hosted `windows-latest` 全自动化三段式构建、两阶段封包（先签后算 `SHA256SUMS.txt` 与 `.zip.sha256`）及去系统 Python `PATH` 干净环境验包流水线，已预留 SignPath 云端 HSM 对接能力。
3. **跨语言与跨环境兼容性修复**
   - 修复英文（`en-US`）Windows 下通过 `WScript.Shell` 创建中文桌面/开始菜单快捷方式失败的问题（`cleantool/shortcuts.py`）。
   - 修复从 PowerShell 7（`pwsh`）环境启动 Windows PowerShell 5.1 验签时因 `PSModulePath` 冲突导致签名状态误报 `Unknown` 的问题（`cleantool/updater.py`、`tools/sign_release.py`）。
   - 修复非中文 Windows 系统下 `pip` 子进程 GBK/GB18030 输出解码异常（`cleantool/p322_pip.py`）。

### 使用与安全提醒 / Usage & Safety Notes

- 下载下方的 `CleanTool-1.6.2-embed-win64.zip` 后，请先核对 SHA-256 校验值，再**完整解压**到普通文件夹（不要删除 `_internal` 目录），双击 **`CleanTool.exe`** 即可使用。
- 本版本目前仍处于 **SignPath Foundation 申请准备阶段**（尚未启用基金会数字签名）；首次运行如遇 Windows SmartScreen「未知发布者」提示，请先核对下方 SHA-256 校验值，并在软件内「设置与说明 → 版本与更新」一键校验全部 1,400+ 个内置文件。
- 升级后不会自动删除或覆盖旧版暂存箱中的已有数据；任何本地文件清理工具都无法保证“绝对安全”，清理前请务必确认目标并做好重要文件备份。
