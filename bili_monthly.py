#!/usr/bin/env python3
"""BiliBili 月度 B 币券领取 + 充电 + 自调度

Cron 触发 (`hermes cron run` 或定时器) → 此脚本：
  1. 校验登录
  2. 查询 /x/vip/privilege/my 拿各 type 的 state + period_end_unix
  3. 对 state=0 的 type 1 (B币券) / type 2 (大会员福利) 调 receive
  4. wallet.coupon_balance >= 2 时全充给 config 中的 UP
  5. 用 period_end_unix 推算下次精确日期，调 hermes cron edit 更新 primary 调度
  6. stdout 最后一行 JSON 是 wakeAgent gate；noop 时整体仅一行 gate=false（agent/no_agent 两种模式都静默）

CLI: bili_monthly.py [--dry-run]   (cron 触发时无 args，默认 real run)
"""

from __future__ import annotations
import datetime
import http.client as http_client
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPT_DIR / "bili_monthly.config.json"

NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
PRIVILEGE_URL = "https://api.bilibili.com/x/vip/privilege/my"
RECEIVE_URL = "https://api.bilibili.com/x/vip/privilege/receive"
CHARGE_URL = "https://api.bilibili.com/x/ugcpay/web/v2/trade/elec/pay/quick"

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
CST = datetime.timezone(datetime.timedelta(hours=8))

TYPE_LABELS = {1: "B币券", 2: "大会员福利"}


def emit_and_exit(report_lines: list[str] | None, wake: bool, code: int = 0) -> None:
    if report_lines:
        sys.stdout.write("\n".join(report_lines) + "\n")
    sys.stdout.write(json.dumps({"wakeAgent": wake}) + "\n")
    sys.stdout.flush()
    sys.exit(code)


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text())


def load_cookies(path: str) -> tuple[str, dict[str, str]]:
    raw = Path(path).read_text()
    raw = re.sub(r"//[^\n]*", "", raw)
    raw = re.sub(r",(\s*[}\]])", r"\1", raw)
    data = json.loads(raw)
    cookie_str = data["BiliBiliCookies"][0] if isinstance(data, dict) else data
    parts: dict[str, str] = {}
    for p in cookie_str.split(";"):
        p = p.strip()
        if "=" in p:
            k, v = p.split("=", 1)
            parts[k.strip()] = v.strip()
    return cookie_str, parts


def http(method: str, url: str, *, cookie: str, form: dict | None = None, timeout: int = 15) -> dict:
    headers = {
        "User-Agent": UA,
        "Cookie": cookie,
        "Referer": "https://www.bilibili.com/",
        "Origin": "https://www.bilibili.com",
    }
    data = None
    if form:
        data = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode("utf-8")
    return json.loads(body)


def notify(cfg: dict, title: str, body: str) -> None:
    key = cfg.get("bark_key")
    if not key:
        return
    try:
        path = "/".join(urllib.parse.quote(part, safe="") for part in (key, title, body))
        query = urllib.parse.urlencode({
            "group": cfg.get("bark_group", "example"),
            "ttl": cfg.get("bark_ttl", 600),
        })
        conn = http_client.HTTPSConnection("api.day.app", timeout=10)
        try:
            conn.request("GET", f"/{path}?{query}")
            response = conn.getresponse()
            if response.status != 200 or json.load(response).get("code") != 200:
                raise ValueError("Bark rejected notification")
        finally:
            conn.close()
    except Exception:
        # Exceptions can include the device key. Never retry the charge.
        sys.stderr.write("[bili_monthly] Bark 推送失败\n")
        return
    sys.stderr.write("[bili_monthly] Bark 已接受推送\n")


def wallet_balance(nav: dict) -> int:
    data = nav["data"]
    balance = data["wallet"]["coupon_balance"]
    if (nav.get("code") != 0 or data.get("isLogin") is not True
            or type(balance) not in (int, float) or balance < 0 or int(balance) != balance):
        raise ValueError("无法核实券余额")
    return int(balance)


def schedule_expr_from_period_end(period_end_unix: int, hour: int, minute: int) -> tuple[str, str]:
    """Return (cron_expr, human_display) for the next claim day."""
    dt = datetime.datetime.fromtimestamp(period_end_unix, CST)
    if dt.hour != 0 or dt.minute != 0:
        dt = dt + datetime.timedelta(minutes=30)
    day = dt.day
    expr = f"{minute} {hour} {day} * *"
    human = f"每月 {day} 日 {hour:02d}:{minute:02d} CST"
    return expr, human


def update_primary_schedule(primary_id: str, expr: str) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            ["hermes", "cron", "edit", primary_id, "--schedule", expr],
            check=False, capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            return False, (result.stderr or result.stdout or "non-zero exit").strip().splitlines()[-1][:120]
        return True, "ok"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"[:120]


def main() -> None:
    dry = "--dry-run" in sys.argv

    try:
        cfg = load_config()
    except Exception as exc:
        emit_and_exit([f"⚠ 配置加载失败：{exc}"], wake=False, code=1)
        return

    primary_id = (cfg.get("primary_cron_id") or "").strip()
    up_mid = int(cfg.get("charge_up_mid", 0))
    cookies_path = cfg.get("cookies_path") or ""
    hour = int(cfg.get("primary_run_hour", 0))
    minute = int(cfg.get("primary_run_minute", 30))

    if not up_mid or not cookies_path:
        emit_and_exit(["⚠ 配置不完整：缺 charge_up_mid 或 cookies_path"], wake=False, code=1)
        return

    try:
        cookie_str, ck = load_cookies(cookies_path)
        csrf = ck.get("bili_jct") or ""
        if not csrf:
            raise ValueError("cookies 缺 bili_jct")
    except Exception as exc:
        emit_and_exit([f"⚠ Cookie 加载失败：{exc}"], wake=False, code=1)
        return

    warnings = []

    def request(method, url, *, form=None, reporting=False):
        result = http(method, url, cookie=cookie_str, form=form)
        if result.get("code") == -101 or (
            url == NAV_URL and result.get("code") == 0
            and (result.get("data") or {}).get("isLogin") is False
        ):
            if not dry:
                notify(cfg, "B站 Cookie 已失效", "请重新登录后再运行大会员领券充电脚本。")
            warnings.append("⚠ BiliBili cookie 已失效，需要重新登录")
            if reporting:
                return {}
            emit_and_exit(warnings, wake=True)
        return result

    # 1. 校验登录
    try:
        nav = request("GET", NAV_URL)
        coupon_now = wallet_balance(nav)
        nav_data = nav["data"]
    except Exception:
        emit_and_exit(["无法查询登录状态或券余额"], wake=False, code=1)
        return

    coin_now = float(nav_data.get("money") or 0)

    # 2. 查询权益状态
    try:
        priv = request("GET", PRIVILEGE_URL)
        if priv.get("code") != 0 or not isinstance(priv.get("data", {}).get("list"), list):
            raise ValueError("权益接口异常")
    except Exception as exc:
        sys.stderr.write(f"[bili_monthly] privilege query failed: {exc}\n")
        emit_and_exit(None, wake=False)
        return

    plist = (priv.get("data") or {}).get("list") or []
    state_by_type = {p.get("type"): p for p in plist if isinstance(p, dict)}

    claimable_types = [t for t in (1, 2) if (state_by_type.get(t) or {}).get("state") == 0]
    can_charge = coupon_now >= 2

    actions_planned = bool(claimable_types) or can_charge

    # 3. Noop 早退（但顺手 drift-correct primary 调度）
    if not actions_planned:
        t1 = state_by_type.get(1)
        if (
            not dry
            and primary_id
            and t1
            and t1.get("period_end_unix")
        ):
            expr, _ = schedule_expr_from_period_end(int(t1["period_end_unix"]), hour, minute)
            update_primary_schedule(primary_id, expr)
        emit_and_exit(None, wake=False)
        return

    # 4. 领取
    claim_results: list[tuple[int, str]] = []
    for t in claimable_types:
        if dry:
            claim_results.append((t, "dry-run 跳过"))
            continue
        try:
            r = request(
                "POST",
                f"{RECEIVE_URL}?type={t}&csrf={urllib.parse.quote(csrf)}",
            )
            if r.get("code") == 0:
                claim_results.append((t, "成功"))
            else:
                claim_results.append((t, f"失败：{r.get('message') or r.get('code')}"))
        except Exception as exc:
            claim_results.append((t, f"异常：{type(exc).__name__}: {exc}"))

    # 5. 刷新钱包
    coupon_after = coupon_now
    if not dry:
        try:
            nav2 = request("GET", NAV_URL)
            coupon_after = wallet_balance(nav2)
        except Exception:
            emit_and_exit(["无法刷新券余额，跳过充电"], wake=False, code=1)
            return

    # 6. 充电
    verified = False
    charge_status: str | None = None
    if coupon_after >= 2:
        if dry:
            charge_status = f"dry-run 跳过（可充 {coupon_after} 张）"
        else:
            try:
                r = request(
                    "POST",
                    CHARGE_URL,
                    form={
                        "bp_num": str(coupon_after),
                        "up_mid": str(up_mid),
                        "oid": str(up_mid),
                        "otype": "up",
                        "csrf": csrf,
                    },
                )
                if r.get("code") == 0:
                    charge_status = "未能核实充电结果"
                    if (r.get("data") or {}).get("status") == 4:
                        after = request("GET", NAV_URL)
                        verified = (wallet_balance(after) == 0 and nav_data.get("mid")
                                    and after["data"].get("mid") == nav_data["mid"])
                        if verified:
                            charge_status = f"成功，{coupon_after} 张 → UP {up_mid}"
                else:
                    charge_status = f"失败：{r.get('message') or r.get('code')}"
            except Exception as exc:
                charge_status = f"异常：{type(exc).__name__}: {exc}"

    # 7. 再查权益拿新 period_end
    next_human = "未知"
    sched_msg = "未更新"
    try:
        priv2 = request("GET", PRIVILEGE_URL, reporting=True)
        t1_new = next(
            (p for p in (priv2.get("data") or {}).get("list", []) if p.get("type") == 1),
            None,
        )
        if t1_new and t1_new.get("period_end_unix"):
            pend = int(t1_new["period_end_unix"])
            dt_next = datetime.datetime.fromtimestamp(pend, CST)
            next_human = dt_next.strftime("%Y-%m-%d %H:%M CST")
            expr, expr_human = schedule_expr_from_period_end(pend, hour, minute)
            if not dry and primary_id:
                ok, msg = update_primary_schedule(primary_id, expr)
                sched_msg = f"{'已更新' if ok else '更新失败'}: {expr_human}{'' if ok else f' ({msg})'}"
            else:
                sched_msg = f"dry-run / 无 primary id，跳过更新（应设：{expr_human}）"
    except Exception as exc:
        sched_msg = f"查询新周期失败：{type(exc).__name__}: {exc}"

    if verified:
        notify(cfg, "B站充电成功",
               f"已给 UP {up_mid} 充电 {coupon_after} B 币，剩余 B 币券 0。下次可领：{next_human}")

    # 8. 报告
    lines = ["📺 BiliBili 月度任务", *warnings]
    for t, st in claim_results:
        lines.append(f"- 领取 {TYPE_LABELS.get(t, f'type{t}')}: {st}")
    if charge_status is not None:
        lines.append(f"- 充电 UP {up_mid}: {charge_status}")
    elif claim_results:
        lines.append(f"- 充电: 跳过（B币券 {coupon_after} 张不足 2）")
    lines.append(f"- 钱包: 硬币 {coin_now:.0f} / 充电前 B币券 {coupon_after} 张（领前 {coupon_now}）")
    lines.append(f"- 下次可领: {next_human}")
    lines.append(f"- 主调度: {sched_msg}")

    emit_and_exit(lines, wake=True)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        sys.stderr.write(f"[bili_monthly] uncaught: {type(exc).__name__}: {exc}\n")
        sys.stdout.write(json.dumps({"wakeAgent": False}) + "\n")
        sys.exit(1)
