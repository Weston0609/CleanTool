"""Build the P2.4 embeddable-Python portable zip (plan B).

Why this exists
---------------
The PyInstaller one-folder build is convenient but unsigned executables are
frequently flagged by antivirus.  This builder uses the official CPython
embeddable distribution, keeps the Python source readable, and launches via a
.bat file.  It is still a portable directory: no installer, service, driver,
scheduled task, registry write, or admin request.

Output:
  release/CleanTool-<version>-embed-win64/
  release/CleanTool-<version>-embed-win64.zip
  release/CleanTool-<version>-embed-win64.zip.sha256
  release/CleanTool-<version>-embed-win64.embed-build.json

Run:
  python tools/build_embeddable.py
  python tools/build_embeddable.py --python-zip path\\to\\python-3.12.6-embed-amd64.zip

The script only writes below build/ and release/.  It never touches user data.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cleantool.version import TOOL_VERSION  # noqa: E402

PYTHON_VERSION = "3.12.6"
PYTHON_EMBED_NAME = f"python-{PYTHON_VERSION}-embed-amd64.zip"
PYTHON_EMBED_SHA256 = "a86a2e28870967745d255cc597d1e4d19ae79e65e927cdc324baa0256202231c"
PYTHON_EMBED_URL = (
    f"https://www.python.org/ftp/python/{PYTHON_VERSION}/{PYTHON_EMBED_NAME}"
)
BUILD_ROOT = ROOT / "build" / "p2.4-embeddable"
CACHE_DIR = ROOT / "build" / "embeddable-cache"
RELEASE_DIR = ROOT / "release"
STAGE = BUILD_ROOT / "stage"
FINAL_NAME = f"CleanTool-{TOOL_VERSION}-embed-win64"
FINAL_DIR = RELEASE_DIR / FINAL_NAME

RUNTIME_FILES = ("main.py",)
PROJECT_DIRS = ("cleantool", "rules", "schemas")
TOOL_FILES = (
    "tools/run_drill.py",
    "tools/verify_drills.py",
    "tools/machine_label.py",
)
BETA_KIT_FILES = {
    "beta-kit/生成测试文件.bat": "生成测试文件.bat",
    "beta-kit/生成演练报告.bat": "生成演练报告.bat",
    "beta-kit/定位演练文件.bat": "定位演练文件.bat",
    "beta-kit/定位并隔离演练文件.bat": "定位并隔离演练文件.bat",
    "beta-kit/使用说明.txt": "测试工具说明.txt",
}
DOC_FILES = {
    "docs/P2_4_DRILL.md": "DRILL.md",
}
RELEASE_SUPPORT_DOC = "docs/RELEASE_SUPPORT.md"
RELEASE_README_DOC = "docs/RELEASE_README.md"
RELEASE_EXCLUDED_FILES = ("cleantool/test_helper.py",)
RELEASE_FORBIDDEN = (
    "DRILL.md",
    "run-drill.bat",
    "verify-drills.bat",
    "生成测试文件.bat",
    "生成演练报告.bat",
    "定位演练文件.bat",
    "定位并隔离演练文件.bat",
    "测试工具说明.txt",
    "cleantool/test_helper.py",
    "reports",
    "tools",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _print_json(data: object) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        print(text)
    except UnicodeEncodeError:
        print(json.dumps(data, ensure_ascii=True, indent=2))


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def copy_file(source: Path, target: Path) -> None:
    if not source.is_file():
        raise SystemExit(f"missing build input: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def copy_tree(
    source: Path, target: Path, *, extra_ignore: tuple[str, ...] = ()
) -> None:
    if not source.is_dir():
        raise SystemExit(f"missing build input: {source}")
    shutil.copytree(
        source,
        target,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", *extra_ignore),
    )


def ensure_python_zip(explicit: Path | None) -> Path:
    if explicit is not None:
        path = explicit.expanduser().resolve()
        if not path.is_file():
            raise SystemExit(f"python zip not found: {path}")
        return path
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    target = CACHE_DIR / PYTHON_EMBED_NAME
    if target.is_file() and target.stat().st_size > 1_000_000:
        return target
    print(f"downloading {PYTHON_EMBED_URL}", flush=True)
    tmp = target.with_suffix(target.suffix + ".part")
    request = urllib.request.Request(PYTHON_EMBED_URL, headers={"User-Agent": "CleanTool-Build/1"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response, tmp.open("wb") as handle:
            total = int(response.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                done += len(chunk)
                if done % (1024 * 1024) < 256 * 1024:
                    print(f"  {done}/{total} bytes", flush=True)
        os.replace(tmp, target)
    except Exception as exc:  # noqa: BLE001 - build must explain the exact failure
        try:
            tmp.unlink()
        except OSError:
            pass
        raise SystemExit(
            f"cannot download {PYTHON_EMBED_URL}: {exc}; "
            "download the official zip manually and pass --python-zip"
        ) from exc
    return target


def extract_python(python_zip: Path) -> None:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True)
    with zipfile.ZipFile(python_zip) as archive:
        names = archive.namelist()
        if not any(name.endswith("python.exe") for name in names):
            raise SystemExit(f"not a CPython embeddable zip: {python_zip}")
        archive.extractall(STAGE)
    # Remove the sample _pth comment marker only if present; '.' must remain so
    # the source tree at the package root is importable.
    pth = next(STAGE.glob("python*._pth"), None)
    if pth is None:
        raise SystemExit(f"missing python*._pth in {python_zip}")
    lines = pth.read_text(encoding="utf-8").splitlines()
    if "." not in [line.strip() for line in lines]:
        lines.insert(0, ".")
    pth.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def copy_project(support_doc: Path, *, release: bool = False) -> None:
    for name in PROJECT_DIRS:
        copy_tree(ROOT / name, STAGE / name)
    if release:
        for relative in RELEASE_EXCLUDED_FILES:
            target = STAGE / relative
            if target.exists():
                target.unlink()
    for name in RUNTIME_FILES:
        copy_file(ROOT / name, STAGE / name)
    if not release:
        for name in TOOL_FILES:
            copy_file(ROOT / name, STAGE / name)
    copy_file(ROOT / "release" / "p2_allowlist.json", STAGE / "release" / "p2_allowlist.json")
    copy_file(
        ROOT / "release" / "p3_yellow_allowlist.json",
        STAGE / "release" / "p3_yellow_allowlist.json",
    )
    icon_src = ROOT / "assets" / "cleantool.ico"
    if not icon_src.is_file():
        from tools.make_icon import build_ico

        build_ico(icon_src)
    copy_file(icon_src, STAGE / "assets" / "cleantool.ico")
    copy_file(support_doc, STAGE / "SUPPORT.md")
    if release:
        copy_file(ROOT / RELEASE_README_DOC, STAGE / "README.txt")
        acceptance_doc = ROOT / "docs" / "ACCEPTANCE_1.6.0.md"
        if acceptance_doc.is_file():
            copy_file(acceptance_doc, STAGE / "ACCEPTANCE.md")
        acceptance_cmd = ROOT / "build" / "acceptance_1_6_0.cmd"
        if acceptance_cmd.is_file():
            copy_file(acceptance_cmd, STAGE / "acceptance_1_6_0.cmd")
        privacy_doc = ROOT / "docs" / "PRIVACY.md"
        if privacy_doc.is_file():
            copy_file(privacy_doc, STAGE / "PRIVACY.md")
        license_doc = ROOT / "LICENSE"
        if license_doc.is_file():
            copy_file(license_doc, STAGE / "LICENSE")
    else:
        for source, target in DOC_FILES.items():
            copy_file(ROOT / source, STAGE / target)
        (STAGE / "reports" / "drills").mkdir(parents=True, exist_ok=True)
        write_text(
            STAGE / "reports" / "drills" / "README.txt",
            "把每台测试机的演练报告放在这里；三份必须来自不同机器。\n",
        )


def copy_beta_kit() -> None:
    r"""Ship the beta test tools at the package root.

    The test machines must not need a separate beta-kit folder: the report
    wrapper detects run-drill.bat in its own directory, and the test-file
    generator writes to %LOCALAPPDATA%\Temp.  Missing inputs abort the build
    instead of producing a package that silently lacks its test tools.
    """
    for source, target in BETA_KIT_FILES.items():
        copy_file(ROOT / source, STAGE / target)


def _tk_sources() -> dict[str, Path]:
    for base in (Path(sys.base_prefix), Path(sys.prefix)):
        tkinter_dir = base / "Lib" / "tkinter"
        pyd = base / "DLLs" / "_tkinter.pyd"
        tcl_dll = base / "DLLs" / "tcl86t.dll"
        tk_dll = base / "DLLs" / "tk86t.dll"
        zlib_dll = base / "DLLs" / "zlib1.dll"
        tcl_dir = base / "tcl"
        # zlib1.dll is an indirect dependency of the Tcl/Tk DLLs; without it
        # _tkinter.pyd imports but fails with "DLL load failed".
        if all(path.exists() for path in (tkinter_dir, pyd, tcl_dll, tk_dll, zlib_dll, tcl_dir)):
            return {
                "tkinter": tkinter_dir,
                "_tkinter": pyd,
                "tcl86t": tcl_dll,
                "tk86t": tk_dll,
                "zlib1": zlib_dll,
                "tcl": tcl_dir,
            }
    return {}


def install_tk(*, verify: bool = True) -> bool:
    """Copy Tk from the build Python when available.

    The official embeddable zip has no Tkinter.  Tk is optional for the drill
    (CLI only), but including it keeps the package useful for the P2 GUI.  If
    the build Python has no Tk, the package remains CLI-only and says so in
    `packaged.json`.
    """
    sources = _tk_sources()
    if not sources:
        return False
    copy_tree(sources["tkinter"], STAGE / "tkinter")
    for key in ("_tkinter", "tcl86t", "tk86t", "zlib1"):
        copy_file(sources[key], STAGE / sources[key].name)
    # Exclude Tcl build-time nmake helper binaries (e.g. x86_64-w64-mingw32-nmakehlp.exe)
    # that are never needed at runtime by Tkinter.
    copy_tree(sources["tcl"], STAGE / "tcl", extra_ignore=("nmake", "*nmakehlp*.exe"))
    if not verify:
        return True
    result = run_stage(
        [str(STAGE / "python.exe"), "-c", "import tkinter; print('tk', tkinter.TkVersion)"],
        check=False,
    )
    if result.returncode != 0:
        print("Tk copied but import failed; keeping the package CLI-only.", file=sys.stderr)
        print(result.stdout, file=sys.stderr)
        print(result.stderr, file=sys.stderr)
        for path in (STAGE / "tkinter", STAGE / "tcl"):
            if path.exists():
                shutil.rmtree(path)
        for name in ("_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "zlib1.dll"):
            target = STAGE / name
            if target.exists():
                target.unlink()
        return False
    return True


def write_package_marker(
    gui_included: bool, python_zip_sha: str, *, release: bool = False
) -> None:
    marker = {
        "schema": "cleantool.package.v1",
        "kind": "embeddable",
        "release_build": bool(release),
        "test_tools_included": not release,
        "tool_version": TOOL_VERSION,
        "python_version": PYTHON_VERSION,
        "python_embed_sha256": python_zip_sha,
        "gui_included": bool(gui_included),
        "resources": [
            "rules",
            "schemas",
            "release/p2_allowlist.json",
            "release/p3_yellow_allowlist.json",
        ],
        "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "notes": (
            "Presence of this file switches rule loading to fail-closed: a missing "
            "or invalid rules/manifest.json must abort, never fall back."
        ),
    }
    write_text(STAGE / "packaged.json", json.dumps(marker, ensure_ascii=False, indent=2) + "\n")


def _find_csc() -> Path:
    candidates = [
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "Microsoft.NET"
        / "Framework64"
        / "v4.0.30319"
        / "csc.exe",
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "Microsoft.NET"
        / "Framework"
        / "v4.0.30319"
        / "csc.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    found = shutil.which("csc.exe") or shutil.which("csc")
    if found:
        return Path(found)
    raise SystemExit("cannot find Windows .NET csc.exe to compile CleanTool.exe launcher")


def compile_native_launcher(output_exe: Path, icon_path: Path) -> Path:
    """Compile the tiny native Windows GUI launcher (CleanTool.exe) with custom icon."""
    csc = _find_csc()
    src = ROOT / "tools" / "launcher_src.cs"
    if not src.is_file():
        raise SystemExit(f"missing launcher source: {src}")
    src_text = src.read_text(encoding="utf-8")
    expected_prefix = ".".join(TOOL_VERSION.split("-")[0].split(".")[:3]) + "."
    if f'AssemblyVersion("{expected_prefix}' not in src_text or f'AssemblyFileVersion("{expected_prefix}' not in src_text:
        raise SystemExit(
            f"launcher_src.cs AssemblyVersion/AssemblyFileVersion must match TOOL_VERSION ({TOOL_VERSION})"
        )
    output_exe.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(csc),
        "/nologo",
        "/target:winexe",
        "/platform:x64",
        "/optimize+",
        "/utf8output",
        "/r:System.Windows.Forms.dll",
        f"/win32icon:{icon_path}",
        f"/out:{output_exe}",
        str(src),
    ]
    completed = subprocess.run(
        cmd,
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    if completed.returncode != 0 or not output_exe.is_file():
        raise SystemExit(
            f"failed to compile CleanTool.exe (rc={completed.returncode}):\n"
            f"{completed.stdout}\n{completed.stderr}"
        )
    return output_exe


def write_launchers(gui_included: bool, *, release: bool = False) -> None:
    if release:
        # Release builds expose a single clean CleanTool.exe at the package root
        # (no .bat clutter); app_main.py is still copied for compatibility.
        if gui_included:
            copy_file(ROOT / "app_main.py", STAGE / "app_main.py")
        return
    write_text(
        STAGE / "CleanTool.bat",
        "@echo off\r\n"
        "setlocal\r\n"
        "set \"CLEANTOOL_PACKAGED=1\"\r\n"
        "cd /d \"%~dp0\"\r\n"
        "\"%~dp0python.exe\" \"%~dp0main.py\" %*\r\n"
        "exit /b %ERRORLEVEL%\r\n",
    )
    write_text(
        STAGE / "run-drill.bat",
        "@echo off\r\n"
        "setlocal\r\n"
        "set \"CLEANTOOL_PACKAGED=1\"\r\n"
        "cd /d \"%~dp0\"\r\n"
        "\"%~dp0python.exe\" \"%~dp0tools\\run_drill.py\" %*\r\n"
        "exit /b %ERRORLEVEL%\r\n",
    )
    write_text(
        STAGE / "verify-drills.bat",
        "@echo off\r\n"
        "setlocal\r\n"
        "set \"CLEANTOOL_PACKAGED=1\"\r\n"
        "cd /d \"%~dp0\"\r\n"
        "\"%~dp0python.exe\" \"%~dp0tools\\verify_drills.py\" %*\r\n"
        "exit /b %ERRORLEVEL%\r\n",
    )
    if gui_included:
        copy_file(ROOT / "app_main.py", STAGE / "app_main.py")
        write_text(
            STAGE / "启动.bat",
            "@echo off\r\n"
            "setlocal\r\n"
            "set \"CLEANTOOL_PACKAGED=1\"\r\n"
            "cd /d \"%~dp0\"\r\n"
            "\"%~dp0python.exe\" \"%~dp0app_main.py\"\r\n"
            "exit /b %ERRORLEVEL%\r\n",
        )


def build_readme(gui_included: bool) -> str:
    gui_line = (
        "双击“启动.bat”启动图形界面；命令行使用 CleanTool.bat。"
        if gui_included
        else "本包是 CLI/演练包（官方 embeddable 未带 Tkinter），没有图形界面；使用 CleanTool.bat。"
    )
    return rf"""C 盘清理助手 {TOOL_VERSION}（embeddable 便携包）
====================================================

这是官方 CPython {PYTHON_VERSION} embeddable 运行时 + 本工具源码的便携包。
不需要安装 Python，不写安装器/服务/驱动/启动项/计划任务。主程序不提升；只有包含“官方维护”页的版本，会在该页单独通过 UAC 启动 Microsoft 签名的 dism.exe。
{gui_line}

先做三件事
----------
1. 校验 zip 的 SHA256，与 .zip.sha256 一致后再解压。
2. 解压到普通目录（不要放在 C:\Windows、Program Files 或受保护目录）。
3. 打开命令提示符，进入本目录：

    CleanTool.bat --version
    CleanTool.bat selfcheck
    CleanTool.bat diagnostics --log-lines 5

版本应为 cleantool {TOOL_VERSION}；selfcheck 应输出 selfcheck: OK。
diagnostics 默认脱敏，不联网、不包含文件内容。

测试工具（已内置，不需要 beta-kit）
------------------------------------
生成测试文件.bat     生成 27 字节的受控回档演练文件
生成演练报告.bat     自动跑完整演练，并写 reports\\drills\\<计算机名>.json
测试工具说明.txt     两个工具的操作步骤和失败处理

直接双击即可；生成演练报告.bat 会识别自己就在包根，不需要放到上一级。
自动演练只操作合成文件，不碰真实缓存。

三机演练
--------
每台机器使用唯一 label：

    run-drill.bat --label machine-2 --out reports\drills\machine-2.json

三台机器的报告汇总后：

    verify-drills.bat --dir reports\drills --require 3

重要事实
--------
1. 3 天是回档保障窗口（72 小时），不是定时器；到期不会自动删除。
2. 隔离是同盘移动，隔离本身不释放磁盘空间；只有你输入“释放”并确认后才永久删除。
3. 发行可清理集固定为 82 条绿规则；红区/黄区/未知文件没有清理入口。
4. 本包未做代码签名；SmartScreen 可能提示“未知发布者”。不要关闭 Defender 来绕过。
5. 不联网、不上传、不创建计划任务、不自动释放隔离文件。

资源路径安全
------------
包根存在 packaged.json。打包模式下 rules/manifest.json 缺失或损坏会直接
拒绝启动/清理，不会回退到内置规则或别的目录。不要手工删除 rules/、schemas/
或 release/p2_allowlist.json。

日志与数据
----------
日志：%LOCALAPPDATA%\CleanTool\logs（滚动 5 个文件，每个 2 MiB）
索引/缓存/隔离区：%LOCALAPPDATA%\CleanTool
删除程序目录不会自动删除上述数据。

生成时间（UTC）：{datetime.now(timezone.utc).isoformat(timespec="seconds")}
"""


def sanitized_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in ("PYTHONHOME", "PYTHONPATH", "CLEANTOOL_HOME", "CLEANTOOL_PACKAGED"):
        env.pop(key, None)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_stage(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        cwd=str(STAGE),
        env=sanitized_env(),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=180,
    )
    if check and result.returncode != 0:
        raise SystemExit(
            f"command failed ({result.returncode}): {' '.join(command)}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def _find_json_object(text: str, schema: str) -> dict | None:
    decoder = json.JSONDecoder()
    for start in (index for index, char in enumerate(text) if char == "{"):
        try:
            value, _ = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and value.get("schema") == schema:
            return value
    return None


def smoke(gui_included: bool, *, release: bool = False) -> dict:
    python = str(STAGE / "python.exe")
    version = run_stage([python, "main.py", "--version"])
    if TOOL_VERSION not in version.stdout:
        raise SystemExit(f"version smoke failed: {version.stdout!r}")
    selfcheck = run_stage([python, "main.py", "selfcheck"])
    if "selfcheck: OK" not in selfcheck.stdout:
        raise SystemExit(f"selfcheck smoke failed: {selfcheck.stdout!r}")
    diagnostics = run_stage([python, "main.py", "diagnostics", "--log-lines", "2", "--json"])
    payload = _find_json_object(diagnostics.stdout, "cleantool.diagnostics.v1")
    if payload is None:
        raise SystemExit(f"diagnostics smoke failed: {diagnostics.stdout!r}")
    tk_version = ""
    if gui_included:
        tk = run_stage([python, "-c", "import tkinter; print(tkinter.TkVersion)"])
        tk_version = tk.stdout.strip().splitlines()[-1]
    result = {
        "version": version.stdout.strip(),
        "selfcheck": selfcheck.stdout.strip().splitlines()[-1],
        "diagnostics_schema": payload.get("schema"),
        "diagnostics_deleted_anything": payload.get("deleted_anything"),
        "tk_version": tk_version,
    }
    if release:
        present = [name for name in RELEASE_FORBIDDEN if (STAGE / name).exists()]
        if present:
            raise SystemExit(f"release package still contains test material: {present}")
        policy_code = (
            "import json;"
            "from cleantool.p2 import load_policy, default_allowlist_path, inspect_environment;"
            "from cleantool.service import RuleService;"
            "env=inspect_environment({'ok': True, 'issues': [], 'warnings': [], 'details': {'build_smoke': True}});"
            "p=load_policy(RuleService().snapshot(), path=default_allowlist_path(), environment=env);"
            "print(json.dumps(p.status(), ensure_ascii=False))"
        )
        policy_run = run_stage([python, "-c", policy_code])
        policy_payload = _find_json_object(policy_run.stdout, "cleantool.p2.allowlist.v1")
        if policy_payload is None:
            raise SystemExit(f"p2 policy smoke failed: {policy_run.stdout!r}")
        manifest = json.loads((STAGE / "rules" / "manifest.json").read_text(encoding="utf-8"))
        expected_hash = str(manifest.get("rules_hash", ""))
        if policy_payload.get("rules_hash") != expected_hash:
            raise SystemExit(
                "p2 policy rules_hash mismatch: "
                f"{policy_payload.get('rules_hash')!r} != {expected_hash!r}"
            )
        if policy_payload.get("code") == "RULES_CHANGED":
            raise SystemExit(f"p2 policy disabled by RULES_CHANGED: {policy_payload!r}")
        if not policy_payload.get("enabled"):
            raise SystemExit(
                "p2 policy is not enabled on this build machine: "
                f"{policy_payload.get('code')} {policy_payload.get('message')}"
            )
        if int(policy_payload.get("entries", 0)) != 82:
            raise SystemExit(f"p2 policy entries != 82: {policy_payload.get('entries')!r}")
        result["p2_policy"] = {
            "enabled": policy_payload.get("enabled"),
            "code": policy_payload.get("code"),
            "entries": policy_payload.get("entries"),
            "rules_hash": policy_payload.get("rules_hash"),
        }
        yellow_code = (
            "import json;"
            "from cleantool.yellow_cleanup import load_yellow_policy, default_yellow_allowlist_path;"
            "from cleantool.service import RuleService;"
            "p=load_yellow_policy(RuleService().snapshot(), path=default_yellow_allowlist_path());"
            "print(json.dumps(p.status(), ensure_ascii=False))"
        )
        yellow_run = run_stage([python, "-c", yellow_code])
        yellow_payload = _find_json_object(yellow_run.stdout, "cleantool.p3.yellow_allowlist.v1")
        if yellow_payload is None:
            raise SystemExit(f"p3 yellow policy smoke failed: {yellow_run.stdout!r}")
        if not yellow_payload.get("enabled") or int(yellow_payload.get("entries", 0)) != 6:
            raise SystemExit(f"p3 yellow policy invalid: {yellow_payload!r}")
        result["p3_yellow_policy"] = {
            "enabled": yellow_payload.get("enabled"),
            "code": yellow_payload.get("code"),
            "entries": yellow_payload.get("entries"),
            "rules_hash": yellow_payload.get("rules_hash"),
        }
    return result


def strip_pycache(base: Path) -> int:
    """Remove bytecode caches so the package carries no build paths or stale code."""
    removed = 0
    for path in sorted(base.rglob("__pycache__"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir():
            shutil.rmtree(path)
            removed += 1
    for path in list(base.rglob("*.pyc")) + list(base.rglob("*.pyo")):
        if path.is_file():
            path.unlink()
    return removed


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the embeddable P2.4 portable package")
    parser.add_argument("--python-zip", type=Path, default=None, help="offline official embeddable zip")
    parser.add_argument("--no-tk", action="store_true", help="do not copy Tkinter even if available")
    parser.add_argument("--skip-smoke", action="store_true", help="skip post-extract runtime smoke")
    parser.add_argument(
        "--release",
        action="store_true",
        help="build the 1.0.0 release package without drill/test tools",
    )
    parser.add_argument(
        "--support-doc",
        type=Path,
        default=None,
        help="support document copied into the package as SUPPORT.md",
    )
    parser.add_argument(
        "--sign",
        action="store_true",
        help="sign PE/PS1 files inside the release dir before hashing & zipping",
    )
    parser.add_argument("--pfx", type=Path, default=None, help="optional PFX certificate path")
    parser.add_argument("--thumbprint", default="", help="optional cert store SHA1 thumbprint")
    parser.add_argument(
        "--timestamp",
        default="http://timestamp.digicert.com",
        help="RFC-3161 timestamp server URL when --sign is enabled",
    )
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="prepare release dir and compile CleanTool.exe without writing final SHA256SUMS/zip",
    )
    parser.add_argument(
        "--finalize-dir",
        type=Path,
        default=None,
        help="finalize an already prepared (and optionally externally signed) release dir into SHA256SUMS + zip + latest.json",
    )
    parser.add_argument(
        "--require-signed",
        action="store_true",
        help="fail-closed if CleanTool.exe does not carry a valid Authenticode signature during finalization",
    )
    parser.add_argument(
        "--require-signer",
        default="",
        help="fail-closed if CleanTool.exe signer subject does not contain this substring",
    )
    parser.add_argument("--channel", default="stable", choices=["stable", "beta", "canary"])
    parser.add_argument("--download-url", default="", help="optional HTTPS zip URL for latest.json")
    parser.add_argument("--release-page-url", default="", help="optional HTTPS release page URL for latest.json")
    parser.add_argument("--notes", default="", help="optional release notes text for latest.json")
    args = parser.parse_args(argv)

    if args.finalize_dir is not None:
        final_dir = args.finalize_dir.resolve()
        if not final_dir.is_dir():
            print(f"finalize directory not found: {final_dir}", file=sys.stderr)
            return 2
        from tools.sign_release import (
            discover_all_pe_files,
            discover_own_signable_files,
            verify_authenticode,
        )

        own_files = discover_own_signable_files(final_dir)
        if not own_files:
            raise SystemExit(f"missing CleanTool.exe in finalize directory: {final_dir}")
        own_checks = verify_authenticode(own_files)
        own_valid = [c for c in own_checks if c.get("status") == "Valid"]
        signed = len(own_valid) == len(own_files)
        signer_name = own_valid[0].get("signer", "") if own_valid else ""
        if args.require_signed and not signed:
            raise SystemExit(f"CleanTool.exe signature required but invalid: {own_checks}")
        if args.require_signer and (not signed or args.require_signer not in signer_name):
            raise SystemExit(
                f"CleanTool.exe signer mismatch: expected {args.require_signer!r}, got {signer_name!r}"
            )
        all_pe = discover_all_pe_files(final_dir)
        upstream_pe = [p for p in all_pe if p.resolve() not in {o.resolve() for o in own_files}]
        upstream_checks = verify_authenticode(upstream_pe)
        corrupted = [c for c in upstream_checks if c.get("status") not in ("Valid", "NotSigned")]
        if corrupted:
            raise SystemExit(f"corrupted upstream signature(s) detected: {corrupted}")

        signing_note = (
            f"已使用 Authenticode 签名自有启动器 CleanTool.exe（签名者：{signer_name}），上游官方运行时签名保持原样。"
            if signed
            else "开源便携版未附带商业代码签名证书；可通过 SHA256SUMS.txt 校验全部文件完整性。"
        )
        sums = write_sha256sums(final_dir)
        archive = make_zip(final_dir)
        archive_hash = sha256_file(archive)
        sidecar = RELEASE_DIR / f"{archive.name}.sha256"
        write_text(sidecar, f"{archive_hash}  {archive.name}\n")

        from cleantool.updater import build_latest_manifest

        latest_manifest = build_latest_manifest(
            version=TOOL_VERSION,
            package_filename=archive.name,
            package_sha256=archive_hash,
            channel=args.channel,
            download_url=args.download_url,
            release_page_url=args.release_page_url,
            notes=args.notes or f"CleanTool {TOOL_VERSION} 便携发布版",
            signed=signed,
            signer=signer_name,
        )
        latest_path = RELEASE_DIR / "latest.json"
        write_text(latest_path, json.dumps(latest_manifest, ensure_ascii=False, indent=2) + "\n")

        summary = {
            "schema": "cleantool.p2.embed_build.v1",
            "tool_version": TOOL_VERSION,
            "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "python_version": PYTHON_VERSION,
            "python_embed": PYTHON_EMBED_NAME,
            "folder": str(final_dir),
            "zip": str(archive),
            "zip_sha256": archive_hash,
            "sha256sums": str(sums),
            "latest_manifest": str(latest_path),
            "signed": signed,
            "signer": signer_name,
            "signing_note": signing_note,
            "finalized_from_dir": True,
            "deleted_anything": False,
        }
        write_text(
            RELEASE_DIR / f"{FINAL_NAME}.embed-build.json",
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        )
        _print_json(summary)
        return 0

    support_default = RELEASE_SUPPORT_DOC if args.release else "docs/P2_4_SUPPORT.md"
    support_doc = args.support_doc or Path(support_default)
    support_doc = support_doc if support_doc.is_absolute() else ROOT / support_doc
    if not support_doc.is_file():
        print(f"support document not found: {support_doc}", file=sys.stderr)
        return 2

    if os.name != "nt":
        print("This build script targets Windows only.", file=sys.stderr)
        return 2
    python_zip = ensure_python_zip(args.python_zip)
    python_sha = sha256_file(python_zip)
    if args.python_zip is None and python_sha.lower() != PYTHON_EMBED_SHA256:
        raise SystemExit(
            f"python embeddable zip SHA256 mismatch: {python_sha} != {PYTHON_EMBED_SHA256}"
        )
    print(f"embed zip: {python_zip} ({python_zip.stat().st_size} bytes, sha256={python_sha})")
    extract_python(python_zip)
    copy_project(support_doc, release=args.release)
    gui_included = False if args.no_tk else install_tk(verify=not args.skip_smoke)
    write_package_marker(gui_included, python_sha, release=args.release)
    write_launchers(gui_included, release=args.release)
    if not args.release:
        copy_beta_kit()
        write_text(STAGE / "README.txt", build_readme(gui_included))
    if not args.skip_smoke:
        smoke_result = smoke(gui_included, release=args.release)
        print("smoke:", json.dumps(smoke_result, ensure_ascii=False))
    else:
        smoke_result = {"skipped": True}

    removed = strip_pycache(STAGE)
    print(f"stripped __pycache__ dirs: {removed}")
    if FINAL_DIR.exists():
        shutil.rmtree(FINAL_DIR)
    if args.release:
        FINAL_DIR.mkdir(parents=True, exist_ok=True)
        internal_dir = FINAL_DIR / "_internal"
        shutil.move(str(STAGE), str(internal_dir))
        # Promote top-level human docs out of _internal so the root stays clean
        for doc_name in ("README.txt", "SUPPORT.md", "PRIVACY.md", "LICENSE"):
            src_doc = internal_dir / doc_name
            if src_doc.is_file():
                shutil.move(str(src_doc), str(FINAL_DIR / doc_name))
        # Keep internal-only acceptance helpers inside _internal
        exe_path = compile_native_launcher(
            FINAL_DIR / "CleanTool.exe",
            internal_dir / "assets" / "cleantool.ico",
        )
        print(f"compiled native launcher: {exe_path} ({exe_path.stat().st_size} bytes)")
    else:
        shutil.move(str(STAGE), str(FINAL_DIR))

    if args.prepare_only:
        summary = {
            "schema": "cleantool.p2.embed_prepare.v1",
            "tool_version": TOOL_VERSION,
            "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "python_version": PYTHON_VERSION,
            "python_embed": PYTHON_EMBED_NAME,
            "python_embed_sha256": python_sha,
            "gui_included": gui_included,
            "folder": str(FINAL_DIR),
            "launcher_exe": str(FINAL_DIR / "CleanTool.exe"),
            "smoke": smoke_result,
            "prepared_only": True,
            "deleted_anything": False,
        }
        _print_json(summary)
        return 0

    signed = False
    signer_name = ""
    signing_note = "开源便携版未附带商业代码签名证书；可通过 SHA256SUMS.txt 校验全部文件完整性。"
    pfx_path = args.pfx or (
        Path(os.environ["CLEANTOOL_SIGN_PFX"])
        if os.environ.get("CLEANTOOL_SIGN_PFX")
        else None
    )
    thumbprint = args.thumbprint or os.environ.get("CLEANTOOL_SIGN_THUMBPRINT", "")
    if args.sign or pfx_path or thumbprint:
        from tools.sign_release import discover_own_signable_files, sign_files, verify_authenticode

        signable = discover_own_signable_files(FINAL_DIR)
        sign_res = sign_files(
            signable,
            pfx=pfx_path,
            thumbprint=thumbprint or None,
            timestamp_url=args.timestamp,
            release_dir=FINAL_DIR,
        )
        if not sign_res.get("ok"):
            raise SystemExit(f"code signing failed: {sign_res}")
        checks = verify_authenticode(signable)
        valid = [c for c in checks if c.get("status") == "Valid"]
        signed = bool(signable) and len(valid) == len(signable)
        signer_name = valid[0].get("signer", "") if valid else ""
        signing_note = (
            f"已使用 Authenticode 签名自有启动器 CleanTool.exe（签名者：{signer_name}）。"
            if signed
            else "自有启动器 CleanTool.exe 签名未通过校验。"
        )

    sums = write_sha256sums(FINAL_DIR)
    archive = make_zip(FINAL_DIR)
    archive_hash = sha256_file(archive)
    sidecar = RELEASE_DIR / f"{archive.name}.sha256"
    write_text(sidecar, f"{archive_hash}  {archive.name}\n")

    from cleantool.updater import build_latest_manifest

    latest_manifest = build_latest_manifest(
        version=TOOL_VERSION,
        package_filename=archive.name,
        package_sha256=archive_hash,
        channel=args.channel,
        download_url=args.download_url,
        release_page_url=args.release_page_url,
        notes=args.notes or f"CleanTool {TOOL_VERSION} 便携发布版",
        signed=signed,
        signer=signer_name,
    )
    latest_path = RELEASE_DIR / "latest.json"
    write_text(latest_path, json.dumps(latest_manifest, ensure_ascii=False, indent=2) + "\n")

    summary = {
        "schema": "cleantool.p2.embed_build.v1",
        "tool_version": TOOL_VERSION,
        "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python_version": PYTHON_VERSION,
        "python_embed": PYTHON_EMBED_NAME,
        "python_embed_sha256": python_sha,
        "gui_included": gui_included,
        "folder": str(FINAL_DIR),
        "zip": str(archive),
        "zip_sha256": archive_hash,
        "sha256sums": str(sums),
        "latest_manifest": str(latest_path),
        "smoke": smoke_result,
        "signed": signed,
        "signer": signer_name,
        "signing_note": signing_note,
        "deleted_anything": False,
    }
    write_text(
        RELEASE_DIR / f"{FINAL_NAME}.embed-build.json",
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
    )
    _print_json(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
