"""Windows 上为异步 Psycopg 选择受支持的事件循环。"""

import asyncio
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from arq.cli import cli

if __name__ == "__main__":
    cli(args=["backend.app.workers.research.WorkerSettings"])
