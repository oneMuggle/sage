"""2026-12-24: 联网同步工具必须声明 is_blocking=True。

WebSearchTool / WebFetchTool / HttpDownloadTool 的 execute() 走同步 httpx
（重试 + 退避 sleep）。agent.py 对 is_blocking=False 的工具在事件循环线程
直接执行 —— 网络慢时会把整个 FastAPI 事件循环冻住（2026-12-24 实测：
一次 web_search 超时重试导致全站 6 分钟无响应，上传/轮询全部排队）。
"""

import pytest

from backend.tools.download_tool import HttpDownloadTool
from backend.tools.web_tool import WebFetchTool, WebSearchTool

pytestmark = [pytest.mark.unit]


@pytest.mark.parametrize("tool_cls", [WebSearchTool, WebFetchTool, HttpDownloadTool])
def test_network_tools_declare_is_blocking(tool_cls):
    assert tool_cls.is_blocking is True
