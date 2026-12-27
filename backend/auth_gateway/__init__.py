"""Sage 认证网关（M2）：账号/会话 + 每用户独立实例的监管与反向代理。

包名避开既有 ``backend/gateway/``（消息平台网关 telegram/discord/slack）。
入口：``python -m backend.auth_gateway <serve|add-user|...>``；
设计文档：docs/technical/238-gateway-auth-isolation.md。
"""
