# -*- coding: utf-8 -*-
"""LTS 回归测试：解析器必须同时支持「旧格式（无颜色码）」与「新版客户端（带 §x 颜色码）」。

设计约束：
  * 只用**合成样本**，不引用任何真实日志（真实日志含玩家名，按纪律不入库）；
  * 覆盖两条真实事故路径：①颜色码让块起始线识别失败 ②UTF-8 被误判为 GBK。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import log_watcher  # noqa: E402
import parsers  # noqa: E402

RANKS = {
    "leader": "会长",
    "vice_leader": "副会长",
    "admin": "管理员",
    "high": "高活跃成员",
    "mid": "中等活跃成员",
    "low": "低活跃成员",
    "entry": "入门成员",
}

COLOR_START = "§a§l--------------------§2§l公会§a§l---------------------"
COLOR_END = "§a§l--------------------------------------------"
PLAIN_START = "--------------------公会---------------------"
PLAIN_END = "--------------------------------------------"


class BlockLineTest(unittest.TestCase):
    """块首尾分隔线：新旧两种写法都必须识别。"""

    def test_start_line_plain(self):
        self.assertTrue(log_watcher.is_block_start_line(PLAIN_START))

    def test_start_line_with_color_codes(self):
        self.assertTrue(log_watcher.is_block_start_line(COLOR_START))

    def test_end_line_plain(self):
        self.assertTrue(log_watcher.is_block_end_line(PLAIN_END))

    def test_end_line_with_color_codes(self):
        self.assertTrue(log_watcher.is_block_end_line(COLOR_END))

    def test_start_line_rejects_member_text(self):
        self.assertFalse(log_watcher.is_block_start_line("成员总数: 191"))


class ExtractBlockTest(unittest.TestCase):
    """整条消息（面板内部用字面 \\n 分隔）→ 块提取。"""

    def _msg(self, start, end):
        content = (
            start + "\\nTestGuild\\n\\n-- 会长 --\\nAlpha ●\\n\\n"
            "-- 入门成员 --\\nBeta ●\\n\\n成员总数: 2\\n在线成员数: 1\\n" + end + " [C]"
        )
        return ["[22:00:00] [Render thread/INFO]: [CHAT] " + content]

    def test_extract_plain_format(self):
        blk = log_watcher.extract_chat_block(self._msg(PLAIN_START, PLAIN_END))
        self.assertIsNotNone(blk)
        info = parsers.parse_guild_list(blk, RANKS)
        self.assertEqual(info["guild_name"], "TestGuild")
        self.assertEqual(info["groups"]["leader"], ["Alpha"])
        self.assertEqual(info["groups"]["entry"], ["Beta"])
        self.assertEqual(info["total"], 2)
        self.assertEqual(info["online"], 1)

    def test_extract_color_code_format(self):
        blk = log_watcher.extract_chat_block(self._msg(COLOR_START, COLOR_END))
        self.assertIsNotNone(blk)
        info = parsers.parse_guild_list(blk, RANKS)
        self.assertEqual(info["guild_name"], "TestGuild")
        self.assertEqual(info["groups"]["leader"], ["Alpha"])
        self.assertEqual(info["total"], 2)


class MemberParseTest(unittest.TestCase):
    """成员详情：颜色码夹在内容行里也要解析出四个字段。"""

    def test_member_with_color_codes(self):
        block = [
            "§a§lTestGuild",
            "Alpha",
            "",
            "加入时间: 2026-11-28 16:34:02",
            "上次在线: 2026-11-28 19:02:53(0.15天前)",
            "§a§l公会经验周贡献:",
            "    今天           : 8 公会经验",
            "    2026-11-27: 0 公会经验",
            "    2026-11-26: 1,322 公会经验",
        ]
        info = parsers.parse_guild_member(block, expected_id="Alpha")
        self.assertEqual(info["joined_at"], "2026-11-28 16:34:02")
        self.assertEqual(info["last_online"], "2026-11-28 19:02:53")
        self.assertEqual(info["weekly_total"], 8 + 0 + 1322)

    def test_member_plain_unchanged(self):
        block = [
            "TestGuild",
            "Alpha",
            "",
            "加入时间: 2026-08-08 10:00:00",
            "上次在线: 当前在线",
            "公会经验周贡献:",
            "    今天           : 5 公会经验",
        ]
        info = parsers.parse_guild_member(block, expected_id="Alpha")
        self.assertEqual(info["weekly_total"], 5)


class EncodingDetectTest(unittest.TestCase):
    """编码探测：UTF-8 与 GBK 都要判对（事故②的回归）。"""

    def _write(self, path, text, encoding, repeat=200):
        with open(path, "wb") as f:
            f.write((text + "\n").encode(encoding) * repeat)

    def test_detect_utf8(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "utf8.log")
            self._write(p, "公会 中文内容 §a§l 颜色码", "utf-8")
            self.assertEqual(log_watcher.detect_encoding(p), "utf-8")

    def test_detect_gbk(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "gbk.log")
            self._write(p, "公会 中文内容", "gbk")
            self.assertEqual(log_watcher.detect_encoding(p), "gbk")

    def test_preferred_encoding_wins(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "x.log")
            self._write(p, "公会", "utf-8")
            self.assertEqual(log_watcher.detect_encoding(p, preferred="gbk"), "gbk")


if __name__ == "__main__":
    unittest.main(verbosity=2)
