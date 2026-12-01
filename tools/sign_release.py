"""P5 release signing & Authenticode verification helper.

Supports two explicit modes:
- ``--verify`` (default, read-only): verifies ``SHA256SUMS.txt`` inside a
  release directory and checks ``Get-AuthenticodeSignature`` for every PE/PS1
  file (``.exe``, ``.dll``, ``.pyd``, ``.ps1``). Note: ``.bat``/``.cmd`` files
  cannot be Authenticode-signed on Windows; their integrity is covered by
  ``SHA256SUMS.txt``.
- ``--sign``: invokes Windows SDK ``signtool.exe`` with a caller-supplied PFX
  (``--pfx`` + ``CLEANTOOL_SIGN_PASSWORD`` env) or certificate store thumbprint
  (``--thumbprint``), optionally RFC-3161 timestamped (``--timestamp``), and
  immediately re-verifies signatures.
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
from typing import Any

SIGNABLE_SUFFIXES = frozenset({".exe", ".dll", ".pyd", ".ps1"})


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def discover_signable_files(release_dir: Path) -> list[Path]:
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
        "  [pscustomobject]@{ path=$p; status=[string]$sig.Status; signer=if($sig.SignerCertificate){$sig.SignerCertificate.Subject}else{''} } "
        "}; "
        "$out | ConvertTo-Json -Compress"
    )
    completed = subprocess.run(
        [str(ps), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        input="\n".join(str(f) for f in files),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    raw = (completed.stdout or "").strip()
    if not raw:
        return [{"path": str(f), "status": "CHECK_FAILED", "signer": ""} for f in files]
    parsed = json.loads(raw)
    if isinstance(parsed, dict):
        parsed = [parsed]
    for item in parsed:
        results.append(
            {
                "path": str(item.get("path") or ""),
                "status": str(item.get("status") or "Unknown"),
                "signer": str(item.get("signer") or ""),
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
) -> dict[str, Any]:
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
    parser = argparse.ArgumentParser(description="CleanTool P5 发布包数字签名与验签工具")
    parser.add_argument("release_dir", type=Path, help="已解压的发布目录（含 CleanTool.bat / SHA256SUMS.txt）")
    parser.add_argument("--sign", action="store_true", help="使用 signtool.exe 执行 Authenticode 签名（默认只验签）")
    parser.add_argument("--pfx", type=Path, help="PFX 证书路径（密码通过 CLEANTOOL_SIGN_PASSWORD 传入）")
    parser.add_argument("--thumbprint", help="本机证书存储区 SHA1 指纹")
    parser.add_argument("--timestamp", default="http://timestamp.digicert.com", help="RFC-3161 时间戳服务 URL")
    parser.add_argument("--out", type=Path, help="写出 JSON 验签报告")
    args = parser.parse_args(argv)

    release_dir = args.release_dir.resolve()
    if not release_dir.is_dir():
        print(f"发布目录不存在：{release_dir}", file=sys.stderr)
        return 2
    files = discover_signable_files(release_dir)
    sign_result = None
    if args.sign:
        sign_result = sign_files(
            files,
            pfx=args.pfx,
            thumbprint=args.thumbprint,
            timestamp_url=args.timestamp,
        )
        if not sign_result.get("ok"):
            print(json.dumps(sign_result, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1

    sums = verify_sha256sums(release_dir)
    sigs = verify_authenticode(files)
    valid_count = sum(1 for item in sigs if item.get("status") == "Valid")
    report = {
        "schema": "cleantool.signature.report.v1",
        "checked_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "release_dir": str(release_dir),
        "signable_files": len(files),
        "valid_signatures": valid_count,
        "all_signed_valid": bool(files) and valid_count == len(files),
        "sha256sums": sums,
        "sign_result": sign_result,
        "signatures": sigs,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0 if (not sums["mismatches"] and report["all_signed_valid"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
