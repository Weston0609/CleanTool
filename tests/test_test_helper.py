from __future__ import annotations

import os
import unittest
from pathlib import Path

from cleantool.test_helper import drill_path, find_record, plan_summary


class FakeService:
    def __init__(self, items: list[dict]) -> None:
        self.items = items
        self.calls: list[dict] = []

    def p2_candidates(self, **kwargs):
        self.calls.append(kwargs)
        offset = int(kwargs.get("offset", 0))
        limit = int(kwargs.get("limit", 200))
        return {"items": self.items[offset : offset + limit]}


class TestHelperTests(unittest.TestCase):
    def test_drill_path_requires_environment(self) -> None:
        self.assertIsNone(drill_path("", "PC"))
        self.assertIsNone(drill_path("C:/Users/u/AppData/Local", ""))
        path = drill_path("C:/Users/u/AppData/Local", "PC")
        self.assertEqual(path, Path("C:/Users/u/AppData/Local/Temp/CleanTool-beta-drill-PC.txt"))

    def test_find_record_pages_until_exact_path(self) -> None:
        target = Path("C:/Users/u/AppData/Local/Temp/CleanTool-beta-drill-PC.txt")
        items = [{"record_id": i, "path": f"C:/Users/u/AppData/Local/Temp/other-{i}.tmp"} for i in range(3)]
        items.append({"record_id": 9, "path": "C:\\Users\\u\\AppData\\Local\\Temp\\CleanTool-beta-drill-PC.txt"})
        service = FakeService(items)
        index, row = find_record(service, target, page_size=2)
        self.assertEqual(index, 3)
        self.assertEqual(row["record_id"], 9)
        self.assertEqual([call["offset"] for call in service.calls], [0, 2])

    def test_find_record_rejects_missing_file(self) -> None:
        service = FakeService([{"record_id": 1, "path": "C:/other.txt"}])
        with self.assertRaises(LookupError):
            find_record(service, Path("C:/Users/u/AppData/Local/Temp/CleanTool-beta-drill-PC.txt"), page_size=1)

    def test_plan_summary_never_claims_a_move(self) -> None:
        text = plan_summary({"status": "planned", "plan_id": "p1", "summary": {"count": 1, "bytes": 27}, "items": [{"record_id": 41, "path": "C:/x.txt"}]})
        self.assertIn("plan_id=p1", text)
        self.assertIn("尚未移动", text)
        self.assertNotIn("已删除", text)

    def test_plan_summary_reports_rejection(self) -> None:
        text = plan_summary({"status": "rejected", "code": "STALE", "message": "changed"})
        self.assertIn("计划未生成", text)
        self.assertIn("STALE", text)


if __name__ == "__main__":
    unittest.main()
