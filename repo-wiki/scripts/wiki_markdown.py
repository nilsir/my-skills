"""Render the Markdown constructs used by the local wiki."""

from __future__ import annotations

from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
import re
from unicodedata import category, normalize


_ATX = re.compile(r'^ {0,3}(#{1,6})(?:\s+|$)(.*)$')
_SETEXT = re.compile(r'^ {0,3}(=+|-+)\s*$')
_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})\s*(.*)$')
_LIST = re.compile(r'^(?P<indent> {0,3})(?P<marker>[-+*]|[0-9]{1,9}[.)])\s+(?P<body>.*)$')
_RULE = re.compile(r'^ {0,3}(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,})$')
_QUOTE = re.compile(r'^ {0,3}> ?(.*)$')
_TAG = re.compile(r'^ {0,3}</?[A-Za-z][\w:-]*(?=[ \t]|/?>|$)')
_REFERENCE = re.compile(r'^ {0,3}\[([^\[\]]+)\]:\s*(<[^<>]+>|\S+)(?:\s+["\x27].*["\x27])?\s*$')
_CELL_DIVIDER = re.compile(r'^:?-{3,}:?$')
_INLINE = re.compile(r"""
    (?P<comment><!--.*?-->)
    |(?P<escape>\\[!"\#\$%&'()*+,\-./:;<=>?@\[\]\\^_`{|}~])
    |(?P<code>(?<!`)(?P<ticks>`+)(?!`)(?P<literal>.*?)(?<!`)(?P=ticks)(?!`))
    |(?P<link>(?P<image>!)?\[(?P<label>(?:\\.|\[[^\[\]\n]*\]|[^\[\]\\\n])*)\]
      \((?P<destination><[^<>\n]*>|(?:\\.|[^\s()\\<>]|\((?:[^()\\]|\\.)*\))*)
        (?:\s+(?:"[^"\n]*"|'[^'\n]*'))?\))
    |(?P<reference>(?P<ref_image>!)?\[(?P<ref_label>[^\[\]\n]+)\](?:\[(?P<ref_key>[^\[\]\n]*)\])?)
    |(?P<autolink><(?:https?://|mailto:)[^\s<>]+>)
    |(?P<strong>(?P<strong_marker>\*\*|__)(?P<strong_text>\S(?:.*?\S)?)(?P=strong_marker))
    |(?P<em>(?P<em_marker>\*|(?<!\w)_)(?P<em_text>[^\s*_](?:.*?[^\s*_])?)(?P=em_marker))
""", re.VERBOSE | re.DOTALL)


@dataclass(frozen=True)
class Heading:
    level: int
    text: str
    anchor: str


@dataclass(frozen=True)
class Section:
    heading: Heading | None
    text: str


@dataclass(frozen=True)
class Document:
    html: str
    headings: list
    sections: list


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, text):
        self.parts.append(text)

    def handle_endtag(self, tag):
        if tag in {"p", "div", "pre", "li", "th", "td", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n")


def plain_text(html):
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    return "".join(parser.parts)


def _slug(text):
    parts = []
    for character in normalize("NFC", text).lower():
        if character.isspace():
            parts.append("-")
        elif character in "-_" or category(character)[0] in "LMN":
            parts.append(character)
    return "".join(parts) or "section"


def _key(text):
    return " ".join(text.casefold().split())


def _destination(text):
    return re.sub(r"\\([()\[\] <>\\])", r"\1", text.removeprefix("<").removesuffix(">"))


def _table_cells(line):
    text = line.strip().removeprefix("|")
    cells = []
    start = 0
    code_ticks = 0
    for token in re.finditer(r"\\.|(?:`+)|\|", text):
        value = token[0]
        if value.startswith("`"):
            if not code_ticks:
                code_ticks = len(value)
            elif code_ticks == len(value):
                code_ticks = 0
        elif value == "|" and not code_ticks:
            cells.append(text[start:token.start()].strip())
            start = token.end()
    if start < len(text):
        cells.append(text[start:].strip())
    return cells


def _fence_end(line, marker):
    return bool(re.fullmatch(r" {0,3}" + re.escape(marker[0]) + r"{%d,}\s*" % len(marker), line))


def _code_block(lines, language=""):
    label = f'<div class="code-language">{escape(language)}</div>' if language else ""
    content = escape("\n".join(lines))
    return f'<div class="code-block">{label}<pre><code>{content}</code></pre></div>'


class Renderer:
    def __init__(self, source, resolve_link):
        self.lines = source.splitlines()
        self.resolve_link = resolve_link
        self.references = {}
        self.headings = []
        self.heading_lines = []
        self.anchors = set()
        self._read_references()

    def render(self):
        blocks = self._blocks(self.lines)
        starts = [(None, 0), *self.heading_lines]
        sections = []
        for position, (heading, start) in enumerate(starts):
            end = starts[position + 1][1] if position + 1 < len(starts) else len(blocks)
            sections.append(Section(heading, plain_text("\n".join(blocks[start:end]))))
        return Document("\n".join(blocks), self.headings, sections)

    def _read_references(self):
        marker = ""
        comment = False
        for index, line in enumerate(self.lines):
            if marker:
                if _fence_end(line, marker):
                    marker = ""
                continue
            if comment or line.lstrip().startswith("<!--"):
                comment = "-->" not in line
                continue
            fence = _FENCE.match(line)
            if fence:
                marker = fence[1]
                continue
            reference = _REFERENCE.match(line)
            if reference:
                self.references.setdefault(_key(reference[1]), _destination(reference[2]))
                self.lines[index] = ""

    def _inline(self, text, links=True):
        parts = []
        end = 0
        for token in _INLINE.finditer(text):
            parts.append(escape(text[end:token.start()]))
            end = token.end()
            if token["comment"]:
                continue
            if token["escape"]:
                parts.append(escape(token[0][1:]))
            elif token["code"]:
                literal = token["literal"].replace("\n", " ")
                if literal.startswith(" ") and literal.endswith(" ") and literal.strip():
                    literal = literal[1:-1]
                parts.append(f"<code>{escape(literal)}</code>")
            elif token["link"] or token["reference"] or token["autolink"]:
                parts.append(self._link(token, links))
            else:
                tag = "strong" if token["strong"] else "em"
                inner = token["strong_text"] if token["strong"] else token["em_text"]
                parts.append(f"<{tag}>{self._inline(inner, links)}</{tag}>")
        parts.append(escape(text[end:]))
        return "".join(parts)

    def _link(self, token, links):
        if token["link"]:
            label = token["label"]
            destination = _destination(token["destination"])
        elif token["reference"]:
            label = token["ref_label"]
            destination = self.references.get(_key(token["ref_key"] or label))
            if destination is None:
                return escape(token[0])
        else:
            label = destination = token[0][1:-1]

        if token["image"] or token["ref_image"]:
            return escape(plain_text(self._inline(label, links=False)))

        label_html = self._inline(label, links=False) if links else escape(label)
        href = self.resolve_link(destination) if links else None
        if not href:
            return label_html
        return f'<a href="{escape(href)}" rel="noreferrer">{label_html}</a>'

    def _heading(self, level, value, track, line):
        rendered = self._inline(re.sub(r"\s+#+\s*$", "", value.strip()))
        if not track:
            return f"<h{level}>{rendered}</h{level}>"
        title = plain_text(rendered)
        slug = _slug(title)
        anchor = slug
        suffix = 1
        while anchor in self.anchors:
            anchor = f"{slug}-{suffix}"
            suffix += 1
        self.anchors.add(anchor)
        heading = Heading(level, title, anchor)
        self.headings.append(heading)
        self.heading_lines.append((heading, line))
        return f'<h{level} id="{escape(anchor)}">{rendered}</h{level}>'

    def _table_dividers(self, lines, index):
        if index + 1 >= len(lines) or "|" not in lines[index]:
            return []
        headers = _table_cells(lines[index])
        dividers = _table_cells(lines[index + 1])
        if headers and len(headers) == len(dividers) and all(_CELL_DIVIDER.fullmatch(cell) for cell in dividers):
            return dividers
        return []

    def _render_table(self, lines, index, dividers):
        def render_row(cells, tag):
            result = []
            for col, divider in enumerate(dividers):
                alignment = ""
                if divider.endswith(":"):
                    alignment = "center" if divider.startswith(":") else "right"
                elif divider.startswith(":"):
                    alignment = "left"
                cell = self._inline(cells[col]) if col < len(cells) else ""
                attr = f' class="align-{alignment}"' if alignment else ""
                result.append(f"<{tag}{attr}>{cell}</{tag}>")
            return f"<tr>{''.join(result)}</tr>"

        header = render_row(_table_cells(lines[index]), "th")
        index += 2
        rows = []
        while index < len(lines) and "|" in lines[index] and lines[index].strip():
            rows.append(render_row(_table_cells(lines[index]), "td"))
            index += 1
        return f'<div class="table-wrap"><table><thead>{header}</thead><tbody>{"".join(rows)}</tbody></table></div>', index

    def _render_list(self, lines, index, first):
        indent = len(first["indent"])
        ordered = first["marker"][0].isdigit()
        tag = "ol" if ordered else "ul"
        start = int(first["marker"][:-1]) if ordered else 1
        start_attr = f' start="{start}"' if start != 1 else ""
        items = []
        while index < len(lines):
            marker = _LIST.match(lines[index])
            if not marker or len(marker["indent"]) != indent or marker["marker"][0].isdigit() != ordered:
                break
            content = [marker["body"]]
            width = marker.start("body")
            index += 1
            while index < len(lines):
                current = lines[index]
                if not current.strip():
                    if index + 1 >= len(lines) or not lines[index + 1].startswith(" " * width):
                        break
                    content.append("")
                elif current.startswith(" " * width):
                    content.append(current[width:])
                else:
                    break
                index += 1
            body = "\n".join(self._blocks(content, track=False))
            items.append(f"<li>{body}</li>")
            if index + 1 < len(lines) and not lines[index].strip() and _LIST.match(lines[index + 1]):
                index += 1
        return f"<{tag}{start_attr}>{''.join(items)}</{tag}>", index

    def _new_block(self, lines, index):
        line = lines[index]
        return (not line.strip() or _ATX.match(line) or _FENCE.match(line) or _LIST.match(line)
                or _RULE.match(line) or _QUOTE.match(line) or _TAG.match(line)
                or line.startswith(("    ", "\t")) or line.lstrip().startswith("<!--")
                or self._table_dividers(lines, index))

    def _blocks(self, lines, track=True):
        output = []
        index = 0
        while index < len(lines):
            line = lines[index]
            if not line.strip():
                index += 1
                continue

            fence = _FENCE.match(line)
            if fence:
                marker, info = fence.groups()
                index += 1
                code = []
                while index < len(lines) and not _fence_end(lines[index], marker):
                    code.append(lines[index])
                    index += 1
                output.append(_code_block(code, info.split()[0] if info else ""))
                index += 1
                continue

            if line.startswith(("    ", "\t")):
                code = []
                while index < len(lines):
                    current = lines[index]
                    if current.startswith(("    ", "\t")):
                        code.append(current[1:] if current.startswith("\t") else current[4:])
                    elif not current.strip():
                        code.append("")
                    else:
                        break
                    index += 1
                while code and not code[-1]:
                    code.pop()
                output.append(_code_block(code))
                continue

            if line.lstrip().startswith("<!--"):
                while index < len(lines) and "-->" not in lines[index]:
                    index += 1
                index += 1
                continue

            heading = _ATX.match(line)
            if heading:
                output.append(self._heading(len(heading[1]), heading[2], track, len(output)))
                index += 1
                continue

            if _TAG.match(line):
                output.append(f"<p>{escape(line.strip())}</p>")
                index += 1
                continue

            dividers = self._table_dividers(lines, index)
            if dividers:
                table, index = self._render_table(lines, index, dividers)
                output.append(table)
                continue

            underline = _SETEXT.match(lines[index + 1]) if index + 1 < len(lines) else None
            if underline and not self._new_block(lines, index):
                level = 1 if underline[1].startswith("=") else 2
                output.append(self._heading(level, line, track, len(output)))
                index += 2
                continue

            if _RULE.match(line):
                output.append("<hr>")
                index += 1
                continue

            first = _LIST.match(line)
            if first:
                listing, index = self._render_list(lines, index, first)
                output.append(listing)
                continue

            quote = _QUOTE.match(line)
            if quote:
                content = []
                while quote:
                    content.append(quote[1])
                    index += 1
                    quote = _QUOTE.match(lines[index]) if index < len(lines) else None
                body = "\n".join(self._blocks(content, track=False))
                output.append(f"<blockquote>{body}</blockquote>")
                continue

            paragraph = [line]
            index += 1
            while index < len(lines) and not self._new_block(lines, index):
                paragraph.append(lines[index])
                index += 1
            text = "\n".join(paragraph)
            output.append(f"<p>{self._inline(text)}</p>")
        return output


def render(source, resolve_link):
    return Renderer(source, resolve_link).render()
