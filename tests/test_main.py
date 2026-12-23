import json
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from src.coros_client import DailyHealthRecord, HrvRecord, SleepPhases, SleepRecord
from src.main import _merge_daily_health, _save_refreshed_token, sync_sleep_data


class TokenPersistenceTests(unittest.TestCase):
    def test_writes_refreshed_token_without_logging_values(self):
        token_data = {
            "access_token": "new-access-secret",
            "refresh_token": "new-refresh-secret",
            "expires_at_epoch": 1800000000,
            "client_id": "dynamic-client-id",
        }

        with patch.dict(
            os.environ,
            {"COROS_TOKEN_OUTPUT_FILE": "/runner-temp/coros-token.json"},
            clear=False,
        ), patch("src.main.Path") as mocked_path, patch(
            "builtins.print"
        ) as mocked_print:
            target = mocked_path.return_value
            temporary = target.with_suffix.return_value
            _save_refreshed_token(token_data)

        written_json = temporary.write_text.call_args.args[0]
        self.assertEqual(json.loads(written_json), token_data)
        temporary.replace.assert_called_once_with(target)
        printed = " ".join(
            str(argument)
            for call in mocked_print.call_args_list
            for argument in call.args
        )
        self.assertNotIn(token_data["access_token"], printed)
        self.assertNotIn(token_data["refresh_token"], printed)


class MergeAndSyncResilienceTests(unittest.IsolatedAsyncioTestCase):
    def test_merge_daily_health_populates_sleep_hr_and_exact_stage_minutes(self):
        sleep_record = SleepRecord(
            date="2026-12-22",
            total_duration_minutes=376,
            phases=SleepPhases(
                deep_minutes=76,
                light_minutes=259,
                rem_minutes=38,
                awake_minutes=6,
                nap_minutes=37,
            ),
            quality_score=71,
        )
        daily_health = DailyHealthRecord(
            date="2026-12-22",
            resting_hr=54,
            daily_avg_hr=77,
            stress_avg=49,
            sleep_total_minutes=382,
            sleep_deep_minutes=78,
            sleep_light_minutes=258,
            sleep_rem_minutes=40,
            sleep_awake_minutes=6,
            sleep_avg_hr=54,
            sleep_min_hr=49,
            sleep_max_hr=62,
        )
        hrv = HrvRecord(date="2026-12-22", hrv_avg=50, hrv_result="Normal")

        with patch("builtins.print"):
            _merge_daily_health(
                [sleep_record],
                hrv_records=[hrv],
                daily_health_records=[daily_health],
            )

        self.assertEqual(sleep_record.resting_hr, 54)
        self.assertEqual(sleep_record.daily_avg_hr, 77)
        self.assertEqual(sleep_record.stress_avg, 49)
        self.assertEqual(sleep_record.avg_hr, 54)
        self.assertEqual(sleep_record.min_hr, 49)
        self.assertEqual(sleep_record.max_hr, 62)
        self.assertEqual(sleep_record.hrv_avg, 50)
        self.assertEqual(sleep_record.hrv_result, "Normal")
        self.assertEqual(sleep_record.phases.deep_minutes, 78)
        self.assertEqual(sleep_record.phases.light_minutes, 258)
        self.assertEqual(sleep_record.phases.rem_minutes, 40)
        self.assertEqual(sleep_record.phases.awake_minutes, 6)
        self.assertEqual(sleep_record.phases.nap_minutes, 37)

    async def test_sync_sleep_data_continues_when_optional_health_tools_fail(self):
        mock_coros = MagicMock()
        mock_coros.get_sleep_data = AsyncMock(return_value=[
            SleepRecord(date="2026-12-23", total_duration_minutes=373, quality_score=69)
        ])
        mock_coros._list_tools = AsyncMock(return_value={"queryDailyHealthData": {}})
        mock_coros.get_daily_health_data = AsyncMock(
            side_effect=ValueError("temporary health failure")
        )
        mock_coros.get_hrv = AsyncMock(
            side_effect=ValueError("temporary hrv failure")
        )
        mock_coros.get_refreshed_token_data.return_value = None
        mock_coros.close = AsyncMock()

        mock_notion = MagicMock()
        mock_notion.sync_sleep_records.return_value = [
            {"action": "updated", "date": "2026-12-23", "page_id": "page-1"}
        ]

        config = {
            "coros_access_token": "token",
            "coros_refresh_token": "refresh",
            "coros_client_id": "client",
            "coros_region": "cn",
            "coros_expires_at": 0,
            "notion_token": "ntn",
            "notion_database_id": "db",
            "sync_days": 7,
        }

        with patch("src.main.CorosClient", return_value=mock_coros), patch(
            "src.main.NotionSleepClient", return_value=mock_notion
        ), patch("builtins.print"):
            stats = await sync_sleep_data(config)

        self.assertEqual(stats, {"total": 1, "created": 0, "updated": 1, "failed": 0})
        mock_notion.sync_sleep_records.assert_called_once()

    def test_does_not_log_values_without_output_file(self):
        token_data = {
            "access_token": "new-access-secret",
            "refresh_token": "new-refresh-secret",
            "expires_at_epoch": 1800000000,
            "client_id": "dynamic-client-id",
        }

        with patch.dict(os.environ, {}, clear=True), patch(
            "builtins.print"
        ) as mocked_print:
            _save_refreshed_token(token_data)

        printed = " ".join(
            str(argument)
            for call in mocked_print.call_args_list
            for argument in call.args
        )
        self.assertNotIn(token_data["access_token"], printed)
        self.assertNotIn(token_data["refresh_token"], printed)


class MergeAndSyncResilienceTests(unittest.IsolatedAsyncioTestCase):
    def test_merge_daily_health_populates_sleep_hr_and_exact_stage_minutes(self):
        sleep_record = SleepRecord(
            date="2026-12-22",
            total_duration_minutes=376,
            phases=SleepPhases(
                deep_minutes=76,
                light_minutes=259,
                rem_minutes=38,
                awake_minutes=6,
                nap_minutes=37,
            ),
            quality_score=71,
        )
        daily_health = DailyHealthRecord(
            date="2026-12-22",
            resting_hr=54,
            daily_avg_hr=77,
            stress_avg=49,
            sleep_total_minutes=382,
            sleep_deep_minutes=78,
            sleep_light_minutes=258,
            sleep_rem_minutes=40,
            sleep_awake_minutes=6,
            sleep_avg_hr=54,
            sleep_min_hr=49,
            sleep_max_hr=62,
        )
        hrv = HrvRecord(date="2026-12-22", hrv_avg=50, hrv_result="Normal")

        with patch("builtins.print"):
            _merge_daily_health(
                [sleep_record],
                hrv_records=[hrv],
                daily_health_records=[daily_health],
            )

        self.assertEqual(sleep_record.resting_hr, 54)
        self.assertEqual(sleep_record.daily_avg_hr, 77)
        self.assertEqual(sleep_record.stress_avg, 49)
        self.assertEqual(sleep_record.avg_hr, 54)
        self.assertEqual(sleep_record.min_hr, 49)
        self.assertEqual(sleep_record.max_hr, 62)
        self.assertEqual(sleep_record.hrv_avg, 50)
        self.assertEqual(sleep_record.hrv_result, "Normal")
        self.assertEqual(sleep_record.phases.deep_minutes, 78)
        self.assertEqual(sleep_record.phases.light_minutes, 258)
        self.assertEqual(sleep_record.phases.rem_minutes, 40)
        self.assertEqual(sleep_record.phases.awake_minutes, 6)
        self.assertEqual(sleep_record.phases.nap_minutes, 37)

    async def test_sync_sleep_data_continues_when_optional_health_tools_fail(self):
        mock_coros = MagicMock()
        mock_coros.get_sleep_data = AsyncMock(return_value=[
            SleepRecord(date="2026-12-23", total_duration_minutes=373, quality_score=69)
        ])
        mock_coros._list_tools = AsyncMock(return_value={"queryDailyHealthData": {}})
        mock_coros.get_daily_health_data = AsyncMock(
            side_effect=ValueError("temporary health failure")
        )
        mock_coros.get_hrv = AsyncMock(
            side_effect=ValueError("temporary hrv failure")
        )
        mock_coros.get_refreshed_token_data.return_value = None
        mock_coros.close = AsyncMock()

        mock_notion = MagicMock()
        mock_notion.sync_sleep_records.return_value = [
            {"action": "updated", "date": "2026-12-23", "page_id": "page-1"}
        ]

        config = {
            "coros_access_token": "token",
            "coros_refresh_token": "refresh",
            "coros_client_id": "client",
            "coros_region": "cn",
            "coros_expires_at": 0,
            "notion_token": "ntn",
            "notion_database_id": "db",
            "sync_days": 7,
        }

        with patch("src.main.CorosClient", return_value=mock_coros), patch(
            "src.main.NotionSleepClient", return_value=mock_notion
        ), patch("builtins.print"):
            stats = await sync_sleep_data(config)

        self.assertEqual(stats, {"total": 1, "created": 0, "updated": 1, "failed": 0})
        mock_notion.sync_sleep_records.assert_called_once()


if __name__ == "__main__":
    unittest.main()
