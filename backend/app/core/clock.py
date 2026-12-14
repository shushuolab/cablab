"""集中式 UTC 时钟与本地日期转换。

所有日期/时间相关的判断都应通过本模块，避免各模块自行处理时区导致不一致。

核心规则：
- 数据库存储 UTC 时间戳（不变）
- 所有"今天"、"本周"等本地日期概念，统一通过 ``local_now()`` / ``today()`` 获取
- SQL 查询中的日期边界，统一通过 ``today_start_utc()`` 获取
- SQL 查询中需要按本地日期分组/过滤，统一通过 ``local_date_col()`` 生成表达式
"""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func


def _get_tz() -> ZoneInfo:
    """获取配置的用户时区（延迟导入避免循环依赖）。"""
    from app.core.config import get_settings

    return ZoneInfo(get_settings().default_timezone)


# ---------------------------------------------------------------------------
# 原始 UTC 时钟
# ---------------------------------------------------------------------------


def real_now() -> datetime:
    """返回当前 UTC 时间，用于基础设施租约和超时。"""
    return datetime.now(UTC)


def now() -> datetime:
    """返回业务使用的当前 UTC 时间。"""
    return real_now()


# ---------------------------------------------------------------------------
# 时区感知的本地时间函数
# ---------------------------------------------------------------------------


def local_now(at: datetime | None = None) -> datetime:
    """返回用户时区下的当前本地时间。"""
    return (at if at is not None else now()).astimezone(_get_tz())


def today() -> date:
    """返回用户时区下的今天日期。"""
    return local_now().date()


def local_date_of(dt: datetime) -> date:
    """返回给定时间点在用户时区下对应的本地日期。

    用于预定课堂按收听时间确定 lesson_date (而非生成启动时的日期)。
    """
    return dt.astimezone(_get_tz()).date()


def today_start_utc(at: datetime | None = None) -> datetime:
    """返回用户时区今天午夜对应的 UTC 时间。

    用于 SQL 查询中的 ``WHERE answered_at >= :today_start``。
    """
    tz = _get_tz()
    local = (at if at is not None else now()).astimezone(tz)
    midnight = datetime.combine(local.date(), datetime.min.time())
    return midnight.replace(tzinfo=tz).astimezone(UTC)


def local_date_col(col):
    """将 UTC timestamptz 列转换为用户时区的本地日期。

    用于 SQLAlchemy 查询中的 ``func.date(col AT TIME ZONE tz)``。
    """
    from app.core.config import get_settings

    tz_name = get_settings().default_timezone
    return func.date(col.op("AT TIME ZONE")(tz_name))
