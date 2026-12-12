# Singapore Rain Alert · 新加坡降雨提醒

出门前知道附近是否已经下雨，或未来两小时是否有阵雨。脚本结合 [NEA 实测雨量](https://data.gov.sg/collections/1459/view) 和 [两小时预报](https://data.gov.sg/collections/1456/view)，只需要 Python 3.11+ 标准库。

## 运行方式

GitHub Actions 计划每五分钟检查一次，实际执行时间可能延迟。也可在 Actions 手动运行。推送代码不会发邮件。

- 默认监测 Bukit Timah（S905）和 City（S108）。在 [rain_alert.py](rain_alert.py) 顶部修改地区和站点。使用公共区域名，避免把家庭住址写入代码或日志。
- 任一站点雨量大于零或任一区域预报含降雨关键词时触发。一个来源异常时继续使用另一个，两个来源都异常时任务失败。
- 通知共用 30 分钟冷却期。工作流串行运行，通过 Actions 缓存传递上次发送时间。缓存过期或被清理可能导致重复提醒。

## 配置通知

在仓库的 Settings → Secrets and variables → Actions 添加下面的 Repository secrets。本机运行可设置同名环境变量。

| 名称 | 用途 |
| --- | --- |
| SMTP_SERVER | 邮件服务器域名 |
| SMTP_PORT | 465 使用隐式 TLS，其他端口使用 STARTTLS |
| SMTP_USER | 登录邮箱，默认接收自己的提醒 |
| SMTP_PASS | SMTP 专用授权码 |
| TO_EMAIL | 可选的单个收件邮箱，留空时使用 SMTP_USER |

先运行 `python -m unittest -v` 离线验证，不会请求天气接口或投递邮件。配置完成后运行 `python rain_alert.py` 会查询实时天气，触发时会实际投递。不要提交邮箱、授权码或本地状态文件。
