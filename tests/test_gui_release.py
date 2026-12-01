from __future__ import annotations

import unittest
from datetime import timedelta, timezone

from cleantool.gui import (
    format_release_time,
    release_completion_text,
    release_hint_text,
    release_schedule,
    release_schedule_for_result,
    release_time_text,
)

UTC8 = timezone(timedelta(hours=8))


def _entry(**overrides):
    data = {
        "entry_id": "e1",
        "status": "quarantined",
        "exists": True,
        "can_purge": False,
        "size": 1024,
        "purge_after_utc": "2026-11-27T08:30:00+00:00",
    }
    data.update(overrides)
    return data


class ReleaseTimeTextTests(unittest.TestCase):
    def test_empty_moved_at_shows_no_date_and_no_estimate(self) -> None:
        text = release_time_text(_entry(purge_after_utc=""))
        self.assertEqual(text, "保障期未知，可恢复，不可释放")
        self.assertNotRegex(text, r"\d{4}-\d{2}-\d{2}")

    def test_invalid_moved_at_shows_no_date_and_no_estimate(self) -> None:
        text = release_time_text(_entry(purge_after_utc="not-a-date"))
        self.assertEqual(text, "保障期未知，可恢复，不可释放")
        self.assertNotRegex(text, r"\d{4}-\d{2}-\d{2}")

    def test_naive_timestamp_is_treated_as_unknown(self) -> None:
        text = release_time_text(_entry(purge_after_utc="2026-11-27T08:30:00"))
        self.assertEqual(text, "保障期未知，可恢复，不可释放")

    def test_utc_to_local_crosses_date_boundary(self) -> None:
        text = format_release_time(
            "2026-11-24T16:30:00+00:00", local_zone=UTC8
        )
        self.assertEqual(text, "2026-11-25 00:30")

    def test_due_state_comes_from_can_purge_flag(self) -> None:
        text = release_time_text(
            _entry(
                purge_after_utc="2099-01-01T00:00:00+00:00",
                can_purge=True,
            )
        )
        self.assertEqual(text, "已可释放")

    def test_past_timestamp_without_can_purge_is_not_called_due(self) -> None:
        text = release_time_text(
            _entry(
                purge_after_utc="2000-01-01T00:00:00+00:00",
                can_purge=False,
            ),
            local_zone=UTC8,
        )
        self.assertEqual(text, "2000-01-01 08:00")

    def test_missing_file_needs_review_not_a_release_time(self) -> None:
        text = release_time_text(_entry(exists=False, can_purge=False))
        self.assertEqual(text, "文件缺失，需复核")


class ReleaseScheduleTests(unittest.TestCase):
    def test_empty_quarantine_has_no_release_time(self) -> None:
        schedule = release_schedule([])
        self.assertIsNone(schedule["earliest"])
        self.assertIsNone(schedule["all"])
        self.assertEqual(schedule["releaseable"], 0)
        self.assertIn("暂无可释放时间", release_hint_text(schedule))

    def test_all_due(self) -> None:
        schedule = release_schedule(
            [_entry(can_purge=True), _entry(entry_id="e2", can_purge=True)]
        )
        self.assertEqual(schedule["earliest"], "已可释放")
        self.assertEqual(schedule["all"], "已可释放")
        self.assertEqual(schedule["due"], 2)

    def test_future_earliest_and_all(self) -> None:
        schedule = release_schedule(
            [
                _entry(purge_after_utc="2026-11-27T08:30:00+00:00"),
                _entry(entry_id="e2", purge_after_utc="2026-11-28T09:45:00+00:00"),
            ],
            local_zone=UTC8,
        )
        self.assertEqual(schedule["earliest"], "2026-11-27 16:30")
        self.assertEqual(schedule["all"], "2026-11-28 17:45")

    def test_mixed_due_future_unknown_hides_all_date(self) -> None:
        schedule = release_schedule(
            [
                _entry(entry_id="due", can_purge=True),
                _entry(entry_id="future", purge_after_utc="2026-11-28T09:45:00+00:00"),
                _entry(entry_id="unknown", purge_after_utc=""),
            ]
        )
        self.assertEqual(schedule["earliest"], "已可释放")
        self.assertIsNone(schedule["all"])
        self.assertEqual(schedule["unknown"], 1)
        hint = release_hint_text(schedule)
        self.assertIn("最早可释放：已可释放", hint)
        self.assertIn("全部可释放：保障期未知，无法计算", hint)
        self.assertIn("含保障期未知条目", hint)
        self.assertNotIn("全部可释放：2026", hint)

    def test_missing_file_is_counted_separately(self) -> None:
        schedule = release_schedule([_entry(exists=False)])
        self.assertEqual(schedule["releaseable"], 0)
        self.assertEqual(schedule["missing"], 1)
        self.assertIn("文件缺失", release_hint_text(schedule))

    def test_completion_text_reports_first_release_without_auto_delete(self) -> None:
        schedule = release_schedule(
            [_entry(purge_after_utc="2026-11-27T08:30:00+00:00")],
            local_zone=UTC8,
        )
        text = release_completion_text(1024, schedule)
        self.assertIn("已隔离", text)
        self.assertIn("最早 2026-11-27 16:30 后可释放", text)
        self.assertIn("不会自动删除", text)

    def test_completion_text_unknown_moved_at_never_invents_a_date(self) -> None:
        schedule = release_schedule([_entry(purge_after_utc="")])
        text = release_completion_text(1024, schedule)
        self.assertIn("保障期未知", text)
        self.assertNotRegex(text, r"\d{4}-\d{2}-\d{2}")

    def test_completion_uses_only_the_entries_this_run_quarantined(self) -> None:
        entries = [
            _entry(entry_id="old-due", can_purge=True),
            _entry(
                entry_id="new-future",
                purge_after_utc="2026-11-27T08:30:00+00:00",
            ),
        ]
        result = {"items": [{"status": "quarantined", "entry_id": "new-future"}]}
        schedule = release_schedule_for_result(entries, result, local_zone=UTC8)
        self.assertEqual(schedule["due"], 0)
        self.assertEqual(schedule["earliest"], "2026-11-27 16:30")
        text = release_completion_text(1024, schedule)
        self.assertNotIn("已可释放", text)
        self.assertIn("最早 2026-11-27 16:30 后可释放", text)

    def test_completion_without_result_entry_ids_does_not_invent_a_date(self) -> None:
        entries = [_entry(entry_id="old-due", can_purge=True)]
        result = {"items": [{"status": "failed", "entry_id": "old-due"}]}
        schedule = release_schedule_for_result(entries, result)
        self.assertEqual(schedule["active"], 0)
        text = release_completion_text(1024, schedule)
        self.assertIn("查看可释放时间", text)
        self.assertNotRegex(text, r"\d{4}-\d{2}-\d{2}")
        self.assertNotIn("已可释放", text)


if __name__ == "__main__":
    unittest.main()
