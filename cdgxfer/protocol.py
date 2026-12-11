"""TCP 帧编解码。

帧格式：
    4 字节大端 JSON 长度 | JSON UTF-8 | 4 字节大端 blob 长度 | blob

普通控制消息 blob 长度为 0；文件块（chunk）把数据放在 blob 中。
"""

from __future__ import annotations

import json
import struct

_HEADER = struct.Struct(">I")

# 协议版本：1 = 基础传输；2 = 支持本地一键解密
PROTO_VERSION = 2

# 消息类型
HELLO = "hello"
HELLO_OK = "hello_ok"
HELLO_DENIED = "hello_denied"
ROOTS_REQ = "roots_req"
ROOTS_RES = "roots_res"
LIST_REQ = "list_req"
LIST_RES = "list_res"
FETCH_REQ = "fetch_req"
SEND_BEGIN = "send_begin"
FILE_BEGIN = "file_begin"
CHUNK = "chunk"
FILE_END = "file_end"
SEND_DONE = "send_done"
PAUSE = "pause"
RESUME = "resume"
CANCEL = "cancel"
ABORT = "abort"
ERROR = "error"
DECRYPT_REQ = "decrypt_req"
DECRYPT_READY = "decrypt_ready"
DECRYPT_DENIED = "decrypt_denied"
DECRYPT_RESULT = "decrypt_result"


def recv_exact(sock, size: int) -> bytes:
    """从 socket 精确读取 size 字节，连接断开时抛 ConnectionError。"""
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise ConnectionError("连接已断开")
        buf.extend(chunk)
    return bytes(buf)


def encode_frame(obj: dict, blob: bytes = b"") -> bytes:
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    parts = [_HEADER.pack(len(data)), data, _HEADER.pack(len(blob))]
    if blob:
        parts.append(blob)
    return b"".join(parts)


def send_frame(sock, obj: dict, blob: bytes = b"", lock=None) -> None:
    payload = encode_frame(obj, blob)
    if lock is None:
        sock.sendall(payload)
    else:
        with lock:
            sock.sendall(payload)


def recv_frame(sock):
    head = recv_exact(sock, 4)
    json_len = _HEADER.unpack(head)[0]
    data = recv_exact(sock, json_len)
    obj = json.loads(data.decode("utf-8"))
    blob_len = _HEADER.unpack(recv_exact(sock, 4))[0]
    blob = recv_exact(sock, blob_len) if blob_len else b""
    return obj, blob
