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
import sys
from typing import Any, Callable, Mapping, Optional

import requests

COOKIE_ENV = "TIANGONG_COOKIE"
COOKIE_FILE_ENV = "TIANGONG_COOKIE_FILE"
DEFAULT_COOKIE_FILE = os.path.join(os.path.expanduser("~"), ".tiangong-cookie")

CHECK_LOGIN_PATH = "https://api.tiangong.cn/usercenter/v1/passport/check"
BENEFITS_PATH = "https://api-cn.tiangong.cn/marketing/mark/get_user_benefits"
DETAIL_PATH = "https://api-cn.tiangong.cn/marketing/mark/detail"

CLIENT_ID = "200000"
REQUEST_TIMEOUT = 20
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


def run(
    *,
    env: Optional[Mapping[str, str]] = None,
    session_factory: Callable[[], requests.Session] = requests.Session,
    output: Callable[[Mapping[str, Any]], None] = emit,
) -> int:
    try:
        cookie = load_cookie(env)
    except ConfigError as exc:
        output({"result": "CONFIG_ERROR", "ok": False, "message": str(exc)})
        return 2

    session = session_factory()
    try:
        is_login, error = check_login(session, cookie)
        if not is_login:
            output(
                {
                    "result": "LOGIN_EXPIRED",
                    "ok": False,
                    "message": error or "login session expired; re-login and update cookie",
                }
            )
            return 2
        try:
            benefits = fetch_benefits(session, cookie)
        except Exception as exc:
            output(
                {
                    "result": "BENEFITS_ERROR",
                    "ok": False,
                    "message": "login ok but benefits read failed: %s" % exc,
                }
            )
            return 1
        result: dict[str, Any] = {"result": "OK", "ok": True, "message": "login valid", **benefits}
        try:
            result.update(fetch_detail(session, cookie))
        except Exception as exc:
            # 明细只是附加诊断信息，读失败不影响主结果
            result["detail_error"] = str(exc)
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