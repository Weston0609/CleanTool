# Security Policy / 安全政策

## Supported Versions / 支持版本

| Version / 版本 | Supported / 是否受安全支持 | Notes / 说明 |
| --- | --- | --- |
| `1.6.1`+ | Yes / 支持 | Active release with all 11 audit fixes (`H0–H5`, `M1–M5`) / 当前受支持版本 |
| `1.6.0-p4` and earlier | **No / 已停用** | Deprecated due to safety & recoverability issues; binaries withdrawn / 已撤下旧包，请升级至 `1.6.1`+ |

---

## Reporting a Vulnerability / 报告安全漏洞

User data safety and file recoverability are CleanTool's highest priorities. If you discover any security vulnerability, unintended deletion path, symlink/junction traversal issue, race condition, or recovery defect:

1. **Please do NOT open a public GitHub Issue with exploit details** before the issue is assessed and patched.
2. **Preferred channel**: Use GitHub's private vulnerability reporting feature (**Security → Advisories → Report a vulnerability**) at:
   - https://github.com/Weston0609/CleanTool/security/advisories/new
3. Please include:
   - Affected CleanTool version and Windows version
   - Clear reproduction steps (strictly using synthetic temporary test directories — never real user files)
   - Expected vs. actual behavior and any relevant error codes or sanitized diagnostics

### Response Commitment / 响应承诺
- **Acknowledgment**: Within 72 hours.
- **High-risk / data-loss issues**: Immediate public pause advisory and withdrawal of affected release binaries if warranted (as practiced during our `1.6.0-p4` → `1.6.1` security audit response), followed by full regression testing before publishing a patched release.
- **No absolute-safety claims**: No local file cleanup software can guarantee absolute safety. CleanTool follows fail-closed defaults, explicit confirmation for irreversible operations, and strict separation of protected system/user directories ("Red Zone").

---

## Security & Safety Design Principles / 安全设计基线

- **Unknown = Protected**: Unclassified paths and Red Zone system/personal directories are never eligible for cleanup.
- **No reparse-point traversal**: NTFS Junctions, Symlinks, and unsupported reparse points (including nested descendants) are rejected fail-closed during staging, restoration, and permanent deletion.
- **No silent overwrites**: Restoring files never silently overwrites existing files at the destination (`MoveFileExW` without replace flag + cross-process lock).
- **Content integrity**: Staged files and directories record SHA-256 / canonical tree SHA-256 hashes verified before restoration and permanent deletion; legacy entries without hashes are preserved untouched and require explicit user review.
- **Offline by default**: No background telemetry, no silent auto-updater, and no hidden scheduled tasks.
