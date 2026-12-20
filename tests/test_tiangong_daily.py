import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tiangong_daily


class FakeResponse:
    def __init__(self, payload, *, status_code=200):
        self.status_code = status_code
        self.payload = payload
        self.text = json.dumps(payload)

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.responses.pop(0)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.responses.pop(0)

    def close(self):
        self.closed = True


def factory_for(responses):
    sessions = []

    def factory():
        session = FakeSession(responses)
        sessions.append(session)
        return session

    factory.sessions = sessions
    return factory


LOGIN_OK = FakeResponse({"code": 0, "data": {"is_login": True}})
LOGIN_EXPIRED = FakeResponse({"code": 0, "data": {"is_login": False}})
BENEFITS_OK = FakeResponse(
    {
        "code": 0,
        "data": {
            "mark_balance": 300,
            "membership_level": "free",
            "benefit_balance_map": {
                "daily_login_mark": {
                    "benefit_balance": 300,
                    "benefit_init_balance": 300,
                }
            },
        },
    }
)


class TiangongDailyTests(unittest.TestCase):
    def test_load_cookie_from_env_requires_sso_token(self):
        with self.assertRaises(tiangong_daily.ConfigError):
            tiangong_daily.load_cookie({"TIANGONG_COOKIE": "uid=abc"})

    def test_load_cookie_reads_file_without_printing_value(self):
        with tempfile.NamedTemporaryFile("w", suffix=".cookie", delete=False) as fh:
            fh.write("k_sso_token=secret-token; uid=abc")
            path = fh.name
        try:
            cookie = tiangong_daily.load_cookie({"TIANGONG_COOKIE_FILE": path})
            self.assertIn("k_sso_token", cookie)
        finally:
            os.unlink(path)

    def test_missing_cookie_is_config_error_exit_two(self):
        lines = []
        code = tiangong_daily.run(
            env={"TIANGONG_COOKIE_FILE": "/nonexistent/.tiangong-cookie-x"},
            output=lines.append,
        )
        self.assertEqual(2, code)
        self.assertEqual("CONFIG_ERROR", lines[-1]["result"])

    def test_login_ok_reads_benefits_snapshot(self):
        lines = []
        factory = factory_for([LOGIN_OK, BENEFITS_OK])
        code = tiangong_daily.run(
            env={"TIANGONG_COOKIE": "k_sso_token=t; uid=u"},
            session_factory=factory,
            output=lines.append,
        )
        self.assertEqual(0, code)
        last = lines[-1]
        self.assertEqual("OK", last["result"])
        self.assertEqual(300, last["mark_balance"])
        self.assertEqual(300, last["daily_login_balance"])
        # 请求必须携带 K-Client-Id
        headers = factory.sessions[0].calls[1][2]["headers"]
        self.assertEqual(tiangong_daily.CLIENT_ID, headers["K-Client-Id"])
        self.assertTrue(factory.sessions[0].closed)

    def test_login_expired_returns_exit_two(self):
        lines = []
        factory = factory_for([LOGIN_EXPIRED])
        code = tiangong_daily.run(
            env={"TIANGONG_COOKIE": "k_sso_token=t; uid=u"},
            session_factory=factory,
            output=lines.append,
        )
        self.assertEqual(2, code)
        self.assertEqual("LOGIN_EXPIRED", lines[-1]["result"])
        self.assertEqual(1, len(factory.sessions[0].calls))

    def test_benefits_error_keeps_login_ok_signal(self):
        lines = []
        factory = factory_for([LOGIN_OK, FakeResponse({"code": 500}, status_code=200)])
        code = tiangong_daily.run(
            env={"TIANGONG_COOKIE": "k_sso_token=t; uid=u"},
            session_factory=factory,
            output=lines.append,
        )
        self.assertEqual(1, code)
        self.assertEqual("BENEFITS_ERROR", lines[-1]["result"])


class FeishuNotifyTests(unittest.TestCase):
    def test_notify_skipped_without_webhook(self):
        result = {"result": "LOGIN_EXPIRED", "ok": False, "message": "x"}
        self.assertFalse(tiangong_daily.notify_failure(result, env={}))

    def test_notify_skipped_when_ok_under_fail_only(self):
        result = {"result": "OK", "ok": True, "message": "login valid"}
        env = {"FEISHU_WEBHOOK": "https://example.test/hook"}
        self.assertFalse(tiangong_daily.notify_failure(result, env=env))

    def test_notify_pushes_on_failure(self):
        calls = []

        def fake_post(url, json=None, timeout=None):
            calls.append((url, json))
            return FakeResponse({"code": 0})

        original = tiangong_daily.requests.post
        tiangong_daily.requests.post = fake_post
        try:
            result = {"result": "LOGIN_EXPIRED", "ok": False, "message": "expired"}
            env = {"FEISHU_WEBHOOK": "https://example.test/hook"}
            ok = tiangong_daily.notify_failure(result, env=env)
        finally:
            tiangong_daily.requests.post = original
        self.assertTrue(ok)
        self.assertEqual(1, len(calls))
        title = calls[0][1]["content"]["post"]["zh_cn"]["title"]
        self.assertEqual("Tiangong Daily", title)

    def test_benefits_error_triggers_feishu_in_run(self):
        lines = []
        calls = []

        def fake_post(url, json=None, timeout=None):
            calls.append(url)
            return FakeResponse({"code": 0})

        factory = factory_for([LOGIN_OK, FakeResponse({"code": 500}, status_code=200)])
        original = tiangong_daily.requests.post
        tiangong_daily.requests.post = fake_post
        try:
            code = tiangong_daily.run(
                env={"TIANGONG_COOKIE": "k_sso_token=t; uid=u",
                     "FEISHU_WEBHOOK": "https://example.test/hook"},
                session_factory=factory,
                output=lines.append,
            )
        finally:
            tiangong_daily.requests.post = original
        self.assertEqual(1, code)
        self.assertEqual("BENEFITS_ERROR", lines[-1]["result"])
        self.assertEqual(1, len(calls))


if __name__ == "__main__":
    unittest.main()