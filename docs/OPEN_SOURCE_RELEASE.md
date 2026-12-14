# 开源免费可信发布、签名与持续更新指南

CleanTool 面向免费开源分发，不要求作者购买商业签名证书即可让用户在任意 Windows 电脑上安全验证和使用；同时也完整预留了 Windows Authenticode 数字签名接入能力。

## 1. 每次发版的构建命令

执行以下命令会自动生成便携文件夹、压缩包、全量文件哈希清单 `SHA256SUMS.txt`、`.zip.sha256` 以及标准更新清单 `release/latest.json`：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python tools\build_embeddable.py --release `
  --download-url "https://github.com/Weston0609/CleanTool/releases/download/release-1.6.2/CleanTool-1.6.2-embed-win64.zip" `
  --release-page-url "https://github.com/Weston0609/CleanTool/releases/tag/release-1.6.2" `
  --notes "CleanTool 1.6.2 开源便携版（MIT 许可，完善签名准备与云端 CI 构建）"
```

两阶段构建（供 GitHub Actions + SignPath 云端 HSM 签名流水线使用）：

```powershell
# 阶段 1：构建未签名目录与 CleanTool.exe（暂不生成最终 SHA256SUMS.txt 与 ZIP）
python tools\build_embeddable.py --release --prepare-only

# （此处由 SignPath 云端 HSM 仅对 CleanTool.exe 签名并做双重验签）

# 阶段 2：在签名与验签通过后，重算 SHA256SUMS.txt、生成最终 ZIP、.zip.sha256 与 latest.json
python tools\build_embeddable.py --release --finalize-dir release\CleanTool-1.6.2-embed-win64
```

## 2. 持续更新接口（零服务器成本）

只需把每次构建产出的 `release/latest.json` 托管在任意 HTTPS 静态地址（例如 GitHub Releases 资产链接、GitHub Pages 或仓库 raw 地址），用户在软件内 **「设置与说明 → 版本与更新」** 填入该 `https://.../latest.json` 地址并点击 **「立即检查更新」** 即可：

- **默认绝不后台联网**：仅用户手动点击时发起一次只读 `HTTPS GET`，不上传任何用户路径或设备信息。
- **强制防篡改校验**：下载新版本压缩包时流式校验 `package_sha256`，哈希不匹配自动丢弃临时文件，且绝不静默替换正在运行的程序。
- **离线也可用**：支持直接选择本地 `latest.json` 文件进行离线版本与灰度核验。

## 3. 开源免付费验证与数字签名方案（严守只签自有二进制红线）

1. **全量文件 SHA-256 完整性校验（默认内置，零成本）**：
   - 每个便携包内置 `SHA256SUMS.txt`，覆盖全部 1,400+ 个文件。
   - 用户可在软件内点击 **「校验安装包完整性与签名」** 或运行 `CleanTool.exe verify-install`，一键确认程序文件未被二次打包或篡改。
2. **接入 SignPath Foundation 免费开源代码签名（零私钥托管）**：
   - 详见仓库根目录 [CODE_SIGNING.md](../CODE_SIGNING.md)。
   - **严格签名范围**：仅对本项目自有源码编译生成的 **`CleanTool.exe`** 进行 Authenticode 签名；绝不对 `_internal/` 中的 CPython 官方运行时（Python Software Foundation 签名）、Microsoft VC++ 运行库（Microsoft 签名）或第三方 Tcl/Tk DLL 重签。
   - **零私钥原则**：仓库与 CI 均不存储 `.pfx` 或私钥文件；正式签名通过 GitHub Actions + `signpath/github-action-submit-signing-request@v3` 提交至 SignPath 云端 HSM 完成，并在签名后强制重新生成 `SHA256SUMS.txt` 与最终 `.zip.sha256`。
3. **独立验签命令**：
   ```powershell
   python tools\sign_release.py release\CleanTool-1.6.2-embed-win64
   ```
