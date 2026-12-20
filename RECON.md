# 天工（Tiangong）每日登录积分 · 侦查记录

> 2026-12-20 实测整理。所有结论均来自真实请求，非推断。

## 积分机制

- 天工是「登录即签到」：每天首次登录赠送 300 积分，**当天北京时间午夜整清零**
  （实测 `mark/detail` 返回 `expire_at=1797782400000` = 2026-12-21 00:00:00 +08:00）。
- 没有可点击的签到按钮，积分发放挂在登录动作上。

## 关键接口（均需请求头 `K-Client-Id: 200000`，缺了报「无效的应用ID」）

| 用途 | 方法 | 地址 | 备注 |
| --- | --- | --- | --- |
| 登录态检查 | GET | `https://api.tiangong.cn/usercenter/v1/passport/check` | 返回 `data.is_login` |
| 积分总览 | POST | `https://api-cn.tiangong.cn/marketing/mark/get_user_benefits` | body `{}`；`mark_balance` 为总余额 |
| 积分明细 | POST | `https://api-cn.tiangong.cn/marketing/mark/detail` | body `{}`；`daily_credits.detail[].expire_at` 为过期毫秒时间戳 |

注意：`/marketing/*` 路由在 `api.tiangong.cn` 上返回 503（ALB），必须走 `api-cn.tiangong.cn`；
`usercenter` 路由只在 `api.tiangong.cn` 上存在。`work.tiangong.cn` 上 marketing 路由返回 410。

## 登录链路（验证码登录，兜底方案备料）

基址 `https://api.tiangong.cn`，前端 JS：`prod-skywork-web-bundle/static/js/index-*.js`。

| 用途 | 路径 | 已知请求体 |
| --- | --- | --- |
| 发送短信验证码 | POST `/usercenter/v1/sms/code` | `{phone, scene}`（scene 为场景标识，前端登录场景待确认） |
| 验证码登录/注册 | POST `/usercenter/v1/auth/sms` | 前端仅出现一次引用，请求体字段未完全挖出 |
| 密码登录 | POST `/usercenter/v1/passport/login` | 密码经 RSA 加密，公钥来自 `/usercenter/v1/passport/encrypt_key` |
| 加密登录 | POST `/usercenter/v1/passport/encrypt_login` | 同上 |

手机号校验规则（前端正则）：`/^1[23456789]\d{9}$/`。

## Cookie

- 登录相关字段只有两个：`k_sso_token`（SSO 令牌）+ `uid`（用户标识）。
  其余 clarity/ga/stripe/mediav 等均为广告跟踪字段，可丢弃。
- 实测最小集（仅 `k_sso_token`+`uid`）即可通过登录态检查。
- **跨天有效性待验证**：已挂定时任务在 2026-12-21 00:05 北京时间自动复测
  （`run_cookie_expiry_test.sh`，结果写入 `cookie-expiry-result.json`）。

## 脚本

- `tiangong_daily.py`：登录态检查 + 积分快照 + 过期时间。Cookie 从
  `TIANGONG_COOKIE` 环境变量或 `TIANGONG_COOKIE_FILE`（默认 `~/.tiangong-cookie`）读取，
  绝不打印凭据。退出码：0 正常 / 1 积分读取失败 / 2 配置错误或登录态失效。
- `tests/test_tiangong_daily.py`：6 个单元测试（FakeSession 模拟，不发真实请求）。

## 方案分叉（等 Cookie 跨天验证结果）

- **Cookie 跨天有效** → 无需每天登录，脚本定时查状态即可，300 分自动到账。
- **Cookie 每天失效** → 需每天凌晨验证码登录；验证码到手机，需用户辅助
  （手动输码或短信转发自动读取），届时再实现。