"""行情网络预检；不修改系统代理，不记录凭据。"""

import argparse
import errno
import json
import os
import socket
from pathlib import Path
from urllib.parse import urlsplit

HOSTS = [
    "push2his.eastmoney.com",
    "finance.sina.com.cn",
    "www.cffex.com.cn",
    "api.tushare.pro",
]


def configure_session(session):
    mode = os.getenv("MARKET_DATA_NETWORK_MODE", "env")
    if mode not in ("env", "direct"):
        raise ValueError("MARKET_DATA_NETWORK_MODE只能为env或direct")
    session.trust_env = mode == "env"
    proxy = os.getenv("MARKET_DATA_PROXY")
    if proxy:
        session.trust_env = False
        session.proxies.update({"http": proxy, "https": proxy})
    return session


def diagnose():
    mode = os.getenv("MARKET_DATA_NETWORK_MODE", "env")
    proxy = os.getenv("MARKET_DATA_PROXY")
    if not proxy and mode == "env":
        proxy = (
            os.getenv("HTTPS_PROXY")
            or os.getenv("https_proxy")
            or os.getenv("ALL_PROXY")
            or os.getenv("all_proxy")
        )
    result = {"mode": mode, "checks": [], "permission_denied": False, "ready": False}
    if mode not in ("env", "direct"):
        result["reason"] = "无效网络模式"
        return result
    if proxy:
        parsed = urlsplit(proxy)
        try:
            host = parsed.hostname
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if not host:
                raise ValueError("代理URL缺少主机名")
            with socket.create_connection((host, port), timeout=5):
                pass
            result["checks"].append(
                {"target": "proxy", "host": host, "port": port, "status": "TCP可连接"}
            )
            result["ready"] = True
        except (OSError, ValueError) as exc:
            denied = getattr(exc, "errno", None) in (errno.EPERM, errno.EACCES)
            result["permission_denied"] = denied
            # 不打印完整代理URL，避免泄漏其中的用户名/密码。
            result["checks"].append(
                {
                    "target": "proxy",
                    "status": "权限拒绝" if denied else "连接失败",
                    "errno": getattr(exc, "errno", None),
                }
            )
            result["reason"] = (
                "当前进程连接代理被权限拒绝；不是已证实的代理停机"
                if denied
                else "代理端点不可连接，请在本机检查代理进程与端口"
            )
    if not proxy or not result["ready"]:
        for host in HOSTS:
            try:
                socket.getaddrinfo(host, 443)
                result["checks"].append(
                    {"target": "DNS", "host": host, "status": "解析成功"}
                )
            except OSError as exc:
                result["checks"].append(
                    {
                        "target": "DNS",
                        "host": host,
                        "status": "解析失败",
                        "errno": exc.errno,
                    }
                )
        if not proxy:
            result["ready"] = any(c["status"] == "解析成功" for c in result["checks"])
            if not result["ready"]:
                result["reason"] = "当前进程无法解析行情域名，请在本机终端对比验证"
    result["note"] = (
        "预检只验证代理TCP或DNS，不代表行情接口认证、响应与历史覆盖已通过。"
    )
    return result


def require_network():
    report = diagnose()
    if not report["ready"]:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print("采集未启动。请在本机终端运行：.venv/bin/python market_network.py")
        return False
    return True


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path)
    a = p.parse_args()
    result = diagnose()
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if a.output:
        a.output.parent.mkdir(parents=True, exist_ok=True)
        a.output.write_text(text)
    return 0 if result["ready"] else 4
