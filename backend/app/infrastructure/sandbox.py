"""受限的纯文本分析示例；不接收 shell 命令、不挂载宿主路径。"""

import asyncio
import json
from uuid import uuid4


async def analyze_text_in_sandbox(text: str, timeout: int = 15) -> dict:
    if len(text) > 10000:
        raise ValueError("文本长度超过 10000 字符")
    code = (
        "import json,sys; s=sys.stdin.read(); "
        "print(json.dumps({'characters':len(s),'lines':len(s.splitlines())}))"
    )
    container_name = f"research-sandbox-{uuid4().hex}"
    process = await asyncio.create_subprocess_exec(
        "docker",
        "run",
        "--rm",
        "--name",
        container_name,
        "--interactive",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "32",
        "--memory",
        "64m",
        "--cpus",
        "0.5",
        "--user",
        "65534:65534",
        "python:3.13-slim",
        "python",
        "-c",
        code,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(input=text.encode("utf-8")), timeout=timeout
        )
    except TimeoutError:
        process.kill()
        await process.wait()
        cleanup = await asyncio.create_subprocess_exec(
            "docker",
            "rm",
            "-f",
            container_name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await cleanup.wait()
        raise TimeoutError("沙箱执行超时，已请求清理容器") from None
    if process.returncode != 0:
        raise RuntimeError(f"沙箱执行失败：{stderr.decode('utf-8', errors='replace')[:300]}")
    return json.loads(stdout)
