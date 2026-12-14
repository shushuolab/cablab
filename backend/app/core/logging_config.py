"""统一日志配置模块。

负责在应用启动时初始化 Python 标准库 logging：
- 控制台输出（StreamHandler）
- 文件持久化（RotatingFileHandler，按大小自动轮转）

所有服务模块通过 ``logging.getLogger(__name__)`` 获取 logger 即可，
无需再单独配置 handler。
"""

import logging
import sys
from pathlib import Path

from app.core.config import get_settings


def setup_logging() -> None:
    """初始化全局日志配置。

    读取 Settings 中的 log_level / log_dir / log_max_bytes / log_backup_count，
    配置根 logger，使其同时输出到控制台和按大小轮转的日志文件。
    """
    settings = get_settings()

    # 解析日志级别，容错处理：若配置非法则回退到 INFO
    level = getattr(logging, settings.log_level.upper(), logging.INFO)

    # 确保日志目录存在
    log_path = Path(settings.log_dir)
    log_path.mkdir(parents=True, exist_ok=True)

    log_file = log_path / "app.log"

    # 统一格式：时间 | 级别 | 模块名:行号 | 消息
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s:%(lineno)d | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # 根 logger
    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    # 避免重复添加 handler（热重载时 lifespan 会再次执行）
    if not root_logger.handlers:
        # 控制台 handler
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setLevel(level)
        stream_handler.setFormatter(formatter)
        root_logger.addHandler(stream_handler)

        # 文件 handler（按大小轮转）
        try:
            from logging.handlers import RotatingFileHandler

            file_handler = RotatingFileHandler(
                filename=str(log_file),
                maxBytes=settings.log_max_bytes,
                backupCount=settings.log_backup_count,
                encoding="utf-8",
            )
            file_handler.setLevel(level)
            file_handler.setFormatter(formatter)
            root_logger.addHandler(file_handler)
        except OSError:
            # 若日志文件目录无写入权限，仅输出到控制台
            logging.warning("无法创建日志文件 %s，仅使用控制台输出", log_file)

    # 屏蔽 passlib + bcrypt 版本兼容性警告（不影响密码校验功能）
    logging.getLogger("passlib.handlers.bcrypt").setLevel(logging.ERROR)

    logging.info("日志系统初始化完成，级别=%s，文件=%s", settings.log_level, log_file)
