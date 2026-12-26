"""蜂巢群（Hive room）协作底座（Agent Hive P1，2026-12-26）。

对标 dsh-Go agent-hive 的"群 = 记录 + 确定性投影"模型：
- ``room_projection``：事件记录 → 视图的纯函数（与到达顺序无关）；
- ``room_names``：座位中文主题命名；
- ``room_scheduler``：确定性派活建议（不落状态、不调 LLM）；
- ``room_store`` / ``room_service``：SQLite 落盘与命令面。
"""
