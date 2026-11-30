# DiveTrail · 尾迹 云端部署

以下匿名统计接口供旧版客户端使用。开启开关后，只预览此后结束并经过一小时等待的合格对局。预览只在本机生成。点击确认才发送战绩，查看社区统计时单独查询汇总。上传的战绩字段为日期、赛季、赛段、模式、英雄、排名、伤害和用于去重的随机派生标记。导出日志与匿名统计各自独立。

1. 在现有 MatchLog CloudBase 环境的 PostgreSQL SQL 编辑器执行 [迁移文件](migrations/20261110090000_matchlog_community.sql)。也可用已登录的 CloudBase CLI 查看和应用项目迁移。
2. 用随机测试设备 ID 调用匿名登录，再带返回的访问令牌调用汇总接口。空测试赛段应返回 `{"ready":false}`。
3. 用保留测试赛季的合成对局验证提交和重发。核对匿名身份无法读明细、同一身份和同一对局标记只存一行、参与者不足五人时隐藏统计。上线前通过管理端按该测试赛季核对和处理试验数据。

管理员可打开 [MatchLog 环境的 PostgreSQL 控制台](https://tcb.cloud.tencent.com/dev?envId=matchlog-d0gaqb8vk26948890#/db/postgres)，在 SQL 编辑器查询匿名战绩表。查看最近七个自然日的对局日期与条数可执行：

```sql
SELECT day, count(*) AS matches
FROM matchlog_private.community_matches
WHERE day >= (now() AT TIME ZONE 'Asia/Shanghai')::date - 6
GROUP BY day
ORDER BY day DESC;
```

`day` 表示对局日期。采集日志可从桌面导出 JSON。排查上传请求可在 CloudBase 日志检索中查网关访问记录。

状态记录和匿名登录令牌保存在应用的数据目录，由桌面端调用 CloudBase，无需把管理密钥打进分发包。服务器按请求即时汇总，每个参与者需至少三局才计入，整体至少五名参与者才返回分布。此版没有定时任务。

- [腾讯云匿名登录](https://docs.cloudbase.net/http-api/auth/auth-sign-in-anonymously)
- [腾讯云数据库函数](https://docs.cloudbase.net/database/postgresql/rpc)
- [腾讯云数据库迁移](https://docs.cloudbase.net/cli-v1/db)

2026-11-11 已部署至 MatchLog 环境。真实网关验收确认匿名登录、未授权拒绝、同一虚构对局重发仅留一行、小样本隐藏。验收记录已从统计表清理。

## 匿名采集日志

桌面「采集日志」中的匿名提交使用[采集日志迁移](migrations/20261111090000_matchlog_diagnostic_upload.sql)和[反馈说明迁移](migrations/20261114090000_matchlog_anonymous_feedback.sql)。1.0 起可以附带至多 1,000 字说明，也可以只提交说明。旧客户端继续使用原接口。按顺序应用这两个迁移后，在 PostgreSQL SQL 编辑器运行以下查询，可查看报告、完整度、事件数和说明。用回执筛选后，查询 `events` 列可查看事件明细，分片按 `batch_index` 排序。

```sql
SELECT left(receipt, 16) AS receipt, min(received_at) AS received_at,
       requested_range, client_version, count(*) = max(batch_total) AS complete,
       sum(jsonb_array_length(events)) AS event_count, max(feedback) AS feedback
FROM matchlog_private.capture_log_batches
GROUP BY owner, receipt, requested_range, client_version
ORDER BY received_at DESC
LIMIT 50;
```

2026-11-11 已部署匿名采集日志迁移。使用一条合成事件验证匿名鉴权及重复提交去重，验收事件已清理。

2026-11-14 已部署反馈说明迁移。真实接口通过仅说明、说明随日志、旧版日志、重复提交和拒绝无授权请求的验证。用于验收的合成报告已清理。

## 下载单份日志

上传者在尾迹「采集日志」填写说明和选择范围后可直接点「提交」，也可先预览。将成功后显示的回执发给管理员。管理员可用上面的查询在控制台核对，也可在项目根目录直接按回执下载 JSON：

```powershell
pwsh -NoProfile -File tools/export_cloud_logs.ps1 -Receipt 0123456789abcdef
```

将示例值替换为实际回执。导出器需要已登录且有数据库查询权限的 CloudBase CLI，文件保存在 `output/reports/cloud-logs/`。它将该报告的分片按顺序合并为一份 JSON，便于随反馈发送。

## 下载全部云端日志

在管理员的 Windows 电脑进入项目根目录，用已登录且拥有查询权限的 CloudBase CLI，然后登记当前 Windows 设备。

```powershell
.venv/Scripts/python.exe -m matchlog.cloud_log_admin enroll --device-only
```

需要口令备用方式时，移除 `--device-only` 并在交互终端输入六位口令。配置仅在本机数据目录保存 Windows 设备指纹和口令校验值。CloudBase 查询仍由 CLI 的管理登录授权。

打开尾迹「采集日志」，点左侧的「下载云端日志」并选择保存位置。JSONL 每行记录一个云端分片，反馈说明只出现在首个分片。首行记录导出时刻，尾行记录报告数、分片数和事件数。通过 `report` 和 `batch_index` 可重组单份日志，通过 `batch_total` 核对该份日志是否收全。

### 自选问题截图（1.0.4）

依次应用旧日志迁移和 [附图迁移](migrations/20261120090000_feedback_images.sql)。
不附图沿用 v1/v2；有图才使用 v3。每份反馈最多两张压缩 JPEG，每个匿名身份每天最多八份带图报告。图片和说明都在私有日志表的第一个分批，沿用已有的管理员导出权限。云端日志 JSONL 的 `pictures` 字段是 JPEG 的 Base64，和同一行的 `receipt` 对应。用 `python tools/extract_feedback_images.py 导出文件.jsonl 新建输出目录` 可按回执还原。
