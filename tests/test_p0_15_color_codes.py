# -*- coding: utf-8 -*-
"""
test_p0_15_color_codes.py —— 新版客户端颜色码兼容(P0-15)
==========================================================
客户端升级到 1.21.11/neoforge 后,公会面板首尾分隔线带 Minecraft 颜色码:
    §a§l--------------------§2§l公会§a§l---------------------
旧判定"去掉『公会』后全为 '-'"永远为假 → 所有 /guild list 与 /guild member
响应块都提取不到 → 查询超时 → 全流程不可用。

本文件锁两态:
  ① 带 §a§l 的起始/结束线可识别,带颜色码的整块可提取、可解析;
  ② 无颜色码的旧日志结果**完全不变**(逐字段相等)。
全部数据为合成值(演示公会 / 演示成员甲),不含真实玩家名。
"""

import unittest

from guild_auto.domain.parsers import (
    parse_guild_list,
    parse_guild_member,
    parse_weekly_exp,
    strip_chat_prefix,
)
from guild_auto.infrastructure.log_watcher import (
    _starts_with_block,
    extract_chat_block,
    is_block_end_line,
    is_block_start_line,
    strip_color_codes,
)

# 与 config/defaults.py 的结构一致;测试只关心解析口径,不需要真实配置
RANK_NAMES = {
    "leader": "会长",
    "admin": "管理员",
    "high": "高活跃成员",
    "mid": "中等活跃成员",
    "low": "低活跃成员",
    "entry": "入门成员",
}

# ---- 真实日志里的两种分隔线(合成数值,格式与实机一致) ----
PLAIN_START = "--------------------公会---------------------"
PLAIN_END = "-------------------------------------------- [C]"
COLOR_START = "§a§l--------------------§2§l公会§a§l---------------------"
COLOR_END = "§a§l-------------------------------------------- [C]"

MSG_HEAD = "[01月2026 10:00:00.000] [Render thread/INFO] [ChatComponent/]: [CHAT] "


def _msg(block_lines):
    """把块内容行拼成网易版"单物理行 + 字面 \\n"的日志消息。"""
    return MSG_HEAD + "\\n".join(block_lines)


def _list_body(colorized):
    """一段最小的 /guild list 面板正文(7 名成员,总数 7,在线 3)。"""
    if colorized:
        title = "§e-- {} --§r"
        total = "§7成员总数: §f7"
        online = "§7在线成员数: §f3"
        bullet = " §7●"
        name = "§f{}"
    else:
        title = "-- {} --"
        total = "成员总数: 7"
        online = "在线成员数: 3"
        bullet = " ●"
        name = "{}"

    def names(*ids):
        return bullet.join([""] + [name.format(i) for i in ids]).lstrip()

    return [
        "                                    演示公会",
        "",
        title.format("会长"),
        names("演示会长"),
        "",
        title.format("管理员"),
        names("演示管理员甲", "演示管理员乙"),
        "",
        title.format("高活跃成员"),
        names("演示高活跃甲"),
        "",
        title.format("中等活跃成员"),
        names("演示中等甲"),
        "",
        title.format("低活跃成员"),
        names("演示低活跃甲"),
        "",
        title.format("入门成员"),
        names("演示入门甲"),
        "",
        total,
        online,
    ]


def _member_body(colorized):
    """/guild member 面板正文;周贡献合计 = 0+16+0+10+0+1,322 = 1,348。"""
    if colorized:
        return [
            "                                    演示公会",
            "                                 §f演示成员甲",
            "",
            "§7加入时间: §f2026-08-07 19:34:16",
            "§7上次在线: §f2026-08-12 18:40:19(2.14天前)",
            "§6公会经验周贡献:",
            "§e    今天           : §a0 公会经验",
            "§7    2026-08-13: §a0 公会经验",
            "§7    2026-08-12: §a16 公会经验",
            "§7    2026-08-11: §a0 公会经验",
            "§7    2026-08-10: §a10 公会经验",
            "§7    2026-08-09: §a0 公会经验",
            "§7    2026-08-08: §a1,322 公会经验",
        ]
    return [
        "                                    演示公会",
        "                                 演示成员甲",
        "",
        "加入时间: 2026-08-07 19:34:16",
        "上次在线: 2026-08-12 18:40:19(2.14天前)",
        "公会经验周贡献:",
        "    今天           : 0 公会经验",
        "    2026-08-13: 0 公会经验",
        "    2026-08-12: 16 公会经验",
        "    2026-08-11: 0 公会经验",
        "    2026-08-10: 10 公会经验",
        "    2026-08-09: 0 公会经验",
        "    2026-08-08: 1,322 公会经验",
    ]


class TestStripColorCodes(unittest.TestCase):
    def test_removes_section_pairs(self):
        self.assertEqual(strip_color_codes(COLOR_START), PLAIN_START)
        self.assertEqual(strip_color_codes(COLOR_END), PLAIN_END)
        self.assertEqual(strip_color_codes("§e演示玩家甲"), "演示玩家甲")

    def test_noop_for_plain_text(self):
        """向后兼容:无颜色码的旧日志必须原样返回(逐字符相等)。"""
        for s in (PLAIN_START, PLAIN_END, "普通聊天行", "", "演示玩家甲 ●"):
            self.assertEqual(strip_color_codes(s), s)

    def test_strips_truncated_trailing_section_sign(self):
        """消息正文以孤立 '§' 结尾时也要吃掉,否则块尾永远闭不上。"""
        self.assertEqual(strip_color_codes("------§"), "------")


class TestBlockPredicatesBothFormats(unittest.TestCase):
    """两态:带 §a§l 可识别;无颜色码旧格式结果不变。"""

    def test_start_line_colorized(self):
        self.assertTrue(is_block_start_line(COLOR_START))
        self.assertTrue(is_block_start_line(COLOR_START + " [C]"))
        self.assertTrue(is_block_start_line("  " + COLOR_START + " [C]  "))

    def test_end_line_colorized(self):
        self.assertTrue(is_block_end_line(COLOR_END))
        self.assertTrue(is_block_end_line("§a§l" + "-" * 20))
        self.assertTrue(is_block_end_line("§a§l" + "-" * 44 + "[C]"), "[C] 不带空格也要剥")
        self.assertTrue(is_block_end_line("§a§l" + "-" * 44 + " [C]§r"), "颜色码在 [C] 之后")
        self.assertTrue(is_block_end_line("§a§l" + "-" * 44 + "§"), "孤立行尾 § 不应阻止块尾识别")
        self.assertFalse(is_block_end_line("§a§l" + "-" * 19), "短于 20 个 - 仍不算块尾")

    def test_start_line_plain_unchanged(self):
        self.assertTrue(is_block_start_line(PLAIN_START))
        self.assertTrue(is_block_start_line(PLAIN_START + " [C]"))
        self.assertFalse(is_block_start_line("----公会---- 标题"))
        self.assertFalse(is_block_start_line(""))

    def test_end_line_plain_unchanged(self):
        self.assertTrue(is_block_end_line(PLAIN_END))
        self.assertTrue(is_block_end_line("-" * 44))
        self.assertFalse(is_block_end_line("--- 标题 ---"))


class TestExtractChatBlockBothFormats(unittest.TestCase):
    def test_extract_colorized_list_panel(self):
        msg = [_msg([COLOR_START] + _list_body(True) + [COLOR_END])]
        block = extract_chat_block(msg)
        self.assertIsNotNone(block, "带颜色码的 list 面板必须能提取")
        self.assertEqual(block[0].strip(), "演示公会")
        self.assertTrue(any("成员总数" in ln for ln in block))

    def test_extract_colorized_member_panel(self):
        msg = [_msg([COLOR_START] + _member_body(True) + [COLOR_END])]
        block = extract_chat_block(msg)
        self.assertIsNotNone(block, "带颜色码的 member 面板必须能提取")
        self.assertTrue(any("公会经验周贡献" in ln for ln in block))

    def test_extracted_block_body_is_color_free(self):
        """返回的块是语义正文:消费方(如 action_executor._find_success)
        对块做精确子串匹配,内联颜色码会让成功回显判失败 → 重发破坏性命令。"""
        msg = [_msg([COLOR_START, "§a成功设置§f演示甲§a的职位为§e管理员§a!", COLOR_END])]
        block = extract_chat_block(msg)
        self.assertEqual(block, ["成功设置演示甲的职位为管理员!"])
        self.assertIn("成功设置演示甲的职位为", "\n".join(block))

    def test_extract_plain_panel_unchanged(self):
        msg = [_msg([PLAIN_START] + _list_body(False) + [PLAIN_END])]
        block = extract_chat_block(msg)
        self.assertIsNotNone(block)
        self.assertEqual(block, [ln.strip() for ln in _list_body(False)])

    def test_starts_with_block_colorized(self):
        """写入中的面板(未闭合)也必须被识别,否则等待中的数据会被丢弃。"""
        self.assertTrue(_starts_with_block([_msg([COLOR_START, "演示公会"])]))
        self.assertTrue(_starts_with_block([_msg([COLOR_START])]))


class TestParsersBothFormats(unittest.TestCase):
    def test_parse_guild_list_colorized_equals_plain(self):
        plain = parse_guild_list(_list_body(False), RANK_NAMES)
        colored = parse_guild_list(_list_body(True), RANK_NAMES)
        self.assertEqual(colored, plain)
        self.assertEqual(colored["total"], 7)
        self.assertEqual(colored["online"], 3)
        self.assertEqual(sum(len(v) for v in colored["groups"].values()), 7)

    def test_parse_guild_member_colorized_equals_plain(self):
        plain = parse_guild_member(_member_body(False), expected_id="演示成员甲")
        colored = parse_guild_member(_member_body(True), expected_id="演示成员甲")
        self.assertEqual(colored, plain)
        self.assertEqual(colored["weekly_total"], 1348)
        self.assertEqual(len(colored["daily"]), 7)

    def test_parse_weekly_exp_colorized_equals_plain(self):
        self.assertEqual(
            parse_weekly_exp(_member_body(True)), parse_weekly_exp(_member_body(False))
        )
        self.assertEqual(parse_weekly_exp(_member_body(True))[0], 1348)

    def test_parse_plain_results_unchanged(self):
        """旧格式逐字段锁定,防止剥离逻辑改动顺带改变既有解析结果。"""
        res = parse_guild_list(_list_body(False), RANK_NAMES)
        self.assertEqual(res["guild_name"], "演示公会")
        self.assertEqual(res["groups"]["leader"], ["演示会长"])
        self.assertEqual(res["groups"]["admin"], ["演示管理员甲", "演示管理员乙"])
        self.assertEqual(res["total"], 7)
        self.assertEqual(res["online"], 3)

    def test_strip_chat_prefix_colorized(self):
        """播报回显(stages/actions 用 strip_chat_prefix)也必须拿到干净正文。"""
        self.assertEqual(strip_chat_prefix("[CHAT] §e演示公会 §f广播§r"), "演示公会 广播")
        self.assertEqual(strip_chat_prefix("[CHAT] 演示公会 广播"), "演示公会 广播")


if __name__ == "__main__":
    unittest.main()
