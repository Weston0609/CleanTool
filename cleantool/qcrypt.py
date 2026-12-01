"""Optional Windows EFS encryption for quarantined files.

Encryption is opt-in and only used for files that are already inside the
quarantine root.  EFS is the OS-native, transparent-at-rest mechanism: it keeps
the file readable by the same user while protecting the bytes from other
accounts and from offline access, and it needs no key material of our own.

The tool never treats a missing EFS capability as an error on other paths: it
probes first, records the reason, and refuses to claim encryption when the OS
did not actually set the encrypted attribute.
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from pathlib import Path
from typing import Optional

FILE_ATTRIBUTE_ENCRYPTED = 0x4000

_STATUS_BY_ROOT: dict[str, dict] = {}


def _extended(path: str) -> str:
    text = str(path)
    if os.name != "nt" or not text:
        return text
    if text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def _kernel32():
    import ctypes

    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    dll.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
    dll.GetFileAttributesW.restype = ctypes.c_uint32
    return dll


def _advapi32():
    import ctypes

    # EncryptFileW/DecryptFileW are exported by advapi32, not kernel32.
    dll = ctypes.WinDLL("advapi32", use_last_error=True)
    dll.EncryptFileW.argtypes = [ctypes.c_wchar_p]
    dll.EncryptFileW.restype = ctypes.c_int
    dll.DecryptFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    dll.DecryptFileW.restype = ctypes.c_int
    return dll


def _probe_root() -> Path:
    from .logs import default_data_dir

    return default_data_dir()


def encrypted_attribute(path: str) -> bool:
    """True when the file carries FILE_ATTRIBUTE_ENCRYPTED."""
    if os.name != "nt":
        return False
    try:
        attrs = _kernel32().GetFileAttributesW(_extended(path))
    except Exception:  # noqa: BLE001 - attribute check must never raise
        return False
    return attrs not in (0xFFFFFFFF, -1) and bool(int(attrs) & FILE_ATTRIBUTE_ENCRYPTED)


def encrypt_file(path: str) -> tuple[bool, str]:
    if os.name != "nt":
        return False, "非 Windows 平台不支持 EFS"
    import ctypes

    target = _extended(path)
    try:
        ctypes.set_last_error(0)
        ok = int(_advapi32().EncryptFileW(target))
        err = int(ctypes.get_last_error())
    except Exception as exc:  # noqa: BLE001
        return False, f"EFS 调用失败：{exc}"
    if not ok:
        return False, f"EFS 加密失败（错误码 {err}）"
    if not encrypted_attribute(path):
        return False, "EFS 未设置加密属性"
    return True, ""


def decrypt_file(path: str) -> tuple[bool, str]:
    if os.name != "nt":
        return False, "非 Windows 平台不支持 EFS"
    import ctypes

    target = _extended(path)
    try:
        ctypes.set_last_error(0)
        ok = int(_advapi32().DecryptFileW(target, 0))
        err = int(ctypes.get_last_error())
    except Exception as exc:  # noqa: BLE001
        return False, f"EFS 解密调用失败：{exc}"
    if not ok:
        return False, f"EFS 解密失败（错误码 {err}）"
    return True, ""


def _last_error() -> int:
    import ctypes

    try:
        return int(ctypes.get_last_error())
    except Exception:  # noqa: BLE001
        return 0


def probe(root: Optional[str] = None, *, force: bool = False) -> dict:
    """Report whether EFS can be used inside the quarantine root.

    Writes a temporary zero-byte file, encrypts it, decrypts it, then removes
    it.  The result is cached per volume/root because it costs disk I/O on
    every settings read.
    """
    if os.name != "nt":
        return {"available": False, "reason": "非 Windows 平台", "root": ""}
    base = Path(root or _probe_root())
    probe_dir = base if base.is_dir() else base.parent
    cache_key = os.path.normcase(os.path.splitdrive(str(probe_dir.resolve()))[0] or str(probe_dir))
    if not force and cache_key in _STATUS_BY_ROOT:
        return dict(_STATUS_BY_ROOT[cache_key])
    probe_dir.mkdir(parents=True, exist_ok=True)
    sample = probe_dir / f".efs-probe-{uuid.uuid4().hex[:8]}.tmp"
    try:
        sample.write_bytes(b"")
        ok, message = encrypt_file(str(sample))
        if ok:
            decrypt_file(str(sample))
        status = {
            "available": bool(ok),
            "reason": "" if ok else message,
            "root": str(probe_dir),
        }
    except OSError as exc:
        status = {"available": False, "reason": f"无法写入探测文件：{exc}", "root": str(probe_dir)}
    finally:
        try:
            if sample.exists():
                sample.unlink()
        except OSError:
            pass
    _STATUS_BY_ROOT[cache_key] = status
    return dict(status)


def reset_probe_cache() -> None:
    _STATUS_BY_ROOT.clear()
