import socket
import threading
import unittest

from cdgxfer import protocol


class ProtocolTests(unittest.TestCase):
    def test_roundtrip_small(self):
        left, right = socket.socketpair()
        try:
            protocol.send_frame(left, {"t": "hello", "name": "测试"}, b"")
            obj, blob = protocol.recv_frame(right)
            self.assertEqual(obj["t"], "hello")
            self.assertEqual(obj["name"], "测试")
            self.assertEqual(blob, b"")
        finally:
            left.close()
            right.close()

    def test_roundtrip_blob(self):
        left, right = socket.socketpair()
        payload = bytes(range(256)) * 4096

        def sender():
            protocol.send_frame(left, {"t": "chunk", "n": len(payload)}, payload)

        thread = threading.Thread(target=sender)
        thread.start()
        obj, blob = protocol.recv_frame(right)
        thread.join()
        self.assertEqual(obj["n"], len(payload))
        self.assertEqual(blob, payload)
        left.close()
        right.close()

    def test_decrypt_messages_and_proto(self):
        from cdgxfer import protocol
        self.assertEqual(protocol.PROTO_VERSION, 2)
        for name in ("DECRYPT_REQ", "DECRYPT_READY", "DECRYPT_DENIED", "DECRYPT_RESULT"):
            self.assertTrue(getattr(protocol, name))


if __name__ == "__main__":
    unittest.main()
