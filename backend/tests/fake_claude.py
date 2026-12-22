"""API de Claude simulada: ejecuta un guion de llamadas a herramientas y anota sus resultados."""

import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeClaude:
    def __init__(self, script: list[tuple[str, dict]]):
        self.script = script
        self.results: dict[int, str] = {}
        self.first_request: dict | None = None
        self.last_request: dict | None = None
        self.subagents: list[tuple[str, float]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_HEAD(self):
                self.send_response(200)
                self.end_headers()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                events = outer._reply(body)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for event in events:
                    self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def _reply(self, body: dict) -> list[dict]:
        names = {t.get("name") for t in body.get("tools", [])}
        if "Bash" not in names:  # peticiones auxiliares de la CLI, como el título de la sesión
            return _message({"type": "text", "text": "ok"})
        opening = json.dumps(body["messages"][0], ensure_ascii=False)
        if "SUBTAREA" in opening:  # es un subagente: escribe un archivo, tarda un poco y termina
            name = opening.split("SUBTAREA-")[1][0]
            self.subagents.append((name, time.monotonic()))
            if len(body["messages"]) == 1 or "tool_result" not in json.dumps(body["messages"]):
                return _message({"type": "tool_use", "id": f"toolu_sub_{name}", "name": "Bash",
                                 "input": {"command": f"sleep 1 && echo listo > {name}.txt"}})
            return _message({"type": "text", "text": f"INFORME-{name}"})
        self.first_request, self.last_request = self.first_request or body, body
        done = 0
        for message in body["messages"]:
            if isinstance(message["content"], list):
                for block in message["content"]:
                    if block["type"] == "tool_result":
                        done += 1
                        self.results[int(block["tool_use_id"].rsplit("_", 1)[1])] = json.dumps(block["content"], ensure_ascii=False)
        if done >= len(self.script):
            return _message({"type": "text", "text": "FIN del guion"})
        name, args = self.script[done]
        if name == "varios":  # varias herramientas en el mismo mensaje
            blocks = [{"type": "tool_use", "id": f"toolu_{done + i}", "name": n, "input": a} for i, (n, a) in enumerate(args)]
            self.script[done : done + 1] = args
            return _message(*blocks)
        return _message({"type": "tool_use", "id": f"toolu_{done}", "name": name, "input": args})


def _message(*blocks: dict) -> list[dict]:
    usage = {"input_tokens": 1, "output_tokens": 1}
    message = {"id": f"msg_{uuid.uuid4().hex}", "type": "message", "role": "assistant", "model": "claude-haiku-5-5", "content": [],
               "stop_reason": None, "stop_sequence": None, "usage": usage}
    events = [{"type": "message_start", "message": message}]
    for i, block in enumerate(blocks):
        if block["type"] == "text":
            start, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": block["text"]}
        else:
            start, delta = {**block, "input": {}}, {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        events += [
            {"type": "content_block_start", "index": i, "content_block": start},
            {"type": "content_block_delta", "index": i, "delta": delta},
            {"type": "content_block_stop", "index": i},
        ]
    stop = "end_turn" if blocks[-1]["type"] == "text" else "tool_use"
    return [
        *events,
        {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": usage},
        {"type": "message_stop"},
    ]
