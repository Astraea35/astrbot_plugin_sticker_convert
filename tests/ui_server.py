import argparse
import base64
import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]
VIEW = ROOT / "views" / "personal-album"


def svg_data(label: str, color: str) -> str:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="480" height="360">'
        f'<rect width="100%" height="100%" fill="{color}"/>'
        f'<text x="50%" y="52%" text-anchor="middle" font-size="64" '
        f'font-family="sans-serif" fill="white">{html.escape(label)}</text>'
        "</svg>"
    )
    encoded = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


ITEMS = [
    {
        "id": index + 1,
        "file_name": f"合成表情-{index + 1:02d}.{'gif' if index % 3 == 0 else 'png'}",
        "mime": "image/gif" if index % 3 == 0 else "image/png",
        "size": 24_000 + index * 1_700,
        "is_animated": index % 3 == 0,
        "created_at": f"2026-12-{9 - index // 6:02d} {10 + index:02d}:20:00",
    }
    for index in range(12)
]


def bridge_script() -> str:
    items = json.dumps(ITEMS, ensure_ascii=False)
    previews = json.dumps(
        [
            svg_data(
                f"M{index + 1}",
                ["#3c78d8", "#d85b5b", "#4c9a72"][index % 3],
            )
            for index in range(12)
        ],
        ensure_ascii=False,
    )
    return f"""
const items = {items};
const previews = {previews};
const mode = new URL(location.href).searchParams.get("mode") || "bound";
const bridge = {{
  async ready() {{ return {{ isDark: false }}; }},
  getContext() {{ return {{ isDark: false }}; }},
  async apiGet(endpoint, params = {{}}) {{
    if (endpoint === "album/session") {{
      return mode !== "unbound" && mode !== "bindcode"
        ? {{ bound: true, platform: "aiocqhttp", platform_label: "QQ", account: "12******89", bound_at: 1765240000 }}
        : {{ bound: false }};
    }}
    if (endpoint === "album/items") {{
      return {{ items, page: 1, pages: 2, page_size: 12, total: 15 }};
    }}
    const match = endpoint.match(/^album\\/items\\/(\\d+)\\/(thumbnail|preview)$/);
    if (match) {{
      const index = Math.max(0, Math.min(11, Number(match[1]) - 1));
      return {{ mime: "image/svg+xml", data_url: previews[index] }};
    }}
    throw new Error("Unexpected synthetic GET: " + endpoint);
  }},
  async apiPost(endpoint, body = {{}}) {{
    if (endpoint === "album/bind/start") {{
      return {{ command: "/表情相册绑定 TESTCODE", ttl: 600, expires_at: Date.now() / 1000 + 600 }};
    }}
    return {{ ok: true }};
  }},
  async download() {{ return {{ filename: "synthetic.png" }}; }}
}};
window.AstrBotPluginView = bridge;
window.AstrBotPluginPage = bridge;
if (mode === "preview" || mode === "dialog") {{
  setTimeout(() => document.querySelector(".thumb-button")?.click(), 350);
}}
if (mode === "dialog") {{
  setTimeout(() => document.getElementById("delete-preview")?.click(), 1200);
}}
if (mode === "bindcode") {{
  setTimeout(() => document.getElementById("start-binding")?.click(), 350);
}}
"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            path = "/personal-album"
        if path == "/personal-album":
            return self._send((VIEW / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/style.css":
            return self._send((VIEW / "style.css").read_bytes(), "text/css; charset=utf-8")
        if path == "/app.js":
            return self._send((VIEW / "app.js").read_bytes(), "text/javascript; charset=utf-8")
        if path == "/api/plugin/page/bridge-sdk.js":
            return self._send(bridge_script().encode("utf-8"), "text/javascript; charset=utf-8")
        self.send_error(404)

    def do_POST(self):
        length = int(self.headers.get("content-length", "0"))
        if length:
            self.rfile.read(length)
        self._send(b'{"ok":true}', "application/json")

    def log_message(self, fmt, *args):
        pass

    def _send(self, body: bytes, content_type: str):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"http://127.0.0.1:{args.port}/personal-album", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
