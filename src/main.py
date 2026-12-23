"""
COROS Sleep Data to Notion Sync
主程序入口
使用 COROS 官方 MCP 服务获取睡眠数据（不会踢出手机 App）
"""

import asyncio
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

from .coros_client import CorosClient, DailyHealthRecord, SleepPhases, SleepRecord
from .notion_client import NotionSleepClient


def load_config() -> dict:
    """
    从环境变量加载配置

    Returns:
        配置字典
    """
    # 加载 .env 文件（本地开发时使用）
    load_dotenv()

    config = {
        "coros_access_token": os.getenv("COROS_ACCESS_TOKEN"),
        "coros_refresh_token": os.getenv("COROS_REFRESH_TOKEN"),
        "coros_client_id": os.getenv("COROS_CLIENT_ID"),
        "coros_region": os.getenv("COROS_REGION", "cn"),
        "coros_expires_at": int(os.getenv("COROS_EXPIRES_AT", "0")),
        "notion_token": os.getenv("NOTION_TOKEN"),
        "notion_database_id": os.getenv("NOTION_DATABASE_ID"),
        "sync_days": int(os.getenv("SYNC_DAYS", "7")),
    }

    # 验证必需的配置
    missing = []
    for k in [
        "coros_access_token",
        "coros_refresh_token",
        "coros_client_id",
        "notion_token",
        "notion_database_id",
    ]:
        if config.get(k) is None:
            missing.append(k)

    if missing:
        raise ValueError(f"缺少必需的环境变量: {', '.join(missing)}")

    return config


def _save_refreshed_token(token_data: dict) -> None:
    """将刷新后的令牌安全写入 Runner 临时文件，交给后续工作流回写 Secrets。"""
    output_path = os.getenv("COROS_TOKEN_OUTPUT_FILE")
    if not output_path:
        print("🔑 COROS Token 已刷新，但未配置自动回写文件。")
        return

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(f"{target.suffix}.tmp")
    temporary.write_text(
        json.dumps(token_data, ensure_ascii=False),
        encoding="utf-8",
    )
    # GitHub-hosted Runner 是临时环境；仍将文件权限限制为当前用户可读写。
    try:
        temporary.chmod(0o600)
    except OSError:
        pass
    temporary.replace(target)
    print("🔑 COROS Token 已刷新，等待安全回写 GitHub Secrets。")


def _merge_daily_health(
    sleep_records: list[SleepRecord],
    resting_hr_records: list = (),
    avg_hr_records: list = (),
    hrv_records: list = (),
    stress_records: list = (),
    daily_health_records: list[DailyHealthRecord] = (),
) -> None:
    """将每日健康指标与精确睡眠摘要按日期合并到睡眠记录中（原地修改）"""
    daily_map = {r.date: r for r in daily_health_records}
    resting_hr_map = {r.date: r.resting_hr for r in resting_hr_records if r.resting_hr is not None}
    avg_hr_map = {r.date: r.avg_hr for r in avg_hr_records if r.avg_hr is not None}
    hrv_map = {r.date: r for r in hrv_records}
    stress_map = {r.date: r.stress_avg for r in stress_records if r.stress_avg is not None}

    merged_count = 0
    for record in sleep_records:
        date = record.date
        has_data = False

        if date in daily_map:
            dh = daily_map[date]
            if dh.resting_hr is not None:
                record.resting_hr = dh.resting_hr
                has_data = True
            if dh.daily_avg_hr is not None:
                record.daily_avg_hr = dh.daily_avg_hr
                has_data = True
            if dh.stress_avg is not None:
                record.stress_avg = dh.stress_avg
                has_data = True
            if dh.sleep_avg_hr is not None:
                record.avg_hr = dh.sleep_avg_hr
                has_data = True
            if dh.sleep_min_hr is not None:
                record.min_hr = dh.sleep_min_hr
                has_data = True
            if dh.sleep_max_hr is not None:
                record.max_hr = dh.sleep_max_hr
                has_data = True

            if any(
                val is not None
                for val in (
                    dh.sleep_deep_minutes,
                    dh.sleep_light_minutes,
                    dh.sleep_rem_minutes,
                    dh.sleep_awake_minutes,
                )
            ):
                if record.phases is None:
                    record.phases = SleepPhases()
                if dh.sleep_deep_minutes is not None:
                    record.phases.deep_minutes = dh.sleep_deep_minutes
                if dh.sleep_light_minutes is not None:
                    record.phases.light_minutes = dh.sleep_light_minutes
                if dh.sleep_rem_minutes is not None:
                    record.phases.rem_minutes = dh.sleep_rem_minutes
                if dh.sleep_awake_minutes is not None:
                    record.phases.awake_minutes = dh.sleep_awake_minutes
                has_data = True

            if record.total_duration_minutes is None:
                if (
                    dh.sleep_deep_minutes is not None
                    and dh.sleep_light_minutes is not None
                    and dh.sleep_rem_minutes is not None
                ):
                    record.total_duration_minutes = (
                        dh.sleep_deep_minutes
                        + dh.sleep_light_minutes
                        + dh.sleep_rem_minutes
                    )
                elif dh.sleep_total_minutes is not None:
                    record.total_duration_minutes = dh.sleep_total_minutes

        if date in resting_hr_map:
            record.resting_hr = resting_hr_map[date]
            has_data = True
        if date in avg_hr_map:
            record.daily_avg_hr = avg_hr_map[date]
            has_data = True
        if date in hrv_map:
            record.hrv_avg = hrv_map[date].hrv_avg
            record.hrv_result = hrv_map[date].hrv_result
            has_data = True
        if date in stress_map:
            record.stress_avg = stress_map[date]
            has_data = True

        if has_data:
            merged_count += 1

    print(f"   已合并 {merged_count}/{len(sleep_records)} 条记录的健康指标")


async def sync_sleep_data(config: dict) -> dict:
    """
    执行睡眠数据同步

    Args:
        config: 配置字典

    Returns:
        同步结果统计
    """
    print(f"🚀 开始同步 COROS 睡眠数据到 Notion")
    print(f"   时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"   同步天数: {config['sync_days']}")
    print()

    # 初始化客户端
    coros_client = CorosClient(
        access_token=config["coros_access_token"],
        refresh_token=config["coros_refresh_token"],
        client_id=config["coros_client_id"],
        region=config["coros_region"],
        expires_at=config["coros_expires_at"] if config["coros_expires_at"] > 0 else None,
    )

    notion_client = NotionSleepClient(
        token=config["notion_token"],
        database_id=config["notion_database_id"],
    )

    try:
        days = config["sync_days"]
        end_dt = datetime.now()
        start_dt = end_dt - timedelta(days=days)
        start_date = start_dt.strftime("%Y%m%d")
        end_date = end_dt.strftime("%Y%m%d")

        # 1. 获取 COROS 睡眠数据
        print("📥 正在从 COROS 获取睡眠数据...")
        sleep_records = await coros_client.get_sleep_data(start_date, end_date)
        print(f"   获取到 {len(sleep_records)} 条睡眠记录")

        if not sleep_records:
            print("⚠️  没有获取到睡眠数据，同步结束")
            return {"total": 0, "created": 0, "updated": 0, "failed": 0}

        # 2. 获取每日健康指标（局部异常自动降级，绝不阻断睡眠主数据同步）
        print()
        print("📥 正在获取每日健康指标...")
        daily_health_records = []
        resting_hr_records = []
        avg_hr_records = []
        hrv_records = []
        stress_records = []

        tools = {}
        try:
            tools = await coros_client._list_tools()
        except Exception as exc:
            print(f"   ⚠️  读取工具列表失败，将尝试按默认工具获取健康指标: {exc}")

        if not tools or "queryDailyHealthData" in tools:
            try:
                daily_health_records = await coros_client.get_daily_health_data(
                    days=days,
                    start_date=start_date,
                    end_date=end_date,
                )
                rhr_count = sum(1 for r in daily_health_records if r.resting_hr is not None)
                dhr_count = sum(1 for r in daily_health_records if r.daily_avg_hr is not None)
                shr_count = sum(1 for r in daily_health_records if r.sleep_avg_hr is not None)
                stress_count = sum(1 for r in daily_health_records if r.stress_avg is not None)
                print(
                    f"   每日健康汇总: {len(daily_health_records)} 天 "
                    f"(静息心率 {rhr_count} 条, 日均心率 {dhr_count} 条, "
                    f"睡眠心率 {shr_count} 条, 压力 {stress_count} 条)"
                )
            except Exception as exc:
                print(f"   ⚠️  获取每日健康汇总失败（已跳过，不影响睡眠同步）: {exc}")
        else:
            for label, fetcher, target_list in (
                ("静息心率", coros_client.get_resting_hr, resting_hr_records),
                ("平均心率", coros_client.get_avg_hr, avg_hr_records),
                ("压力水平", coros_client.get_stress, stress_records),
            ):
                try:
                    fetched = await fetcher(days=days)
                    target_list.extend(fetched)
                    print(f"   {label}: {len(target_list)} 条")
                except Exception as exc:
                    print(f"   ⚠️  获取{label}失败（已跳过，不影响睡眠同步）: {exc}")

        try:
            hrv_records = await coros_client.get_hrv(
                days=days,
                start_date=start_date,
                end_date=end_date,
            )
            print(f"   HRV: {len(hrv_records)} 条")
        except Exception as exc:
            print(f"   ⚠️  获取 HRV 失败（已跳过，不影响睡眠同步）: {exc}")

        # 3. 按日期合并健康指标到睡眠记录
        print()
        print("🔗 正在按日期合并数据...")
        _merge_daily_health(
            sleep_records,
            resting_hr_records=resting_hr_records,
            avg_hr_records=avg_hr_records,
            hrv_records=hrv_records,
            stress_records=stress_records,
            daily_health_records=daily_health_records,
        )

        # 4. 同步到 Notion（notion-client SDK 是同步调用）
        print()
        print("📤 正在同步到 Notion...")
        results = notion_client.sync_sleep_records(sleep_records)

        # 5. 统计结果
        stats = {
            "total": len(results),
            "created": sum(1 for r in results if r["action"] == "created"),
            "updated": sum(1 for r in results if r["action"] == "updated"),
            "failed": sum(1 for r in results if r["action"] == "failed"),
        }

        # 6. 输出详细结果
        print()
        print("📊 同步结果:")
        for result in results:
            if result["action"] == "created":
                print(f"   ✅ 创建: {result['date']}")
            elif result["action"] == "updated":
                print(f"   🔄 更新: {result['date']}")
            elif result["action"] == "failed":
                print(f"   ❌ 失败: {result['date']} - {result.get('error')}")

        print()
        print(f"📈 统计:")
        print(f"   总计: {stats['total']} 条")
        print(f"   创建: {stats['created']} 条")
        print(f"   更新: {stats['updated']} 条")
        print(f"   失败: {stats['failed']} 条")

        return stats

    finally:
        # 即使同步后续步骤失败，也要保存已经轮换的 refresh token，避免下次失效。
        refreshed_token = coros_client.get_refreshed_token_data()
        if refreshed_token:
            _save_refreshed_token(refreshed_token)
        await coros_client.close()


def main():
    """主函数"""
    try:
        # 加载配置
        config = load_config()

        # 执行同步
        stats = asyncio.run(sync_sleep_data(config))

        # 如果有失败，返回非零退出码
        if stats["failed"] > 0:
            sys.exit(1)

    except Exception as e:
        print(f"❌ 同步失败: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
