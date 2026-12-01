from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest import mock

from cleantool.report import write_json_data


class WriteJsonDataTests(unittest.TestCase):
    def test_writes_dict_without_to_dict(self) -> None:
        payload = {"schema": "cleantool.scan.v2", "scan_id": "s1", "status": "complete"}
        target = Path("virtual") / "nested" / "scan.json"
        with mock.patch("pathlib.Path.mkdir") as mkdir, mock.patch(
            "pathlib.Path.write_text"
        ) as write_text:
            written = write_json_data(payload, target)
        self.assertEqual(written, target)
        mkdir.assert_called_once_with(parents=True, exist_ok=True)
        text = write_text.call_args.args[0]
        self.assertEqual(json.loads(text), payload)
        self.assertEqual(write_text.call_args.kwargs, {"encoding": "utf-8"})


if __name__ == "__main__":
    unittest.main()
