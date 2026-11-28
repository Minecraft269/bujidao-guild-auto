# CHANGELOG

## 2026-11-29 — 兼容新版客户端（1.21.11 / neoforge）+ 编码误判修复

### 背景

1. 布吉岛服务器/客户端升级后，`/guild list` 与 `/guild member` 的响应块**首尾分隔线**
   开始携带 Minecraft 颜色/格式码（`§a§l` / `§2§l` …）。
2. 排查过程中发现 `detect_encoding` 的采样方式有缺陷：按任意字节偏移采样会把
   UTF-8 多字节字符切在两段之间，严格解码失败后误判为 GBK——整份日志乱码，
   `公会` 等关键词匹配 0 次，表现为"命令发出去了但永远等不到响应块"。

### 修复（2 个文件，均向后兼容）

| 文件 | 修改 |
|---|---|
| `log_watcher.py` | 新增 `strip_color_codes()`；`is_block_start_line` / `is_block_end_line` / `extract_chat_block` / `_starts_with_block` 判定前先剥离颜色码；`detect_encoding` 改为**按行对齐采样**（丢弃首尾不完整行）+ 末尾最多回退 3 字节容错 |
| `parsers.py` | 新增 `strip_color_codes()`；`_strip_all` / `strip_chat_prefix` / `parse_guild_member` 的文本匹配前先剥离颜色码 |

### 兼容性（实测数据）

| 样本 | 客户端 | 编码 | 公会列表 | 成员详情 |
|---|---|---|---|---|
| `latest.log.8`（2026-11-28） | 新版 | UTF-8 | ✅ 191 人 / 在线 35 | ✅ 183 条 |
| `latest.log.7`（2026-11-22） | 旧版 | GBK | ✅ 200 人 / 在线 57 | ✅ 196 条 |
| `latest.log.6`（2026-11-22） | 旧版 | GBK | ✅ 200 人 / 在线 51 | ✅ 188 条 |
| `latest.log.5`（2026-11-14） | 旧版 | GBK | ✅ 200 人 / 在线 35 | ✅ 193 条 |

一致性校验：各等级人数之和与「成员总数」逐一吻合。

### 为什么要"声明"兼容旧版

- **颜色码剥离对无颜色码的旧日志是无操作（no-op）**，不改变任何既有匹配结果；
- `detect_encoding(preferred=...)` 显式指定编码时行为不变；
- 编码检测顺序仍为 `utf-8 → gbk → gb2312`，改动仅限"采样方式"与"末尾容错"；
- 因此**新旧客户端、UTF-8 与 GBK 两种编码可以同时工作**，无需改配置。

### 升级方式

覆盖 `log_watcher.py` 与 `parsers.py` 两个文件即可；`config.py` / `config.json` 无需改动。
