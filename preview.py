"""在本机空闲端口预览静态站点，关闭终端即可停止。"""
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit


class Preview(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(Path(__file__).resolve().parent), **kwargs)

    def send_head(self):
        parts = unquote(urlsplit(self.path).path).replace("\\", "/").split("/")
        if any(p.startswith(".") for p in parts):
            return self.send_error(404)
        return super().send_head()

    def list_directory(self, path):
        return self.send_error(404)


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 0), Preview) as server:
        url = "http://127.0.0.1:%d/" % server.server_port
        print("红利系统", url, "按 Ctrl+C 停止", flush=True)
        webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
