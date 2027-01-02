"""An XML file as text plus the position of every start tag and attribute value.

An ordinary parser forgets spacing, quotes, line ends and encoding, so a file written from its tree
differs from the original everywhere. Here the original text is kept and values are found by position:
a write changes the named places and nothing else."""

from __future__ import annotations

import bisect
import io
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from itertools import zip_longest


class LosslessError(ValueError):
    pass


_SKIP = re.compile(r"<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|<![A-Za-z][^>\[]*>", re.DOTALL)
_END = re.compile(r"</([^\s>]+)\s*>")
_START = re.compile(r"<([^\s/>!?]+)((?:\s+[^\s=>/\"']+\s*=\s*(?:\"[^\"<]*\"|'[^'<]*'))*)\s*(/?)>")
_ATTR = re.compile(r"([^\s=>/\"']+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
_REF = re.compile(r"&(#x[0-9a-fA-F]+|#[0-9]+|lt|gt|amp|quot|apos);")
_NAMED = {"lt": "<", "gt": ">", "amp": "&", "quot": '"', "apos": "'"}
_BOMS = ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"))


def _char(m: re.Match) -> str:
    r = m.group(1)
    return _NAMED[r] if r in _NAMED else chr(int(r[2:], 16) if r[1] in "x" else int(r[1:]))


def unescape(raw: str) -> str:
    """The value an XML parser reports for an attribute written as `raw`."""
    return _REF.sub(_char, re.sub(r"\r\n|[\r\n\t]", " ", raw))


@dataclass(eq=False)
class Element:
    tag: str
    start: int
    attrs_at: int
    end: int  # end of the start tag
    doc: Document = field(repr=False)
    children: list[Element] = field(default_factory=list, repr=False)
    close: int = 0  # end of the whole element, with its children and closing tag

    def spans(self) -> dict[str, tuple[int, int]]:
        """Attribute name -> where its value is in the text, without the quotes."""
        return {m.group(1): m.span(2) if m.group(2) is not None else m.span(3)
                for m in _ATTR.finditer(self.doc.text, self.attrs_at, self.end)}

    def attrs(self) -> dict[str, str]:
        return {k: unescape(self.doc.text[s:e]) for k, (s, e) in self.spans().items()}

    def find(self, tag: str) -> list[Element]:
        return [c for c in self.children if c.tag == tag]

    def iter(self) -> Iterator[Element]:
        yield self
        for c in self.children:
            yield from c.iter()

    @property
    def line(self) -> int:
        return self.doc.line_at(self.start)


class Document:
    def __init__(self, data: bytes) -> None:
        self.bom, encoding = next(((b, e) for b, e in _BOMS if data.startswith(b)), (b"", ""))
        body = data[len(self.bom):]
        if not encoding:
            m = re.match(rb"\s*<\?xml[^>]*?encoding\s*=\s*[\"']([A-Za-z0-9._-]+)", body)
            encoding = m.group(1).decode() if m else "utf-8"
        self.encoding = encoding
        try:
            self.text = body.decode(encoding)
        except (UnicodeDecodeError, LookupError) as exc:
            raise LosslessError(f"The file is not valid {encoding}.") from exc
        self._lines = [m.start() for m in re.finditer("\n", self.text)]
        self.root = self._scan()

    def line_at(self, pos: int) -> int:
        return bisect.bisect_left(self._lines, pos) + 1

    def _scan(self) -> Element:
        text, pos, root, stack = self.text, 0, None, []
        while (pos := text.find("<", pos)) >= 0:
            if m := _START.match(text, pos):
                el = Element(m.group(1), pos, m.start(2), m.end(), self)
                if stack:
                    stack[-1].children.append(el)
                elif root is None:
                    root = el
                else:
                    raise LosslessError("The file has more than one root element.")
                if m.group(3):
                    el.close = el.end
                else:
                    stack.append(el)
            elif m := _END.match(text, pos):
                if not stack or stack[-1].tag != m.group(1):
                    raise LosslessError(f"Unexpected closing tag on line {self.line_at(pos)}.")
                stack.pop().close = m.end()
            elif not (m := _SKIP.match(text, pos)):
                raise LosslessError(f"Markup on line {self.line_at(pos)} is not understood.")
            pos = m.end()
        if root is None or stack:
            raise LosslessError("The file is not complete.")
        return root

    def write(self, edits: Iterable[tuple[int, int, str]] = ()) -> bytes:
        """The file with text[start:end] replaced for each (start, end, new text); all else untouched.
        Edits are given in file order, so a large file does not need a second copy of them."""
        out, at = io.StringIO(newline=""), 0
        for start, end, new in edits:
            if start < at:
                raise LosslessError("Edits overlap or are not in file order.")
            out.write(self.text[at:start])
            out.write(new)
            at = end
        out.write(self.text[at:])
        return self.bom + out.getvalue().encode(self.encoding)

    def check_against(self, data: bytes, parsed: Iterable[tuple[str, dict[str, str]]]) -> None:
        """Prove the positions: a standard parser must see the same elements and values (`parsed`), and writing
        every attribute back where it was found must give the identical file."""
        if self.write(self._compared(parsed)) != data:
            raise LosslessError("Writing the file back does not give the same bytes.")

    def _compared(self, parsed: Iterable[tuple[str, dict[str, str]]]) -> Iterator[tuple[int, int, str]]:
        """Every attribute value as an edit that changes nothing, after comparing it with the parser's."""
        for mine, theirs in zip_longest(self.root.iter(), parsed):
            if mine is None or theirs is None:
                raise LosslessError("Two readers disagree about the number of elements.")
            # ASCII 31 is not legal XML; read_root hands the parser a space instead.
            if mine.tag != theirs[0] or {k: v.replace("\x1f", " ") for k, v in mine.attrs().items()} != theirs[1]:
                raise LosslessError(f"Two readers disagree about line {mine.line}.")
            yield from ((s, e, self.text[s:e]) for s, e in mine.spans().values())
