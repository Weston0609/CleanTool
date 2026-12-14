"""P5/1.6.2 release signing & Authenticode verification helper.

Strict signing-scope invariant (SignPath Foundation compliance):
- CleanTool MUST ONLY sign its own compiled binary (``CleanTool.exe`` at the
  release root). Third-party upstream binaries inside ``_internal/`` (such as
  Python Software Foundation CPython DLLs, Microsoft VC++ runtime DLLs, or
  Tcl/Tk libraries) MUST NEVER be re-signed.

Supports two explicit modes:
- ``--verify`` (default, read-only): verifies ``SHA256SUMS.txt`` inside a
  release directory and checks ``Get-AuthenticodeSignature`` for ``CleanTool.exe``
  plus read-only audit inspection of upstream PE binaries inside ``_internal/``.
- ``--sign``: invokes Windows SDK ``signtool.exe`` ONLY on CleanTool's own
  ``CleanTool.exe`` with a caller-supplied PFX or certificate thumbprint,
  RFC-3161 timestamped, and immediately re-verifies signatures.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

SIGNABLE_SUFFIXES = frozenset({".exe", ".dll", ".pyd", ".ps1"})
OWN_SIGNABLE_FILENAMES = frozenset({"CleanTool.exe"})


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def is_own_signable_file(path: Path, release_dir: Optional[Path] = None) -> bool:
    """Return True iff *path* is CleanTool's own top-level native binary."""
    if path.name not in OWN_SIGNABLE_FILENAMES:
        return False
    if any(part.lower() == "_internal" for part in path.parts):
        return False
    if release_dir is not None:
        try:
            rel = path.resolve().relative_to(release_dir.resolve())
        except ValueError:
            return False
        if len(rel.parts) != 1 or rel.parts[0] not in OWN_SIGNABLE_FILENAMES:
            return False
    return True


def discover_own_signable_files(release_dir: Path) -> list[Path]:
    """Return ONLY CleanTool's own native executable(s) eligible for signing."""
    root = release_dir.resolve()
    found: list[Path] = []
    for name in sorted(OWN_SIGNABLE_FILENAMES):
        candidate = root / name
        if candidate.is_file() and not candidate.is_symlink():
            found.append(candidate)
    return found


def discover_signable_files(release_dir: Path) -> list[Path]:
    """Strict default: return ONLY CleanTool's own signable binaries."""
    return discover_own_signable_files(release_dir)


def discover_all_pe_files(release_dir: Path) -> list[Path]:
    """Read-only inventory of all PE/PS1 files inside a release directory."""
    found: list[Path] = []
    for item in sorted(release_dir.rglob("*")):
        if item.is_file() and item.suffix.lower() in SIGNABLE_SUFFIXES:
            found.append(item)
    return found


def verify_sha256sums(release_dir: Path) -> dict[str, Any]:
    sums_file = release_dir / "SHA256SUMS.txt"
    if not sums_file.is_file():
        return {"present": False, "checked": 0, "mismatches": ["SHA256SUMS.txt missing"]}
    checked = 0
    mismatches: list[str] = []
    for raw in sums_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            mismatches.append(f"malformed line: {line}")
            continue
        expected, rel = parts[0].lower(), parts[1].lstrip("*").strip()
        target = release_dir / rel
        if not target.is_file():
            mismatches.append(f"missing: {rel}")
            continue
        checked += 1
        actual = _sha256_file(target).lower()
        if actual != expected:
            mismatches.append(f"mismatch: {rel}")
    return {"present": True, "checked": checked, "mismatches": mismatches}


def verify_authenticode(files: list[Path]) -> list[dict[str, Any]]:
    if os.name != "nt" or not files:
        return []
    ps = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not ps.is_file():
        return [{"path": str(f), "status": "POWERSHELL_NOT_FOUND", "signer": ""} for f in files]
    results: list[dict[str, Any]] = []
    # Query in batches via PowerShell using stdin file list to avoid command-line quoting issues.
    script = (
        "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$ErrorActionPreference='SilentlyContinue'; "
        "$paths = @($input); "
        "$out = foreach ($p in $paths) { "
        "  $sig = Get-AuthenticodeSignature -LiteralPath $p; "
        "  [pscustomobject]@{ "
        "    path=$p; "
        "    status=[string]$sig.Status; "
        "    signer=if($sig.SignerCertificate){$sig.SignerCertificate.Subject}else{''}; "
        "    timestamper=if($sig.TimeStamperCertificate){$sig.TimeStamperCertificate.Subject}else{''} "
        "  } "
        "}; "
        "$out | ConvertTo-Json -Compress"
    )
    ps_env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    completed = subprocess.run(
        [str(ps), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        input="\n".join(str(f) for f in files),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=ps_env,
        timeout=120,
        check=False,
    )
    raw = (completed.stdout or "").strip()
    if not raw:
        return [{"path": str(f), "status": "CHECK_FAILED", "signer": "", "timestamper": ""} for f in files]
    parsed = json.loads(raw)
    if isinstance(parsed, dict):
        parsed = [parsed]
    for item in parsed:
        ts = str(item.get("timestamper") or "")
        results.append(
            {
                "path": str(item.get("path") or ""),
                "status": str(item.get("status") or "Unknown"),
                "signer": str(item.get("signer") or ""),
                "timestamper": ts,
                "timestamped": bool(ts),
            }
        )
    return results


def sign_files(
    files: list[Path],
    *,
    pfx: Optional[Path] = None,
    thumbprint: Optional[str] = None,
    timestamp_url: str = "",
    signtool: Optional[str] = None,
    release_dir: Optional[Path] = None,
) -> dict[str, Any]:
    if not files:
        return {"ok": False, "code": "NO_OWN_BINARY", "message": "未找到可签名的自有二进制文件（CleanTool.exe）。"}
    forbidden = [str(f) for f in files if not is_own_signable_file(f, release_dir=release_dir)]
    if forbidden:
        return {
            "ok": False,
            "code": "THIRD_PARTY_BINARY_FORBIDDEN",
            "message": "安全策略拒绝：仅允许签名自有产物 CleanTool.exe，禁止重签第三方或上游二进制文件。",
            "forbidden": forbidden,
        }
    exe = signtool or shutil.which("signtool.exe") or shutil.which("signtool")
    if not exe:
        return {"ok": False, "code": "SIGNTOOL_NOT_FOUND", "message": "未找到 signtool.exe（需安装 Windows SDK）。"}
    if not pfx and not thumbprint:
        return {"ok": False, "code": "CERT_REQUIRED", "message": "必须提供 --pfx 或 --thumbprint。"}
    argv = [str(exe), "sign", "/fd", "SHA256"]
    if pfx:
        argv.extend(["/f", str(pfx)])
        password = os.environ.get("CLEANTOOL_SIGN_PASSWORD", "")
        if password:
            argv.extend(["/p", password])
    else:
        argv.extend(["/sha1", str(thumbprint)])
    if timestamp_url:
        argv.extend(["/tr", timestamp_url, "/td", "SHA256"])
    argv.extend(str(f) for f in files)
    completed = subprocess.run(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    return {
        "ok": completed.returncode == 0,
        "exit_code": completed.returncode,
        "stdout": completed.stdout[-4000:],
        "stderr": completed.stderr[-4000:],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CleanTool 发布包数字签名与验签工具（仅签 CleanTool.exe）")
    parser.add_argument("release_dir", type=Path, help="已解压的发布目录（含 CleanTool.exe / SHA256SUMS.txt）")
    parser.add_argument("--sign", action="store_true", help="使用 signtool.exe 仅对 CleanTool.exe 执行签名（默认只验签）")
    parser.add_argument("--pfx", type=Path, help="PFX 证书路径（密码通过 CLEANTOOL_SIGN_PASSWORD 传入）")
    parser.add_argument("--thumbprint", help="本机证书存储区 SHA1 指纹")
    parser.add_argument("--timestamp", default="http://timestamp.digicert.com", help="RFC-3161 时间戳服务 URL")
    parser.add_argument("--require-signer", default="", help="要求 CleanTool.exe 签名主体包含指定字符串")
    parser.add_argument("--require-timestamp", action="store_true", help="要求 CleanTool.exe 必须带有 RFC-3161 时间戳")
    parser.add_argument("--out", type=Path, help="写出 JSON 验签报告")
    args = parser.parse_args(argv)

    release_dir = args.release_dir.resolve()
    if not release_dir.is_dir():
        print(f"发布目录不存在：{release_dir}", file=sys.stderr)
        return 2
    own_files = discover_own_signable_files(release_dir)
    all_pe = discover_all_pe_files(release_dir)
    upstream_files = [p for p in all_pe if p.resolve() not in {o.resolve() for o in own_files}]

    sign_result = None
    if args.sign:
        sign_result = sign_files(
            own_files,
            pfx=args.pfx,
            thumbprint=args.thumbprint,
            timestamp_url=args.timestamp,
            release_dir=release_dir,
        )
        if not sign_result.get("ok"):
            print(json.dumps(sign_result, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1

    sums = verify_sha256sums(release_dir)
    own_sigs = verify_authenticode(own_files)
    upstream_sigs = verify_authenticode(upstream_files)
    own_valid = sum(1 for item in own_sigs if item.get("status") == "Valid")
    own_signed_valid = bool(own_files) and own_valid == len(own_files)
    if own_signed_valid and args.require_signer:
        own_signed_valid = all(args.require_signer in item.get("signer", "") for item in own_sigs)
    if own_signed_valid and args.require_timestamp:
        own_signed_valid = all(bool(item.get("timestamped")) for item in own_sigs)

    upstream_valid = sum(1 for item in upstream_sigs if item.get("status") == "Valid")
    upstream_invalid = [
        item for item in upstream_sigs if item.get("status") not in ("Valid", "NotSigned")
    ]
    report = {
        "schema": "cleantool.signature.report.v2",
        "checked_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "release_dir": str(release_dir),
        "signable_files": len(own_files),
        "valid_signatures": own_valid,
        "all_signed_valid": own_signed_valid,
        "own_signed_valid": own_signed_valid,
        "upstream_pe_count": len(upstream_files),
        "upstream_valid_signatures": upstream_valid,
        "upstream_corrupted_signatures": len(upstream_invalid),
        "sha256sums": sums,
        "sign_result": sign_result,
        "signatures": own_sigs,
        "upstream_signatures": upstream_sigs,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(text)
    ok = (not sums["mismatches"]) and own_signed_valid and (len(upstream_invalid) == 0)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
