# Singapore Rain Alert · 新加坡降雨提醒

出门前知道附近是否已经下雨，或未来两小时是否有阵雨。脚本结合 [NEA 实测雨量](https://data.gov.sg/collections/1459/view) 和 [两小时预报](https://data.gov.sg/collections/1456/view)，只需要 Python 3.11+ 标准库。

## 运行方式

GitHub Actions 计划每五分钟检查一次，实际执行时间可能延迟。也可在 Actions 手动运行。推送代码不会发邮件。

- 监测区域和站点通过私有配置提供。公开日志只记录数量。没有配置时跳过查询和发送。
- 任一站点雨量大于零或任一区域预报含降雨关键词时触发。一个来源异常时继续使用另一个，两个来源都异常时任务失败。
- 通知共用 30 分钟冷却期。工作流串行运行，通过 Actions 缓存传递上次发送时间。缓存过期或被清理可能导致重复提醒。

## 选择监测地点

在本地创建已忽略的 `locations.local.json`。下面的例子使用虚构区域和站点，运行前请按 [两小时预报](https://api-open.data.gov.sg/v2/real-time/api/two-hr-forecast) 的 `area` 和 [雨量站清单](https://api-open.data.gov.sg/v2/real-time/api/rainfall) 的 `id` 填写。标签会显示在邮件里。

```json
{
  "areas": ["Demo North", "Demo South"],
  "stations": {"S001": "North", "S002": "South"}
}
```

`python rain_alert.py --dry-run` 会查询真实天气，保留原有冷却时间且不连接邮件服务器。环境变量 `RAIN_LOCATIONS` 优先于本地文件。GitHub Actions 仅读取密钥。

## 配置通知

在仓库的 Settings → Secrets and variables → Actions 添加下面的 Repository secrets。本机运行可设置同名环境变量。

| 名称 | 用途 |
| --- | --- |
| RAIN_LOCATIONS | 上述 JSON 的完整内容，必填 |
| SMTP_SERVER | 邮件服务器域名 |
| SMTP_PORT | 465 使用隐式 TLS，其他端口使用 STARTTLS |
| SMTP_USER | 登录邮箱，默认接收自己的提醒 |
| SMTP_PASS | SMTP 专用授权码 |
| TO_EMAIL | 可选的单个收件邮箱，留空时使用 SMTP_USER |

先运行 `python -m unittest -v` 离线验证，不会请求天气接口或投递邮件。配置完成后运行 `python rain_alert.py` 会查询实时天气，触发时会实际投递。不要提交邮箱、授权码或本地状态文件。
