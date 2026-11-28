# -*- coding: utf-8 -*-
"""
main.py —— 布吉岛公会管理脚本(全自动版)入口
=============================================
流程:读取配置 → 初始化 → 窗口置前 → /guild list → 逐人 /guild member →
      判定(继承规则)→ /gc 通知 → 执行 升/降/踢 → 输出报告

运行:
    python main.py [--config 配置文件] [--admin 管理员] [--log 日志路径]
                   [--options 游戏配置路径] [--dry-run]

首次运行自动生成 config.json;所有业务参数均在配置中,请阅读《配置说明.md》。
"""
import argparse
import json
import os
import re
import sys
import threading
import time

from pynput import keyboard

import config as config_mod
from actions import ActionExecutor, build_notification, decide_actions, new_rank_after
from config import console
from log_watcher import LogWatcher, detect_encoding
from parsers import ParseError, parse_guild_list, parse_guild_member
from reporter import write_action_report, write_contribution_report
from window_input import HumanInput, activate_window, find_game_window

DEFAULT_CONFIG_FILE = "config.json"

# ---------------------------------------------------------------------------
# 暂停机制(原脚本继承:pynput 全局监听)
# ---------------------------------------------------------------------------
_paused = False
_pause_lock = threading.Lock()


def _toggle_pause():
    global _paused
    with _pause_lock:
        _paused = not _paused
    console(f">>> 脚本已{'暂停' if _paused else '继续'}(按 {_pause_key_name} 切换) <<<")


def _on_press(key):
    try:
        if key == _pause_key:
            _toggle_pause()
    except Exception:
        pass


_pause_key = None
_pause_key_name = "?"


def start_pause_listener(pause_key_cfg):
    """启动暂停键监听(pynput)。支持单字符('u')或特殊键名('esc')。"""
    global _pause_key, _pause_key_name
    _pause_key_name = str(pause_key_cfg)
    if len(str(pause_key_cfg)) == 1:
        _pause_key = keyboard.KeyCode.from_char(str(pause_key_cfg))
    else:
        _pause_key = getattr(keyboard.Key, str(pause_key_cfg), keyboard.KeyCode.from_char("u"))
    listener = keyboard.Listener(on_press=_on_press)
    listener.daemon = True
    listener.start()
    return listener


def wait_if_paused():
    while True:
        with _pause_lock:
            if not _paused:
                return
        time.sleep(0.1)


# ---------------------------------------------------------------------------
# 管理员名自动识别与待办持久化(断点续做)
# ---------------------------------------------------------------------------
def auto_detect_admin(cfg):
    """从游戏日志启动参数 '--username, <ID>' 识别管理员名;配置已填则直接返回。"""
    if cfg.get("admin"):
        return cfg["admin"]
    path = cfg.get("game_log", "")
    try:
        with open(path, encoding=detect_encoding(path, cfg.get("log_encoding", "auto")),
                  errors="replace") as f:
            for line in f:
                m = re.search(r"--username\s*[,，]?\s*([^\s,，]+)", line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return ""


def pending_path_of(cfg):
    return os.path.join(cfg.get("report_dir", "reports"), "pending_actions.json")


def load_pending(path):
    """读取待办文件;不存在或损坏返回空列表。"""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("items", []) if isinstance(data, dict) else []
        return [it for it in items if isinstance(it, dict) and it.get("player") and it.get("actions")]
    except (OSError, json.JSONDecodeError):
        return []


def save_pending(path, guild_name, items):
    """写入待办文件(已完成项已从 items 中移除,未完成的保留)。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"guild_name": guild_name or "", "items": items},
                  f, ensure_ascii=False, indent=2)


def run_pending(cfg, watcher, human, hwnd, executor, path):
    """断点续做:读取上次未完成(或失败)的操作,询问后执行,并更新待办文件。
    返回 (continue_stat, remaining):是否继续新的统计 + 仍未完成的项。
    不进行任何新的统计查询。"""
    items = load_pending(path)
    if not items:
        return True, []
    sw = cfg["switches"]
    console(f"\n=== 发现上次未完成操作 {len(items)} 条(不进行新的统计查询)===")
    for it in items:
        console(f"  {it['player']}: {'/'.join(it['actions'])} | 等级 {it.get('rank','?')} | "
                f"周贡献 {it.get('weekly','?')} | 状态 {it.get('status','pending')}")
    do_exec = False
    if sw["execution_enabled"]:
        try:
            ans = input("是否执行以上操作?输入 y 或直接回车=执行,输入 n=跳过(保留待下次): ").strip().lower()
        except EOFError:
            ans = "n"
        do_exec = (ans != "n")
    else:
        console("(dry-run:不执行,保留待下次)")

    remaining = []
    if do_exec:
        for it in items:
            wait_if_paused()
            console(f"  执行 {it['player']}: {it['actions']}")
            results = executor.execute_actions(it["player"], it["actions"])
            done = sum(1 for _, ok, _ in results if ok)
            if done == len(results):
                console(f"    ✓ {it['player']} 全部完成,已从待办移除")
                continue  # 完成 → 不写回待办
            it["actions"] = it["actions"][done:]  # 剩余动作保留,下次继续
            it["status"] = "failed"
            failed = next(((a, e) for a, ok, e in results if not ok), None)
            it["error"] = f"执行失败({failed[0]}): {failed[1]}" if failed else "未执行"
            console(f"    ⚠ {it['player']} 未完成: {it['error']}")
            remaining.append(it)
    else:
        remaining = items  # 用户选择跳过:全部保留

    save_pending(path, cfg.get("guild_name") or "", remaining)
    if remaining:
        console(f"仍有 {len(remaining)} 条未完成,已保留在待办文件,下次启动可继续")
    else:
        console("全部待办操作已完成")
    try:
        ans = input("直接退出(回车)还是继续新的统计操作(输入 c 回车)?: ").strip().lower()
    except EOFError:
        ans = ""
    return ans != "c", remaining


# ---------------------------------------------------------------------------
# 查询原语
# ---------------------------------------------------------------------------
def send_and_capture(watcher, human, hwnd, cmd, timeout, verbose=True):
    """发送命令并等待日志出现公会面板响应块(消息级切分)。
    返回块行列表;超时返回 None。"""
    if hwnd is not None:
        activate_window(hwnd)
    if verbose:
        console(f"  → {cmd}")
    human.send_command(cmd, wait=False)
    return watcher.wait_for_chat_block(timeout=timeout)


def query_guild_list(cfg, watcher, human, hwnd):
    """查询并解析 /guild list。失败抛 RuntimeError。"""
    cmds = cfg["commands"]
    cmd = cmds["guild_list"]
    retries = int(cfg["timeouts"].get("max_retries", 3))
    timeout = float(cfg["timeouts"].get("response_wait", 12.0))
    last_err = None
    for attempt in range(1, retries + 1):
        wait_if_paused()  # 任务原子边界:指令发出前暂停(恢复后从本条任务起点重试,不丢任务)
        console(f"[{attempt}/{retries}] 发送 {cmd} ...")
        block = send_and_capture(watcher, human, hwnd, cmd, timeout)
        if not block:
            last_err = "等待响应超时"
            continue
        try:
            info = parse_guild_list(block, cfg["rank_names"])
            if cfg.get("guild_name") and info["guild_name"] != cfg["guild_name"]:
                last_err = f"公会名不匹配: 期望 {cfg['guild_name']},实际 {info['guild_name']}"
                continue
            return info
        except ParseError as e:
            last_err = str(e)
    raise RuntimeError(f"/guild list 解析失败: {last_err}")


def query_member(cfg, watcher, human, hwnd, pid):
    """查询单个成员,返回 MemberInfo dict;重试耗尽返回 None。"""
    cmds = cfg["commands"]
    cmd = cmds["guild_member"].format(player=pid)
    retries = int(cfg["timeouts"].get("max_retries", 3))
    timeout = float(cfg["timeouts"].get("response_wait", 12.0))
    verbose = cfg["switches"].get("verbose_log", True)
    for attempt in range(1, retries + 1):
        wait_if_paused()
        block = send_and_capture(watcher, human, hwnd, cmd, timeout, verbose=verbose)
        human.wait_between_commands()  # 命令间随机间隔(模拟人工,防频率检测;重试间同样生效)
        if not block:
            console(f"    [{pid}] 第{attempt}次超时")
            continue
        try:
            info = parse_guild_member(block, expected_id=pid)
            return info
        except ParseError as e:
            console(f"    [{pid}] 第{attempt}次解析失败: {e}")
    return None


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def parse_args():
    ap = argparse.ArgumentParser(description="布吉岛公会管理脚本(全自动版)")
    ap.add_argument("--config", default=DEFAULT_CONFIG_FILE, help="配置文件路径(默认 ./config.json)")
    ap.add_argument("--admin", default=None, help="管理员名(覆盖配置)")
    ap.add_argument("--log", default=None, help="游戏日志路径(覆盖配置)")
    ap.add_argument("--options", default=None, help="游戏 options.txt 路径(覆盖配置)")
    ap.add_argument("--dry-run", action="store_true", help="试运行:仅查询+通知+报告,不执行升/降/踢")
    return ap.parse_args()


def main():
    args = parse_args()

    # 1. 配置
    created = config_mod.ensure_default_config(args.config)
    if created:
        # 首次运行:提醒先查看配置,回车退出;下次启动配置文件存在则不再提醒
        console(f"首次运行:已生成默认配置文件 {os.path.abspath(args.config)}")
        console("请先查看并修改该配置文件——每个配置键前都有 '//' 中文注释,说明作用与取值范围")
        console("重点确认:管理员名(留空自动识别)、日志路径、聊天键、升/降/踢阈值、各开关")
        console("详细说明见同目录《配置说明.md》")
        try:
            input("按回车退出...")
        except EOFError:
            pass
        sys.exit(0)
    cfg = config_mod.load_config(args.config)
    config_mod.apply_cli_overrides(cfg, args)
    if args.dry_run:
        cfg["switches"]["execution_enabled"] = False
        console("※ dry-run 模式:只查询+通知+输出报告,不执行任何升/降/踢")
    # 管理员名:配置已填用之;否则自动从日志 --username 启动参数识别
    auto_admin = auto_detect_admin(cfg)
    if auto_admin:
        if not cfg.get("admin") and not args.admin:
            console(f"管理员: {auto_admin}(自动识别自游戏日志 --username)")
        cfg["admin"] = auto_admin
    elif not cfg.get("admin"):
        console("⚠ 未识别到管理员名(配置 admin 留空且日志无 --username 行),公告联系人将不完整")

    issues = config_mod.validate_config(cfg)
    errors = [m for lvl, m in issues if lvl == "error"]
    for lvl, m in issues:
        console(f"  [{'错误' if lvl == 'error' else '警告'}] {m}")
    if errors:
        console("配置校验失败,请修正后重试(参考《配置说明.md》)")
        sys.exit(1)

    sw = cfg["switches"]
    console("=" * 56)
    console("布吉岛公会管理脚本(全自动版)")
    console(f"  管理员: {cfg.get('admin') or '(未设置,建议 --admin 或配置)'}")
    console(f"  公会群: {cfg.get('guild_qq')}")
    console(f"  开关: 升职{'✓' if sw['promote_enabled'] else '✗'} 降职{'✓' if sw['demote_enabled'] else '✗'} "
            f"踢出{'✓' if sw['kick_enabled'] else '✗'} 执行{'✓' if sw['execution_enabled'] else '✗(dry-run)'} "
            f"通知{'✓' if sw['notify_enabled'] else '✗'}")
    console("=" * 56)

    # 2. 初始化(异常时释放已打开的资源)
    watcher = None
    listener = None
    try:
        watcher = LogWatcher(cfg["game_log"], encoding=cfg.get("log_encoding", "auto"),
                             poll_interval_ms=int(cfg["timeouts"].get("poll_interval_ms", 300)))
        watcher.open()
        console(f"日志已连接: {cfg['game_log']} (编码 {watcher.encoding})")

        human = HumanInput(cfg)
        console(f"聊天键: {human.chat_key}(来自 {'options.txt' if cfg['chat_key']=='auto' else '配置'})")

        hwnd = find_game_window(cfg["window_keywords"])
        if hwnd:
            activate_window(hwnd)
            console("游戏窗口已置前")
        else:
            console("⚠ 未找到游戏窗口(请确认游戏已启动、窗口标题包含关键词)")
            try:
                ans = input("按回车仍继续发送命令(可能误操作其他程序),输入 q 回车退出: ").strip().lower()
            except EOFError:  # 无 stdin(如后台运行)时视为拒绝,防止误操作
                ans = "q"
            if ans == "q":
                console("已退出")
                sys.exit(0)

        executor = ActionExecutor(cfg, human, watcher, hwnd=hwnd)
        listener = start_pause_listener(cfg.get("pause_key", "u"))
        console(f"暂停键: {_pause_key_name}(随时按暂停/继续)")
    except Exception:
        if watcher is not None:
            watcher.close()
        if listener is not None:
            listener.stop()
        raise

    try:
        # 断点续做:检查上次未完成(或失败)的操作
        pending_path = pending_path_of(cfg)
        cont, _remaining = run_pending(cfg, watcher, human, hwnd, executor, pending_path)
        if not cont:
            console("\n再见,本次仅处理了上次未完成的操作")
            return

        # 3. /guild list
        console("\n[1/5] 查询公会列表 ...")
        guild = query_guild_list(cfg, watcher, human, hwnd)
        gname = guild["guild_name"]
        console(f"公会: {gname} | 成员总数 {guild['total']} | 在线 {guild['online']}")
        for rk, ids in guild["groups"].items():
            console(f"  {cfg['rank_names'].get(rk, rk)}: {len(ids)} 人")

        # 4. 查询范围过滤
        scope = cfg.get("query_scope", "all")
        skip = set(cfg.get("skip_ranks", []))
        targets = []  # [(rank, pid)]
        for rk, ids in guild["groups"].items():
            if rk in skip:
                continue
            if scope == "all" or rk == scope:
                targets.extend((rk, pid) for pid in ids)
        console(f"[2/5] 逐人查询: 共 {len(targets)} 名玩家(范围 {scope},跳过 {sorted(skip)})")

        # 5. 逐人查询
        records = []
        failures = []
        for idx, (rk, pid) in enumerate(targets, 1):
            wait_if_paused()
            console(f"[{idx}/{len(targets)}] 查询 {pid} ({cfg['rank_names'].get(rk, rk)})")
            info = query_member(cfg, watcher, human, hwnd, pid)
            if info is None:
                failures.append({"player": pid, "rank": rk, "reason": "查询重试耗尽"})
                continue
            info["rank"] = rk
            records.append(info)
            if sw.get("verbose_log", True):
                console(f"    周贡献: {info['weekly_total']} | 加入: {info['joined_at']} | 上次在线: {info['last_online']}")

        # 6. 判定(继承规则)
        console(f"[3/5] 判定: {len(records)} 名玩家")
        for r in records:
            actions, trigger = decide_actions(r["rank"], r["weekly_total"], cfg["thresholds"])
            r["actions"] = actions
            r["trigger"] = trigger
            if actions:
                console(f"  {r['player']}: 周贡献 {r['weekly_total']} → {'/'.join(actions)} (阈值 {trigger})")

        # 7. 通知(/gc,查询完成后、执行前)
        if sw["notify_enabled"]:
            console("[4/5] 发送 /gc 通知 ...")
            n_promote = sum(1 for r in records if r["actions"] and r["actions"][0] == "promote")
            n_demote = sum(1 for r in records if r["actions"] and r["actions"][0] == "demote")
            n_kick = sum(1 for r in records if r["actions"] and r["actions"][0] == "kick")
            mode = sw.get("notify_mode", "summary")
            if mode == "summary":
                wait_if_paused()  # 任务原子边界:广播发出前暂停
                tmpl = cfg["notify_templates"].get("summary",
                    "本周公会清人结果:升职 {promote} 人,降职 {demote} 人,踢出 {kick} 人,执行人:{admin},详情见群文件")
                msg = tmpl.format(promote=n_promote, demote=n_demote, kick=n_kick, admin=cfg.get("admin") or "管理员")
                executor.gc_broadcast(msg)
                console(f"  /gc {msg}")
            else:  # per_player:逐人按原文案
                for r in records:
                    if r["actions"]:
                        wait_if_paused()  # 任务原子边界:每条广播发出前暂停
                        msg = build_notification(r["player"], r["weekly_total"], r["actions"], cfg)
                        executor.gc_broadcast(msg)
                        console(f"  /gc {msg}")
                        human.wait_between_commands()
        else:
            console("[4/5] 通知已关闭,跳过 /gc")

        # 8. 执行(先询问是否执行)
        console("[5/5] 执行操作 ...")
        executed = []
        actionable = [r for r in records if r["actions"]]
        if sw["execution_enabled"] and actionable:
            n_p = sum(1 for r in actionable if r["actions"][0] == "promote")
            n_d = sum(1 for r in actionable if r["actions"][0] == "demote")
            n_k = sum(1 for r in actionable if r["actions"][0] == "kick")
            console(f"待执行操作: 升职 {n_p} 人, 降职 {n_d} 人, 踢出 {n_k} 人")
            try:
                ans = input("是否执行以上操作?输入 y 或直接回车=执行,输入 n=跳过(仅输出报告): ").strip().lower()
            except EOFError:
                ans = "n"
            if ans == "n":
                console("已跳过执行(仅输出报告)")
                sw["execution_enabled"] = False
        pending_kicks = [r for r in records if r["actions"] and r["actions"][0] == "kick"]
        if sw["execution_enabled"] and pending_kicks and cfg.get("kick_confirm", True):
            console(f"⚠ 即将踢出 {len(pending_kicks)} 人(不可逆): {[r['player'] for r in pending_kicks]}")
            ans = input("确认执行踢出?输入 kick-confirm 后回车执行,其他输入跳过踢出: ").strip().lower()
            if ans != "kick-confirm":
                console("已跳过全部踢出(其他操作照常执行)")
                for r in pending_kicks:
                    r["executed"] = True  # 标记已处理,防止执行循环再次执行(不可逆操作)
                    r["error"] = "kick 已按确认要求跳过"
                    r["new_rank"] = r["rank"]
                executed.extend(pending_kicks)

        if sw["execution_enabled"]:
            for r in records:
                if r.get("executed"):
                    continue
                wait_if_paused()
                if not r["actions"]:
                    r["executed"] = False
                    executed.append(r)
                    continue
                kind = r["actions"][0]
                if kind == "promote" and not sw["promote_enabled"]:
                    r["executed"], r["error"] = False, "升职开关已关闭"
                    r["new_rank"] = r["rank"]
                    executed.append(r)
                    continue
                if kind == "demote" and not sw["demote_enabled"]:
                    r["executed"], r["error"] = False, "降职开关已关闭"
                    r["new_rank"] = r["rank"]
                    executed.append(r)
                    continue
                if kind == "kick" and not sw["kick_enabled"]:
                    r["executed"], r["error"] = False, "踢出开关已关闭"
                    r["new_rank"] = r["rank"]
                    executed.append(r)
                    continue
                console(f"  执行 {r['player']}: {r['actions']}")
                results = executor.execute_actions(r["player"], r["actions"])
                failed = next(((a, e) for a, ok, e in results if not ok), None)
                r["executed"] = True
                r["error"] = f"执行失败({failed[0]}): {failed[1]}" if failed else None
                # 部分失败:按成功条数计算实际新等级(如 promote×2 第一条成功则升 1 级)
                ok_count = sum(1 for _, ok, _ in results if ok)
                r["new_rank"] = new_rank_after(r["rank"], r["actions"][:ok_count]) if ok_count else r["rank"]
                if failed:
                    console(f"    ⚠ {r['player']} 执行失败: {failed[1]}")
                executed.append(r)
        else:
            console("  dry-run:跳过全部执行")
            for r in records:
                if r["actions"]:
                    r["executed"] = False
                    r["error"] = "未执行(dry-run)"
                    r["new_rank"] = new_rank_after(r["rank"], r["actions"])
                executed.append(r)
            executed.extend(dict(f, new_rank=f.get("rank"), actions=[],
                                 error=f.get("reason") or "查询失败") for f in failures)

        # 9. 报告
        console("\n输出报告 ...")
        p1 = write_contribution_report(cfg["report_dir"], gname, records, cfg.get("admin", ""))
        action_records = executed + [dict(f, new_rank=f.get("rank"), actions=[],
                                          error=f.get("reason") or "查询失败") for f in failures
                                     if not any(f["player"] == e.get("player") for e in executed)]
        p2 = write_action_report(cfg["report_dir"], gname, action_records, cfg)
        console(f"  贡献报告: {os.path.abspath(p1)}")
        console(f"  公告文件: {os.path.abspath(p2)}")

        # 10. 未完成操作(跳过/失败)写入待办,供下次启动续做(与上次失败项合并)
        incomplete = []
        for r in records:
            if r.get("actions") and r.get("error"):
                incomplete.append({
                    "player": r["player"], "rank": r["rank"],
                    "actions": r["actions"], "trigger": r.get("trigger"),
                    "weekly": r.get("weekly_total"), "status": "failed",
                    "error": r.get("error"),
                })
        if incomplete:
            merged = load_pending(pending_path) + incomplete
            save_pending(pending_path, gname, merged)
            console(f"⚠ {len(incomplete)} 条操作未完成(跳过/失败),已写入待办文件({pending_path}),下次启动可续做")

        # 总结
        console("\n" + "=" * 56)
        console(f"完成!查询 {len(records)} 人,失败 {len(failures)} 人,"
                f"升职 {sum(1 for r in executed if r.get('actions') and r['actions'][0]=='promote' and r.get('executed') and not r.get('error'))} 人,"
                f"降职 {sum(1 for r in executed if r.get('actions') and r['actions'][0]=='demote' and r.get('executed') and not r.get('error'))} 人,"
                f"踢出 {sum(1 for r in executed if r.get('actions') and r['actions'][0]=='kick' and r.get('executed') and not r.get('error'))} 人")
        console("=" * 56)
        try:
            input("\n按回车退出...")
        except EOFError:
            pass
    finally:
        watcher.close()
        try:
            listener.stop()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        console("\n用户中断")
    except Exception as e:
        console(f"\n错误: {e}")
        sys.exit(1)
