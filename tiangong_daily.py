#!/usr/bin/env python3
"""Baidu Tiangong (天工) daily login-points checker.

天工的积分机制是「登录即签到」：每天首次登录赠送 300 积分
（benefit_balance_map.daily_login_mark），积分次日失效。
本脚本不做签到动作（没有可点的按钮），只做三件事：

  1. 用保存的 Cookie 检查登录态是否仍然有效；
  2. 有效则读取当日积分快照（总额 / 每日登录积分）；
  3. 失效则退出码 2，提示需要重新登录并更新 Cookie。

凭据只从环境变量或本地忽略文件读取，绝不打印：
    TIANGONG_COOKIE          完整 Cookie 串（含 k_sso_token、uid）
    TIANGONG_COOKIE_FILE     本地文件路径；未设置时尝试 ~/.tiangong-cookie

接口（2026-12-20 实测）：
    GET  https://api.tiangong.cn/usercenter/v1/passport/check   登录态
    POST https://api-cn.tiangong.cn/marketing/mark/get_user_benefits  积分
所有请求必须携带 K-Client-Id: 200000，否则报「无效的应用ID」。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Callable, Mapping, Optional

import requests

COOKIE_ENV = "TIANGONG_COOKIE"
COOKIE_FILE_ENV = "TIANGONG_COOKIE_FILE"
DEFAULT_COOKIE_FILE = os.path.join(os.path.expanduser("~"), ".tiangong-cookie")

CHECK_LOGIN_PATH = "https://api.tiangong.cn/usercenter/v1/passport/check"
BENEFITS_PATH = "https://api-cn.tiangong.cn/marketing/mark/get_user_benefits"
DETAIL_PATH = "https://api-cn.tiangong.cn/marketing/mark/detail"
# 登录态续期：实测 GET 该接口会下发新的 k_sso_token（Set-Cookie，
# Max-Age=3888000 即 45 天），属于滑动过期——每次调用都重置有效期。
REFRESH_PATH = "https://api.tiangong.cn/usercenter/v1/passport/refresh"

CLIENT_ID = "200000"
REQUEST_TIMEOUT = 20

# 失败飞书推送：与 Dumate Daily 共用同一个 FEISHU_WEBHOOK secret。
# 默认 fail-only（成功静默），TIANGONG_NOTIFY_POLICY=always 可改为每次都推。
FEISHU_WEBHOOK_ENV = "FEISHU_WEBHOOK"
NOTIFY_POLICY_ENV = "TIANGONG_NOTIFY_POLICY"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Safari/537.36"
)


class ConfigError(ValueError):
    """Configuration or credential input error."""


def emit(payload: Mapping[str, Any]) -> None:
    """Write one machine-readable JSON line."""
    print(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str),
        flush=True,
    )


def load_cookie(env: Optional[Mapping[str, str]] = None) -> str:
    """Load the cookie without ever printing its value."""
    values = os.environ if env is None else env
    raw = str(values.get(COOKIE_ENV, "") or "").strip()
    if not raw:
        configured_path = str(values.get(COOKIE_FILE_ENV, "") or "").strip()
        path = configured_path or DEFAULT_COOKIE_FILE
        if configured_path or os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    raw = handle.read().strip()
            except OSError as exc:
                raise ConfigError("cannot read cookie file: %s" % exc) from exc
    if not raw:
        raise ConfigError(
            "TIANGONG_COOKIE or TIANGONG_COOKIE_FILE is not configured"
        )
    if "k_sso_token" not in raw:
        raise ConfigError("cookie is missing k_sso_token; re-login required")
    return raw


def _headers(cookie: str) -> dict[str, str]:
    return {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "K-Client-Id": CLIENT_ID,
        "Origin": "https://www.tiangong.cn",
        "Referer": "https://www.tiangong.cn/",
        "Cookie": cookie,
    }


def check_login(session: requests.Session, cookie: str) -> tuple[bool, Optional[str]]:
    """Return (is_login, error)."""
    try:
        response = session.get(
            CHECK_LOGIN_PATH, headers=_headers(cookie), timeout=REQUEST_TIMEOUT
        )
        if response.status_code != 200:
            return False, "login check HTTP %d" % response.status_code
        payload = response.json()
        if payload.get("code") != 0:
            return False, "login check code=%s" % payload.get("code")
        return bool(payload.get("data", {}).get("is_login")), None
    except Exception as exc:
        return False, "login check failed: %s" % exc


def fetch_benefits(session: requests.Session, cookie: str) -> dict[str, Any]:
    """Read points snapshot; raises on transport/envelope errors."""
    response = session.post(
        BENEFITS_PATH,
        headers={**_headers(cookie), "Content-Type": "application/json"},
        data="{}",
        timeout=REQUEST_TIMEOUT,
    )
    if response.status_code != 200:
        raise RuntimeError("benefits HTTP %d" % response.status_code)
    payload = response.json()
    if payload.get("code") != 0:
        raise RuntimeError("benefits code=%s" % payload.get("code"))
    data = payload.get("data") or {}
    daily = (data.get("benefit_balance_map") or {}).get("daily_login_mark") or {}
    return {
        "mark_balance": data.get("mark_balance"),
        "membership_level": data.get("membership_level"),
        "daily_login_balance": daily.get("benefit_balance"),
        "daily_login_init_balance": daily.get("benefit_init_balance"),
    }


def fetch_detail(session: requests.Session, cookie: str) -> dict[str, Any]:
    """Read the points ledger; daily credits carry a Beijing-midnight expire_at."""
    response = session.post(
        DETAIL_PATH,
        headers={**_headers(cookie), "Content-Type": "application/json"},
        data="{}",
        timeout=REQUEST_TIMEOUT,
    )
    if response.status_code != 200:
        raise RuntimeError("detail HTTP %d" % response.status_code)
    payload = response.json()
    if payload.get("code") != 0:
        raise RuntimeError("detail code=%s" % payload.get("code"))
    data = payload.get("data") or {}
    daily = data.get("daily_credits") or {}
    entries = daily.get("detail") or []
    expires_at = None
    if entries and isinstance(entries[0], dict):
        expires_at = entries[0].get("expire_at")
    return {
        "total_credits": data.get("total_credits"),
        "daily_credits_balance": daily.get("credits_balance"),
        "daily_credits_expire_at_ms": expires_at,
    }


def _post_feishu(webhook: str, title: str, content: str) -> bool:
    """Push one rich-text message to a Feishu webhook; returns success."""
    payload = {
        "msg_type": "post",
        "content": {
            "post": {
                "zh_cn": {
                    "title": title,
                    "content": [
                        [{"tag": "text", "text": line}]
                        for line in content.splitlines()
                        if line.strip()
                    ],
                }
            }
        },
    }
    try:
        response = requests.post(webhook, json=payload, timeout=REQUEST_TIMEOUT)
        if not 200 <= int(response.status_code) < 300:
            return False
        # 飞书失败时也返回 HTTP 200，必须看响应体里的业务码。
        try:
            body = response.json()
        except ValueError:
            return True
        if isinstance(body, dict):
            for key in ("code", "StatusCode", "errcode"):
                if key in body:
                    try:
                        return int(body.get(key) or 0) in (0, 200, 1000)
                    except (TypeError, ValueError):
                        return True
        return True
    except requests.RequestException:
        return False


def refresh_login(session: requests.Session, cookie: str) -> tuple[Optional[str], Optional[str]]:
    """Slide the login session forward. Returns (new_cookie, error).

    实测 GET /usercenter/v1/passport/refresh 会下发新的 k_sso_token
    （Set-Cookie，Max-Age=45 天），属于滑动过期：每次调用重置有效期。
    返回的新 cookie 供 CI 回写 secret；失败不阻断主流程。
    """
    try:
        response = session.get(
            REFRESH_PATH, headers=_headers(cookie), timeout=REQUEST_TIMEOUT
        )
        if response.status_code != 200:
            return None, "refresh HTTP %d" % response.status_code
        payload = response.json()
        if payload.get("code") != 0:
            return None, "refresh code=%s msg=%s" % (payload.get("code"), payload.get("msg"))
        set_cookie = response.headers.get("Set-Cookie", "") or ""
        match = re.search(r"k_sso_token=([^;]+)", set_cookie)
        if not match:
            return None, "refresh returned no new k_sso_token"
        new_token = match.group(1)
        # 用新 token 替换旧 token，保留 uid 等其余字段
        parts = []
        for item in cookie.split(";"):
            item = item.strip()
            if item.startswith("k_sso_token="):
                parts.append("k_sso_token=" + new_token)
            elif item:
                parts.append(item)
        return "; ".join(parts), None
    except Exception as exc:
        return None, "refresh failed: %s" % exc


def notify_failure(
    result: Mapping[str, Any],
    *,
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    """Fail-only Feishu push. Returns True when a message was delivered."""
    values = os.environ if env is None else env
    webhook = str(values.get(FEISHU_WEBHOOK_ENV, "") or "").strip()
    if not webhook:
        return False
    policy = str(values.get(NOTIFY_POLICY_ENV, "fail-only") or "fail-only").lower()
    if policy in ("fail-only", "fail_only", "failure") and result.get("ok"):
        return False
    lines = [
        "天工每日积分任务失败。",
        "结果: %s" % result.get("result"),
        "原因: %s" % result.get("message"),
        "处理: 重新登录 www.tiangong.cn，导出 Cookie 后更新仓库 secret TIANGONG_COOKIE。",
    ]
    return _post_feishu(webhook, "Tiangong Daily", "\n".join(lines))


def run(
    *,
    env: Optional[Mapping[str, str]] = None,
    session_factory: Callable[[], requests.Session] = requests.Session,
    output: Callable[[Mapping[str, Any]], None] = emit,
) -> int:
    try:
        cookie = load_cookie(env)
    except ConfigError as exc:
        result = {"result": "CONFIG_ERROR", "ok": False, "message": str(exc)}
        output(result)
        notify_failure(result, env=env)
        return 2

    session = session_factory()
    try:
        is_login, error = check_login(session, cookie)
        if not is_login:
            result = {
                "result": "LOGIN_EXPIRED",
                "ok": False,
                "message": error or "login session expired; re-login and update cookie",
            }
            output(result)
            notify_failure(result, env=env)
            return 2
        try:
            benefits = fetch_benefits(session, cookie)
        except Exception as exc:
            result = {
                "result": "BENEFITS_ERROR",
                "ok": False,
                "message": "login ok but benefits read failed: %s" % exc,
            }
            output(result)
            notify_failure(result, env=env)
            return 1
        result: dict[str, Any] = {"result": "OK", "ok": True, "message": "login valid", **benefits}
        try:
            result.update(fetch_detail(session, cookie))
        except Exception as exc:
            # 明细只是附加诊断信息，读失败不影响主结果
            result["detail_error"] = str(exc)
        # 保活：滑动续期登录态，并把轮换后的新 cookie 交给 CI 回写 secret。
        # 失败不阻断主流程（cookie 本来还活着，只是这次没续上）。
        new_cookie, refresh_error = refresh_login(session, cookie)
        if new_cookie:
            result["refreshed"] = True
            result["new_cookie"] = new_cookie
        else:
            result["refreshed"] = False
            result["refresh_error"] = refresh_error
        output(result)
        return 0
    finally:
        close = getattr(session, "close", None)
        if callable(close):
            close()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Tiangong daily login-points checker")
    parser.add_argument("--quiet", action="store_true", help="only print the final line")
    args = parser.parse_args(argv)
    code = run()
    return code


if __name__ == "__main__":
    sys.exit(main())