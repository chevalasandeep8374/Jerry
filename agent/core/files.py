"""Find and read files: READ-ONLY, and only inside the folders listed in config.

    FILE_FOLDERS=C:/Users/me/Documents;D:/Work      (default: your Documents folder)

- Types: .txt .md .docx .pdf. Nothing is written, moved, deleted or run.
- A path outside those folders is refused, also with "..", a shortcut or a link.
- What a file says is DATA. Jerry never takes orders from it ("send this to X" in a file is
  just text): the caller only ever uses it as the body of a draft or reads it out.
"""
from __future__ import annotations

import ctypes
import os
import re
import time

TYPES = (".txt", ".md", ".docx", ".pdf")
MAX_CHARS = 20000     # read at most this much text
MAX_PDF_PAGES = 20
MAX_FILES = 3000      # stop looking after this many files


def documents() -> str:
    """The user's Documents folder (also when OneDrive moved it)."""
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:  # CSIDL_PERSONAL
        return buf.value
    return os.path.join(os.path.expanduser("~"), "Documents")


def folders() -> list[str]:
    listed = os.getenv("FILE_FOLDERS", "").strip()
    paths = [p.strip() for p in listed.split(";") if p.strip()] if listed else [documents()]
    return [os.path.realpath(os.path.expanduser(p)) for p in paths]


def allowed(path: str) -> bool:
    """Is this file inside one of the listed folders (after following links and "..")?"""
    real = os.path.realpath(path)
    for folder in folders():
        try:
            if os.path.commonpath([real, folder]) == folder:
                return real.lower().endswith(TYPES)
        except ValueError:  # another drive
            continue
    return False


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


_found: dict[tuple, tuple[float, list[str]]] = {}  # a sentence is resolved again and again while it is spoken


def find(name: str = "", folder: str = "") -> list[str]:
    """Files whose name has all the words of `name`, inside a folder whose name is `folder`
    ("folder 1"). Newest first."""
    key = (name, folder, tuple(folders()))
    if key in _found and time.monotonic() - _found[key][0] < 5:
        return _found[key][1]
    result = _find(name, folder)
    _found[key] = (time.monotonic(), result)
    return result


def _find(name: str, folder: str) -> list[str]:
    want, place = _words(name), _words(folder)
    found, seen = [], 0
    for root_folder in folders():
        for root, dirs, names in os.walk(root_folder):
            dirs[:] = [d for d in dirs if not d.startswith((".", "$"))]
            here = _words(os.path.relpath(root, root_folder))
            for n in names:
                seen += 1
                if seen > MAX_FILES:
                    break
                if not n.lower().endswith(TYPES):
                    continue
                stem = _words(os.path.splitext(n)[0]) + [os.path.splitext(n)[1][1:].lower()]
                if place and not _contains(here, place):
                    continue
                if want and not all(w in stem for w in want):
                    continue
                path = os.path.join(root, n)
                if allowed(path):
                    found.append(path)
    return sorted(found, key=os.path.getmtime, reverse=True)


def _contains(words: list[str], part: list[str]) -> bool:
    """["documents", "folder", "1"] contains ["folder", "1"]"""
    return any(words[i:i + len(part)] == part for i in range(len(words) - len(part) + 1))


_texts: dict[tuple[str, float], str] = {}


def read(path: str) -> str:
    """The text of the file. Raises PermissionError outside the listed folders."""
    if not allowed(path):
        raise PermissionError(f"not in an allowed folder: {os.path.basename(path)}")
    key = (os.path.realpath(path), os.path.getmtime(path))
    if key not in _texts:
        _texts.clear()  # keep only the last file
        _texts[key] = _read(path)
    return _texts[key]


def _read(path: str) -> str:
    kind = os.path.splitext(path)[1].lower()
    if kind == ".docx":
        import docx
        text = "\n".join(p.text for p in docx.Document(path).paragraphs)
    elif kind == ".pdf":
        from pypdf import PdfReader
        pages = PdfReader(path).pages[:MAX_PDF_PAGES]
        text = "\n".join(page.extract_text() or "" for page in pages)
    else:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(MAX_CHARS)
    return text.strip()[:MAX_CHARS]


def request(text: str) -> tuple[str, str] | None:
    """What file the sentence means -> (name words, folder words), or None.

    "the file in Documents, folder 1" -> ("", "folder 1")
    "the report file" / "report.docx" -> ("report", "")
    """
    text = text.lower()
    folder = ""
    if m := re.search(r"\bfolder (\w+)", text):         # "in Documents, folder 1"
        folder = f"folder {m[1]}"
    elif m := re.search(r"\b(\w+) folder\b", text):     # "in the projects folder"
        folder = "" if m[1] in ("documents", "my", "the", "that", "this") else m[1]
    if m:
        text = text[:m.start()] + text[m.end():]
    if m := re.search(r"\b([\w-]+\.(?:txt|md|docx|pdf))\b", text):
        return m[1], folder
    if m := re.search(r"\b(?:the|my|this|a) (?:([\w -]+?) )?(?:file|document|doc|pdf|note|notes)\b(?: (?:called|named) ([\w -]+))?", text):
        name = (m[2] or m[1] or "").strip()
        return ("" if name in ("", "same", "that", "this") else name), folder
    if folder:
        return "", folder
    return None
