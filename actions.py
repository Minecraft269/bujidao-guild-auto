# -*- coding: utf-8 -*-
"""
actions.py —— 业务判定与动作执行
=================================
职责:
  * decide_actions —— 按继承的阈值矩阵判定 升职/降职/踢出(docs/业务规则继承清单.md §1)
  * build_notification —— 渲染通知文案(继承原脚本 §3)
  * ActionExecutor —— 发送 /gc 广播、执行升/降/踢命令,并检测日志错误回显
"""
import time

from parsers import strip_chat_prefix
from window_input import activate_window

# 等级链:值越小等级越低(用于计算 升职N次/降职 后的新等级)
RANK_ORDER = ["entry", "low", "mid", "high"]


def decide_actions(rank, weekly, thresholds):
    """按继承规则判定动作。

    返回 (actions, trigger_key):
      actions:   动作名列表,如 ["promote","promote"] / ["demote"] / ["kick"] / []
      trigger_key:触发的阈值配置键名(用于报告标注;无动作时为 None)
    边界语义与原脚本逐字一致(含/不含边界见 docs/业务规则继承清单.md §1)。
    """
    t = thresholds
    if rank == "high":
        if weekly <= t.get("high_demote", 30000):
            return ["demote"], "high_demote"
    elif rank == "mid":
        if weekly >= t.get("mid_promote", 30000):
            return ["promote"], "mid_promote"
        if weekly < t.get("mid_demote", 5000):
            return ["demote"], "mid_demote"
    elif rank == "low":
        if weekly >= t.get("low_promote_2", 30000):
            return ["promote", "promote"], "low_promote_2"
        if weekly >= t.get("low_promote_1", 10000):
            return ["promote"], "low_promote_1"
        if weekly < t.get("low_demote", 3500):
            return ["demote"], "low_demote"
    elif rank == "entry":
        if weekly >= t.get("entry_promote_3", 30000):
            return ["promote", "promote", "promote"], "entry_promote_3"
        if weekly >= t.get("entry_promote_2", 10000):
            return ["promote", "promote"], "entry_promote_2"
        if weekly >= t.get("entry_promote_1", 3500):
            return ["promote"], "entry_promote_1"
        if weekly < t.get("entry_kick", 3500):
            return ["kick"], "entry_kick"
    return [], None


def new_rank_after(rank, actions):
    """动作执行后的新等级(报告用):升职 N 级 / 降职 1 级 / 踢出。
    返回:等级 key 或 "kicked";无动作返回原等级。"""
    if not actions:
        return rank
    if actions[0] == "kick":
        return "kicked"
    if actions[0] == "demote":
        if rank in RANK_ORDER:
            idx = RANK_ORDER.index(rank)
            return RANK_ORDER[idx - 1] if idx > 0 else rank
        return rank
    # promote ×N
    if rank in RANK_ORDER:
        idx = RANK_ORDER.index(rank)
        return RANK_ORDER[min(idx + len(actions), len(RANK_ORDER) - 1)]
    return rank


def build_notification(player, weekly, actions, cfg, count=None):
    """渲染通知文案(继承原脚本文案,见 docs/业务规则继承清单.md §3)。
    count:升职次数(默认取 actions 长度);无动作时用 none 模板。"""
    templates = cfg.get("notify_templates", {})
    guild_qq = cfg.get("guild_qq", "")
    if not actions:
        tmpl = templates.get("none", "{player} 这周贡献为:{weekly} 执行操作:无 公会群:{guild_qq}")
        return tmpl.format(player=player, weekly=weekly, guild_qq=guild_qq)
    kind = actions[0]
    if kind == "kick":
        tmpl = templates.get("kick")
    elif kind == "demote":
        tmpl = templates.get("demote")
    else:
        tmpl = templates.get("promote")
    if count is None:
        count = len(actions)
    return tmpl.format(player=player, weekly=weekly, count=count, guild_qq=guild_qq)


def build_command(cfg, action, player):
    """按配置的命令格式生成指令文本。"""
    cmds = cfg.get("commands", {})
    if action == "promote":
        return cmds.get("guild_promote", "/guild promote {player}").format(player=player)
    if action == "demote":
        return cmds.get("guild_demote", "/guild demote {player}").format(player=player)
    if action == "kick":
        reason = cfg.get("commands", {}).get("kick_reason", "未完成一周最低标准")
        return cmds.get("guild_kick", "/guild kick {player} {reason}").format(player=player, reason=reason)
    raise ValueError(f"未知动作: {action}")


# ---------------------------------------------------------------------------
# 执行器
# ---------------------------------------------------------------------------
class ActionExecutor:
    """执行 /gc 广播与升/降/踢命令,通过日志钩子检测错误回显。"""

    def __init__(self, cfg, human_input, watcher, hwnd=None):
        self.cfg = cfg
        self.input = human_input
        self.watcher = watcher
        self.hwnd = hwnd
        self.verbose = cfg.get("switches", {}).get("verbose_log", True)
        self.error_patterns = cfg.get("error_patterns", [])
        # 错误回显检测窗口(秒):发送命令后收集日志的时长;慢服务器可调大
        self.error_check_window = float(cfg.get("timeouts", {}).get("error_check_window", 4.0))

    def _ensure_window(self):
        """发送前重新激活游戏窗口(确认交互/窗口切换后焦点会丢失,防止命令发往其他程序)。"""
        if self.hwnd is not None:
            activate_window(self.hwnd)

    def _find_error(self, text):
        for pat in self.error_patterns:
            if pat and pat in text:
                return pat
        return None

    def gc_broadcast(self, text):
        """通过 /gc 在游戏内广播(查询完成后、执行操作前发送)。"""
        prefix = self.cfg.get("commands", {}).get("gc_prefix", "/gc")
        self._ensure_window()
        self.input.send_chat_text(f"{prefix} {text}")

    def execute_action(self, action, player):
        """执行单条动作命令;返回 (ok, error_text|None)。
        发送前激活游戏窗口;发送后收集 error_check_window 秒回显,
        命中 error_patterns 判定失败(游戏回显为 [CHAT] 行)。"""
        cmd = build_command(self.cfg, action, player)
        if self.verbose:
            print(f"  → 发送: {cmd}")
        self._ensure_window()
        self.input.send_chat_text(cmd)
        lines = self.watcher.read_until(timeout=self.error_check_window)
        for line in lines:
            if "[CHAT]" in line:
                content = strip_chat_prefix(line)
                err = self._find_error(content)
                if err:
                    return False, err
        return True, None

    def execute_actions(self, player, actions):
        """执行一组动作;返回 [(action, ok, error)] 列表。"""
        results = []
        for action in actions:
            ok, err = self.execute_action(action, player)
            results.append((action, ok, err))
            if not ok:
                break  # 失败即停(如已踢出,后续动作无意义)
            self.input.wait_between_commands()
        return results
