# -*- coding: utf-8 -*-
"""
log_watcher.py —— 日志钩子模块
===============================
职责:增量监控游戏日志文件(latest.log,类 tail -f),提供
  * 编码自动检测(utf-8 → gbk → gb2312,兼容网易版客户端)
  * 新行读取(含文件轮转处理)
  * "发命令→等待响应块→超时" 原语(块 = 两条分隔线之间)

变更记录:见 CHANGELOG.md
  2026-11-29 兼容新版客户端：剥离面板颜色码(§x) + detect_encoding 改按行对齐采样
"""
import os
import re
import time

# ---------------------------------------------------------------------------
# 编码检测
# ---------------------------------------------------------------------------
_ENCODING_CANDIDATES = ("utf-8", "gbk", "gb2312")


def _read_line_aligned(path, pos, length=65536):
    """从 pos 读取 length 字节，并丢弃首尾不完整的行。

    2026-11-28 修复：原实现按任意字节偏移采样，UTF-8 多字节字符一旦被切在
    两段之间，严格解码就抛 UnicodeDecodeError → 误判成 gbk → 整份日志乱码、
    「公会」等关键词全部匹配不到（真实日志实测：UTF-8 正确、判成 gbk 后 公会=0）。
    按行对齐后样本只含完整行，UTF-8 严格解码不会因截断失败。
    """
    try:
        with open(path, "rb") as f:
            f.seek(pos)
            data = f.read(length)
    except OSError:
        return b""
    if pos > 0:
        nl = data.find(b"\n")
        data = data[nl + 1:] if nl >= 0 else b""
    nl = data.rfind(b"\n")
    if nl >= 0:
        data = data[: nl + 1]
    return data


def detect_encoding(path, preferred="auto"):
    """检测日志文件编码。
    - preferred 非 auto 时直接使用(不检测);
    - auto:按行对齐采样(见 _read_line_aligned),依次尝试 utf-8/gbk/gb2312 严格解码,
      第一个成功者胜;全部失败则回退 gbk + errors=replace(尽力解码中文)。
    多处采样防止"开头长段纯 ASCII、中文在后"的文件被误判为 utf-8。
    """
    if preferred != "auto":
        return preferred
    try:
        size = os.path.getsize(path)
    except OSError:
        return "gbk"
    positions = sorted({0, size // 4, size // 2, size * 3 // 4, max(0, size - 65536)})
    sample = b"".join(_read_line_aligned(path, pos) for pos in positions)
    if not sample:
        return "gbk"
    for enc in _ENCODING_CANDIDATES:
        # 末尾最多可能出现被截断的多字节字符(行内截断读入时),逐步回退再试
        probe = sample
        for _ in range(4):
            try:
                probe.decode(enc)
                return enc
            except UnicodeDecodeError:
                if not probe:
                    break
                probe = probe[:-1]
    return "gbk"


# ---------------------------------------------------------------------------
# 日志钩子
# ---------------------------------------------------------------------------
class LogWatcher:
    """增量读取日志文件。用法:
        w = LogWatcher(path)
        w.open()
        lines = w.read_new_lines()
    或配合 wait_for_block 等待命令响应块。
    """

    def __init__(self, path, encoding="auto", poll_interval_ms=300):
        self.path = path
        self.encoding = encoding
        self.poll = poll_interval_ms / 1000.0
        self._fh = None
        self._size = 0

    # ---- 打开 ----
    def open(self, wait_seconds=60):
        """打开日志文件;若文件不存在则轮询等待(wait_seconds 内)。"""
        deadline = time.time() + wait_seconds
        while not os.path.exists(self.path):
            if time.time() > deadline:
                raise FileNotFoundError(
                    f"游戏日志不存在: {self.path}\n请确认游戏已启动且路径配置正确(--log 或 config.json 的 game_log)。")
            time.sleep(1.0)
        self.encoding = detect_encoding(self.path, self.encoding)
        self._fh = open(self.path, "rb")
        # 跳到末尾:只关心本次运行之后的新日志
        self._fh.seek(0, os.SEEK_END)
        self._size = self._fh.tell()

    def close(self):
        if self._fh:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    # ---- 读取新行 ----
    def _reopen_if_rotated(self):
        """检测轮转(latest.log 被改名/重建):文件不存在或变小 → 重新打开。"""
        if not os.path.exists(self.path):
            self.close()
            return True
        size_now = os.path.getsize(self.path)
        if size_now < self._size:
            # 文件被截断/轮转:关闭句柄(read_new_lines 会统一重新打开并读全部)
            self.close()
            self._size = 0
            return True
        return False

    def read_new_lines(self, block=True):
        """读取自上次以来的新行,返回行列表(自动按当前编码解码,忽略坏字节)。
        block=True:至少读到一行才返回(内部轮询等待)。"""
        out = []
        while True:
            if self._fh is None or self._reopen_if_rotated():
                self._fh = open(self.path, "rb")
            data = self._fh.read()
            self._size += len(data)
            if data:
                text = data.decode(self.encoding, errors="replace")
                out.extend(text.splitlines())
            if out or not block:
                return out
            time.sleep(self.poll)

    # ---- 等待响应块(消息级) ----
    def wait_for_chat_block(self, timeout=12.0, max_pending_chars=2_000_000):
        """等待并收集一个公会面板响应块。

        真实日志中整个面板是【单条日志消息】(时间戳前缀仅在消息首行,
        面板内部换行无前缀,结尾分隔线可能带 "[C]" 复制标记)。
        因此:累积物理行 → 按时间戳切分为消息 → 对完整消息提取块。
        返回块内容行列表(不含首尾分隔线);超时返回 None。
        """
        pending = []
        deadline = time.time() + timeout
        while time.time() < deadline:
            for line in self.read_new_lines(block=False):
                pending.append(line)
            messages = split_messages(pending)
            # 最后一条可能不完整(还没等到其结尾),保留在 pending 中
            if messages:
                for msg in messages[:-1]:
                    block = extract_chat_block(msg)
                    if block is not None:
                        return block
                # 最后一条若完整,尝试提取(可能本身就是完整消息)
                block = extract_chat_block(messages[-1])
                if block is not None:
                    return block
                # 若最后一条是"以块起始线开头但尚未闭合"的面板消息(日志写入中),
                # 必须完整保留等待补齐,否则块中间行会永久丢失;
                # 若是普通聊天消息,只保留消息头即可(防止 pending 无限增长)
                if _starts_with_block(messages[-1]):
                    pending = messages[-1]
                else:
                    pending = messages[-1][:1]
            if sum(len(l) for l in pending) > max_pending_chars:
                pending = pending[-200:]
            time.sleep(self.poll)
        return None

    def read_until(self, timeout=2.0):
        """读取并返回指定时长内到达的所有新行(用于执行命令后收集回显)。"""
        out = []
        deadline = time.time() + timeout
        while time.time() < deadline:
            out.extend(self.read_new_lines(block=False))
            time.sleep(self.poll)
        return out


# ---------------------------------------------------------------------------
# 消息切分与块提取
# 真实日志格式(网易版):整个面板是【单条日志消息】——时间戳前缀只出现在
# 消息首行,面板内部换行无前缀;消息结尾分隔线带复制标记 " [C]"。
# 因此按"时间戳开头"把物理行切分为消息,再从消息内提取块。
# ---------------------------------------------------------------------------
# 消息首行模式: [148月2026 21:23:46.135] [Render thread/INFO] [模块/]: 内容
_MSG_HEAD_RE = re.compile(r"^\[\d+[^\]]*\]\s*\[[^\]]+\]")
# 块起始线: "--------------------公会---------------------"(可能带 " [C]")
# 块结尾线: "--------------------------------------------" (可能带 " [C]")
#
# 2026-11-28 新版客户端（1.21.11 / neoforge）开始在这些面板行里插入
# Minecraft 颜色/格式码（§a§l / §2§l …）。若不剥离，"§a§l----§2§l公会§a§l----"
# 会因为含非 '-' 字符而**永远认不出块起始线**，导致所有响应块超时。
_COLOR_RE = re.compile(r"§.")


def strip_color_codes(s):
    """去掉 Minecraft 颜色/格式码（§ + 单字符），其余文本原样保留。"""
    return _COLOR_RE.sub("", s) if s else s


def is_block_start_line(line):
    """起始分隔线:剥离颜色码与尾部 [C] 后，去掉 '公会' 应全为 '-'。"""
    s = strip_color_codes(line.strip())
    if s.endswith("[C]"):
        s = s[:-3].strip()
    return "公会" in s and set(s.replace("公会", "").replace(" ", "")) == {"-"}


def is_block_end_line(line):
    """结束分隔线:剥离颜色码后全为 '-' 且不含 '公会'(兼容尾部 ' [C]' 标记)。"""
    s = strip_color_codes(line.strip())
    if s.endswith("[C]"):
        s = s[:-3].strip()
    return s and set(s) == {"-"} and len(s) >= 20


def split_messages(lines):
    """把物理行列表按"时间戳开头"切分为消息列表(无前缀行归入上一条消息)。
    返回 [ [line, ...], ... ]。"""
    messages = []
    for line in lines:
        if _MSG_HEAD_RE.match(line):
            messages.append([line])
        elif messages:
            messages[-1].append(line)
    return messages


def extract_chat_block(msg_lines):
    """从一条消息的物理行中提取公会面板块。

    规则:[CHAT] 之后的内容,若首行是块起始线,收集到块结尾线为止。
    返回块内容行列表(不含首尾分隔线);不匹配返回 None。

    注意:网易版日志中面板整体是【一条物理行】,内部换行以字面 "\\n"(反斜杠+n)
    写入(实测 184 人面板为单行 2233 字符);标准 Java 版为物理多行。两种都兼容:
    先把字面 "\\n" 还原为真实换行,再按行处理。
    """
    text = "\n".join(msg_lines)
    idx = text.rfind("[CHAT]")
    if idx < 0:
        return None
    content = text[idx + len("[CHAT]"):]
    content = strip_color_codes(content).replace("\\n", "\n")
    lines = [l.strip() for l in content.splitlines()]
    # 去掉头部空行(保留后续空行:解析器的多行名字拼接依赖空行终止)
    while lines and not lines[0]:
        lines.pop(0)
    if not lines or not is_block_start_line(lines[0]):
        return None
    block = []
    for l in lines[1:]:
        if is_block_end_line(l):
            return block
        block.append(l)
    return None  # 消息内未出现结尾线(异常/被截断)


def _starts_with_block(msg_lines):
    """判断消息是否以公会面板起始线开头(用于识别"写入中"的面板消息)。"""
    text = "\n".join(msg_lines)
    idx = text.rfind("[CHAT]")
    if idx < 0:
        return False
    content = strip_color_codes(text[idx + len("[CHAT]"):]).replace("\\n", "\n")
    for l in content.splitlines():
        if not l.strip():
            continue
        return is_block_start_line(l.strip())
    return False
