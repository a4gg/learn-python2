import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse, urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler

SHORTCUTS = [
    ("goo", "https://news.goo.ne.jp"),
    ("VOA", "https://www.voanews.com"),
    ("Nikkei Asia", "https://asia.nikkei.com"),
    ("The Guardian", "https://www.theguardian.com"),
    ("NPR", "https://www.npr.org"),
    ("The Washington Post", "https://www.washingtonpost.com"),
    ("ICIJ", "https://www.icij.org"),
]

UPSTREAM_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7_13 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.0 Mobile/15E148 Safari/604.1"
)


class LimitedRedirectHandler(HTTPRedirectHandler):
    def __init__(self, max_redirects=4):
        super().__init__()
        self.max_redirects = max_redirects
        self.redirects = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if self.redirects >= self.max_redirects:
            return None
        self.redirects += 1
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def esc(val: str) -> str:
    return (
        val.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def proxy_url(target: str) -> str:
    return "/?url=" + quote(target, safe="")


def normalize_target(raw: str) -> str:
    raw = raw.strip()
    if not re.match(r"^https?://", raw, re.I):
        return "https://" + raw
    return raw


def rewrite_html(html: str, base_url: str) -> str:
    # Strip scripts, inline event handlers, javascript: URLs, and integrity attributes
    html = re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.I | re.S)
    html = re.sub(r"""\s+on[a-z]+\s*=\s*("[^"]*"|'[^']*')""", "", html, flags=re.I)
    html = re.sub(r"""\b(href|src)\s*=\s*("javascript:[^"]*"|'javascript:[^']*')""", "", html, flags=re.I)
    html = re.sub(r"""\s+integrity\s*=\s*("[^"]*"|'[^']*')""", "", html, flags=re.I)

    # Add lazy loading to images without loading=
    html = re.sub(r"<img\b(?![^>]*\bloading=)", '<img loading="lazy" ', html, flags=re.I)

    # Rewrite href, src, action
    def repl_attr(m):
        attr, val = m.group(1), m.group(2)
        if val.startswith(("#", "data:", "magnet:", "mailto:")):
            return m.group(0)
        abs_url = urljoin(base_url, val)
        return f'{attr}="{proxy_url(abs_url)}"'

    html = re.sub(r"""\b(href|src|action)=["']([^"'#][^"']*)["']""", repl_attr, html, flags=re.I)

    # Rewrite CSS url(...)
    def repl_css_url(m):
        raw = m.group(1).strip().strip("'\"")
        if raw.startswith("data:"):
            return m.group(0)
        return f'url("{proxy_url(urljoin(base_url, raw))}")'

    html = re.sub(r"url\(\s*([^)]+?)\s*\)", repl_css_url, html, flags=re.I)

    # Rewrite srcset
    def repl_srcset(m):
        entries = []
        for entry in m.group(1).split(","):
            parts = entry.strip().split()
            if parts:
                parts[0] = proxy_url(urljoin(base_url, parts[0]))
                entries.append(" ".join(parts))
        return 'srcset="' + ", ".join(entries) + '"'

    html = re.sub(r'\bsrcset=["\']([^"\']+)["\']', repl_srcset, html, flags=re.I)

    banner = (
        '<div style="position:sticky;top:0;width:85%;padding:8px 12px;z-index:19890604;'
        'box-sizing:border-box;display:flex;align-items:center;gap:6px;background:#fff;">'
        '<a style="background:#0066cc;color:#fff;padding:4px 8px;text-decoration:none;" href="/">Home</a>'
        '<form method="GET" style="display:flex;flex:1;gap:6px;">'
        f'<input type="text" name="url" value="{esc(base_url)}" style="flex:1;padding:4px 8px;border:1px solid #555;" required />'
        '<button type="submit" style="background:#0066cc;color:#fff;padding:4px 10px;">Go</button>'
        "</form></div>"
    )

    if re.search(r"<body\b", html, re.I):
        return re.sub(r"(<body[^>]*>)", r"\1" + banner, html, count=1, flags=re.I)
    return banner + html


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def client_ip(self) -> str:
        xff = self.headers.get("X-Forwarded-For", "")
        return xff.split(",")[0].strip() if xff else self.client_address[0]

    def do_GET(self):
        ua = self.headers.get("User-Agent", "")
        if "Firefox" not in ua:
            body = f"{self.client_ip()}\n".encode("utf-8")
            self.send_response(451)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        raw_url = (qs.get("url", [""])[0]).strip()

        if not raw_url:
            options = "".join(
                f'<option value="{esc(u)}">{esc(label)}</option>' for label, u in SHORTCUTS
            )
            page = (
                "<!DOCTYPE html><html><head><meta charset='UTF-8'>"
                "<meta name='viewport' content='width=device-width, initial-scale=1.0'></head><body>"
                "<p style='text-align:center'>Trivial Python </p>"
                "<form method='GET' >"
                "<input type='text' name='url' placeholder='https://example.com' style='width:70%;padding:8px;' required />"
                "<button type='submit'>Go</button></form>"
                "<form method='GET' >"
                f"<label>Shortcuts:</label><select name='url'>{options}</select>"
                "<input type='submit' value='Go'></form></body></html>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return

        target_url = normalize_target(raw_url)
        headers = {
            "User-Agent": UPSTREAM_UA,
            "Referer": "https://www.bing.com/",
            "Accept-Encoding": "identity",
        }
        cookie_hdr = self.headers.get("Cookie")
        if cookie_hdr:
            headers["Cookie"] = cookie_hdr

        opener = build_opener(LimitedRedirectHandler(max_redirects=4))
        try:
            req = Request(target_url, headers=headers)
            with opener.open(req, timeout=15) as resp:
                status = resp.getcode() or 200
                effective_url = resp.geturl() or target_url
                content_type = resp.headers.get("Content-Type", "")
                data = resp.read()
        except Exception as exc:
            msg = f"proxy error: {esc(str(exc))}".encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)
            return

        is_m3u8 = (
            "mpegurl" in content_type.lower()
            or "m3u8" in content_type.lower()
            or bool(re.search(r"\.m3u8(\?.*)?$", target_url, re.I))
        )

        if is_m3u8:
            lines = data.decode("utf-8", errors="replace").splitlines()
            out_lines = []
            for line in lines:
                trimmed = line.strip()
                if not trimmed or trimmed.startswith("#"):
                    out_lines.append(line)
                else:
                    out_lines.append(proxy_url(urljoin(effective_url, trimmed)))
            out = "\n".join(out_lines).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return

        if "text/html" in content_type.lower():
            text = data.decode("utf-8", errors="replace")
            out = rewrite_html(text, effective_url).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type or "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return

        self.send_response(status)
        if content_type:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), ProxyHandler)
    server.serve_forever()
