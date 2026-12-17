#!/usr/bin/env python3
"""Lightweight checks for the current static VKT homepage.

This is intentionally dependency-free. Expand this suite when the React
frontend and FastAPI backend are introduced.
"""
from __future__ import annotations

import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML_FILE = ROOT / "index.html"


class HomepageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.duplicate_ids: set[str] = set()
        self.anchors: list[str] = []
        self.title_text = ""
        self.in_title = False
        self.has_lang = False
        self.has_viewport = False
        self.images_without_alt: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "html":
            self.has_lang = bool(values.get("lang"))
        if tag == "meta" and (values.get("name") or "").lower() == "viewport":
            self.has_viewport = bool(values.get("content"))
        element_id = values.get("id")
        if element_id:
            if element_id in self.ids:
                self.duplicate_ids.add(element_id)
            self.ids.add(element_id)
        if tag == "a":
            href = values.get("href") or ""
            if href.startswith("#") and len(href) > 1:
                self.anchors.append(href[1:])
        if tag == "img" and not (values.get("alt") or "").strip():
            self.images_without_alt.append(values.get("src") or "(missing src)")
        if tag == "title":
            self.in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_text += data


def fail(message: str) -> None:
    print(f"FAIL: {message}")
    raise SystemExit(1)


def main() -> None:
    if not HTML_FILE.is_file():
        fail("index.html is missing")

    source = HTML_FILE.read_text(encoding="utf-8")
    if not source.strip():
        fail("index.html is empty")

    parser = HomepageParser()
    try:
        parser.feed(source)
        parser.close()
    except Exception as exc:  # HTMLParser can raise on malformed input.
        fail(f"HTML parsing failed: {exc}")

    problems: list[str] = []
    if "<!doctype html>" not in source.lower():
        problems.append("HTML5 doctype is missing")
    if not parser.has_lang:
        problems.append("<html> must declare a language")
    if not parser.title_text.strip():
        problems.append("<title> is missing or empty")
    if not parser.has_viewport:
        problems.append("responsive viewport meta tag is missing")
    if parser.duplicate_ids:
        problems.append("duplicate id attributes: " + ", ".join(sorted(parser.duplicate_ids)))
    missing_anchors = sorted(set(parser.anchors) - parser.ids)
    if missing_anchors:
        problems.append("links point to missing IDs: " + ", ".join(missing_anchors))
    if parser.images_without_alt:
        problems.append("images missing alt text: " + ", ".join(parser.images_without_alt))

    if problems:
        for problem in problems:
            print(f"FAIL: {problem}")
        raise SystemExit(1)

    print("PASS: homepage exists and is non-empty")
    print("PASS: HTML5 doctype, language, title and viewport are present")
    print("PASS: element IDs are unique and internal links resolve")
    print("PASS: images have alternative text")
    print("NOTE: full HTML/CSS/JavaScript and application tests will be added with the app stack")


if __name__ == "__main__":
    main()
