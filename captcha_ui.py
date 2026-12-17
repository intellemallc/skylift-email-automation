"""Serve the saved-capture preview and an OpenAI-compatible model request form.

Run with: python captcha_ui.py
"""
from __future__ import annotations

import argparse
import ast
import base64
import json
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, getproxies, urlopen

from config import settings

DIRECTORY = settings.data_dir / "captcha" / "youtube"
MODEL = "GLM-4.6V-Flash"
DEFAULT_ENDPOINT = "https://yd3gccv5e3edzx-7860.proxy.runpod.net/v1"
PROMPT = """You are a highly accurate visual recognition system.

**Target object:** {object}

Carefully analyze the provided image and follow these instructions:

1. Automatically identify the grid dimensions, regardless of whether it is a 3×3, 4×4, or another grid size.
2. Number the blocks sequentially from left to right, starting from the top row and proceeding downward, beginning at 1.
3. Determine whether the grid contains independent images or a single continuous image divided into blocks.
4. Examine every block individually while considering the surrounding visual context.
5. Identify all blocks containing the target object, including partially visible portions of the object.
6. Pay close attention to small, blurred, obstructed, or low-resolution objects.
7. Take sufficient time to analyze and internally double-check your selections before responding. Prioritize accuracy over speed.

**Output requirements:**
- Return only the selected block numbers in ascending order, separated by commas.
- Do not include explanations, reasoning, brackets, or additional text.
- If no blocks match, return 0.

Example output:
2,5,6,9"""


def prompt_template() -> str:
    """Read the saved PROMPT assignment without executing the server module."""
    source = Path(__file__).read_text(encoding="utf-8-sig")
    try:
        module = ast.parse(source)
        for statement in module.body:
            if isinstance(statement, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "PROMPT" for target in statement.targets
            ):
                value = ast.literal_eval(statement.value)
                if isinstance(value, str):
                    return value
    except (SyntaxError, ValueError) as exc:
        raise ValueError("Save PROMPT as a valid triple-quoted string in captcha_ui.py.") from exc
    raise ValueError("PROMPT must be a string assignment in captcha_ui.py.")


def preview(filename: str) -> dict:
    if not isinstance(filename, str) or "/" in filename or "\\" in filename or not filename.endswith("_grid.png"):
        raise ValueError("Choose a cropped _grid.png capture.")
    image = DIRECTORY / filename
    if image.resolve().parent != DIRECTORY.resolve():
        raise ValueError("Capture must be inside the YouTube screenshot folder.")
    text_path = image.with_name(filename.removesuffix("_grid.png") + "_instructions.txt")
    lines = text_path.read_text(encoding="utf-8-sig").splitlines()
    if len(lines) < 2 or not lines[1].strip():
        raise ValueError("The instructions file must contain the object on its second line.")
    object_name = lines[1].strip()
    image_url = "data:image/png;base64," + base64.b64encode(image.read_bytes()).decode("ascii")
    return {"file": filename, "text_file": text_path.name, "object": object_name,
            "instructions": "\n".join(lines), "prompt": prompt_template().replace("{object}", object_name),
            "image_url": image_url, "model": MODEL}


def analyze(data: dict) -> dict:
    capture = preview(data.get("file", ""))
    endpoint = str(data.get("endpoint") or DEFAULT_ENDPOINT).strip().rstrip("/")
    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Enter an HTTP or HTTPS API URL without embedded credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError("The API URL must not contain a query string or fragment.")
    if not parsed.path.endswith("/chat/completions"):
        endpoint += "/chat/completions"
    api_key = str(data.get("api_key", "")).strip()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {"model": MODEL, "messages": [{"role": "user", "content": [
        {"type": "text", "text": capture["prompt"]},
        {"type": "image_url", "image_url": {"url": capture["image_url"]}},
    ]}]}
    started = time.monotonic()
    try:
        request = Request(endpoint, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urlopen(request, timeout=120) as response:
            result = json.load(response)
        content = result["choices"][0]["message"]["content"]
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise ValueError("The model returned an unsupported response format.")
    except HTTPError as exc:
        raise RuntimeError(f"Model API returned HTTP {exc.code}. Check the API URL, key and model availability.") from None
    except (URLError, TimeoutError, OSError) as exc:
        reason = str(exc.reason) if isinstance(exc, URLError) else str(exc)
        if api_key:
            reason = reason.replace(api_key, "[redacted]")
        proxy = getproxies().get(parsed.scheme)
        proxy_note = ""
        if proxy:
            proxy_url = urlparse(proxy)
            proxy_note = f" The server uses a {parsed.scheme.upper()} proxy at {proxy_url.hostname}:{proxy_url.port}."
        raise RuntimeError(f"Could not connect to the model API. {reason}.{proxy_note}") from None
    except (KeyError, IndexError, TypeError, ValueError):
        raise RuntimeError("Model API did not return choices[0].message.content as text.") from None
    return {"response": content, "model": MODEL, "file": capture["file"],
            "object": capture["object"], "elapsed_seconds": round(time.monotonic() - started, 2)}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, data, status=200, content_type="application/json; charset=utf-8"):
        body = json.dumps(data).encode("utf-8") if isinstance(data, (dict, list)) else data
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def local_request(self):
        host = self.headers.get("Host", "")
        if urlparse("http://" + host).hostname not in ("localhost", "127.0.0.1"):
            self.send({"error": "Forbidden host"}, 403)
            return False
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != host:
            self.send({"error": "Forbidden origin"}, 403)
            return False
        return True

    def do_GET(self):
        if not self.local_request():
            return
        url = urlparse(self.path)
        try:
            if url.path == "/api/prompt":
                return self.send({"template": prompt_template()})
            if url.path == "/api/captures":
                files = sorted(DIRECTORY.glob("*_grid.png"), reverse=True)
                return self.send([p.name for p in files if p.with_name(
                    p.name.removesuffix("_grid.png") + "_instructions.txt").is_file()])
            if url.path == "/api/preview":
                return self.send(preview(parse_qs(url.query).get("file", [""])[0]))
            if url.path in ("/", "/index.html"):
                return self.send((DIRECTORY / "index.html").read_bytes(), content_type="text/html; charset=utf-8")
            return self.send({"error": "Not found"}, 404)
        except (ValueError, FileNotFoundError, OSError) as exc:
            self.send({"error": str(exc)}, 400)

    def do_POST(self):
        if not self.local_request():
            return
        if urlparse(self.path).path != "/api/analyze":
            return self.send({"error": "Not found"}, 404)
        try:
            if self.headers.get_content_type() != "application/json":
                raise ValueError("Send an application/json request.")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536:
                raise ValueError("Invalid request size.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Request must be a JSON object.")
            self.send(analyze(data))
        except (ValueError, FileNotFoundError, OSError) as exc:
            self.send({"error": str(exc)}, 400)
        except RuntimeError as exc:
            self.send({"error": str(exc)}, 502)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Capture UI running at http://127.0.0.1:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
