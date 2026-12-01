"""完整报告（full_report）的只读汇总与显式写盘测试。"""
from __future__ import annotations

import json
import unittest
import uuid
from pathlib import Path

from cleantool import full_report

_TMP = Path("build") / "test-tmp-report"


def _dir() -> Path:
    _TMP.mkdir(parents=True, exist_ok=True)
    path = (Path.cwd() / _TMP / ("t-" + uuid.uuid4().hex[:10])).resolve()
    path.mkdir()
    return path


class _StubService:
    def p4_watermark(self):
        return {
            "schema": "cleantool.p4.watermark.v1",
            "status": "low",
            "drive": "C:\\",
            "total_bytes": 100 * 1024**3,
            "free_bytes": 4 * 1024**3,
            "thresholds": {"low_bytes": 10 * 1024**3, "critical_bytes": 5 * 1024**3},
        }

    def quarantine_summary(self):
        return {
            "schema": "cleantool.quarantine.summary.v1",
            "entries": 3,
            "batches": 2,
            "counts": {"quarantined": 2, "restored": 1, "purged": 0, "aborted": 0},
        }

    def p2_due(self):
        return {"entries": [{"entry_id": "a"}]}

    def p321_status(self):
        return {
            "policy": {"enabled": True, "code": "OK", "entries": 6, "message": "已加载（6 条应用缓存）。"},
            "summary": {"entries": 0, "counts": {"quarantined": 0, "restored": 0}, "bytes_quarantined": 0},
        }

    def p4_snapshots(self, *, limit=5):
        return {"entries": [{"snapshot_id": "s1", "kind": "manual", "generated_at": "2026-11-30T00:00:00Z", "free_bytes": 4 * 1024**3, "label": "x"}]}

    def p324_route_map(self):
        return {"coverage": {"total": 20, "counts": {"read_only_route": 8}}}


class _BrokenService(_StubService):
    def p4_watermark(self):
        raise OSError("disk gone")


class BuildReportTests(unittest.TestCase):
    def test_report_shape(self):
        report = full_report.build_report(_StubService())
        self.assertEqual(report["schema"], "cleantool.report.v1")
        self.assertFalse(report["deleted_anything"])
        self.assertEqual(report["rules"]["total"], 184)
        self.assertEqual(report["watermark"]["status"], "low")
        self.assertEqual(report["p2_due"]["count"], 1)
        self.assertEqual(report["p324_coverage"]["total"], 21)

    def test_section_failure_does_not_break_report(self):
        report = full_report.build_report(_BrokenService())
        self.assertIn("error", report["watermark"])
        self.assertEqual(report["quarantine"]["entries"], 3)

    def test_markdown_has_sections_and_boundary(self):
        text = full_report.render_markdown(full_report.build_report(_StubService()))
        for heading in ("## 1. 容量水位", "## 2. 隔离区", "## 3. 谨慎区策略", "## 4. 最近快照", "## 5. 审计日志尾巴", "## 6. 边界"):
            self.assertIn(heading, text)
        self.assertIn("deleted_anything=false", text)
        self.assertIn("4.0 GB", text)

    def test_write_markdown_and_json(self):
        report = full_report.build_report(_StubService())
        folder = _dir()
        md = full_report.write_report(report, folder / "r.md")
        js = full_report.write_report(report, folder / "r.json")
        self.assertTrue(md.read_text(encoding="utf-8").startswith("# C 盘清理助手"))
        self.assertEqual(json.loads(js.read_text(encoding="utf-8"))["schema"], "cleantool.report.v1")
        self.assertRaises(ValueError, full_report.write_report, report, folder / "r.txt", fmt="pdf")

    def test_unknown_watermark_with_none_thresholds_and_taken_at_render_cleanly(self):
        report = full_report.build_report(_StubService())
        report["watermark"] = {
            "status": "unknown",
            "drive": "C:\\",
            "total_bytes": None,
            "free_bytes": None,
            "thresholds": None,
            "error": "OSError: unreadable",
        }
        report["snapshots"] = [
            {
                "snapshot_id": "s2",
                "kind": "manual",
                "taken_at": "2026-12-01T01:02:03Z",
                "free_bytes": 10 * 1024**3,
                "label": "check",
            }
        ]
        md = full_report.render_markdown(report)
        self.assertIn("2026-12-01T01:02:03Z", md)
        self.assertIn("OSError: unreadable", md)
        self.assertIn("### DO 审计", md)


class TailTests(unittest.TestCase):
    def test_tail_reads_last_lines(self):
        folder = _dir()
        log = folder / "p322.log"
        log.write_text("\n".join(f"line{i}" for i in range(50)) + "\n", encoding="utf-8")
        data = full_report._tail(log, lines=3)
        self.assertTrue(data["exists"])
        self.assertEqual(data["lines"], ["line47", "line48", "line49"])

    def test_missing_log_is_not_an_error(self):
        data = full_report._tail(_dir() / "missing.log")
        self.assertFalse(data["exists"])
        self.assertEqual(data["lines"], [])


if __name__ == "__main__":
    unittest.main()
