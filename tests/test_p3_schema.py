from __future__ import annotations

import json
import shutil
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator

from cleantool.p3 import P3_OPERATION_ID, P3Service


SCHEMAS = Path("schemas")


def _validator(name: str) -> Draft202012Validator:
    schema = json.loads((SCHEMAS / name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _env_ok() -> dict:
    return {
        "elevated": False,
        "dism_path": r"C:\Windows\System32\dism.exe",
        "can_run": True,
        "reasons": [],
    }


class P3SchemaTest(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path("build") / f"_p3schema_{uuid.uuid4().hex[:8]}"
        self.base.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.base, ignore_errors=True)

    def test_preview_and_idle_state_validate(self) -> None:
        service = P3Service(state_dir=self.base / "state", free_space=lambda: 100)
        _validator("p3.preview.v1.schema.json").validate(service.preview())
        _validator("p3.state.v1.schema.json").validate(service.status())

    @patch("cleantool.p3._environment", return_value=_env_ok())
    def test_completed_state_validates(self, _env) -> None:
        service = P3Service(
            state_dir=self.base / "state",
            launcher=lambda _op: {"status": "completed", "exit_code": 0},
            free_space=lambda: 100,
        )
        service.start(P3_OPERATION_ID, confirmed=True)
        service.wait(5)
        _validator("p3.state.v1.schema.json").validate(service.status())
        _validator("p3.preview.v1.schema.json").validate({**service.preview(), "status": "preview"})

    def test_operation_result_validates(self) -> None:
        service = P3Service(state_dir=self.base / "state", free_space=lambda: 100)
        _validator("p3.operation.v1.schema.json").validate(
            service.start("UNKNOWN", confirmed=True)
        )
        with patch("cleantool.p3._environment", return_value=_env_ok()):
            _validator("p3.operation.v1.schema.json").validate(
                service.start(P3_OPERATION_ID, confirmed=False)
            )


if __name__ == "__main__":
    unittest.main()
