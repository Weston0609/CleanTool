# 开源免费可信发布、签名与持续更新指南

CleanTool 面向免费开源分发，不要求作者购买商业签名证书即可让用户在任意 Windows 电脑上安全验证和使用；同时也完整预留了 Windows Authenticode 数字签名接入能力。

## 1. 每次发版的构建命令

执行以下命令会自动生成便携文件夹、压缩包、全量文件哈希清单 `SHA256SUMS.txt`、`.zip.sha256` 以及标准更新清单 `release/latest.json`：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python tools\build_embeddable.py --release `
  --download-url "https://github.com/<你的用户名>/<仓库名>/releases/download/v1.6.0-p4/CleanTool-1.6.0-p4-embed-win64.zip" `
  --release-page-url "https://github.com/<你的用户名>/<仓库名>/releases/tag/v1.6.0-p4" `
  --notes "极简 4 区界面，新增版本检查与安装包完整性校验"
```

## 2. 持续更新接口（零服务器成本）

只需把每次构建产出的 `release/latest.json` 托管在任意 HTTPS 静态地址（例如 GitHub Releases 资产链接、GitHub Pages 或仓库 raw 地址），用户在软件内 **「设置与说明 → 版本与更新」** 填入该 `https://.../latest.json` 地址并点击 **「立即检查更新」** 即可：

- **默认绝不后台联网**：仅用户手动点击时发起一次只读 `HTTPS GET`，不上传任何用户路径或设备信息。
- **强制防篡改校验**：下载新版本压缩包时流式校验 `package_sha256`，哈希不匹配自动丢弃临时文件，且绝不静默替换正在运行的程序。
- **离线也可用**：支持直接选择本地 `latest.json` 文件进行离线版本与灰度核验。

## 3. 开源免付费验证与数字签名方案

1. **全量文件 SHA-256 完整性校验（默认内置，零成本）**：
   - 每个便携包内置 `SHA256SUMS.txt`，覆盖全部 1,400+ 个文件。
   - 用户可在软件内点击 **「校验安装包完整性与签名」** 或运行 `CleanTool.bat verify-install`，一键确认程序文件未被二次打包或篡改。
2. **接入免费开源代码签名（可选）**：
   - 开源项目可申请 [SignPath Foundation](https://signpath.org/) 免费开源 Windows 代码签名证书，或使用自己的 `.pfx` / 本机证书指纹。
   - 拿到证书后，打包时只需追加 `--sign --pfx <证书路径>`（密码通过环境变量 `CLEANTOOL_SIGN_PASSWORD` 传入，禁止硬编码进代码）或 `--sign --thumbprint <SHA1指纹>`，构建脚本会自动签名、重算 `SHA256SUMS.txt` 并在 `latest.json` 中标记 `"signed": true`。
3. **独立验签命令**：
   ```powershell
   python tools\sign_release.py release\CleanTool-1.6.0-p4-embed-win64
   ```
