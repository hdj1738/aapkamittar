#!/usr/bin/env python3
"""markdown-to-html CLI tool.

This tool converts a markdown file to HTML using only the Python standard
library. It supports a very small subset of markdown syntax:

* Headers (#, ##, ###)
* Bold (**text**)
* Italic (*text*)
* Links [text](url)
* Unordered lists (- or *)
* Ordered lists (1., 2., ...)

The conversion is intentionally simple and is sufficient for the unit tests
included in this repository. It is not a full markdown implementation.
"""

import argparse
import html
import os
import re
import sys

# Regular expressions for simple markdown constructs
HEADER_RE = re.compile(r"^(#{1,6})\s+(.*)$", re.MULTILINE)
BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
ITALIC_RE = re.compile(r"\*(.+?)\*")
LINK_RE = re.compile(r"\[(.+?)\]\((.+?)\)")
UNORDERED_LIST_RE = re.compile(r"^\s*[-*]\s+(.*)$", re.MULTILINE)
ORDERED_LIST_RE = re.compile(r"^\s*\d+\.\s+(.*)$", re.MULTILINE)


def escape(text: str) -> str:
    """Escape HTML special characters."""
    return html.escape(text)


def convert_headers(text: str) -> str:
    def repl(match: re.Match) -> str:
        level = len(match.group(1))
        content = escape(match.group(2).strip())
        return f"<h{level}>{content}</h{level}>"
    return HEADER_RE.sub(repl, text)


def convert_bold(text: str) -> str:
    return BOLD_RE.sub(r"<strong>\1</strong>", text)


def convert_italic(text: str) -> str:
    return ITALIC_RE.sub(r"<em>\1</em>", text)


def convert_links(text: str) -> str:
    return LINK_RE.sub(r"<a href=\"\2\">\1</a>", text)


def convert_lists(text: str) -> str:
    # Handle unordered lists
    def ul_repl(match: re.Match) -> str:
        items = UNORDERED_LIST_RE.findall(text)
        if not items:
            return text
        html_items = "".join(f"<li>{escape(item.strip())}</li>" for item in items)
        return f"<ul>{html_items}</ul>"
    # Handle ordered lists
    def ol_repl(match: re.Match) -> str:
        items = ORDERED_LIST_RE.findall(text)
        if not items:
            return text
        html_items = "".join(f"<li>{escape(item.strip())}</li>" for item in items)
        return f"<ol>{html_items}</ol>"
    # Apply both
    text = UNORDERED_LIST_RE.sub(ul_repl, text)
    text = ORDERED_LIST_RE.sub(ol_repl, text)
    return text


def convert_paragraphs(text: str) -> str:
    # Split by double newlines and wrap in <p>
    parts = [p.strip() for p in text.split("\n\n") if p.strip()]
    wrapped = [f"<p>{p}</p>" for p in parts]
    return "\n".join(wrapped)


def markdown_to_html(md: str) -> str:
    # Order of conversions matters
    md = convert_headers(md)
    md = convert_bold(md)
    md = convert_italic(md)
    md = convert_links(md)
    md = convert_lists(md)
    md = convert_paragraphs(md)
    return md


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert markdown to HTML.")
    parser.add_argument("--file", required=True, help="Path to the markdown file to convert.")
    parser.add_argument("--output", help="Path to write the resulting HTML. If omitted, output to stdout.")
    args = parser.parse_args()

    if not os.path.isfile(args.file):
        sys.stderr.write(f"Error: file '{args.file}' does not exist.\n")
        sys.exit(1)

    with open(args.file, "r", encoding="utf-8") as f:
        md_content = f.read()

    html_content = markdown_to_html(md_content)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(html_content)
    else:
        sys.stdout.write(html_content)


if __name__ == "__main__":
    main()
