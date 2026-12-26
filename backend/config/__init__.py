import os

DEFAULT_BACKEND_HOST = "127.0.0.1"


def is_web_mode() -> bool:
    """检查是否运行在 web mode（提供静态文件服务）。"""
    return os.getenv("SAGE_WEB_MODE") == "1"


def backend_host(environ=None) -> str:
    """后端监听地址：``SAGE_BACKEND_HOST`` 环境变量，缺省仅回环。

    默认 ``127.0.0.1``（与桌面 / Web 模式的既有行为一致）。服务器部署需要
    直绑内网地址时显式设置；推荐做法仍是同机反向代理对外，本机后端不直接
    暴露（见 docs/technical/231-server-deployment.md）。
    """
    env = os.environ if environ is None else environ
    host = (env.get("SAGE_BACKEND_HOST") or "").strip()
    return host or DEFAULT_BACKEND_HOST


def backend_connect_host(environ=None) -> str:
    """可连接的后端主机：通配监听回落 127.0.0.1，IPv6 字面量加方括号。

    把 ``backend_host()`` 的监听地址换算成可用于 URL 的主机段：绑定
    ``0.0.0.0`` / ``::`` 时本机连接回落到 ``127.0.0.1``；绑定具体地址
    （如内网 IP）时沿用该地址，保证 ``BACKEND_URL`` 与实际监听一致。
    """
    host = backend_host(environ)
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host
