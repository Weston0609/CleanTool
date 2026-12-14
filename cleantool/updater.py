"""Manual HTTPS/local update checker & installation integrity verifier (P5).

Privacy & safety boundaries:
- Zero automatic or background network requests. Network access happens ONLY
  when the user explicitly invokes ``check_update`` or ``download_update`` with
  an ``https://`` URL.
- Only ``https://`` remote URLs are permitted (plain ``http://`` is rejected to
  prevent MITM tampering). Local JSON paths are also accepted for offline
  verification.
- Never sends user paths, machine names, or telemetry.
- Downloaded packages are streamed to a temporary file, verified byte-for-byte
  against the manifest ``package_sha256``, and deleted immediately on mismatch.
  Nothing is auto-executed or silently overwritten.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .rollout import (
    ROLLOUT_CHANNELS,
    RolloutError,
    local_seed,
    machine_bucket,
    parse_semver,
)
from .version import TOOL_VERSION

UPDATE_MANIFEST_SCHEMA = "cleantool.update.v1"
UPDATE_CHECK_SCHEMA = "cleantool.update.check.v1"
INTEGRITY_REPORT_SCHEMA = "cleantool.integrity.v1"

MAX_MANIFEST_BYTES = 1024 * 1024  # 1 MiB
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024  # 512 MiB
DEFAULT_TIMEOUT_SECONDS = 15

_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class UpdateError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}


def _is_https_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(str(url or "").strip())
    return parsed.scheme.lower() == "https" and bool(parsed.netloc)


def _validate_optional_https(url: str, field_name: str) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    if not _is_https_url(text):
        raise UpdateError(
            "INSECURE_URL",
            f"{field_name} 必须是 https:// 安全地址（已拒绝不安全协议）。",
        )
    return text


def validate_update_manifest(payload: Any) -> dict[str, Any]:
    """Validate an update manifest (``cleantool.update.v1``) fail-closed."""
    if not isinstance(payload, dict):
        raise UpdateError("BAD_MANIFEST", "更新清单必须是 JSON 对象。")
    if payload.get("schema") != UPDATE_MANIFEST_SCHEMA:
        raise UpdateError(
            "BAD_SCHEMA",
            f"更新清单 schema 必须是 {UPDATE_MANIFEST_SCHEMA}。",
        )
    channel = str(payload.get("channel") or "stable").strip().lower()
    if channel not in ROLLOUT_CHANNELS:
        raise UpdateError(
            "BAD_CHANNEL",
            f"channel 必须是 {', '.join(ROLLOUT_CHANNELS)} 之一。",
        )
    latest_version = str(payload.get("latest_version") or "").strip()
    try:
        parse_semver(latest_version)
    except RolloutError as exc:
        raise UpdateError("BAD_VERSION", exc.message) from exc
    min_version = str(payload.get("min_version") or "0.0.0").strip()
    try:
        parse_semver(min_version)
    except RolloutError as exc:
        raise UpdateError("BAD_VERSION", exc.message) from exc

    raw_pct = payload.get("rollout_percent", 100)
    if isinstance(raw_pct, bool) or not isinstance(raw_pct, int) or not (0 <= raw_pct <= 100):
        raise UpdateError("BAD_ROLLOUT", "rollout_percent 必须是 0..100 的整数。")

    pkg_sha = str(payload.get("package_sha256") or "").strip().lower()
    if not _SHA256_RE.match(pkg_sha):
        raise UpdateError(
            "BAD_HASH",
            "package_sha256 必须是合法的 sha256:<64位小写hex>。",
        )

    download_url = _validate_optional_https(
        str(payload.get("download_url") or ""), "download_url"
    )
    release_page_url = _validate_optional_https(
        str(payload.get("release_page_url") or ""), "release_page_url"
    )
    rulepack_url = _validate_optional_https(
        str(payload.get("rulepack_url") or ""), "rulepack_url"
    )
    rulepack_sha = str(payload.get("rulepack_sha256") or "").strip().lower()
    if rulepack_sha and not _SHA256_RE.match(rulepack_sha):
        raise UpdateError("BAD_HASH", "rulepack_sha256 格式不合法。")

    raw_notes = payload.get("notes", "")
    if isinstance(raw_notes, list):
        notes = "\n".join(str(line).strip() for line in raw_notes if str(line).strip())
    else:
        notes = str(raw_notes or "").strip()

    return {
        "schema": UPDATE_MANIFEST_SCHEMA,
        "channel": channel,
        "latest_version": latest_version,
        "min_version": min_version,
        "published_at": str(payload.get("published_at") or "").strip(),
        "rollout_percent": raw_pct,
        "download_url": download_url,
        "release_page_url": release_page_url,
        "package_filename": str(payload.get("package_filename") or "").strip(),
        "package_sha256": pkg_sha,
        "rulepack_url": rulepack_url,
        "rulepack_sha256": rulepack_sha,
        "signed": bool(payload.get("signed", False)),
        "signer": str(payload.get("signer") or "").strip(),
        "notes": notes,
    }


def _fetch_https_bytes(url: str, *, max_bytes: int, timeout: int) -> bytes:
    if not _is_https_url(url):
        raise UpdateError("INSECURE_URL", "仅允许通过 https:// 地址检查或下载更新。")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"CleanTool/{TOOL_VERSION}",
            "Accept": "application/json, application/octet-stream;q=0.9",
        },
        method="GET",
    )
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            # Guard against HTTPS -> HTTP downgrade redirect.
            final_url = str(getattr(resp, "geturl", lambda: url)() or url)
            if not _is_https_url(final_url):
                raise UpdateError("INSECURE_REDIRECT", "更新服务器重定向到了非 HTTPS 地址，已拒绝。")
            chunks: list[bytes] = []
            total = 0
            while True:
                buf = resp.read(65536)
                if not buf:
                    break
                total += len(buf)
                if total > max_bytes:
                    raise UpdateError("RESPONSE_TOO_LARGE", "更新清单体积超过安全上限，已拒绝。")
                chunks.append(buf)
            return b"".join(chunks)
    except UpdateError:
        raise
    except urllib.error.HTTPError as exc:
        raise UpdateError("HTTP_ERROR", f"服务器返回 HTTP {exc.code}：{exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise UpdateError("NETWORK_ERROR", f"无法连接到更新源：{exc.reason}") from exc
    except OSError as exc:
        raise UpdateError("NETWORK_ERROR", f"网络读取失败：{exc}") from exc


def load_update_manifest(
    source: str,
    *,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    fetcher: Optional[Callable[[str], bytes]] = None,
) -> dict[str, Any]:
    """Load & validate a manifest from an ``https://`` URL or a local file path."""
    target = str(source or "").strip()
    if not target:
        raise UpdateError("NO_UPDATE_SOURCE", "尚未配置更新清单地址（https://.../latest.json）或本地清单文件。")

    parsed = urllib.parse.urlparse(target)
    scheme = parsed.scheme.lower()
    if scheme == "https":
        raw_bytes = (
            fetcher(target)
            if fetcher is not None
            else _fetch_https_bytes(target, max_bytes=MAX_MANIFEST_BYTES, timeout=timeout)
        )
    elif scheme in ("http", "ftp"):
        raise UpdateError("INSECURE_URL", "为防止劫持，只接受 https:// 地址或本地文件，不支持 http://。")
    else:
        path = Path(target)
        try:
            st = path.stat()
        except OSError as exc:
            raise UpdateError("LOCAL_MANIFEST_NOT_FOUND", f"无法读取本地更新清单：{exc}") from exc
        if st.st_size > MAX_MANIFEST_BYTES:
            raise UpdateError("RESPONSE_TOO_LARGE", "本地更新清单超过 1 MiB 上限。")
        try:
            raw_bytes = path.read_bytes()
        except OSError as exc:
            raise UpdateError("LOCAL_MANIFEST_READ_FAILED", f"读取本地更新清单失败：{exc}") from exc

    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError("BAD_JSON", f"更新清单不是合法的 UTF-8 JSON：{exc}") from exc
    return validate_update_manifest(payload)


def check_update(
    source: str,
    *,
    current_version: str = TOOL_VERSION,
    channel: str = "stable",
    seed: Optional[str] = None,
    data_dir: Optional[str | os.PathLike[str]] = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    fetcher: Optional[Callable[[str], bytes]] = None,
) -> dict[str, Any]:
    """Explicit one-shot update check against an HTTPS URL or local manifest file."""
    checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    chosen_channel = str(channel or "stable").strip().lower()
    if chosen_channel not in ROLLOUT_CHANNELS:
        return {
            "schema": UPDATE_CHECK_SCHEMA,
            "ok": False,
            "status": "error",
            "code": "BAD_CHANNEL",
            "message": f"未知更新通道：{chosen_channel}",
            "checked_at": checked_at,
            "current_version": current_version,
            "update_available": False,
            "manifest": None,
            "deleted_anything": False,
        }
    try:
        manifest = load_update_manifest(source, timeout=timeout, fetcher=fetcher)
    except UpdateError as exc:
        return {
            "schema": UPDATE_CHECK_SCHEMA,
            "ok": False,
            "status": "error",
            "code": exc.code,
            "message": exc.message,
            "checked_at": checked_at,
            "current_version": current_version,
            "update_available": False,
            "manifest": None,
            "deleted_anything": False,
        }

    cur_ver = parse_semver(current_version)
    latest_ver = parse_semver(manifest["latest_version"])
    min_ver = parse_semver(manifest["min_version"])
    used_seed = seed if seed is not None else local_seed(data_dir)
    bucket = machine_bucket(
        used_seed, salt=f"{manifest['channel']}:{manifest['latest_version']}"
    )

    update_available = False
    if chosen_channel != manifest["channel"]:
        status, code = "channel_mismatch", "CHANNEL_MISMATCH"
        message = f"该更新清单属于 {manifest['channel']} 通道，与当前选择的 {chosen_channel} 通道不一致。"
    elif cur_ver >= latest_ver:
        status, code = "up_to_date", "UP_TO_DATE"
        message = f"当前已是最新版本（{current_version}）。"
    elif cur_ver < min_ver:
        status, code = "manual_upgrade_required", "BELOW_MIN_VERSION"
        message = (
            f"发现新版本 {manifest['latest_version']}，但当前版本 {current_version} "
            f"低于直升基线 {manifest['min_version']}，请前往发布页下载完整包覆盖。"
        )
        update_available = True
    elif manifest["rollout_percent"] == 0:
        status, code = "paused", "ROLLOUT_PAUSED"
        message = f"新版本 {manifest['latest_version']} 当前已暂停灰度推送。"
    elif bucket >= manifest["rollout_percent"]:
        status, code = "not_in_rollout", "OUTSIDE_ROLLOUT_BUCKET"
        message = (
            f"发现灰度版本 {manifest['latest_version']}（当前推送比例 {manifest['rollout_percent']}%），"
            "本机暂未命中灰度分桶，可等待全量发布后再升级。"
        )
    else:
        status, code = "update_available", "UPDATE_AVAILABLE"
        update_available = True
        message = f"发现新版本 {manifest['latest_version']}（当前 {current_version}）。"

    return {
        "schema": UPDATE_CHECK_SCHEMA,
        "ok": True,
        "status": status,
        "code": code,
        "message": message,
        "checked_at": checked_at,
        "current_version": current_version,
        "latest_version": manifest["latest_version"],
        "channel": chosen_channel,
        "bucket": bucket,
        "update_available": update_available,
        "manifest": manifest,
        "deleted_anything": False,
    }


def _safe_package_filename(manifest: dict[str, Any]) -> str:
    raw = str(manifest.get("package_filename") or "").strip()
    if not raw and manifest.get("download_url"):
        raw = Path(urllib.parse.urlparse(manifest["download_url"]).path).name
    if not raw:
        raw = f"CleanTool-{manifest['latest_version']}-win64.zip"
    clean = Path(raw).name
    if clean in ("", ".", "..") or any(ch in clean for ch in '<>:"/\\|?*'):
        clean = f"CleanTool-{manifest['latest_version']}-win64.zip"
    return clean


def download_update(
    manifest: dict[str, Any],
    dest_dir: str | os.PathLike[str],
    *,
    timeout: int = 60,
    downloader: Optional[Callable[[str], bytes]] = None,
) -> dict[str, Any]:
    """Download an update archive over HTTPS and verify SHA-256 before committing."""
    try:
        clean = validate_update_manifest(manifest)
    except UpdateError as exc:
        return {
            "ok": False,
            "status": "rejected",
            "code": exc.code,
            "message": exc.message,
            "saved_path": "",
            "sha256": "",
            "bytes": 0,
            "deleted_anything": False,
        }

    url = clean["download_url"]
    if not url:
        return {
            "ok": False,
            "status": "rejected",
            "code": "NO_DOWNLOAD_URL",
            "message": "更新清单未提供 download_url，请通过发布页手动下载。",
            "saved_path": "",
            "sha256": "",
            "bytes": 0,
            "deleted_anything": False,
        }

    target_dir = Path(dest_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    final_path = target_dir / _safe_package_filename(clean)
    tmp_path = target_dir / f".{final_path.name}.tmp-{uuid.uuid4().hex[:8]}"

    hasher = hashlib.sha256()
    total = 0
    try:
        if downloader is not None:
            data = downloader(url)
            if len(data) > MAX_DOWNLOAD_BYTES:
                raise UpdateError("RESPONSE_TOO_LARGE", "安装包体积超过安全上限。")
            hasher.update(data)
            total = len(data)
            tmp_path.write_bytes(data)
        else:
            if not _is_https_url(url):
                raise UpdateError("INSECURE_URL", "只允许通过 https:// 下载安装包。")
            req = urllib.request.Request(
                url,
                headers={"User-Agent": f"CleanTool/{TOOL_VERSION}"},
                method="GET",
            )
            ctx = ssl.create_default_context()
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                final_url = str(getattr(resp, "geturl", lambda: url)() or url)
                if not _is_https_url(final_url):
                    raise UpdateError("INSECURE_REDIRECT", "下载重定向到了非 HTTPS 地址，已拒绝。")
                with tmp_path.open("wb") as fh:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_DOWNLOAD_BYTES:
                            raise UpdateError("RESPONSE_TOO_LARGE", "安装包体积超过安全上限。")
                        hasher.update(chunk)
                        fh.write(chunk)
                    fh.flush()
                    os.fsync(fh.fileno())

        actual_sha = "sha256:" + hasher.hexdigest()
        if actual_sha != clean["package_sha256"]:
            raise UpdateError(
                "HASH_MISMATCH",
                f"下载文件校验失败（期望 {clean['package_sha256'][:20]}...，实际 {actual_sha[:20]}...），"
                "已自动丢弃临时文件，请勿使用损坏或被篡改的安装包。",
            )
        os.replace(tmp_path, final_path)
    except Exception as exc:  # noqa: BLE001
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        if isinstance(exc, UpdateError):
            code, msg = exc.code, exc.message
        else:
            code, msg = "DOWNLOAD_FAILED", f"下载安装包失败：{exc}"
        return {
            "ok": False,
            "status": "failed",
            "code": code,
            "message": msg,
            "saved_path": "",
            "sha256": "",
            "bytes": 0,
            "deleted_anything": False,
        }

    return {
        "ok": True,
        "status": "downloaded",
        "code": "OK",
        "message": f"新版本已下载并通过 SHA-256 完整性校验，保存在：{final_path}（请手动解压替换，本工具不会静默自更新）。",
        "saved_path": str(final_path),
        "sha256": actual_sha,
        "bytes": total,
        "deleted_anything": False,
    }


def _sha256_of_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _probe_authenticode_single(target: Path) -> dict[str, str]:
    if os.name != "nt" or not target.is_file():
        return {"status": "NotApplicable", "signer": ""}
    ps = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not ps.is_file():
        return {"status": "Unknown", "signer": ""}
    script = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$ErrorActionPreference='SilentlyContinue'; "
        "$p = [Console]::In.ReadLine(); "
        "$sig = Get-AuthenticodeSignature -LiteralPath $p; "
        "[pscustomobject]@{ status=[string]$sig.Status; signer=if($sig.SignerCertificate){$sig.SignerCertificate.Subject}else{''} } "
        "| ConvertTo-Json -Compress"
    )
    try:
        ps_env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
        completed = subprocess.run(
            [str(ps), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
            input=str(target) + "\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=ps_env,
            timeout=15,
            check=False,
        )
        raw = (completed.stdout or "").strip()
        if not raw:
            return {"status": "Unknown", "signer": ""}
        data = json.loads(raw)
        return {
            "status": str(data.get("status") or "Unknown"),
            "signer": str(data.get("signer") or ""),
        }
    except Exception:  # noqa: BLE001
        return {"status": "Unknown", "signer": ""}


def verify_installation_integrity(
    install_dir: Optional[str | os.PathLike[str]] = None,
) -> dict[str, Any]:
    """Verify SHA256SUMS.txt integrity & optional Authenticode signature."""
    checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    if install_dir is not None:
        base = Path(install_dir).resolve()
    else:
        env_install = os.environ.get("CLEANTOOL_INSTALL_DIR", "").strip()
        env_home = os.environ.get("CLEANTOOL_HOME", "").strip()
        if env_install:
            base = Path(env_install).resolve()
        elif env_home:
            home_path = Path(env_home).resolve()
            if (home_path.parent / "SHA256SUMS.txt").is_file():
                base = home_path.parent
            else:
                base = home_path
        else:
            base = Path(__file__).resolve().parents[1]

    sums_file = base / "SHA256SUMS.txt"
    sums_present = sums_file.is_file()
    checked_files = 0
    mismatches: list[str] = []

    if sums_present:
        for raw in sums_file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            parts = line.split(None, 1)
            if len(parts) != 2:
                mismatches.append(f"格式异常：{line}")
                continue
            expected, rel = parts[0].lower(), parts[1].lstrip("*").strip()
            target = base / rel
            if not target.is_file():
                mismatches.append(f"缺失文件：{rel}")
                continue
            checked_files += 1
            if _sha256_of_file(target).lower() != expected:
                mismatches.append(f"哈希不一致：{rel}")

    # Check Authenticode signature on primary executable if packaged
    probe_target = None
    for candidate in ("CleanTool.exe", "pythonw.exe", "python.exe"):
        p = base / candidate
        if p.is_file():
            probe_target = p
            break
    sig_info = (
        _probe_authenticode_single(probe_target)
        if probe_target is not None
        else {"status": "NotPackaged", "signer": ""}
    )
    sig_status = sig_info["status"]
    signer = sig_info["signer"]
    signed_valid = sig_status == "Valid"

    if sums_present and not mismatches:
        integrity_ok = True
        if signed_valid:
            summary = f"完整可信：已校验 {checked_files} 个文件 SHA-256 全部一致，且数字签名有效（{signer}）。"
        else:
            summary = (
                f"文件完整：已校验 {checked_files} 个文件 SHA-256 全部一致（开源便携版未附带付费数字证书，属正常现象）。"
            )
    elif sums_present and mismatches:
        integrity_ok = False
        summary = f"检测到 {len(mismatches)} 个文件与发布校验清单不一致，建议重新从官方开源仓库下载。"
    else:
        integrity_ok = True
        summary = "当前为源码/开发目录运行（不含发布包 SHA256SUMS.txt 清单）；正式便携包内置完整文件校验。"

    return {
        "schema": INTEGRITY_REPORT_SCHEMA,
        "checked_at": checked_at,
        "tool_version": TOOL_VERSION,
        "install_dir": str(base),
        "sums_present": sums_present,
        "checked_files": checked_files,
        "mismatches": mismatches[:20],
        "mismatch_count": len(mismatches),
        "integrity_ok": integrity_ok,
        "signature_target": str(probe_target) if probe_target else "",
        "signature_status": sig_status,
        "signer": signer,
        "signed_valid": signed_valid,
        "summary": summary,
        "deleted_anything": False,
    }


def build_latest_manifest(
    *,
    version: str,
    package_filename: str,
    package_sha256: str,
    channel: str = "stable",
    download_url: str = "",
    release_page_url: str = "",
    notes: str = "",
    signed: bool = False,
    signer: str = "",
    rollout_percent: int = 100,
) -> dict[str, Any]:
    """Build a canonical ``cleantool.update.v1`` manifest dict for release publishing."""
    sha = package_sha256 if package_sha256.startswith("sha256:") else f"sha256:{package_sha256.lower()}"
    return validate_update_manifest(
        {
            "schema": UPDATE_MANIFEST_SCHEMA,
            "channel": channel,
            "latest_version": version,
            "min_version": "1.0.0",
            "published_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "rollout_percent": int(rollout_percent),
            "package_filename": package_filename,
            "package_sha256": sha,
            "download_url": download_url,
            "release_page_url": release_page_url,
            "signed": bool(signed),
            "signer": signer,
            "notes": notes,
        }
    )
