"""Build the P2.4 portable one-folder zip and SHA256 manifest.

Run:  python tools/build_portable.py
Output:
  release/CleanTool-<version>-win64/          (folder)
  release/CleanTool-<version>-win64.zip       (portable archive)
  release/CleanTool-<version>-win64.zip.sha256

This script only writes below build/ and release/.  It never touches user data.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cleantool.version import TOOL_VERSION  # noqa: E402

BUILD_ROOT = ROOT / "build" / "p2.4-portable"
RELEASE_DIR = ROOT / "release"
DIST_DIR = BUILD_ROOT / "dist"
WORK_DIR = BUILD_ROOT / "work"
SPEC_DIR = BUILD_ROOT / "spec"
FINAL_NAME = f"CleanTool-{TOOL_VERSION}-win64"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def build_readme() -> str:
    return rf"""C 盘清理助手 {TOOL_VERSION}（P2.4 便携版）
================================================

这是免安装的 one-folder 便携包。解压后双击 CleanTool.exe 启动 GUI；
带参数时同一个 exe 也可当 CLI 使用（例如 CleanTool.exe --version）。

重要事实
--------
1. 3 天是回档保障窗口（72 小时），不是定时器；到期不会自动删除。
2. 隔离是同盘移动，隔离本身不释放磁盘空间；只有你输入“释放”并确认后才永久删除。
3. 发行可清理集固定为 82 条绿规则；红区/黄区/未知文件没有清理入口。
4. 本构建未做代码签名，SmartScreen 可能提示“未知发布者”；请先校验 SHA256。
5. 不联网、不上传、不请求管理员权限、不创建计划任务/服务/驱动/启动项。

校验
----
同目录 SHA256SUMS.txt 列出每个文件的哈希。PowerShell：
  Get-FileHash .\CleanTool.exe -Algorithm SHA256
与 SHA256SUMS.txt 中对应行比对；不一致不要运行。

日志与数据
----------
日志：%LOCALAPPDATA%\CleanTool\logs（滚动 5 个文件，每个 2 MiB）
索引/缓存/隔离区：%LOCALAPPDATA%\CleanTool
删除程序目录不会自动删除上述数据；退出程序也不会自动释放隔离文件。

支持
----
完整说明见 SUPPORT.md。出现“未确认就删除”“自动释放”“红/黄/未知可勾选”
等任一情况，请立即停止并反馈。

生成时间（UTC）：{datetime.now(timezone.utc).isoformat(timespec="seconds")}
"""


def write_sha256sums(base: Path) -> Path:
    lines = []
    for path in sorted(base.rglob("*")):
        if path.is_file() and path.name != "SHA256SUMS.txt":
            lines.append(f"{sha256_file(path)}  {path.relative_to(base).as_posix()}")
    target = base / "SHA256SUMS.txt"
    write_text(target, "\n".join(lines) + "\n")
    return target


def make_zip(base: Path) -> Path:
    target = RELEASE_DIR / f"{FINAL_NAME}.zip"
    if target.exists():
        target.unlink()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(base.rglob("*")):
            if path.is_file():
                archive.write(path, arcname=(Path(FINAL_NAME) / path.relative_to(base)).as_posix())
    return target


def main() -> int:
    if os.name != "nt":
        print("This build script targets Windows only.", file=sys.stderr)
        return 2
    if BUILD_ROOT.exists():
        shutil.rmtree(BUILD_ROOT)
    DIST_DIR.mkdir(parents=True)
    SPEC_DIR.mkdir(parents=True)
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    final_dir = RELEASE_DIR / FINAL_NAME
    if final_dir.exists():
        shutil.rmtree(final_dir)

    # Runtime data only. Support text is copied next to the executable; internal
    # design docs stay out of the public archive.
    add_data = [
        ("rules", "rules"),
        ("schemas", "schemas"),
        ("release/p2_allowlist.json", "release"),
    ]
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--console",
        "--name",
        "CleanTool",
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(WORK_DIR),
        "--specpath",
        str(SPEC_DIR),
    ]
    for source, destination in add_data:
        command.extend(["--add-data", f"{ROOT / source};{destination}"])
    command.append(str(ROOT / "app_main.py"))

    print("Running:", " ".join(command))
    subprocess.run(command, cwd=str(ROOT), check=True)

    built = DIST_DIR / "CleanTool"
    if not built.is_dir():
        raise SystemExit(f"PyInstaller output missing: {built}")
    shutil.move(str(built), str(final_dir))

    # Ship the human support document next to the executable, plus a short readme.
    support_source = ROOT / "docs" / "P2_4_SUPPORT.md"
    if not support_source.is_file():
        raise SystemExit(f"missing support document: {support_source}")
    shutil.copy2(support_source, final_dir / "SUPPORT.md")
    write_text(final_dir / "README.txt", build_readme())

    sums = write_sha256sums(final_dir)
    archive = make_zip(final_dir)
    archive_hash = sha256_file(archive)
    sidecar = RELEASE_DIR / f"{archive.name}.sha256"
    write_text(sidecar, f"{archive_hash}  {archive.name}\n")

    summary = {
        "schema": "cleantool.p2.build.v1",
        "tool_version": TOOL_VERSION,
        "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python": sys.version.split()[0],
        "folder": str(final_dir),
        "zip": str(archive),
        "zip_sha256": archive_hash,
        "sha256sums": str(sums),
        "signed": False,
        "signing_note": "No code-signing certificate was available in this build environment.",
        "deleted_anything": False,
    }
    write_text(RELEASE_DIR / f"{FINAL_NAME}.build.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
