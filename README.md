# BiliBili Monthly B Coin Coupon Cron

一个自用的 B站大会员月度权益自动化脚本：

- 查询大会员权益状态
- 领取 B币券 / 大会员福利
- B币券达到门槛时自动给指定 UP 主充电
- 根据 B站返回的权益周期，自动更新主 cron 的下次触发日期
- 搭配每日 fallback cron，避免因为周期变化或调度漂移漏领

> ⚠️ 风险提示：本脚本使用你自己的 B站 Cookie 登录态调用接口。请自行确认平台规则和账号风险。不要把 Cookie、真实配置、运行日志发给任何人。

## 文件说明

| 文件 | 说明 |
|---|---|
| `bili_monthly.py` | 主脚本，无内置 Cookie / token |
| `bili_monthly.config.example.json` | 示例配置，复制为 `bili_monthly.config.json` 后填写自己的值 |
| `.gitignore` | 防止误提交真实配置和 Cookie |

## 配置

复制示例配置：

```bash
cp bili_monthly.config.example.json bili_monthly.config.json
```

编辑 `bili_monthly.config.json`：

```json
{
  "primary_cron_id": "YOUR_PRIMARY_CRON_JOB_ID",
  "charge_up_mid": 123456789,
  "cookies_path": "/absolute/path/to/your/cookies.json",
  "primary_run_hour": 0,
  "primary_run_minute": 30
}
```

字段说明：

| 字段 | 说明 |
|---|---|
| `primary_cron_id` | 主 cron 的 job id，用于脚本自动更新下次精确触发时间 |
| `charge_up_mid` | 要自动充电的 UP 主 mid |
| `cookies_path` | 你的 B站 Cookie 文件绝对路径 |
| `primary_run_hour` | 主 cron 触发小时，默认 `0` |
| `primary_run_minute` | 主 cron 触发分钟，默认 `30` |

Cookie 文件格式示例：

```json
{
  "BiliBiliCookies": [
    "SESSDATA=YOUR_SESSDATA; bili_jct=YOUR_CSRF; DedeUserID=YOUR_UID"
  ]
}
```

## 两个 cron 的设计思路

### 1. 主 cron：精确触发

主 cron 负责真正执行月度任务：

1. 校验 B站登录态
2. 查询 `/x/vip/privilege/my`
3. 对 `state=0` 的权益执行领取：
   - `type=1`：B币券
   - `type=2`：大会员福利
4. 刷新钱包余额
5. 如果 B币券数量 `>= 2`，调用充电接口给配置里的 UP 主充电
6. 再次查询权益周期，用 `period_end_unix` 推算下次可领取日期
7. 调用 Hermes CLI 更新主 cron：

```bash
hermes cron edit <primary_cron_id> --schedule "<cron_expr>"
```

这样主任务不是固定每月 1 日跑，而是跟随 B站实际会员权益周期。

示例：

```bash
hermes cron create "30 0 30 * *" \
  --name "BiliBili B币券 精确触发" \
  --script bili_monthly.py
```

> 具体 CLI 参数可能随 Hermes 版本变化；也可以直接用 Hermes 的 cron 工具 / UI 创建。

### 2. fallback cron：每日静默兜底

fallback cron 每天跑一次同一个脚本，但通常不打扰用户：

- 没有可领权益、没有可充电余额时，脚本只输出：

```json
{"wakeAgent": false}
```

- 如果主 cron 日期漂移、B站周期变化、上次没跑到，fallback 会补上
- 如果 Cookie 失效，脚本会输出需要重新登录的提醒

建议设置成 `no_agent=true` 的 script-only watchdog，避免每天生成无意义通知。

示例：

```bash
hermes cron create "0 9 * * *" \
  --name "BiliBili B币券 每日 fallback" \
  --script bili_monthly.py \
  --no-agent
```

## 手动测试

```bash
python3 bili_monthly.py --dry-run
```

真实运行：

```bash
python3 bili_monthly.py
```

## 分享/开源前检查

请确认不要包含：

- `bili_monthly.config.json`
- `cookies.json`
- 任何包含 `SESSDATA`、`bili_jct`、`DedeUserID` 的文件
- 运行日志
- 你的真实 Hermes cron job id

可以用下面命令粗略扫描：

```bash
grep -RInE 'SESSDATA|bili_jct|DedeUserID|BiliBiliCookies|cookie|csrf|token|secret|password|api[_-]?key' .
```

注意：脚本源码中出现 `cookie` / `csrf` 变量名是正常的；真正危险的是实际值。

## Bark 通知

在本机的 `bili_monthly.config.json` 增加 `bark_key`（设备密钥）。可选设置 `bark_group` 和 `bark_ttl`，默认分别为 `example` 和 600。不要提交真实配置。

正式运行时，B 站明确返回未登录时提醒重新登录。充电接口返回成功且订单状态为 4，回查同一账号的券余额为 0 时发送充电成功通知。模拟运行、无操作、仅领券、接口异常或无法核实时静默。推送失败只在本地提示，不重试充电。
