"""配置进程日志。"""

import logging


def configure_logging(level: str) -> None:
    """按时间、级别和模块输出结构化键值日志。"""
    logging.basicConfig(
        level=level,
        format="time=%(asctime)s level=%(levelname)s logger=%(name)s message=%(message)s",
    )
