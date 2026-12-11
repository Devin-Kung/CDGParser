import logging
import logging
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from cdgxfer.config import Config
from cdgxfer.session import PeerNode

BASE_PYTHON = getattr(sys, "_base_executable", None) or sys.executable


def wait_task(node: PeerNode, xid: str, timeout: float = 40.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = node.transfers.get(xid)
        if task is not None and task.finished:
            return task
        time.sleep(0.05)
    raise AssertionError("任务超时: %s" % xid)


@unittest.skipUnless(os.name == "nt", "仅在 Windows 下测试")
class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.sender_root = base / "sender"
        self.receiver_root = base / "receiver"
        self.sender_root.mkdir()
        self.receiver_root.mkdir()

        self.cfg = Config(
            path=base / "config.ini",
            python_path=BASE_PYTHON,
            helper="python",
            chunk_kb=64,
        )
        self.cfg.hosts[".txt"] = "python"
        self.log = logging.getLogger("test.integration")
        self.log.addHandler(logging.NullHandler())

        self.events = []
        self.sender = PeerNode(self.cfg, self.events.append, self.log, "sender")
        self.sender.approve = lambda ip, name: True
        port = self.sender.start_server(0)
        self.receiver = PeerNode(self.cfg, self.events.append, self.log, "receiver")
        self.receiver.connect("127.0.0.1", port)
        self.assertTrue(self.receiver.connected.wait(5))

    def tearDown(self):
        self.receiver.shutdown()
        self.sender.shutdown()
        self.tmp.cleanup()

    def test_receiver_push_to_sender(self):
        self.sender.transfers.incoming_approval = lambda info: True
        source = self.receiver_root / "back.txt"
        source.write_text("from receiver", encoding="utf-8")
        xid = self.receiver.transfers.push([str(source)], str(self.sender_root))
        task = wait_task(self.receiver, xid)
        self.assertEqual(task.state, "已完成")
        target = self.sender_root / "back.txt"
        self.assertTrue(target.exists())
        self.assertEqual(target.read_text(encoding="utf-8"), "from receiver")

    def test_receiver_push_to_sender_denied(self):
        self.sender.transfers.incoming_approval = lambda info: False
        source = self.receiver_root / "denied.txt"
        source.write_text("no", encoding="utf-8")
        xid = self.receiver.transfers.push([str(source)], str(self.sender_root))
        task = wait_task(self.receiver, xid)
        self.assertNotEqual(task.state, "已完成")
        self.assertFalse((self.sender_root / "denied.txt").exists())

    def test_pull_push_and_conflict(self):
        file1 = self.sender_root / "hello.txt"
        content = ("hello cdg " * 1000).encode("utf-8")
        file1.write_bytes(content)

        sub = self.sender_root / "sub"
        sub.mkdir()
        (sub / "nested.txt").write_text("nested", encoding="utf-8")
        (sub / "empty").mkdir()

        # 浏览对端根目录
        result = {}
        done = []

        def on_roots(msg, err):
            result["msg"] = msg
            result["err"] = err
            done.append(True)

        self.receiver.request_roots(on_roots)
        deadline = time.time() + 5
        while not done and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(done)
        self.assertTrue(result["msg"]["roots"])

        # 拉取文件 + 目录
        xid = self.receiver.transfers.fetch([str(file1), str(sub)], str(self.receiver_root))
        task = wait_task(self.receiver, xid)
        self.assertEqual(task.state, "已完成", task.error)
        self.assertEqual((self.receiver_root / "hello.txt").read_bytes(), content)
        self.assertEqual(
            (self.receiver_root / "sub" / "nested.txt").read_text(encoding="utf-8"), "nested")
        self.assertTrue((self.receiver_root / "sub" / "empty").is_dir())

        # 再次拉取同名文件，应自动重命名
        xid2 = self.receiver.transfers.fetch([str(file1)], str(self.receiver_root))
        wait_task(self.receiver, xid2)
        self.assertTrue((self.receiver_root / "hello (1).txt").exists())

        # 发送端主动推送
        file2 = self.sender_root / "push.txt"
        file2.write_text("pushed", encoding="utf-8")
        push_dst = self.receiver_root / "inbox"
        push_dst.mkdir()
        xid3 = self.sender.transfers.push([str(file2)], str(push_dst))
        wait_task(self.sender, xid3)
        deadline = time.time() + 10
        while time.time() < deadline and self.receiver.transfers.get(xid3) is None:
            time.sleep(0.05)
        recv_task = self.receiver.transfers.get(xid3)
        if recv_task is not None:
            deadline = time.time() + 10
            while time.time() < deadline and not recv_task.finished:
                time.sleep(0.05)
        self.assertEqual((push_dst / "push.txt").read_text(encoding="utf-8"), "pushed")


    def sync_peer_hosts(self):
        """接收端在握手时会快照发送端的可解密清单；测试里改完 hosts 后手动同步。"""
        self.receiver.transfers.peer_hosts = dict(self.sender.config.hosts)

    def test_local_decrypt_roundtrip(self):
        self.cfg.hosts.clear()
        self.cfg.hosts[".java"] = "python"
        self.sync_peer_hosts()
        # 不设置 decrypt_approval：验证默认无需发送端确认

        src = self.receiver_root / "src"
        (src / "sub").mkdir(parents=True)
        (src / "empty").mkdir()
        (src / "Main.java").write_text("class Main {}", encoding="utf-8")
        (src / "sub" / "Util.java").write_text("class Util {}", encoding="utf-8")
        (src / "readme.txt").write_text("skip me", encoding="utf-8")
        single = self.receiver_root / "Solo.java"
        single.write_text("class Solo {}", encoding="utf-8")

        xid = self.receiver.transfers.begin_decrypt([str(src), str(single)])
        task = wait_task(self.receiver, xid)
        self.assertEqual(task.state, "已完成", task.error)

        mirror = self.receiver_root / "src_明文"
        self.assertEqual((mirror / "Main.java").read_text(encoding="utf-8"), "class Main {}")
        self.assertEqual((mirror / "sub" / "Util.java").read_text(encoding="utf-8"),
                         "class Util {}")
        self.assertTrue((mirror / "empty").is_dir())
        self.assertEqual((mirror / "readme.txt").read_text(encoding="utf-8"), "skip me")
        self.assertEqual((self.receiver_root / "Solo (1).java").read_text(encoding="utf-8"),
                         "class Solo {}")
        self.assertEqual(task.skipped, [])
        self.assertEqual(task.copied, 1)
        # 回传腿必须是隐藏子任务：界面上只能出现一条解密任务，不能冒出「接收」行
        decrypt_adds = [e for e in self.events if e.get("type") == "task_add"
                        and getattr(e.get("task"), "direction", "") == "decrypt"]
        recv_adds = [e for e in self.events if e.get("type") == "task_add"
                     and getattr(e.get("task"), "direction", "") == "recv"]
        self.assertEqual(len(decrypt_adds), 2)   # 接收端 1 条 + 发送端 1 条
        self.assertEqual(recv_adds, [])
        temp_dir = os.path.join(tempfile.gettempdir(), "cdgxfer_decrypt", xid)
        deadline = time.time() + 10
        while time.time() < deadline and os.path.exists(temp_dir):
            time.sleep(0.05)
        self.assertFalse(os.path.exists(temp_dir))

    def test_local_decrypt_denied(self):
        self.cfg.hosts.clear()
        self.cfg.hosts[".java"] = "python"
        self.sync_peer_hosts()
        self.sender.transfers.decrypt_approval = lambda info: False
        src = self.receiver_root / "deny.java"
        src.write_text("class Deny {}", encoding="utf-8")
        xid = self.receiver.transfers.begin_decrypt([str(src)])
        task = wait_task(self.receiver, xid)
        self.assertEqual(task.state, "失败")
        self.assertIn("拒绝", task.error)
        self.assertFalse((self.receiver_root / "deny_明文").exists())

    def test_local_decrypt_plain_only(self):
        """全部是不可解密扩展名时只做本地镜像，不打扰发送端。"""
        self.cfg.hosts.clear()
        self.cfg.hosts[".java"] = "python"
        self.sync_peer_hosts()
        src = self.receiver_root / "docs"
        (src / "sub").mkdir(parents=True)
        (src / "a.txt").write_text("plain a", encoding="utf-8")
        (src / "sub" / "b.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

        xid = self.receiver.transfers.begin_decrypt([str(src)])
        task = wait_task(self.receiver, xid)
        self.assertEqual(task.state, "已完成", task.error)
        mirror = self.receiver_root / "docs_明文"
        self.assertEqual((mirror / "a.txt").read_text(encoding="utf-8"), "plain a")
        self.assertTrue((mirror / "sub" / "b.png").exists())
        self.assertEqual(task.copied, 2)
        self.assertEqual(task.skipped, [])
        self.assertIsNone(self.sender.transfers.decrypt_active)

    def test_local_decrypt_suspect_ciphertext(self):
        """不可解密扩展名但带亿赛通文件头时，原样复制并提示疑似密文。"""
        self.cfg.hosts.clear()
        self.cfg.hosts[".java"] = "python"
        self.sync_peer_hosts()
        src = self.receiver_root / "mixed"
        src.mkdir()
        (src / "plain.txt").write_text("ok", encoding="utf-8")
        (src / "secret.txt").write_bytes(b"E-SafeNet LOCK" + b"\x00" * 32)

        xid = self.receiver.transfers.begin_decrypt([str(src)])
        task = wait_task(self.receiver, xid)
        self.assertEqual(task.state, "已完成", task.error)
        mirror = self.receiver_root / "mixed_明文"
        self.assertTrue((mirror / "plain.txt").exists())
        self.assertTrue((mirror / "secret.txt").exists())
        self.assertEqual(task.copied, 2)
        self.assertEqual(len(task.skipped), 1)
        self.assertEqual(task.skipped[0]["rel"], "mixed\\secret.txt")
        self.assertIn("疑似密文", task.skipped[0]["reason"])

    def test_pause_resume_and_cancel(self):
        payload = os.urandom(16 * 1024 * 1024)

        paused_file = self.sender_root / "paused.txt"
        paused_file.write_bytes(payload)
        xid = self.receiver.transfers.fetch([str(paused_file)], str(self.receiver_root))
        self.receiver.transfers.pause(xid)
        task = self.receiver.transfers.get(xid)
        deadline = time.time() + 10
        while time.time() < deadline and task.state != "已暂停":
            time.sleep(0.05)

        time.sleep(0.4)
        done1 = task.done
        time.sleep(0.5)
        done2 = task.done
        self.assertLessEqual(done2 - done1, 512 * 1024)

        self.receiver.transfers.resume(xid)
        task = wait_task(self.receiver, xid)
        self.assertEqual(task.state, "已完成", task.error)
        self.assertEqual((self.receiver_root / "paused.txt").read_bytes(), payload)

        cancel_file = self.sender_root / "cancel.txt"
        cancel_file.write_bytes(payload)
        xid2 = self.receiver.transfers.fetch([str(cancel_file)], str(self.receiver_root))
        self.receiver.transfers.pause(xid2)
        task2 = self.receiver.transfers.get(xid2)
        deadline = time.time() + 10
        while time.time() < deadline and task2.state != "已暂停":
            time.sleep(0.05)
        self.receiver.transfers.cancel(xid2)
        task2 = wait_task(self.receiver, xid2)
        self.assertEqual(task2.state, "已取消", task2.error)
        self.assertEqual(list(self.receiver_root.glob("*.part")), [])


class ConnectCodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.cfg = Config(
            path=base / "config.ini",
            python_path=BASE_PYTHON,
            helper="python",
            chunk_kb=64,
        )
        self.log = logging.getLogger("test.code")
        self.log.addHandler(logging.NullHandler())
        self.calls = []
        self.sender = PeerNode(self.cfg, lambda event: None, self.log, "sender")

    def tearDown(self):
        self.sender.shutdown()
        self.tmp.cleanup()

    def approve(self, ip, name):
        self.calls.append((ip, name))
        return True

    def test_correct_code_skips_approval(self):
        self.sender.approve = self.approve
        port = self.sender.start_server(0, "123456")
        receiver = PeerNode(self.cfg, lambda event: None, self.log, "receiver")
        try:
            receiver.connect("127.0.0.1", port, "123456")
            self.assertTrue(receiver.connected.wait(5))
            self.assertTrue(self.sender.connected.wait(5))
            self.assertEqual(self.calls, [])
        finally:
            receiver.shutdown()

    def test_wrong_code_denied(self):
        self.sender.approve = self.approve
        port = self.sender.start_server(0, "123456")
        receiver = PeerNode(self.cfg, lambda event: None, self.log, "receiver")
        try:
            with self.assertRaisesRegex(RuntimeError, "连接码错误"):
                receiver.connect("127.0.0.1", port, "654321")
            self.assertFalse(receiver.connected.is_set())
            self.assertFalse(self.sender.connected.is_set())
            self.assertEqual(self.calls, [])
        finally:
            receiver.shutdown()

    def test_missing_code_requires_approval(self):
        self.sender.approve = self.approve
        port = self.sender.start_server(0, "123456")
        receiver = PeerNode(self.cfg, lambda event: None, self.log, "receiver")
        try:
            receiver.connect("127.0.0.1", port)
            self.assertTrue(receiver.connected.wait(5))
            self.assertEqual(len(self.calls), 1)
        finally:
            receiver.shutdown()

    def test_approval_aborted_when_peer_cancels(self):
        started = threading.Event()
        aborted = threading.Event()
        release = threading.Event()

        def approve(ip, name):
            started.set()
            release.wait(10)
            return False

        def on_abort():
            aborted.set()
            release.set()

        self.sender.approve = approve
        self.sender.approval_aborted = on_abort
        port = self.sender.start_server(0, "123456")
        receiver = PeerNode(self.cfg, lambda event: None, self.log, "receiver")

        def client():
            try:
                receiver.connect("127.0.0.1", port)
            except Exception:  # noqa: BLE001
                pass

        try:
            threading.Thread(target=client, daemon=True).start()
            self.assertTrue(started.wait(5), "发送端未进入审批等待")
            receiver.cancel_connect()
            self.assertTrue(aborted.wait(5), "接收端取消后未通知发送端关闭审批")
            self.assertFalse(self.sender.connected.is_set())
        finally:
            release.set()
            receiver.shutdown()


class ConnectCancelTests(unittest.TestCase):
    def test_cancel_connect(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(path=Path(tmp) / "config.ini", python_path=BASE_PYTHON)
            log = logging.getLogger("test.cancel")
            log.addHandler(logging.NullHandler())
            listener = socket.socket()
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            stop = threading.Event()

            def server():
                try:
                    conn, _ = listener.accept()
                    conn.recv(4096)
                    while not stop.is_set():
                        time.sleep(0.05)
                    conn.close()
                except OSError:
                    pass

            threading.Thread(target=server, daemon=True).start()
            node = PeerNode(cfg, lambda event: None, log, "receiver")
            errors = []

            def client():
                try:
                    node.connect("127.0.0.1", port)
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            worker = threading.Thread(target=client, daemon=True)
            worker.start()
            time.sleep(0.6)
            node.cancel_connect()
            worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertTrue(errors)
            stop.set()
            node.shutdown()
            listener.close()


if __name__ == "__main__":
    unittest.main()
