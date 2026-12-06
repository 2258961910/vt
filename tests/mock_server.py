"""一个假的 OpenAI 兼容服务，用于离线验证调用层，不依赖任何模型。"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ITEM_RE = re.compile(r"^\[\[(\d+)\]\]\|(\d+)\|(.*)$", re.M)


class MockState:
    def __init__(self):
        self.mode = "ok"          # ok | drop | repetition | long | empty_once
        self.calls: list[dict] = []
        self.drop_index = 2
        self.empty_budget = 1     # 前 N 次返回空回复
        self.models = ["mock-mt"]

    def reset(self, mode: str = "ok"):
        self.mode = mode
        self.calls.clear()
        self.empty_budget = 1


class Handler(BaseHTTPRequestHandler):
    state: MockState

    def log_message(self, *args):  # 静音
        pass

    def _send(self, code: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            self._send(200, {"object": "list", "data": [{"id": m} for m in self.state.models]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8")
        payload = json.loads(raw)
        self.state.calls.append(payload)

        if "messages" not in payload:
            self._send(400, {"error": {"message": "messages required"}})
            return

        user = ""
        for msg in payload["messages"]:
            if msg.get("role") == "user":
                user = msg.get("content", "")
        items = ITEM_RE.findall(user)

        if self.state.mode == "empty_once" and self.state.empty_budget > 0:
            self.state.empty_budget -= 1
            self._send(200, {
                "model": payload.get("model"),
                "choices": [{"message": {"role": "assistant", "content": ""},
                             "finish_reason": "length"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 8},
            })
            return

        lines = []
        for idx, cap, text in items:
            n = int(idx)
            if self.state.mode == "drop" and n == self.state.drop_index:
                continue
            if self.state.mode == "repetition":
                body = "这句话一直重复" * 10
            elif self.state.mode == "long":
                body = "".join(f"这是第{i}段很长的测试译文" for i in range(10))
            else:
                body = f"译文{n}：{text[:12]}"
            lines.append(f"[[{n}]]|{body}")

        content = "\n".join(lines)
        self._send(200, {
            "model": payload.get("model"),
            "choices": [{"message": {"role": "assistant", "content": content},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": len(user) // 4, "completion_tokens": len(content) // 4},
        })


def start_server(state: MockState) -> tuple[ThreadingHTTPServer, str]:
    handler = type("BoundHandler", (Handler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/v1"
