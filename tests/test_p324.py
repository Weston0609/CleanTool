"""P3.4：scoop / yarn / pnpm 官方命令与只读路线页的边界测试。"""
from __future__ import annotations

import json
import subprocess
import unittest
import uuid
from pathlib import Path

_TMP_ROOT = Path("build") / "test-tmp-p324"


def _mkdtemp() -> Path:
    _TMP_ROOT.mkdir(parents=True, exist_ok=True)
    path = (Path.cwd() / _TMP_ROOT / ("t-" + uuid.uuid4().hex[:12])).resolve()
    path.mkdir()
    return path

from cleantool.p324_store import (
    COVERAGE_KINDS,
    coverage,
    coverage_gaps,
    MANAGERS,
    StoreCacheService,
    route_map,
)
from cleantool.yellow_cleanup import YELLOW_RULE_IDS


class _FakeEnv:
    """在临时目录里造一个最小可解析的环境。"""

    def __init__(self, manager: str) -> None:
        self.root = _mkdtemp()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.manager = manager
        self.env = {
            "PATH": str(self.bin),
            "SystemRoot": str(self.root / "Windows"),
            "LOCALAPPDATA": str(self.root / "Local"),
            "APPDATA": str(self.root / "Roaming"),
            "USERPROFILE": str(self.root / "User"),
        }
        (self.root / "Local").mkdir()
        (self.root / "Roaming").mkdir()
        (self.root / "User").mkdir()
        self.node = self.bin / "node.exe"
        self.node.write_bytes(b"MZ")
        self.powershell = self.bin / "powershell.exe"
        self.powershell.write_bytes(b"MZ")
        if manager == "scoop":
            self.script = self.root / "scoop" / "apps" / "scoop" / "current" / "bin" / "scoop.ps1"
        elif manager == "yarn":
            self.script = self.root / "Local" / "Yarn" / "bin" / "yarn.js"
        else:
            self.script = self.root / "Roaming" / "npm" / "node_modules" / "pnpm" / "bin" / "pnpm.mjs"
        self.script.parent.mkdir(parents=True, exist_ok=True)
        self.script.write_text("// fake\n", encoding="utf-8")
        if manager == "scoop":
            self.env["SCOOP"] = str(self.root / "scoop")
        self.env["CLEANTOOL_P324_SCRIPT"] = str(self.script)
        self.env["CLEANTOOL_NODE_EXE"] = str(self.node)
        self.env["CLEANTOOL_POWERSHELL_EXE"] = str(self.powershell)

    def close(self) -> None:
        return None


def _make(manager: str, **kwargs: object) -> tuple[StoreCacheService, _FakeEnv]:
    fake = _FakeEnv(manager)
    kwargs.setdefault("env", fake.env)
    kwargs.setdefault("elevated", lambda: False)
    service = StoreCacheService(manager, **kwargs)  # type: ignore[arg-type]
    return service, fake


class ResolveTests(unittest.TestCase):
    def test_missing_tools_is_unavailable_not_a_guess(self) -> None:
        if True:
            td = str(_mkdtemp())
            env = {"PATH": td, "SystemRoot": td, "LOCALAPPDATA": td, "APPDATA": str(Path(td) / "R")}
            for manager in sorted(MANAGERS):
                service = StoreCacheService(manager, env=env, elevated=lambda: False)
                resolved = service.resolve()
                self.assertFalse(resolved["available"], manager)
                self.assertEqual(resolved["argv"], [], manager)
                planned = service.plan()
                self.assertEqual(planned["status"], "rejected", manager)
                self.assertEqual(planned["code"], "STORE_NOT_AVAILABLE", manager)

    def test_yarn_argv_is_fixed_and_has_no_shell(self) -> None:
        service, fake = _make("yarn")
        try:
            resolved = service.resolve()
            self.assertTrue(resolved["available"])
            self.assertEqual(
                resolved["argv"],
                [str(fake.node), str(fake.script), "cache", "clean"],
            )
        finally:
            fake.close()

    def test_pnpm_argv_is_fixed(self) -> None:
        service, fake = _make("pnpm")
        try:
            resolved = service.resolve()
            self.assertTrue(resolved["available"])
            self.assertEqual(
                resolved["argv"],
                [str(fake.node), str(fake.script), "store", "prune"],
            )
        finally:
            fake.close()

    def test_scoop_uses_powershell_with_quoted_script(self) -> None:
        service, fake = _make("scoop")
        try:
            resolved = service.resolve()
            self.assertTrue(resolved["available"])
            argv = resolved["argv"]
            self.assertEqual(argv[0], str(fake.powershell))
            self.assertEqual(argv[1:5], ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command"])
            self.assertEqual(argv[5], f"& '{fake.script}' cache rm '*'")
        finally:
            fake.close()

    def test_scoop_escapes_single_quotes_in_script_path(self) -> None:
        service, fake = _make("scoop")
        try:
            tricky = fake.root / "O'Brien" / "scoop.ps1"
            tricky.parent.mkdir(parents=True, exist_ok=True)
            tricky.write_text("# fake\n", encoding="utf-8")
            env = dict(fake.env)
            env["CLEANTOOL_P324_SCRIPT"] = str(tricky)
            svc = StoreCacheService("scoop", env=env, elevated=lambda: False)
            resolved = svc.resolve()
            self.assertTrue(resolved["available"])
            expected = str(tricky).replace("'", "''")
            self.assertEqual(resolved["argv"][5], f"& '{expected}' cache rm '*'")
        finally:
            fake.close()

    def test_elevated_process_is_refused(self) -> None:
        service, fake = _make("pnpm", elevated=lambda: True)
        try:
            planned = service.plan()
            self.assertEqual(planned["status"], "rejected")
            self.assertEqual(planned["code"], "ELEVATED")
        finally:
            fake.close()


class CleanTests(unittest.TestCase):
    def test_preview_never_runs_the_runner(self) -> None:
        calls: list[object] = []

        def runner(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append((args, kwargs))
            raise AssertionError("preview must not run")

        service, fake = _make("pnpm", runner=runner)
        try:
            result = service.clean(apply=False, confirmed=False)
            self.assertEqual(result["status"], "planned")
            self.assertEqual(result["code"], "OK")
            self.assertFalse(result["external_command"])
            self.assertFalse(result["applied"])
            self.assertEqual(calls, [])
        finally:
            fake.close()

    def test_apply_without_confirmation_is_rejected_before_launch(self) -> None:
        calls: list[object] = []

        def runner(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append((args, kwargs))
            raise AssertionError("unconfirmed apply must not run")

        service, fake = _make("yarn", runner=runner)
        try:
            result = service.clean(apply=True, confirmed=False)
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "CONFIRMATION_REQUIRED")
            self.assertEqual(calls, [])
        finally:
            fake.close()

    def test_apply_runs_fixed_argv_and_writes_audit_log(self) -> None:
        seen: dict[str, object] = {}

        def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            seen["argv"] = list(argv)
            seen["kwargs"] = kwargs
            return subprocess.CompletedProcess(argv, 0, "Pruned 0 packages\n", "")

        if True:
            td = str(_mkdtemp())
            service, fake = _make("pnpm", runner=runner, state_dir=td)
            try:
                result = service.clean(apply=True, confirmed=True)
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["code"], "OK")
                self.assertTrue(result["external_command"])
                self.assertFalse(result["deleted_anything"])
                self.assertEqual(result["exit_code"], 0)
                self.assertIn("Pruned", result["stdout_tail"])
                self.assertEqual(
                    seen["argv"],
                    [str(fake.node), str(fake.script), "store", "prune"],
                )
                kwargs = seen["kwargs"]
                self.assertIs(kwargs["shell"], False)  # type: ignore[index]
                self.assertNotIn("NODE_OPTIONS", kwargs["env"])  # type: ignore[index]
                self.assertNotIn("NODE_PATH", kwargs["env"])  # type: ignore[index]
                log = Path(td) / "p324.log"
                self.assertTrue(log.is_file())
                payload = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
                self.assertEqual(payload["manager"], "pnpm")
                self.assertFalse(payload["deleted_anything"])
            finally:
                fake.close()

    def test_nonzero_exit_is_reported_once(self) -> None:
        def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(argv, 3, "", "boom\n")

        service, fake = _make("scoop", runner=runner)
        try:
            result = service.clean(apply=True, confirmed=True)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["code"], "EXIT_NONZERO")
            self.assertEqual(result["exit_code"], 3)
            self.assertIn("boom", result["stderr_tail"])
        finally:
            fake.close()

    def test_timeout_is_reported_without_retry(self) -> None:
        calls: list[int] = []

        def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(1)
            raise subprocess.TimeoutExpired(argv, 1)

        service, fake = _make("yarn", runner=runner, timeout_seconds=1)
        try:
            result = service.clean(apply=True, confirmed=True)
            self.assertEqual(result["status"], "timeout")
            self.assertEqual(result["code"], "TIMEOUT")
            self.assertEqual(len(calls), 1)
        finally:
            fake.close()

    def test_launch_failure_is_reported(self) -> None:
        def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            raise OSError("no such file")

        service, fake = _make("pnpm", runner=runner)
        try:
            result = service.clean(apply=True, confirmed=True)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["code"], "LAUNCH_FAILED")
            self.assertFalse(result["deleted_anything"])
        finally:
            fake.close()


class RouteMapTests(unittest.TestCase):
    def test_routes_are_read_only_and_paths_are_expanded(self) -> None:
        if True:
            root = _mkdtemp()
            logs = root / "Windows" / "Logs" / "CBS"
            logs.mkdir(parents=True)
            (logs / "CBS.log").write_text("x" * 100, encoding="utf-8")
            env = {"SystemRoot": str(root / "Windows"), "LOCALAPPDATA": str(root), "APPDATA": str(root)}
            data = route_map(env=env)
            self.assertFalse(data["deleted_anything"])
            self.assertTrue(data["routes"])
            for route in data["routes"]:
                self.assertFalse(route["executable"])
                for item in route["paths"]:
                    self.assertNotIn("%", item["path"])
            cbs = next(
                item
                for route in data["routes"]
                for item in route["paths"]
                if item["path"].endswith("CBS")
            )
            self.assertTrue(cbs["exists"])
            self.assertEqual(cbs["bytes"], 100)
            self.assertEqual(cbs["files"], 1)

    def test_measure_false_skips_tree_walk(self) -> None:
        if True:
            root = _mkdtemp()
            logs = root / "Windows" / "Logs" / "CBS"
            logs.mkdir(parents=True)
            (logs / "CBS.log").write_text("x" * 100, encoding="utf-8")
            env = {"SystemRoot": str(root / "Windows"), "LOCALAPPDATA": str(root), "APPDATA": str(root)}
            data = route_map(env=env, measure=False)
            self.assertFalse(data["measured"])
            self.assertEqual(sum(p["bytes"] for r in data["routes"] for p in r["paths"]), 0)
            cbs = next(
                item
                for route in data["routes"]
                for item in route["paths"]
                if item["path"].endswith("CBS")
            )
            self.assertTrue(cbs["exists"])

    def test_broad_appdata_directories_are_not_measured(self) -> None:
        if True:
            root = _mkdtemp()
            (root / "big.bin").write_bytes(b"x" * 4096)
            env = {"SystemRoot": str(root), "LOCALAPPDATA": str(root), "APPDATA": str(root)}
            data = route_map(env=env)
            broad = next(
                route for route in data["routes"] if "YELLOW-OLD-APP-LOCAL" in route["rules"]
            )
            for item in broad["paths"]:
                self.assertTrue(item["exists"])
                self.assertEqual(item["bytes"], 0)
                self.assertEqual(item["files"], 0)


class P324SourceTests(unittest.TestCase):
    def test_source_has_no_shell_or_direct_delete(self) -> None:
        source = Path("cleantool/p324_store.py").read_text(encoding="utf-8")
        for forbidden in (
            "shell=True",
            "os.remove(",
            "os.unlink(",
            "os.rmdir(",
            "shutil.rmtree(",
            "shutil.move(",
            "os.replace(",
            "DeleteFileW",
            "RemoveDirectoryW",
        ):
            self.assertNotIn(forbidden, source, forbidden)

    def test_tokens_are_fixed_per_manager(self) -> None:
        self.assertEqual(MANAGERS["scoop"]["operation_id"], "SCOOP_CACHE_CLEAN")
        self.assertEqual(MANAGERS["yarn"]["operation_id"], "YARN_CACHE_CLEAN")
        self.assertEqual(MANAGERS["pnpm"]["operation_id"], "PNPM_STORE_PRUNE")
        for manager in MANAGERS:
            self.assertIsInstance(StoreCacheService(manager, elevated=lambda: False), StoreCacheService)

    def test_unknown_manager_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            StoreCacheService("cargo", elevated=lambda: False)


class CoverageTests(unittest.TestCase):
    """20 条黄色规则必须每条都有归属，不允许孤儿。"""

    def _catalog_ids(self):
        payload = json.loads(Path("rules/yellow.json").read_text(encoding="utf-8"))
        return [rule["id"] for rule in payload["rules"]]

    def test_every_catalog_rule_is_covered(self):
        ids = self._catalog_ids()
        self.assertGreaterEqual(len(ids), 20)
        self.assertEqual(len(ids), coverage()["total"])
        self.assertEqual(coverage_gaps(ids), [])

    def test_counts_and_kinds(self):
        data = coverage()
        self.assertEqual(data["schema"], "cleantool.p324.coverage.v1")
        self.assertEqual(data["total"], len(self._catalog_ids()))
        self.assertFalse(data["deleted_anything"])
        self.assertEqual(sum(data["counts"].values()), data["total"])
        for item in data["rules"]:
            self.assertIn(item["kind"], COVERAGE_KINDS)
            self.assertTrue(item["entry"])

    def test_quarantine_rules_are_exactly_the_p321_set(self):
        quarantined = {i["rule_id"] for i in coverage()["rules"] if i["kind"] == "p321_quarantine"}
        self.assertEqual(quarantined, set(YELLOW_RULE_IDS))

    def test_missing_and_unknown_rules_are_reported(self):
        ids = self._catalog_ids()
        self.assertEqual(coverage_gaps(ids[:-1]), [ids[-1]])
        gaps = coverage_gaps(["YELLOW-NOT-A-RULE"])
        self.assertIn("YELLOW-NOT-A-RULE", gaps)
        self.assertEqual(len(gaps), coverage()["total"] + 1)


if __name__ == "__main__":
    unittest.main()

