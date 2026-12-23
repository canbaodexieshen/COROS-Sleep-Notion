import base64
import json
import time
import unittest
from urllib.parse import parse_qs
from unittest.mock import patch

import httpx

from src.coros_client import (
    COROS_MCP_URL,
    CorosClient,
    _client_id_from_access_token,
)


class CorosClientMcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.redirect_requests = []
        self.available_sleep_tool = "querySleepOverview"

        async def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if request.url.host == "mcp.coros.com":
                self.redirect_requests.append((str(request.url), request.headers, body))
                return httpx.Response(
                    307,
                    headers={"location": "https://mcpcn.coros.com/mcp"},
                )
            self.requests.append((str(request.url), body))
            method = body["method"]

            if method == "initialize":
                result = {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "coros", "version": "test"},
                }
            elif method == "tools/list":
                result = {
                    "tools": [
                        {
                            "name": self.available_sleep_tool,
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "days": {"type": "integer"},
                                    "timezone": {"type": "string"},
                                },
                            },
                        }
                    ]
                }
                payload = json.dumps(
                    {"jsonrpc": "2.0", "id": body["id"], "result": result},
                    indent=2,
                )
                sse = "\n".join(f"data: {line}" for line in payload.splitlines())
                return httpx.Response(
                    200,
                    content=f"{sse}\n\n",
                    headers={"content-type": "text/event-stream"},
                )
            elif method == "tools/call":
                self.assertEqual(
                    body["params"]["name"], self.available_sleep_tool
                )
                self.assertEqual(
                    body["params"]["arguments"],
                    {"days": 3, "timezone": "Asia/Shanghai"},
                )
                result = {
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "# Sleep Overview\n\n"
                                "## 2026-09-25 (Friday)\n"
                                "- **Sleep Score:** 88\n"
                                "- **Main Sleep Duration:** 7 hr 30 min\n"
                                "- **Deep Sleep:** 1 hr 30 min (20%)\n"
                                "- **Light Sleep:** 4 hr 30 min (60%)\n"
                                "- **REM:** 1 hr 30 min (20%)\n"
                                "- **Awake Duration:** 5 min\n"
                                "- **Awake Count:** 1\n"
                                "- **Naps:** 20 min"
                            ),
                        }
                    ]
                }
            else:
                return httpx.Response(400, json={"error": "unexpected method"})

            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": body["id"], "result": result},
            )

        self.client = CorosClient(
            access_token="test-access-token",
            refresh_token="test-refresh-token",
            expires_at=int(time.time()) + 3600,
        )
        await self.client.client.aclose()
        self.client.client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            follow_redirects=False,
        )

    async def asyncTearDown(self):
        await self.client.close()

    async def test_discovers_tool_and_adapts_arguments(self):
        with patch("builtins.print"):
            records = await self.client.get_sleep_data("20260925", "20260927")

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].date, "2026-09-25")
        self.assertEqual(records[0].total_duration_minutes, 450)
        self.assertEqual(records[0].quality_score, 88)
        self.assertEqual([item[1]["method"] for item in self.requests], [
            "initialize",
            "tools/list",
            "tools/call",
        ])
        self.assertEqual(len(self.redirect_requests), 1)
        self.assertEqual(self.redirect_requests[0][0], COROS_MCP_URL)
        self.assertEqual(
            self.redirect_requests[0][1]["authorization"],
            "Bearer test-access-token",
        )
        self.assertTrue(
            all(item[0] == "https://mcpcn.coros.com/mcp" for item in self.requests)
        )

    async def test_falls_back_to_legacy_sleep_tool_name(self):
        self.available_sleep_tool = "querySleepData"

        with patch("builtins.print"):
            records = await self.client.get_sleep_data("20260925", "20260927")

        self.assertEqual(len(records), 1)
        tool_call = next(
            body for _, body in self.requests if body["method"] == "tools/call"
        )
        self.assertEqual(tool_call["params"]["name"], "querySleepData")

    async def test_refresh_uses_regional_issuer_and_dynamic_client_id(self):
        requests = []

        async def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            self.assertEqual(request.url.host, "mcpcn.coros.com")
            self.assertEqual(request.url.path, "/oauth2/token")
            form = parse_qs(request.content.decode("utf-8"))
            self.assertEqual(form["grant_type"], ["refresh_token"])
            self.assertEqual(form["client_id"], ["dynamic-client-id"])
            self.assertEqual(form["refresh_token"], ["old-refresh-token"])
            return httpx.Response(200, json={
                "access_token": "new-access-token",
                "refresh_token": "new-refresh-token",
                "expires_in": 3600,
            })

        client = CorosClient(
            access_token="old-access-token",
            refresh_token="old-refresh-token",
            client_id="dynamic-client-id",
            region="cn",
            expires_at=0,
        )
        await client.client.aclose()
        client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            with patch("builtins.print"):
                token = await client._ensure_token()
        finally:
            await client.close()

        self.assertEqual(token, "new-access-token")
        self.assertEqual(len(requests), 1)
        self.assertEqual(
            client.get_refreshed_token_data()["client_id"],
            "dynamic-client-id",
        )

    def test_extracts_dynamic_client_id_from_access_token(self):
        payload = base64.urlsafe_b64encode(json.dumps({
            "client_id": "client-from-token",
        }).encode("utf-8")).decode("ascii").rstrip("=")

        self.assertEqual(
            _client_id_from_access_token(f"header.{payload}.signature"),
            "client-from-token",
        )

    def test_parses_multiple_markdown_date_blocks(self):
        records = self.client._parse_sleep_text(
            "# Sleep Overview\n\n"
            "### Wake-up Date: 2026/09/24:\n"
            "- Sleep Score: 81\n"
            "- Main Sleep: 7h\n\n"
            "### 2026-09-25 Friday\n"
            "- Sleep Score: 88\n"
            "- Main Sleep Duration: 7 hours 30 minutes\n"
            "- Deep Sleep: 20%\n"
        )

        self.assertEqual([record.date for record in records], [
            "2026-09-24",
            "2026-09-25",
        ])
        self.assertEqual(records[0].total_duration_minutes, 420)
        self.assertEqual(records[1].total_duration_minutes, 450)
        self.assertEqual(records[1].deep_pct, 20)

    def test_parses_structured_sleep_overview(self):
        records = self.client._parse_structured_sleep({
            "sleepOverviews": [
                {
                    "wake_up_date": "20260925",
                    "sleep_score": 88,
                    "main_sleep_duration": "7h 30min",
                    "deep_sleep_ratio": 0.2,
                    "light_sleep_ratio": "60%",
                    "rem_ratio": 20,
                    "awake_duration": "5 min",
                    "awake_count": 1,
                    "nap_minutes": 20,
                }
            ]
        })

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].date, "2026-09-25")
        self.assertEqual(records[0].total_duration_minutes, 450)
        self.assertEqual(records[0].deep_pct, 20)
        self.assertEqual(records[0].phases.deep_minutes, 90)

    def test_parses_new_sleep_overview_asleep_and_naps_labels(self):
        records = self.client._parse_sleep_text(
            "Sleep Overview\n"
            "========================\n"
            "Note: each record below is dated by its wake-up day.\n\n"
            "2026-12-22\n"
            "Sleep Score: 71\n"
            "Daily Sleep: 6h 53min (incl. naps)\n"
            "Main Sleep (asleep): 6h 16min\n"
            "Main Sleep Period (incl. awake): 6h 22min\n"
            "Sleep metrics scope: daily\n"
            "Deep Sleep Ratio: 20%\n"
            "Light Sleep Ratio: 68%\n"
            "REM Ratio: 10%\n"
            "Awake Ratio: 2%\n"
            "Awake Time: 6 min\n"
            "Awake Count (>5 min): 0\n"
            "Main Sleep Window: 2026-12-22 01:08 - 2026-12-22 07:30\n"
            "Naps Total (asleep): 37 min\n"
            "Naps Period (incl. awake): 39 min\n"
            "Nap Window: 2026-12-22 14:24 - 2026-12-22 15:03\n"
        )

        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertEqual(rec.date, "2026-12-22")
        self.assertEqual(rec.quality_score, 71)
        self.assertEqual(rec.total_duration_minutes, 376)
        self.assertEqual(rec.phases.awake_minutes, 6)
        self.assertEqual(rec.phases.nap_minutes, 37)
        self.assertEqual(rec.awake_count, 0)

    def test_parses_daily_health_data_text(self):
        records = self.client._parse_daily_health_text(
            "Daily Health Data — Last 2 days | Resting HR (current): 61 bpm | HRV Baseline: 42 ms\n"
            "Note: sleep entries are dated by their wake-up day.\n\n"
            "--- 20261223 ---\n"
            "Steps: 3,777 | Calories: 245 kcal | Exercise: 0 min\n"
            "Average Stress: 39\n"
            "Relaxed: No data\n"
            "Heart Rate: Avg 70 bpm | Min 50 bpm | Max 101 bpm\n"
            "Test RHR: 54 bpm\n"
            "Sleep Summary:\n"
            "  Total: 6h 22min | Deep: 1h 35min | Light: 2h 52min | REM: 1h 46min | Awake: 9 min\n"
            "  Sleep HR: Avg 55 bpm | Min 50 bpm | Max 65 bpm\n\n"
            "--- 20261221 ---\n"
            "Steps: 8,397 | Calories: 609 kcal | Exercise: 32 min\n"
            "Average Stress: 29\n"
            "Heart Rate: Avg 71 bpm | Min 49 bpm | Max 170 bpm\n"
            "Test RHR: 56 bpm\n"
            "Sleep Summary:\n"
            "  Total: 6h 25min | Deep: 1h 11min | Light: 4h 54min | REM: 20 min | Awake: 0 min\n"
            "  Sleep HR: Avg 55 bpm | Min 49 bpm | Max 69 bpm\n"
        )

        self.assertEqual(len(records), 2)
        first = records[0]
        self.assertEqual(first.date, "2026-12-23")
        self.assertEqual(first.resting_hr, 54)
        self.assertEqual(first.daily_avg_hr, 70)
        self.assertEqual(first.stress_avg, 39)
        self.assertEqual(first.sleep_total_minutes, 382)
        self.assertEqual(first.sleep_deep_minutes, 95)
        self.assertEqual(first.sleep_light_minutes, 172)
        self.assertEqual(first.sleep_rem_minutes, 106)
        self.assertEqual(first.sleep_awake_minutes, 9)
        self.assertEqual(first.sleep_avg_hr, 55)
        self.assertEqual(first.sleep_min_hr, 50)
        self.assertEqual(first.sleep_max_hr, 65)

        second = records[1]
        self.assertEqual(second.date, "2026-12-21")
        self.assertEqual(second.sleep_awake_minutes, 0)

    async def test_legacy_health_getters_fallback_to_daily_health_data_with_cache(self):
        tool_calls = []

        async def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            method = body["method"]
            if method == "initialize":
                result = {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "coros", "version": "test"},
                }
            elif method == "tools/list":
                result = {
                    "tools": [
                        {
                            "name": "queryDailyHealthData",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "startDate": {"type": "string"},
                                    "endDate": {"type": "string"},
                                    "days": {"type": "integer"},
                                    "metrics": {"type": "string"},
                                },
                            },
                        },
                        {
                            "name": "querySleepHrv",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "startDate": {"type": "string"},
                                    "endDate": {"type": "string"},
                                    "days": {"type": "integer"},
                                },
                            },
                        },
                    ]
                }
            elif method == "tools/call":
                tool_calls.append(body["params"])
                if body["params"]["name"] == "queryDailyHealthData":
                    result = {
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    "--- 20261223 ---\n"
                                    "Average Stress: 39\n"
                                    "Heart Rate: Avg 70 bpm | Min 50 bpm | Max 101 bpm\n"
                                    "Test RHR: 54 bpm\n"
                                ),
                            }
                        ]
                    }
                elif body["params"]["name"] == "querySleepHrv":
                    result = {
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    "HRV Assessment — Last 3 days\n"
                                    "2026-12-23:\n"
                                    "  HRV Avg: 50 ms — Normal\n"
                                    "Sleep HRV Time Series — Last 3 days\n"
                                    "2026-12-23:\n"
                                    "  timestamp=1797784790, hrv=28 ms\n"
                                ),
                            }
                        ]
                    }
                else:
                    return httpx.Response(400, json={"error": "unexpected tool"})
            else:
                return httpx.Response(400, json={"error": "unexpected method"})

            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": body["id"], "result": result},
            )

        client = CorosClient(
            access_token="test-access-token",
            refresh_token="test-refresh-token",
            expires_at=int(time.time()) + 3600,
            mcp_url="https://mcpcn.coros.com/mcp",
        )
        await client.client.aclose()
        client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            rhr = await client.get_resting_hr(days=3)
            avg_hr = await client.get_avg_hr(days=3)
            stress = await client.get_stress(days=3)
            hrv = await client.get_hrv(start_date="20261216", end_date="20261223")
        finally:
            await client.close()

        self.assertEqual(len(rhr), 1)
        self.assertEqual(rhr[0].resting_hr, 54)
        self.assertEqual(avg_hr[0].avg_hr, 70)
        self.assertEqual(stress[0].stress_avg, 39)
        self.assertEqual(len(hrv), 1)
        self.assertEqual(hrv[0].hrv_avg, 50)
        self.assertEqual(hrv[0].hrv_result, "Normal")

        daily_calls = [c for c in tool_calls if c["name"] == "queryDailyHealthData"]
        hrv_calls = [c for c in tool_calls if c["name"] == "querySleepHrv"]
        self.assertEqual(len(daily_calls), 1)
        # 8 calendar days (20261216..20261223) split into 7 + 1 day chunks
        self.assertEqual(len(hrv_calls), 2)
        self.assertLessEqual(hrv_calls[0]["arguments"]["days"], 7)
        self.assertLessEqual(hrv_calls[1]["arguments"]["days"], 7)


if __name__ == "__main__":
    unittest.main()
