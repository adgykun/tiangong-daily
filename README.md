# 天工（Tiangong）每日登录积分自动化

百度天工（tiangong.cn）是「登录即签到」：每天首次登录赠送 **300 积分**，
**当天北京时间午夜整清零**（实测积分明细 `expire_at` 为当日 24:00 +08:00）。

本仓库做三件事：

1. 用保存的 Cookie 检查登录态是否仍然有效；
2. 有效则读取当日积分快照（总额 / 每日登录积分 / 过期时间）；
3. 失效则失败退出，提示重新登录并更新 Cookie。

天工没有可点击的签到按钮，积分发放挂在登录动作上。只要 Cookie（登录态）
还活着，每天会自动发放当日积分，无需任何额外动作。

## 凭据

| 变量 | 说明 |
| --- | --- |
| `TIANGONG_COOKIE` | 完整 Cookie 串；登录相关只需 `k_sso_token` + `uid` 两个字段，其余可删 |
| `TIANGONG_COOKIE_FILE` | 本地文件路径；未设置时尝试 `~/.tiangong-cookie` |

Cookie 获取：浏览器登录 `www.tiangong.cn` 后，从 DevTools → Network → 任意
`tiangong.cn` 请求头里复制整行 Cookie。凭据只从环境变量/本地忽略文件读取，
绝不打印、绝不入库。

## 本地运行

```bash
pip install -r requirements.txt
export TIANGONG_COOKIE_FILE=~/.tiangong-cookie   # 或 TIANGONG_COOKIE=...
python tiangong_daily.py
```

退出码：`0` 正常 · `1` 积分读取失败 · `2` 配置错误或登录态失效。

## 接口（2026-12-20 实测）

所有请求必须携带 `K-Client-Id: 200000`，否则报「无效的应用ID」。

| 用途 | 方法 | 地址 |
| --- | --- | --- |
| 登录态检查 | GET | `https://api.tiangong.cn/usercenter/v1/passport/check` |
| 积分总览 | POST | `https://api-cn.tiangong.cn/marketing/mark/get_user_benefits` |
| 积分明细 | POST | `https://api-cn.tiangong.cn/marketing/mark/detail` |

注意：`/marketing/*` 路由在 `api.tiangong.cn` 上返回 503（ALB），必须走
`api-cn.tiangong.cn`；`usercenter` 路由只在 `api.tiangong.cn` 上存在。

## GitHub Actions

`.github/workflows/tiangong-daily.yml` 每天三档 cron 错峰运行（脚本幂等，
重复跑只返回同一快照），仓库 Secrets 配置 `TIANGONG_COOKIE` 即可。
登录态失效时 job 失败并提示更新 Cookie。

⚠️ **secret 自动回写需要额外权限**：workflow 里的「Write back refreshed cookie」
步骤用 `gh secret set` 把续期后的新 Cookie 写回仓库 secret，但 GitHub 免费账户
默认**关闭** Repository secrets 写入权限，会报 `403 Resource not accessible by
integration`。已用 `continue-on-error` 兜底（回写失败只警告、不判 job 失败），
但 Cookie 滚动续期链会断，失效时需手动更新 Secret。彻底开启：电脑网页版打开
`github.com/settings/actions` → General → 勾选 Repository secrets 写入权限
（**手机网页版没有此入口**，需电脑或桌面版网站）。

## 免责声明

仅供个人学习交流，遵守平台服务条款，使用本项目产生的一切后果由使用者自行承担。