#!/usr/bin/env python3
"""Serve the repository's Markdown wiki on the local loopback interface."""

import argparse
from collections import deque
from functools import partial
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import sys
from unicodedata import normalize
from urllib.parse import parse_qs, quote, unquote, urlsplit
import webbrowser

sys.dont_write_bytecode = True
from wiki_markdown import render


ASSETS = Path(__file__).resolve().parents[1] / "assets"
ASSET_TYPES = {
    "/assets/wiki.css": "text/css; charset=utf-8",
    "/assets/wiki.js": "text/javascript; charset=utf-8",
}
MARKDOWN_SUFFIXES = {".md", ".markdown"}
LINE_FRAGMENT = re.compile(r"L[1-9][0-9]*(?:-L?[1-9][0-9]*)?")
CSP = ("default-src 'none'; style-src 'self'; script-src 'self'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def relative_path(value):
    if not value or "\\" in value or any(ord(character) < 32 for character in value):
        return None
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value or ".." in path.parts or not path.parts:
        return None
    return path


def is_markdown(path):
    return path.suffix.casefold() in MARKDOWN_SUFFIXES


def read_inside(root, path):
    open_relative = os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW")
    if not open_relative:
        return (root / path).read_bytes()

    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(root, directory_flags)
    try:
        for part in path.parts[:-1]:
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path.name, flags, dir_fd=directory), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise OSError("Not a regular file")
            return handle.read()
    finally:
        os.close(directory)


class Workspace:
    def __init__(self, root, index):
        self.root = root
        self.wiki_root = (root / index.parent).resolve(strict=True).relative_to(root)
        self.index = self.locate(index)

    def locate(self, path):
        if path is None:
            return None
        try:
            target = (self.root / path).resolve(strict=True)
            relative = target.relative_to(self.root)
            if target.is_file():
                return relative
        except (OSError, ValueError, RuntimeError):
            pass
        return None

    def read(self, path):
        target = self.locate(path)
        if target is None:
            return None
        try:
            content = read_inside(self.root, target)
            if b"\x00" not in content:
                return content.decode("utf-8-sig")
        except (OSError, UnicodeDecodeError):
            pass
        return None

    def url(self, kind, path, fragment=""):
        route = "/" if kind == "doc" and path == self.index else f"/{kind}/{quote(path.as_posix())}"
        return route + ("#" + quote(fragment) if fragment else "")


class Wiki:
    def __init__(self, workspace):
        self.workspace = workspace
        self.documents = {}
        self.allowed = set()
        self.pending = deque()
        self._follow("doc", workspace.index)
        while self.pending:
            path = self.pending.popleft()
            source = self.workspace.read(path)
            if source is not None:
                resolver = partial(self._resolve, path, follow=True)
                self.documents[path] = render(source, resolver)

    def _follow(self, kind, path):
        route = (kind, path)
        if route in self.allowed:
            return
        self.allowed.add(route)
        if kind == "doc" and self.workspace.wiki_root in path.parents:
            self.pending.append(path)

    def _resolve(self, current, target, *, follow):
        if not target or any(ord(character) < 32 for character in target) or "\\" in target:
            return None
        try:
            link = urlsplit(target)
        except ValueError:
            return None
        if (link.scheme in ("http", "https") and link.netloc) or (link.scheme == "mailto" and link.path):
            return target
        if link.scheme or link.netloc:
            return None

        fragment = unquote(link.fragment)
        if not link.path:
            return "#" + quote(fragment) if fragment else None
        local = unquote(link.path)
        if local.startswith("/"):
            local = local[1:]
        else:
            local = current.parent.as_posix() + "/" + local
        path = self.workspace.locate(relative_path(posixpath.normpath(local)))
        if path is None:
            return None
        kind = "doc" if is_markdown(path) and not LINE_FRAGMENT.fullmatch(fragment) else "source"
        if follow:
            self._follow(kind, path)
        elif (kind, path) not in self.allowed:
            return None
        return self.workspace.url(kind, path, fragment)

    def document(self, path):
        if ("doc", path) not in self.allowed:
            return None
        if path in self.documents:
            return self.documents[path]
        source = self.workspace.read(path)
        if source is None:
            return None
        return render(source, partial(self._resolve, path, follow=False))

    @staticmethod
    def title(path, document):
        return next((heading.text for heading in document.headings if heading.text), path.stem)


def layout(wiki, title, content, *, current=None, query="", outline=None, source=False):
    navigation = []
    for path, document in wiki.documents.items():
        label = escape(wiki.title(path, document))
        url = wiki.workspace.url("doc", path)
        active = ' aria-current="page"' if path == current else ""
        navigation.append(f'<li><a href="{url}"{active}>{label}</a></li>')
    outline_html = ""
    if outline:
        sections = "".join(
            f'<li class="outline-{heading.level}"><a href="#{quote(heading.anchor)}">{escape(heading.text)}</a></li>'
            for heading in outline if heading.level > 1
        )
        if sections:
            outline_html = f'<nav class="outline" aria-label="本页目录"><h2>本页目录</h2><ul>{sections}</ul></nav>'

    repo = escape(wiki.workspace.root.name)
    view = "source-pane" if source else "reading-pane"
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · {repo} Wiki</title>
<link rel="stylesheet" href="/assets/wiki.css">
<script src="/assets/wiki.js" defer></script>
</head>
<body>
<a class="skip-link" href="#wiki:main">跳到正文</a>
<header class="masthead">
  <a class="project" href="/" aria-label="{repo} Wiki 首页">
    <span class="project-icon" aria-hidden="true">
      <span></span><span></span><span></span>
    </span>
    <span>{repo}<span class="project-type">Wiki</span></span>
  </a>
  <form action="/search" method="get" role="search" class="search-form">
    <label for="wiki:search" class="visually-hidden">搜索 Wiki</label>
    <input id="wiki:search" type="search" name="q" placeholder="搜索 Wiki" value="{escape(query)}" maxlength="200" required>
    <button type="submit">搜索</button>
  </form>
</header>
<div class="workspace">
  <aside class="rail">
    <nav aria-label="Wiki 目录">
      <h2>目录</h2>
      <ul>{"".join(navigation)}</ul>
    </nav>
  </aside>
  <div class="page {'has-outline' if outline_html else ''}">
    <main id="wiki:main" class="{view}" tabindex="-1">{content}</main>
    {outline_html}
  </div>
</div>
</body>
</html>"""


def show_document(wiki, path, document):
    title = wiki.title(path, document)
    trail = ""
    if path != wiki.workspace.index:
        trail = '<nav aria-label="当前位置" class="trail"><a href="/">Wiki 首页</a><span aria-hidden="true">/</span>正文</nav>'
    heading = "" if document.headings else f"<h1>{escape(title)}</h1>"
    body = f'{trail}<article class="markdown">{heading}{document.html}</article>'
    pages = list(wiki.documents)
    if path in pages:
        position = pages.index(path)
        neighbors = []
        for delta, label in ((-1, "上一页"), (1, "下一页")):
            if 0 <= position + delta < len(pages):
                neighbor = pages[position + delta]
                neighbor_title = wiki.title(neighbor, wiki.documents[neighbor])
                url = wiki.workspace.url("doc", neighbor)
                neighbors.append(f'<a href="{url}"><span>{label}</span>{escape(neighbor_title)}</a>')
        if neighbors:
            body += f'<nav class="neighbors" aria-label="相邻页面">{"".join(neighbors)}</nav>'
    return layout(wiki, title, body, current=path, outline=document.headings)


def show_source(wiki, path, source):
    lines = []
    for number, line in enumerate(source.splitlines(), 1):
        line_id = f"L{number}"
        lines.append(
            f'<span class="source-line" id="{line_id}"><a class="line-number" href="#{line_id}" '
            f'aria-label="第 {number} 行">{number}</a><code>{escape(line)}</code></span>'
        )
    trail = '<nav aria-label="当前位置" class="trail"><a href="/">Wiki 首页</a><span aria-hidden="true">/</span>源码</nav>'
    body = (
        f'{trail}<h1>{escape(path.name)}</h1><p class="source-path">{escape(path.as_posix())}</p>'
        f'<div class="source-code" aria-label="源文件">{"".join(lines)}</div>'
    )
    return layout(wiki, path.name, body, source=True)


def folded(text):
    return normalize("NFKC", text).casefold()


def excerpts(wiki, terms):
    for index, (path, document) in enumerate(wiki.documents.items()):
        title = wiki.title(path, document)
        full_text = folded(title + "\n" + "\n".join(section.text for section in document.sections))
        if not all(term in full_text for term in terms):
            continue

        def relevance(section):
            heading = folded(section.heading.text) if section.heading else ""
            body = folded(section.text)
            return sum(3 if term in heading else int(term in body) for term in terms)

        section = max(document.sections, key=relevance)
        text = " ".join(section.text.split())
        search_text = folded(text)
        occurrences = [search_text.find(term) for term in terms]
        first = min((position for position in occurrences if position >= 0), default=0)
        start = max(0, first - 30)
        snippet = ("…" if start else "") + text[start:start + 150]
        if len(text) > start + 150:
            snippet += "…"
        anchor = section.heading.anchor if section.heading and section.heading.level > 1 else ""
        score = sum(term in folded(title) for term in terms)
        yield -score, index, title, wiki.workspace.url("doc", path, anchor), snippet


def show_search(wiki, query):
    terms = folded(query).split()
    results = list(sorted(excerpts(wiki, terms))) if terms else []
    if results:
        matches = []
        for _, _, title, href, snippet in results:
            excerpt = f"<p>{escape(snippet)}</p>" if snippet else ""
            matches.append(f'<li><h2><a href="{href}">{escape(title)}</a></h2>{excerpt}</li>')
        summary = f'<p class="search-summary">找到 {len(results)} 个页面</p>'
        content = f'{summary}<ol class="results">{"".join(matches)}</ol>'
    elif terms:
        content = f'<p class="search-summary">没有找到匹配页面。试试缩短关键词或更换关键词。</p>'
    else:
        content = '<p class="search-summary">输入关键词搜索标题和正文。</p>'
    return layout(wiki, "搜索 Wiki", f"<h1>搜索 Wiki</h1>{content}", query=query)


class Handler(BaseHTTPRequestHandler):
    def __init__(self, request, client_address, server, workspace):
        self.workspace = workspace
        super().__init__(request, client_address, server)

    def do_GET(self):
        self._request()

    def do_HEAD(self):
        self._request()

    def log_message(self, format, *args):
        pass

    def _respond(self, status, body, content_type="text/html; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status, message):
        self._respond(status, message + "\n", "text/plain; charset=utf-8")

    def _request(self):
        address, port = self.server.server_address
        if self.headers.get_all("Host") != [f"{address}:{port}"]:
            self._error(HTTPStatus.FORBIDDEN, "请使用阅读器启动时显示的访问地址。")
            return
        try:
            url = urlsplit(self.path)
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "无法识别此访问地址。")
            return
        if url.scheme or url.netloc:
            self._error(HTTPStatus.BAD_REQUEST, "无法识别此访问地址。")
            return
        if url.path in ASSET_TYPES:
            asset = ASSETS / PurePosixPath(url.path).name
            try:
                content = asset.read_bytes()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "阅读器资源不存在。")
            else:
                self._respond(HTTPStatus.OK, content, ASSET_TYPES[url.path])
            return

        wiki = Wiki(self.workspace)
        if url.path == "/search":
            query = parse_qs(url.query).get("q", [""])[0].strip()[:200]
            self._respond(HTTPStatus.OK, show_search(wiki, query))
            return
        if url.path == "/":
            kind, path = "doc", self.workspace.index
        else:
            _, _, rest = url.path.partition("/")
            kind, _, target = rest.partition("/")
            path = relative_path(unquote(target))
        if (kind, path) in wiki.allowed:
            if kind == "doc":
                document = wiki.document(path)
                if document is not None:
                    self._respond(HTTPStatus.OK, show_document(wiki, path, document))
                    return
            if kind == "source":
                source = self.workspace.read(path)
                if source is not None:
                    self._respond(HTTPStatus.OK, show_source(wiki, path, source))
                    return
        self._error(HTTPStatus.NOT_FOUND, "页面不存在、无法以 UTF-8 读取，或尚未被 Wiki 引用。")


def main():
    parser = argparse.ArgumentParser(description="在本机回环地址阅读仓库的 Markdown Wiki。")
    parser.add_argument("--repo", type=Path, required=True, help="仓库根目录")
    parser.add_argument("--index", default="docs/wiki/README.md", help="仓库内的 Markdown 首页路径")
    parser.add_argument("--port", type=int, default=0, help="本机端口，默认由系统分配")
    parser.add_argument("--no-open", action="store_true", help="仅输出网址")
    args = parser.parse_args()
    try:
        root = args.repo.expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        parser.error("无法读取 --repo 指定的目录")
    if not root.is_dir():
        parser.error("--repo 必须是仓库根目录")
    index = relative_path(posixpath.normpath(args.index))
    if not index or not is_markdown(index):
        parser.error("--index 必须是仓库内的 Markdown 相对路径")
    try:
        workspace = Workspace(root, index)
    except (OSError, RuntimeError, ValueError):
        parser.error("无法读取 --index 指定的 UTF-8 Markdown 首页")
    if (
        workspace.index is None
        or workspace.wiki_root not in workspace.index.parents
        or workspace.read(workspace.index) is None
    ):
        parser.error("无法读取 --index 指定的 UTF-8 Markdown 首页")
    if not 0 <= args.port < 65536:
        parser.error("--port 必须在 0 到 65535 之间")

    handler = partial(Handler, workspace=workspace)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    except OSError as error:
        parser.error(f"无法启动本地阅读器（{error}）")
    with server:
        address, port = server.server_address
        url = f"http://{address}:{port}/"
        print(url, flush=True)
        if not args.no_open:
            try:
                webbrowser.open(url)
            except (OSError, webbrowser.Error):
                pass
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
