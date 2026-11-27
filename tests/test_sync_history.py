from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from skillmgr.sync_history import (
    MAX_HISTORY,
    SyncRecord,
    append_sync_record,
    load_sync_history,
)


def make_record(index: int) -> SyncRecord:
    when = datetime(2026, 8, 9, tzinfo=timezone.utc) + timedelta(minutes=index)
    return SyncRecord(
        id=f"record-{index}",
        operation="pull" if index % 2 == 0 else "push",
        status="success",
        stage="complete",
        started_at=when.isoformat(),
        finished_at=when.isoformat(),
        device_id="test-device",
        branch="main",
        message=f"record {index}",
    )


class SyncHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name) / ".skillmgr" / "sync-history.json"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_missing_file_returns_empty_history(self) -> None:
        records, warning = load_sync_history(path=self.path)

        self.assertEqual([], records)
        self.assertIsNone(warning)

    def test_append_returns_newest_first_and_keeps_fifty(self) -> None:
        for index in range(MAX_HISTORY + 1):
            self.assertIsNone(append_sync_record(make_record(index), path=self.path))

        records, warning = load_sync_history(path=self.path)

        self.assertIsNone(warning)
        self.assertEqual(MAX_HISTORY, len(records))
        self.assertEqual("record-50", records[0].id)
        self.assertEqual("record-1", records[-1].id)

    def test_corrupt_json_is_reported_without_overwrite(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{broken", encoding="utf-8")

        records, warning = load_sync_history(path=self.path)

        self.assertEqual([], records)
        self.assertIn("损坏", warning or "")
        before = self.path.read_text(encoding="utf-8")
        save_warning = append_sync_record(make_record(1), path=self.path)
        self.assertIn("损坏", save_warning or "")
        self.assertEqual(before, self.path.read_text(encoding="utf-8"))

    def test_atomic_replace_failure_returns_warning(self) -> None:
        with patch("skillmgr.sync_history.os.replace", side_effect=OSError("denied")):
            warning = append_sync_record(make_record(1), path=self.path)

        self.assertIn("记录保存失败", warning or "")
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
