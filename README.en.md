# CleanTool — Safe, Offline, Recoverable Windows C-Drive Cleaner

[中文说明 (Chinese README)](README.md) | [License (MIT)](LICENSE) | [Code Signing Policy](CODE_SIGNING.md) | [Security Policy](SECURITY.md) | [Privacy Policy](docs/PRIVACY.md)

> **Core Principle: Unknown ≠ Deletable; Unknown = Protected.**  
> CleanTool is a free, open-source, strictly offline Windows desktop utility designed to analyze disk usage and clean verified cache/temporary files with staged rollback and SHA-256 integrity verification.

---

## What CleanTool Does (and Does Not Do)

- **Space Overview (Read-Only)**: Scans C-drive free space, large files, and folder occupancy without modifying, moving, or deleting any file.
- **Verified Cache Cleanup**: Only exposes strictly allowlisted temporary/cache targets, clearly explaining *what each item is*, *what happens if removed*, and *whether removal is safe*.
- **Recoverable Stash (Rollback Box)**: Moves items into an isolated stash with configurable retention (1 / 3 / 7 days), SHA-256 / tree-SHA-256 integrity verification, one-click restore without silent overwrite, and explicit confirmation before permanent deletion. **Expired items are never deleted automatically in the background.**
- **Hard Red-Zone Protection**: Windows system directories, drivers, personal documents/desktop, and parent ancestors of protected directories are blocked across scan, stash, restore, and purge operations. NTFS Junctions and Symlinks (including nested ones) are rejected fail-closed.
- **Offline & Zero Telemetry**: Runs 100% locally. No account, no ads, no analytics, no background service, and no hidden network traffic.

---

## Download & Quick Start

1. Download the verified portable Windows 64-bit archive from [GitHub Releases](https://github.com/Weston0609/CleanTool/releases):
   - Archive: `CleanTool-<version>-embed-win64.zip`
   - Checksum: `CleanTool-<version>-embed-win64.zip.sha256`
2. Verify the archive SHA-256 in PowerShell before extracting:
   ```powershell
   Get-FileHash .\CleanTool-<version>-embed-win64.zip -Algorithm SHA256
   ```
3. Extract the full archive to a regular folder (e.g., `D:\CleanTool`) and double-click **`CleanTool.exe`** (no separate Python installation required; keep the `_internal` folder intact).
4. Optional CLI integrity checks:
   ```powershell
   .\CleanTool.exe --version
   .\CleanTool.exe selfcheck
   .\CleanTool.exe verify-install
   ```

---

## Integrity, SmartScreen & Code Signing

- Every portable release ships with `SHA256SUMS.txt` covering all 1,400+ files inside the package. You can verify package integrity at any time via **Settings → Version & Updates → Verify Package Integrity & Signature** or `CleanTool.exe verify-install`.
- CleanTool is free open-source software and is preparing an application to the [SignPath Foundation](https://signpath.org/) for free open-source code signing of `CleanTool.exe`. See [CODE_SIGNING.md](CODE_SIGNING.md) for scope, verification steps, and governance details.
- While unsigned, Windows SmartScreen may display an "Unknown publisher" notice on first launch; verify the published `.sha256` checksum before proceeding.

---

## Development & Automated Verification

Requirements: Windows 10/11, Python 3.12+ (with Tkinter).

```powershell
# Run rule catalog self-check
python main.py selfcheck

# Run full unit & security regression test suite
python -m unittest discover -s tests
```

Releases are built reproducibly via GitHub Actions ([`.github/workflows/release.yml`](.github/workflows/release.yml)) using the official CPython embeddable runtime (SHA-256 pinned) and the native launcher compiled from [`tools/launcher_src.cs`](tools/launcher_src.cs).

---

## License

Released under the [MIT License](LICENSE). CleanTool contains no proprietary components and no commercial dual-licensing.
