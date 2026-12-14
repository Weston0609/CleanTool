# Code Signing Policy / 代码签名政策

> **Current Status / 当前状态**: **Pending Approval** — CleanTool is preparing to apply for free open-source code signing through the SignPath Foundation. Until approved, official releases remain unsigned and are verified via SHA-256 checksums (`SHA256SUMS.txt` and `.zip.sha256`).

---

## English Policy

### Attribution
Once approved and active:

> Free code signing provided by [SignPath.io](https://signpath.io), certificate by [SignPath Foundation](https://signpath.org).

### Scope of Signed Binaries
- **Own binaries only**: Only CleanTool's own compiled native launcher executable — **`CleanTool.exe`** (compiled from [`tools/launcher_src.cs`](tools/launcher_src.cs)) — is eligible for code signing.
- **No re-signing of third-party binaries**: Bundled upstream components (such as the official CPython embeddable runtime signed by the Python Software Foundation, Microsoft Visual C++ runtime DLLs signed by Microsoft, and third-party Tcl/Tk libraries) are **never** re-signed with CleanTool's or SignPath Foundation's certificate.
- **Trusted automated builds only**: Production signing requests may only originate from official automated builds executed on GitHub-hosted runners in [`Weston0609/CleanTool`](https://github.com/Weston0609/CleanTool) (`.github/workflows/release.yml`) with SignPath origin verification enabled. Local developer builds are never signed with release certificates.
- **Zero private key exposure**: No private keys or `.pfx` files are stored in this repository, GitHub Secrets, or CI runners. All signing keys remain inside SignPath's hardware security modules (HSMs).

### Team Roles and Governance
CleanTool is currently maintained as a solo open-source project. All roles are explicitly accounted for and protected by multi-factor authentication (MFA) on both GitHub and SignPath:

- **Author / Committer**: [`@Weston0609`](https://github.com/Weston0609)
- **Reviewer**: [`@Weston0609`](https://github.com/Weston0609)
- **Approver**: [`@Weston0609`](https://github.com/Weston0609)

Production release signing policies require explicit manual approval by an authorized Approver before any release binary is signed.

### Verification
Every official release package provides two independent integrity layers:
1. **Digital Signature (once SignPath signing is active)**: Right-click `CleanTool.exe` → **Properties** → **Digital Signatures** (expected signer: `SignPath Foundation`, with valid RFC-3161 timestamp), or run:
   ```powershell
   Get-AuthenticodeSignature .\CleanTool.exe
   ```
2. **Full-Package SHA-256 Checksums (always active)**: Compare the downloaded archive against the published `.zip.sha256` file and run `CleanTool.exe verify-install` (or use **Settings → Version & Updates → Verify Package Integrity & Signature** in the GUI) to verify all 1,400+ files listed in `SHA256SUMS.txt`.

### Privacy Policy
CleanTool is an offline-first desktop application that collects no telemetry and transmits no user data. Full details are documented in our [Privacy Policy](docs/PRIVACY.md).

---

## 中文说明

- **当前状态**：待申请审批（Pending Approval）。在正式获批启用前，官方发布包继续提供 `SHA256SUMS.txt` 与 `.zip.sha256` 全量 SHA-256 校验。
- **签名范围红线**：仅对本项目自有源码（[`tools/launcher_src.cs`](tools/launcher_src.cs)）在 GitHub Actions 官方托管环境中编译生成的 **`CleanTool.exe`** 进行 Authenticode 签名；绝不对包内 Python Software Foundation、Microsoft 或第三方 Tcl/Tk 二进制文件进行重签。
- **零私钥托管**：仓库与 CI 均不保存任何 `.pfx` 或私钥文件；签发请求仅来自公开的 GitHub Actions 流水线，并经维护者（`@Weston0609`，已启用 MFA）审核放行。
- **隐私政策**：见 [docs/PRIVACY.md](docs/PRIVACY.md)。
