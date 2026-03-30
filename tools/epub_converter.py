"""
EPUB 3 Converter - Main module.

Converts markdown files to EPUB 3 format ebooks.
"""

from __future__ import annotations

import argparse
import os
import re
import uuid
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date
from typing import List, Optional, Tuple


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass
class ConversionConfig:
    """Configuration for the conversion process."""
    input_file: str
    output_file: str
    title: Optional[str] = None
    author: Optional[str] = None
    language: str = "en"


@dataclass
class EPUBMetadata:
    """EPUB metadata."""
    title: str
    language: str
    identifier: str  # UUID
    author: Optional[str] = None
    date: str = ""  # ISO 8601 format
    publisher: Optional[str] = None
    subject: Optional[str] = None
    description: Optional[str] = None
    cover: Optional[str] = None   # filename of cover image resource
    css: Optional[str] = None     # path to custom CSS file


@dataclass
class BookFrontmatter:
    """Parsed frontmatter metadata block from the top of a markdown file."""
    identifier: Optional[str] = None
    title: Optional[str] = None
    creator: Optional[str] = None
    cover: Optional[str] = None
    css: Optional[str] = None
    language: Optional[str] = None
    publisher: Optional[str] = None
    subject: Optional[str] = None
    description: Optional[str] = None


@dataclass
class Chapter:
    """Represents a single chapter."""
    title: str
    filename: str   # XHTML filename
    content: str    # Raw markdown content
    order: int      # Reading order


@dataclass
class Resource:
    """Represents an external resource."""
    filename: str
    file_path: str
    media_type: str
    target_dir: str  # e.g. "images/", "fonts/"


# ---------------------------------------------------------------------------
# 1. CLI Interface
# ---------------------------------------------------------------------------

def parse_arguments(args: List[str]) -> ConversionConfig:
    """
    Parse and validate command-line arguments.

    Args:
        args: Raw command-line arguments

    Returns:
        ConversionConfig object with validated parameters

    Raises:
        SystemExit: If arguments are invalid (via argparse)
    """
    parser = argparse.ArgumentParser(
        description="Convert a Markdown file to EPUB 3 format."
    )
    parser.add_argument("input_file", help="Path to the input .md file")
    parser.add_argument(
        "-o", "--output",
        default=None,
        help="Output .epub file path (default: <input_stem>.epub)",
    )
    parser.add_argument("--title", default=None, help="Book title")
    parser.add_argument("--author", default=None, help="Book author")
    parser.add_argument("--language", default="en", help="Book language (default: en)")

    parsed = parser.parse_args(args)

    # Validate input file exists
    if not os.path.isfile(parsed.input_file):
        parser.error(f"Input file not found: {parsed.input_file}")

    # Determine output path
    if parsed.output is None:
        stem = os.path.splitext(os.path.basename(parsed.input_file))[0]
        output_file = stem + ".epub"
    else:
        output_file = parsed.output
        # Validate output directory exists
        output_dir = os.path.dirname(output_file)
        if output_dir and not os.path.isdir(output_dir):
            parser.error(f"Output directory does not exist: {output_dir}")

    return ConversionConfig(
        input_file=parsed.input_file,
        output_file=output_file,
        title=parsed.title,
        author=parsed.author,
        language=parsed.language,
    )


def main(args: List[str]) -> int:
    """
    Main entry point for the converter.

    Args:
        args: Command-line arguments

    Returns:
        Exit code (0 for success, non-zero for errors)
    """
    import sys

    try:
        # Stage: Argument Parsing
        try:
            config = parse_arguments(args)
        except SystemExit as exc:
            return exc.code if exc.code is not None else 1

        # Stage: File Reading
        try:
            content = read_markdown_file(config.input_file)
        except FileNotFoundError as exc:
            print(
                f"[File Reading] Error: File not found\nContext: {exc}",
                file=sys.stderr,
            )
            return 1
        except ValueError as exc:
            print(
                f"[File Reading] Error: Invalid file\nContext: {exc}",
                file=sys.stderr,
            )
            return 1
        except UnicodeDecodeError as exc:
            print(
                f"[File Reading] Error: Encoding error\nContext: {exc}",
                file=sys.stderr,
            )
            return 1

        # Stage: Frontmatter Parsing
        frontmatter, content = parse_frontmatter(content)

        # Stage: Chapter Detection
        try:
            chapters = detect_chapters(content)
        except Exception as exc:
            print(
                f"[Chapter Detection] Error: Failed to detect chapters\nContext: {exc}",
                file=sys.stderr,
            )
            return 1

        # Stage: Typography Processing
        try:
            processed_chapters = []
            for chapter in chapters:
                processed_content = apply_smart_quotes(chapter.content)
                processed_content = normalize_punctuation(processed_content)
                processed_chapters.append(Chapter(
                    title=chapter.title,
                    filename=chapter.filename,
                    content=processed_content,
                    order=chapter.order,
                ))
            chapters = processed_chapters
        except Exception as exc:
            print(
                f"[Typography Processing] Error: Failed to process typography\nContext: {exc}",
                file=sys.stderr,
            )
            return 1

        # Stage: Resource Collection
        try:
            references = detect_file_references(content)
            source_dir = os.path.dirname(os.path.abspath(config.input_file))
            resources, missing = collect_resources(references, source_dir)
            # Warnings for missing references are already printed by collect_resources

            # Collect inline image references from all chapter content
            existing_filenames = {r.filename for r in resources}
            # Scan the full content (before chapter split) for ![alt](file) references
            full_content_for_images = content
            for img_filename in detect_image_references(full_content_for_images):
                if img_filename in existing_filenames:
                    continue
                img_path = os.path.join(source_dir, img_filename)
                if os.path.isfile(img_path):
                    ext = os.path.splitext(img_filename)[1].lower()
                    resources.append(Resource(
                        filename=img_filename,
                        file_path=img_path,
                        media_type=get_media_type(ext),
                        target_dir="images/",
                    ))
                    existing_filenames.add(img_filename)
                else:
                    import sys as _sys
                    print(
                        f"Warning: Image '{img_filename}' not found in '{source_dir}'",
                        file=_sys.stderr,
                    )

            # Ensure the cover image is included as a resource (it comes from
            # frontmatter, not from an inline #reference, so add it explicitly)
            if frontmatter.cover:
                cover_filenames = {r.filename for r in resources}
                if frontmatter.cover not in cover_filenames:
                    import glob as _glob
                    cover_base = os.path.splitext(frontmatter.cover)[0]
                    cover_pattern = os.path.join(source_dir, frontmatter.cover)
                    cover_matches = _glob.glob(cover_pattern)
                    if not cover_matches:
                        cover_matches = _glob.glob(os.path.join(source_dir, cover_base + ".*"))
                    for cover_path in cover_matches:
                        cover_fname = os.path.basename(cover_path)
                        cover_ext = os.path.splitext(cover_fname)[1].lower()
                        cover_media = get_media_type(cover_ext)
                        resources.append(Resource(
                            filename=cover_fname,
                            file_path=cover_path,
                            media_type=cover_media,
                            target_dir="images/",
                        ))
        except Exception as exc:
            print(
                f"[Resource Collection] Error: Failed to collect resources\nContext: {exc}",
                file=sys.stderr,
            )
            return 1

        # Build metadata — CLI flags take precedence over frontmatter
        title = config.title or frontmatter.title
        if not title:
            title = os.path.splitext(os.path.basename(config.input_file))[0]

        author = config.author or frontmatter.creator
        language = config.language if config.language != "en" else (frontmatter.language or config.language)
        identifier = frontmatter.identifier or f"urn:uuid:{uuid.uuid4()}"

        # Resolve CSS path relative to the input file's directory
        css_path: Optional[str] = None
        if frontmatter.css:
            source_dir = os.path.dirname(os.path.abspath(config.input_file))
            css_path = os.path.join(source_dir, frontmatter.css)

        metadata = EPUBMetadata(
            title=title,
            language=language,
            identifier=identifier,
            author=author,
            date=date.today().isoformat(),
            publisher=frontmatter.publisher,
            subject=frontmatter.subject,
            description=frontmatter.description,
            cover=frontmatter.cover,
            css=css_path,
        )

        # Stage: EPUB Packaging
        try:
            create_epub_package(config.output_file, chapters, resources, metadata)
        except IOError as exc:
            print(
                f"[EPUB Packaging] Error: Failed to create EPUB package\nContext: {exc}",
                file=sys.stderr,
            )
            return 1
        except Exception as exc:
            print(
                f"[EPUB Packaging] Error: Unexpected error during packaging\nContext: {exc}",
                file=sys.stderr,
            )
            return 1

        # Stage: Validation
        try:
            is_valid, errors = validate_epub_structure(config.output_file)
            if not is_valid:
                for error in errors:
                    print(
                        f"[Validation] Error: EPUB structure invalid\nContext: {error}",
                        file=sys.stderr,
                    )
                return 1
        except Exception as exc:
            print(
                f"[Validation] Error: Validation failed\nContext: {exc}",
                file=sys.stderr,
            )
            return 1

        print(f"Successfully created '{config.output_file}' with {len(chapters)} chapter(s).")
        return 0

    except Exception as exc:
        print(
            f"[Unknown] Error: Unexpected error\nContext: {exc}",
            file=sys.stderr,
        )
        return 1


# ---------------------------------------------------------------------------
# 2. Markdown Parser
# ---------------------------------------------------------------------------

def read_markdown_file(file_path: str) -> str:
    """
    Read markdown file content.

    Args:
        file_path: Path to markdown file

    Returns:
        File content as UTF-8 string

    Raises:
        FileNotFoundError: If file doesn't exist
        ValueError: If file extension is not .md or file is empty
        UnicodeDecodeError: If file encoding is invalid
    """
    _, ext = os.path.splitext(file_path)
    if ext.lower() != ".md":
        raise ValueError("File must have .md extension")

    if not os.path.isfile(file_path):
        raise FileNotFoundError(f"File not found: {file_path}")

    with open(file_path, "rb") as fh:
        raw = fh.read()

    content = raw.decode("utf-8")  # raises UnicodeDecodeError on bad encoding

    if not content.strip():
        raise ValueError("Markdown file is empty")

    # Normalize line endings to LF
    content = content.replace("\r\n", "\n").replace("\r", "\n")

    return content


# ---------------------------------------------------------------------------
# 2b. Frontmatter Parser
# ---------------------------------------------------------------------------

def parse_frontmatter(content: str) -> Tuple["BookFrontmatter", str]:
    """
    Parse optional frontmatter metadata block from markdown content.

    The frontmatter is a sequence of "key: value" lines at the very top of
    the file, terminated by a "---" horizontal line.  If the file does not
    start with a frontmatter block the function returns an empty
    BookFrontmatter and the original content unchanged.

    Args:
        content: Full markdown file content (LF-normalised)

    Returns:
        Tuple of (BookFrontmatter, remaining_content_after_frontmatter)
    """
    _KNOWN_KEYS = {
        "identifier", "title", "creator", "cover", "css",
        "language", "publisher", "subject", "description",
    }

    lines = content.split("\n")
    frontmatter_lines: List[str] = []
    separator_index: Optional[int] = None

    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped == "---":
            separator_index = i
            break
        # A valid frontmatter line must match "key: value" (or "key:" with empty value)
        if re.match(r'^[\w-]+\s*:', stripped):
            frontmatter_lines.append(stripped)
        elif stripped == "":
            # Allow blank lines inside the frontmatter block
            continue
        else:
            # Non-matching line before any "---" → not a frontmatter block
            return BookFrontmatter(), content

    if separator_index is None:
        # No "---" found — no frontmatter
        return BookFrontmatter(), content

    # Parse key: value pairs
    kwargs: dict = {}
    for line in frontmatter_lines:
        match = re.match(r'^([\w-]+)\s*:\s*(.*)', line)
        if match:
            key = match.group(1).lower().strip()
            value = match.group(2).strip()
            if key in _KNOWN_KEYS and value:
                kwargs[key] = value

    fm = BookFrontmatter(**kwargs)
    remaining = "\n".join(lines[separator_index + 1:])
    return fm, remaining


# ---------------------------------------------------------------------------
# 3. Chapter Detector
# ---------------------------------------------------------------------------

def detect_chapters(markdown_content: str) -> List[Chapter]:
    """
    Detect chapters using horizontal line markers (---).

    Args:
        markdown_content: Full markdown file content

    Returns:
        List of Chapter objects in reading order

    Notes:
        - Horizontal lines (---) mark chapter boundaries
        - First line after marker becomes XHTML filename
        - First H1 after marker becomes chapter title
        - If no markers found, treats entire content as single chapter
    """
    # Normalize line endings
    content = markdown_content.replace("\r\n", "\n").replace("\r", "\n")

    # Split on lines that are exactly "---"
    lines = content.split("\n")
    sections: List[str] = []
    current: List[str] = []

    for line in lines:
        if line.rstrip() == "---":
            sections.append("\n".join(current))
            current = []
        elif line.startswith("---!"):
            # Chapter separator immediately followed by content (e.g. ---![img](file))
            sections.append("\n".join(current))
            current = [line[3:]]  # strip the leading ---
        else:
            current.append(line)
    sections.append("\n".join(current))

    # If no markers found, treat entire content as single chapter
    if len(sections) == 1:
        section_content = sections[0]
        title = _extract_h1_title(section_content) or "Chapter 1"
        return [Chapter(title=title, filename="chapter1.xhtml", content=section_content, order=1)]

    chapters: List[Chapter] = []
    order = 1

    for section in sections:
        # Skip empty sections before the first marker
        if not section.strip():
            continue

        section_lines = section.split("\n")

        # First non-empty line is the filename (strip and append .xhtml)
        filename_base = ""
        remaining_lines = section_lines
        for i, ln in enumerate(section_lines):
            stripped = ln.strip()
            if stripped:
                # If the first non-empty line is an image, keep it as content
                if stripped.startswith("!["):
                    filename_base = ""
                    remaining_lines = section_lines[i:]  # image stays in content
                else:
                    filename_base = stripped
                    remaining_lines = section_lines[i + 1:]  # skip the filename line
                break

        filename = (filename_base.replace(" ", "_") + ".xhtml") if filename_base else f"chapter{order}.xhtml"

        # First H1 in the remaining content is the chapter title
        content = "\n".join(remaining_lines)
        if filename_base.lower() == "contents":
            title = "CONTENTS"
        else:
            title = _extract_h1_title(content) or f"Chapter {order}"

        chapters.append(Chapter(
            title=title,
            filename=filename,
            content=content,
            order=order,
        ))
        order += 1

    return chapters


def _extract_h1_title(text: str) -> Optional[str]:
    """Extract the first H1 heading text from markdown content."""
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("# ") and not stripped.startswith("## "):
            return stripped[2:].strip()
    return None


# ---------------------------------------------------------------------------
# 4. Markdown-to-XHTML Converter
# ---------------------------------------------------------------------------

def escape_xml_chars(text: str) -> str:
    """
    Escape XML special characters.

    Args:
        text: Raw text

    Returns:
        Text with &, <, >, ", ' escaped
    """
    # Escape & first to avoid double-escaping
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")
    text = text.replace('"', "&quot;")
    text = text.replace("'", "&apos;")
    return text


def _extract_footnotes(markdown: str) -> Tuple[str, dict]:
    """
    Extract footnote definitions from markdown content.

    Supports single-line and multi-paragraph footnotes (Pandoc style).
    Continuation lines are indented with 4 spaces (or a tab); blank lines
    between indented blocks are part of the same footnote.

    Footnote definitions have the form:
        [^label]: First paragraph text.

            Second paragraph (indented 4 spaces).

            Third paragraph.

    Args:
        markdown: Raw markdown content

    Returns:
        Tuple of (markdown_without_definitions, {label: [para1, para2, ...]})
        Values are lists of paragraph strings (each paragraph is one string).
    """
    footnotes: dict = {}       # label → list of paragraph strings
    clean_lines: List[str] = []
    fn_pattern = re.compile(r'^\[\^([^\]]+)\]:\s*(.*)')

    lines = markdown.split("\n")
    i = 0
    current_label: Optional[str] = None
    current_paras: List[str] = []   # paragraphs for current footnote
    current_para_lines: List[str] = []  # lines of the paragraph being built

    def _flush_para():
        text = " ".join(current_para_lines).strip()
        if text:
            current_paras.append(text)
        current_para_lines.clear()

    def _flush_footnote():
        if current_label is not None:
            _flush_para()
            footnotes[current_label] = current_paras[:]

    while i < len(lines):
        line = lines[i]
        m = fn_pattern.match(line)
        if m:
            # Save any previous footnote
            _flush_footnote()
            current_label = m.group(1)
            current_paras = []
            current_para_lines = []
            first_text = m.group(2).strip()
            if first_text:
                current_para_lines.append(first_text)
            i += 1
            continue

        if current_label is not None:
            # Inside a footnote block: accept indented lines and blank lines
            if line.startswith("    ") or line.startswith("\t"):
                stripped = line[4:] if line.startswith("    ") else line[1:]
                if stripped.strip() == "":
                    # Blank indented line → paragraph break
                    _flush_para()
                else:
                    current_para_lines.append(stripped.rstrip())
                i += 1
                continue
            elif line.strip() == "":
                # Bare blank line — peek ahead to see if next non-blank is indented
                j = i + 1
                while j < len(lines) and lines[j].strip() == "":
                    j += 1
                if j < len(lines) and (lines[j].startswith("    ") or lines[j].startswith("\t")):
                    # Continuation after blank line — treat blank as paragraph separator
                    _flush_para()
                    i += 1
                    continue
                else:
                    # End of footnote block
                    _flush_footnote()
                    current_label = None
                    current_paras = []
                    current_para_lines = []
                    clean_lines.append(line)
                    i += 1
                    continue
            else:
                # Non-indented, non-blank line ends the footnote
                _flush_footnote()
                current_label = None
                current_paras = []
                current_para_lines = []
                clean_lines.append(line)
                i += 1
                continue

        clean_lines.append(line)
        i += 1

    # Flush any trailing footnote
    _flush_footnote()

    return "\n".join(clean_lines), footnotes


def _render_footnote_section(footnotes: dict, label_order: List[str], css_path: str = "") -> str:
    """
    Render footnote definitions as EPUB 3 <aside epub:type="footnote"> elements.

    Each footnote value is a list of paragraph strings. Single-paragraph
    footnotes render as one <p class="footnote">; multi-paragraph footnotes
    render multiple <p> elements inside the aside.

    Format:
        <aside id="fn001" epub:type="footnote">
          <p class="footnote"><a href="#fn-001"><sup>1</sup></a> text</p>
        </aside>

    Args:
        footnotes: Dict of label → list of paragraph strings
        label_order: Labels in the order they were first referenced

    Returns:
        XHTML string for the footnotes block, or "" if no footnotes
    """
    if not label_order:
        return ""
    parts = []
    for n, label in enumerate(label_order, start=1):
        paras = footnotes.get(label, [])
        if not paras:
            paras = [""]
        fn_id = f"fn{n:03d}"
        ref_href = f"#fn-{n:03d}"
        back = f'<a href="{ref_href}"><sup>{n}</sup></a>'
        parts.append(f'<aside id="{fn_id}" epub:type="footnote">')
        for k, para in enumerate(paras):
            text = escape_xml_chars(para)
            if k == 0:
                parts.append(f'  <p class="footnote">{back} {text}</p>')
            else:
                parts.append(f'  <p class="footnote">{text}</p>')
        parts.append('</aside>')
    return "\n".join(parts)


def convert_markdown_to_xhtml(markdown: str) -> str:
    """
    Convert markdown content to XHTML.

    Args:
        markdown: Markdown content

    Returns:
        Valid XHTML body content (without wrapping document structure)

    Conversions:
        - # Heading → <h1>Heading</h1>
        - ## Heading → <h2>Heading</h2>
        - **bold** → <b>bold</b>
        - *italic* → <i>italic</i>
        - Paragraphs → <p>...</p>
        - [^1] → superscript footnote reference
        - [^1]: text → footnote section at end of chapter
        - All-caps opening paragraphs → <p class="fl"><span class="dropcaps3/dropcaps">X</span>...
        - Escapes XML special characters
    """
    # Normalize line endings
    markdown = markdown.replace("\r\n", "\n").replace("\r", "\n")

    # Extract footnote definitions before block processing
    markdown, footnotes = _extract_footnotes(markdown)

    lines = markdown.split("\n")

    # Split into blocks separated by blank lines
    blocks: List[List[str]] = []
    current_block: List[str] = []
    for line in lines:
        if line.strip() == "":
            if current_block:
                blocks.append(current_block)
                current_block = []
        else:
            current_block.append(line)
    if current_block:
        blocks.append(current_block)

    output_parts: List[str] = []
    dropcap_count = 0  # tracks how many dropcap paragraphs have been emitted
    all_label_order: List[str] = []  # footnote labels in order of first reference

    _CLASS_HINT_RE = re.compile(r'^(\.[a-zA-Z][a-zA-Z0-9_-]*)+$')

    for block in blocks:
        first_line = block[0]

        if first_line.strip() == "---":
            continue

        # CSS class hint: first line of block matches ".classname" (dot + CSS identifier)
        # Strip it from the block and apply as class to the paragraph or heading
        extra_class: Optional[str] = None
        class_hint_match = _CLASS_HINT_RE.match(first_line.strip())
        if class_hint_match:
            extra_class = " ".join(c for c in first_line.strip().split(".") if c)
            block = block[1:]
            if not block:
                continue  # hint with no following content — skip
            first_line = block[0]

        heading_match = re.match(r'^(#{1,6})\s+(.*)', first_line)
        if heading_match and len(block) == 1:
            level = len(heading_match.group(1))
            heading_text = heading_match.group(2)
            heading_text = _convert_inline(heading_text)
            if extra_class:
                output_parts.append(f'<h{level} class="{extra_class}">{heading_text}</h{level}>')
            else:
                output_parts.append(f"<h{level}>{heading_text}</h{level}>")
            continue

        # Table block
        if _is_table_block(block):
            output_parts.append(_convert_table_block(block))
            continue

        # A leading space on the first line opts the paragraph out of dropcap
        suppress_dropcap = block[0].startswith(" ")

        para_lines: List[str] = []
        for line in block:
            processed = _convert_inline_with_footnotes(line.lstrip(" ") if suppress_dropcap else line, footnotes, all_label_order)
            para_lines.append(processed)

        # Multiple lines in a block (no blank line between) → soft line breaks
        if len(para_lines) > 1:
            para_text = "<br />\n".join(para_lines)
        else:
            para_text = para_lines[0] if para_lines else ""

        if extra_class:
            p_element = f'<p class="{extra_class}">{para_text}</p>'
        elif suppress_dropcap:
            p_element = f"<p>{para_text}</p>"
        else:
            p_element = apply_dropcap(para_text, dropcap_count)
        if 'class="fl"' in p_element:
            dropcap_count += 1
            output_parts.append("")  # blank line before dropcap paragraph
        output_parts.append(p_element)

    # Append footnote section at end of chapter if any were referenced
    fn_section = _render_footnote_section(footnotes, all_label_order)
    if fn_section:
        output_parts.append('<p class="hr"></p>')
        output_parts.append(fn_section)

    return "\n".join(output_parts)


def _is_table_block(block: List[str]) -> bool:
    """Return True if the block looks like a Markdown table (pipe-delimited rows)."""
    return any(line.strip().startswith("|") for line in block)


def _convert_table_block(block: List[str]) -> str:
    """
    Convert a Markdown pipe-table block to an XHTML <table>.

    The separator row (cells containing only dashes/spaces) is detected and
    used to distinguish header rows (above separator) from body rows (below).

    Args:
        block: Lines of the table block

    Returns:
        XHTML <table> string
    """
    def _parse_row(line: str) -> List[str]:
        """Split a pipe-delimited row into cell strings."""
        line = line.strip()
        if line.startswith("|"):
            line = line[1:]
        if line.endswith("|"):
            line = line[:-1]
        return [cell.strip() for cell in line.split("|")]

    def _is_separator_row(line: str) -> bool:
        return bool(re.match(r'^\|?[\s\-|:]+\|?$', line.strip()))

    # Find separator row index
    sep_idx: Optional[int] = None
    for i, line in enumerate(block):
        if _is_separator_row(line):
            sep_idx = i
            break

    header_lines = block[:sep_idx] if sep_idx is not None else []
    body_lines = block[sep_idx + 1:] if sep_idx is not None else block

    parts = ['<table>']
    if header_lines:
        parts.append('  <thead>')
        for line in header_lines:
            cells = _parse_row(line)
            parts.append('    <tr>')
            for cell in cells:
                parts.append(f'      <th>{_convert_inline(cell)}</th>')
            parts.append('    </tr>')
        parts.append('  </thead>')

    if body_lines:
        parts.append('  <tbody>')
        for line in body_lines:
            if not line.strip():
                continue
            cells = _parse_row(line)
            parts.append('    <tr>')
            for cell in cells:
                parts.append(f'      <td>{_convert_inline(cell)}</td>')
            parts.append('    </tr>')
        parts.append('  </tbody>')

    parts.append('</table>')
    return "\n".join(parts)


def _convert_inline(text: str) -> str:
    """Apply inline markdown conversions (bold, italic, links, images) and XML escaping."""
    # Images must be matched before links (![...] vs [...])
    img_store: List[tuple] = []

    def _replace_img(m: re.Match) -> str:
        alt = m.group(1)
        src = m.group(2)
        idx = len(img_store)
        img_store.append((alt, src))
        return f'\x00IMG{idx}\x00'

    text = re.sub(r'!\[([^\]]*)\]\(([^)]+)\)', _replace_img, text)

    # Collect links before XML escaping; store by index to avoid escaping the target
    link_store: List[tuple] = []

    def _replace_link(m: re.Match) -> str:
        link_text = m.group(1)
        target = m.group(2)
        if '.' not in os.path.basename(target):
            target = target + '.xhtml'
        idx = len(link_store)
        link_store.append((link_text, target))
        return f'\x00LINK{idx}\x00'

    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', _replace_link, text)

    # Escape XML chars
    text = escape_xml_chars(text)
    text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', text)
    text = re.sub(r'\*(.+?)\*', r'<i>\1</i>', text)

    # Restore image placeholders
    def _restore_img(m: re.Match) -> str:
        idx = int(m.group(1))
        alt, src = img_store[idx]
        safe_alt = escape_xml_chars(alt)
        ext = os.path.splitext(src)[1].lower()
        media = get_media_type(ext)
        img_src = f"images/{src}" if media.startswith("image/") else src
        return f'<img src="{img_src}" alt="{safe_alt}"/>'

    text = re.sub(r'\x00IMG(\d+)\x00', _restore_img, text)

    # Restore link placeholders
    def _restore_link(m: re.Match) -> str:
        idx = int(m.group(1))
        link_text, target = link_store[idx]
        safe_target = target.replace("&", "&amp;").replace('"', "&quot;")
        safe_text = escape_xml_chars(link_text)
        safe_text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', safe_text)
        safe_text = re.sub(r'\*(.+?)\*', r'<i>\1</i>', safe_text)
        return f'<a href="{safe_target}">{safe_text}</a>'

    text = re.sub(r'\x00LINK(\d+)\x00', _restore_link, text)
    return text



def _convert_inline_with_footnotes(text: str, footnotes: dict, label_order: List[str]) -> str:
    """
    Apply inline markdown conversions including footnote reference and link substitution.

    Footnote refs [^label] and links [text](url) are replaced before XML escaping.
    label_order is mutated in-place to track reference order.
    """
    # Replace footnote refs BEFORE XML escaping so brackets are still raw
    def _replace_ref(m: re.Match) -> str:
        label = m.group(1)
        if label not in label_order:
            label_order.append(label)
        n = label_order.index(label) + 1
        return f'\x00FNREF{n}\x00'

    text = re.sub(r'\[\^([^\]]+)\](?!:)', _replace_ref, text)

    # Replace images BEFORE links (![...] vs [...])
    img_store: List[tuple] = []

    def _replace_img(m: re.Match) -> str:
        alt = m.group(1)
        src = m.group(2)
        idx = len(img_store)
        img_store.append((alt, src))
        return f'\x00IMG{idx}\x00'

    text = re.sub(r'!\[([^\]]*)\]\(([^)]+)\)', _replace_img, text)

    # Replace links BEFORE XML escaping; store by index to protect target from escaping
    link_store: List[tuple] = []

    def _replace_link(m: re.Match) -> str:
        link_text = m.group(1)
        target = m.group(2)
        if '.' not in os.path.basename(target):
            target = target + '.xhtml'
        idx = len(link_store)
        link_store.append((link_text, target))
        return f'\x00LINK{idx}\x00'

    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', _replace_link, text)

    # Now do normal inline processing (XML escape + bold/italic)
    text = escape_xml_chars(text)
    text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', text)
    text = re.sub(r'\*(.+?)\*', r'<i>\1</i>', text)

    # Restore footnote ref placeholders
    def _restore_ref(m: re.Match) -> str:
        n = int(m.group(1))
        return f'<a id="fn-{n:03d}" href="#fn{n:03d}"><sup>{n}</sup></a>'

    text = re.sub(r'\x00FNREF(\d+)\x00', _restore_ref, text)

    # Restore image placeholders
    def _restore_img(m: re.Match) -> str:
        idx = int(m.group(1))
        alt, src = img_store[idx]
        safe_alt = escape_xml_chars(alt)
        ext = os.path.splitext(src)[1].lower()
        media = get_media_type(ext)
        img_src = f"images/{src}" if media.startswith("image/") else src
        return f'<img src="{img_src}" alt="{safe_alt}"/>'

    text = re.sub(r'\x00IMG(\d+)\x00', _restore_img, text)

    # Restore link placeholders
    def _restore_link(m: re.Match) -> str:
        idx = int(m.group(1))
        link_text, target = link_store[idx]
        safe_target = target.replace("&", "&amp;").replace('"', "&quot;")
        safe_text = escape_xml_chars(link_text)
        safe_text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', safe_text)
        safe_text = re.sub(r'\*(.+?)\*', r'<i>\1</i>', safe_text)
        return f'<a href="{safe_target}">{safe_text}</a>'

    text = re.sub(r'\x00LINK(\d+)\x00', _restore_link, text)
    return text


def _is_allcaps_opening(text: str) -> bool:
    """
    Return True if the paragraph text opens with an all-caps word.

    Strips a leading opening quote (straight or smart) before checking.
    An all-caps word is two or more ASCII uppercase letters A-Z with no
    lowercase letters. The word must be followed by a space, punctuation,
    or end-of-string — a word like 'Hello' (mixed case) does NOT qualify.

    Special rule: if the first word is a single letter (e.g. "A" or "I"),
    the second word must also be all-caps for dropcap to apply.
    So "A World Fleet" → False, "A WORLD Fleet" → True.
    """
    stripped = text.lstrip('\u201c"')
    m = re.match(r'^([A-Z]+)(?=[^a-zA-Z]|$)', stripped)
    if not m:
        return False
    first_word = m.group(1)
    if len(first_word) == 1:
        # Single-letter first word: check that the second word is also all-caps
        rest = stripped[m.end():].lstrip(' \t')
        # If there's no second word (e.g. "I?" or "A."), treat as normal paragraph
        if not rest or not rest[0].isalpha():
            return False
        m2 = re.match(r'^([A-Z]{2,})(?=[^a-zA-Z]|$)', rest)
        return bool(m2)
    return True


def apply_dropcap(para_text: str, dropcap_count: int) -> str:
    """
    Wrap a paragraph with drop-cap markup if it opens with an all-caps word.

    Args:
        para_text: Already-converted inline XHTML paragraph content
        dropcap_count: Number of dropcap paragraphs already emitted in this chapter
                       (0 means this would be the first → use dropcaps3)

    Returns:
        Full <p> element string, either plain or with dropcap markup
    """
    if not _is_allcaps_opening(para_text):
        return f"<p>{para_text}</p>"

    span_class = "dropcaps3" if dropcap_count == 0 else "dropcaps"

    # Determine the drop-cap character(s): opening quote + first letter, or just first letter
    if para_text and para_text[0] in ('"', '\u201c'):
        # Quote character + next uppercase letter
        dropcap_chars = para_text[:2]
        rest = para_text[2:]
    else:
        dropcap_chars = para_text[0]
        rest = para_text[1:]

    return f'<p class="fl"><span class="{span_class}">{dropcap_chars}</span>{rest}</p>'


# ---------------------------------------------------------------------------
# 5. Typography Processor
# ---------------------------------------------------------------------------

def apply_smart_quotes(text: str) -> str:
    """
    Convert straight quotes to smart quotes.

    Args:
        text: Text with straight quotes

    Returns:
        Text with smart quotes

    Rules:
        - " at word start / after whitespace → \u201c (opening double)
        - " at word end / before whitespace or punctuation → \u201d (closing double)
        - ' at word start / after whitespace → \u2018 (opening single)
        - ' at word end or in contractions → \u2019 (closing single)
    """
    # Opening double quote: " after whitespace or at start of string
    text = re.sub(r'((?<=\s)|(?<=^))"', '\u201c', text, flags=re.MULTILINE)
    # Closing double quote: " before whitespace, punctuation, or end of string
    text = re.sub(r'"((?=[\s.,;:!?])|(?=$))', '\u201d', text, flags=re.MULTILINE)
    # Any remaining straight double quotes: if preceded by a non-space char → closing,
    # otherwise → opening
    text = re.sub(r'(?<=\S)"', '\u201d', text)
    text = re.sub(r'"', '\u201c', text)

    # Opening single quote: ' after whitespace or at start of string
    text = re.sub(r'((?<=\s)|(?<=^))\'', '\u2018', text, flags=re.MULTILINE)
    # All remaining single quotes → closing (handles contractions, end-of-word, etc.)
    text = re.sub(r"'", '\u2019', text)

    return text


def normalize_punctuation(text: str) -> str:
    """
    Normalize punctuation spacing.

    Args:
        text: Text with potentially irregular punctuation

    Returns:
        Text with normalized punctuation

    Rules:
        - ". . ." → "..."
        - ". . . ." → "...."
        - " ?" → "?"
        - " !" → "!"
    """
    # Replace spaced ellipsis patterns: ". . . ." → "...." and ". . ." → "..."
    # Handle longer patterns first to avoid partial replacement
    text = re.sub(r'\.\s\.\s\.\s\.', '....', text)
    text = re.sub(r'\.\s\.\s\.', '...', text)
    # Remove whitespace immediately before ? and !
    # But not before ![ (markdown image syntax)
    text = re.sub(r'\s+\?', '?', text)
    text = re.sub(r'\s+!(?!\[)', '!', text)
    return text


# ---------------------------------------------------------------------------
# 6. Resource Collector
# ---------------------------------------------------------------------------

def detect_file_references(text: str) -> List[str]:
    """
    Detect file references using #<filename> pattern (no extension).

    Args:
        text: Text content

    Returns:
        List of unique referenced base filenames (without extensions)

    Notes:
        - Pattern: # followed by word characters (letters, digits, underscores, hyphens)
          NOT followed by a dot and extension
        - Returns unique references preserving first-occurrence order
    """
    # Match #<name> optionally followed by .<ext>, then filter out those with extensions.
    # This avoids regex backtracking issues with negative lookaheads.
    full_pattern = re.compile(r'#([\w-]+(?:\.\w+)?)')
    seen: set = set()
    result: List[str] = []
    for m in full_pattern.finditer(text):
        token = m.group(1)
        # Skip tokens that contain a dot (they have an extension)
        if '.' in token:
            continue
        if token not in seen:
            seen.add(token)
            result.append(token)
    return result


def detect_image_references(text: str) -> List[str]:
    """
    Detect inline image references using ![alt](filename) Markdown syntax.

    Args:
        text: Markdown content

    Returns:
        List of unique image filenames (with extensions), preserving first-occurrence order
    """
    seen: set = set()
    result: List[str] = []
    for m in re.finditer(r'!\[[^\]]*\]\(([^)]+)\)', text):
        filename = m.group(1).strip()
        if filename not in seen:
            seen.add(filename)
            result.append(filename)
    return result



def get_media_type(file_extension: str) -> str:
    """
    Determine MIME type from file extension.

    Args:
        file_extension: File extension including leading dot (e.g., '.jpg')

    Returns:
        MIME type (e.g., 'image/jpeg'), or 'application/octet-stream' for unknown types
    """
    _MEDIA_TYPES = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".gif": "image/gif",
        ".svg": "image/svg+xml",
        ".ttf": "font/ttf",
        ".otf": "font/otf",
        ".woff": "font/woff",
        ".woff2": "font/woff2",
    }
    return _MEDIA_TYPES.get(file_extension.lower(), "application/octet-stream")


def collect_resources(
    references: List[str],
    source_dir: str,
) -> Tuple[List[Resource], List[str]]:
    """
    Collect referenced files from source directory.

    Args:
        references: List of filename base references (without extensions)
        source_dir: Directory to search for files

    Returns:
        Tuple of (found resources, missing references)

    Notes:
        - Searches for all files matching <reference>.* in source_dir
        - Emits a warning to stderr for missing references (not an error)
        - Assigns target_dir as "images/" for image types, "fonts/" for font types,
          "misc/" for others
        - Preserves original filename and extension
    """
    import sys
    import glob

    resources: List[Resource] = []
    missing: List[str] = []

    for ref in references:
        pattern = os.path.join(source_dir, ref + ".*")
        matches = glob.glob(pattern)

        if not matches:
            print(
                f"Warning: Referenced file '#{ref}' not found in source directory '{source_dir}'",
                file=sys.stderr,
            )
            missing.append(ref)
            continue

        for file_path in matches:
            filename = os.path.basename(file_path)
            ext = os.path.splitext(filename)[1].lower()
            media_type = get_media_type(ext)

            if media_type.startswith("image/"):
                target_dir = "images/"
            elif media_type.startswith("font/"):
                target_dir = "fonts/"
            else:
                target_dir = "misc/"

            resources.append(Resource(
                filename=filename,
                file_path=file_path,
                media_type=media_type,
                target_dir=target_dir,
            ))

    return resources, missing


# ---------------------------------------------------------------------------
# 7. EPUB Generator
# ---------------------------------------------------------------------------

def generate_book_css() -> str:
    """
    Generate book.css stylesheet.

    Returns:
        CSS content for ebook styling
    """
    return """\
body {
    font-family: Georgia, "Times New Roman", serif;
    font-size: 1em;
    line-height: 1.6;
    margin: 1em 2em;
}

h1 {
    font-size: 2em;
    margin-top: 1.5em;
    margin-bottom: 0.5em;
}

h2 {
    font-size: 1.6em;
    margin-top: 1.2em;
    margin-bottom: 0.4em;
}

h3 {
    font-size: 1.3em;
    margin-top: 1em;
    margin-bottom: 0.3em;
}

h4 {
    font-size: 1.1em;
    margin-top: 0.8em;
    margin-bottom: 0.3em;
}

h5 {
    font-size: 1em;
    margin-top: 0.8em;
    margin-bottom: 0.3em;
}

h6 {
    font-size: 0.9em;
    margin-top: 0.8em;
    margin-bottom: 0.3em;
}

p {
    text-indent: 1.5em;
    margin-top: 0;
    margin-bottom: 0.5em;
}

nav ol {
    list-style-type: none;
    padding-left: 0;
}

nav ol li {
    margin: 0.4em 0;
}

nav ol li a {
    text-decoration: none;
}

img {
    max-width: 100%;
    height: auto;
}
"""


def generate_cover_xhtml(cover_image_filename: str, css_path: str) -> str:
    """
    Generate cover.xhtml — a simple page displaying the cover image.

    Args:
        cover_image_filename: Filename of the cover image (e.g. "cover.jpg")
        css_path: Relative path to the CSS file

    Returns:
        Valid XHTML 1.1 document with a centred cover image
    """
    ext = os.path.splitext(cover_image_filename)[1].lower()
    media_type = get_media_type(ext)
    if media_type.startswith("image/"):
        target_dir = "images/"
    else:
        target_dir = "misc/"
    img_src = escape_xml_chars(target_dir + cover_image_filename)
    alt = escape_xml_chars(cover_image_filename)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">\n'
        '<head>\n'
        '  <title>Cover</title>\n'
        '  <meta charset="utf-8"/>\n'
        f'  <link rel="stylesheet" href="{css_path}" type="text/css"/>\n'
        '</head>\n'
        '<body>\n'
        f'  <div style="text-align:center;">'
        f'<img src="{img_src}" alt="{alt}" style="max-width:100%;"/>'
        f'</div>\n'
        '</body>\n'
        '</html>'
    )


def generate_xhtml_file(chapter: Chapter, css_path: str) -> str:
    """
    Generate XHTML file content for a chapter.

    Args:
        chapter: Chapter object with raw markdown content
        css_path: Relative path to CSS file

    Returns:
        Valid XHTML 1.1 document
    """
    body_content = convert_markdown_to_xhtml(chapter.content)
    title = escape_xml_chars(chapter.title)

    # Wrap contents page in a dedicated div for CSS targeting
    stem = os.path.splitext(chapter.filename)[0]
    if stem == "contents":
        body_content = f'<div class="contents">\n{body_content}\n</div>'

    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en" lang="en">\n'
        '<head>\n'
        f'  <title>{title}</title>\n'
        '  <meta charset="utf-8"/>\n'
        f'  <link rel="stylesheet" href="{css_path}" type="text/css"/>\n'
        '</head>\n'
        f'<body class="{stem}">\n'
        f'{body_content}\n'
        '</body>\n'
        '</html>'
    )


def generate_container_xml() -> str:
    """
    Generate META-INF/container.xml.

    Returns:
        Valid container XML pointing to content.opf
    """
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0"'
        ' xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        '  <rootfiles>\n'
        '    <rootfile full-path="OEBPS/content.opf"'
        ' media-type="application/oebps-package+xml"/>\n'
        '  </rootfiles>\n'
        '</container>'
    )


def generate_content_opf(
    metadata: EPUBMetadata,
    chapters: List[Chapter],
    resources: List[Resource],
) -> str:
    """
    Generate content.opf package document.

    Args:
        metadata: EPUB metadata (title, author, etc.)
        chapters: List of chapters
        resources: List of external resources

    Returns:
        Valid OPF 3.0 XML document
    """
    lines: List[str] = []
    lines.append('<?xml version="1.0" encoding="UTF-8"?>')
    lines.append(
        '<package version="3.0" xmlns="http://www.idpf.org/2007/opf"'
        f' unique-identifier="BookId">'
    )

    # --- metadata ---
    lines.append('  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"'
                 ' xmlns:opf="http://www.idpf.org/2007/opf">')
    lines.append(f'    <dc:title>{escape_xml_chars(metadata.title)}</dc:title>')
    lines.append(f'    <dc:language>{escape_xml_chars(metadata.language)}</dc:language>')
    lines.append(f'    <dc:identifier id="BookId">{escape_xml_chars(metadata.identifier)}</dc:identifier>')
    if metadata.author:
        lines.append(f'    <dc:creator>{escape_xml_chars(metadata.author)}</dc:creator>')
    if metadata.date:
        lines.append(f'    <dc:date>{escape_xml_chars(metadata.date)}</dc:date>')
    lines.append(f'    <meta property="dcterms:modified">{escape_xml_chars(metadata.date)}T00:00:00Z</meta>')
    if metadata.publisher:
        lines.append(f'    <dc:publisher>{escape_xml_chars(metadata.publisher)}</dc:publisher>')
    if metadata.subject:
        lines.append(f'    <dc:subject>{escape_xml_chars(metadata.subject)}</dc:subject>')
    if metadata.description:
        lines.append(f'    <dc:description>{escape_xml_chars(metadata.description)}</dc:description>')
    if metadata.cover:
        safe_cover_id = re.sub(r'[^a-zA-Z0-9_-]', '-', metadata.cover)
        lines.append(f'    <meta name="cover" content="res-{safe_cover_id}"/>')
    lines.append('  </metadata>')

    # --- manifest ---
    lines.append('  <manifest>')
    # cover.xhtml — first entry, linear="no" (only when cover image is set)
    if metadata.cover:
        lines.append('    <item id="cover-page" href="cover.xhtml" media-type="application/xhtml+xml"/>')
    # book.css (or custom css)
    css_filename = os.path.basename(metadata.css) if metadata.css else "book.css"
    lines.append(f'    <item id="book-css" href="{css_filename}" media-type="text/css"/>')
    # toc.ncx
    lines.append('    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')
    # toc.xhtml
    lines.append('    <item id="toc" href="toc.xhtml" media-type="application/xhtml+xml" properties="nav"/>')
    # chapters
    for chapter in chapters:
        item_id = f"chapter-{chapter.order}"
        lines.append(
            f'    <item id="{item_id}" href="{escape_xml_chars(chapter.filename)}"'
            f' media-type="application/xhtml+xml"/>'
        )
    # resources
    for resource in resources:
        # Build a safe unique ID from the filename
        safe_id = re.sub(r'[^a-zA-Z0-9_-]', '-', resource.filename)
        href = escape_xml_chars(resource.target_dir + resource.filename)
        cover_attr = ""
        if metadata.cover and resource.filename == metadata.cover:
            cover_attr = ' properties="cover-image"'
        lines.append(
            f'    <item id="res-{safe_id}" href="{href}"'
            f' media-type="{resource.media_type}"{cover_attr}/>'
        )
    lines.append('  </manifest>')

    # --- spine ---
    lines.append('  <spine toc="ncx">')
    if metadata.cover:
        lines.append('    <itemref idref="cover-page" linear="no"/>')
    for chapter in chapters:
        lines.append(f'    <itemref idref="chapter-{chapter.order}"/>')
    lines.append('  </spine>')

    # --- guide ---
    lines.append('  <guide>')
    lines.append('    <reference type="toc" title="Table of Contents" href="toc.xhtml"/>')
    lines.append('  </guide>')

    lines.append('</package>')
    return "\n".join(lines)


def generate_toc_ncx(
    metadata: EPUBMetadata,
    chapters: List[Chapter],
) -> str:
    """
    Generate toc.ncx navigation file.

    Args:
        metadata: EPUB metadata
        chapters: List of chapters

    Returns:
        Valid NCX 2005-1 XML document
    """
    lines: List[str] = []
    lines.append('<?xml version="1.0" encoding="UTF-8"?>')
    lines.append(
        '<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN"'
        ' "http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">'
    )
    lines.append(
        '<ncx version="2005-1" xmlns="http://www.daisy.org/z3986/2005/ncx/">'
    )
    lines.append('  <head>')
    lines.append(f'    <meta name="dtb:uid" content="{escape_xml_chars(metadata.identifier)}"/>')
    lines.append('    <meta name="dtb:depth" content="1"/>')
    lines.append('    <meta name="dtb:totalPageCount" content="0"/>')
    lines.append('    <meta name="dtb:maxPageNumber" content="0"/>')
    lines.append('  </head>')
    lines.append(f'  <docTitle><text>{escape_xml_chars(metadata.title)}</text></docTitle>')
    lines.append('  <navMap>')
    play_order = 1
    if metadata.cover:
        lines.append(f'    <navPoint id="navpoint-cover" playOrder="{play_order}">')
        lines.append('      <navLabel><text>COVER</text></navLabel>')
        lines.append('      <content src="cover.xhtml"/>')
        lines.append('    </navPoint>')
        play_order += 1
    for chapter in chapters:
        lines.append(f'    <navPoint id="navpoint-{chapter.order}" playOrder="{play_order}">')
        lines.append(f'      <navLabel><text>{escape_xml_chars(chapter.title.upper())}</text></navLabel>')
        lines.append(f'      <content src="{escape_xml_chars(chapter.filename)}"/>')
        lines.append('    </navPoint>')
        play_order += 1
    lines.append('  </navMap>')
    lines.append('</ncx>')
    return "\n".join(lines)


def generate_toc_xhtml(chapters: List[Chapter], css_path: str, metadata: "EPUBMetadata" = None) -> str:
    """
    Generate toc.xhtml table of contents.

    Args:
        chapters: List of chapters
        css_path: Relative path to CSS file
        metadata: EPUB metadata (used to add cover entry when present)

    Returns:
        Valid XHTML with nav element
    """
    lines: List[str] = []
    lines.append('<?xml version="1.0" encoding="utf-8"?>')
    lines.append('<!DOCTYPE html>')
    lines.append('<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">')
    lines.append('<head>')
    lines.append('  <title>Table of Contents</title>')
    lines.append('  <meta charset="utf-8"/>')
    lines.append(f'  <link rel="stylesheet" href="{css_path}" type="text/css"/>')
    lines.append('</head>')
    lines.append('<body>')
    lines.append('  <nav epub:type="toc" xmlns:epub="http://www.idpf.org/2007/ops">')
    lines.append('    <ol>')
    if metadata and metadata.cover:
        lines.append('      <li><a href="cover.xhtml">COVER</a></li>')
    for chapter in chapters:
        href = escape_xml_chars(chapter.filename)
        title = escape_xml_chars(chapter.title.upper())
        lines.append(f'      <li><a href="{href}">{title}</a></li>')
    lines.append('    </ol>')
    lines.append('  </nav>')
    lines.append('</body>')
    lines.append('</html>')
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 8. Package Builder
# ---------------------------------------------------------------------------

def create_epub_package(
    output_path: str,
    chapters: List[Chapter],
    resources: List[Resource],
    metadata: EPUBMetadata,
) -> None:
    """
    Create EPUB 3 ZIP archive.

    Args:
        output_path: Path for output .epub file
        chapters: List of chapters
        resources: List of external resources
        metadata: EPUB metadata

    Raises:
        IOError: If package creation fails

    Structure:
        mimetype (uncompressed, first file)
        META-INF/
            container.xml
        OEBPS/
            content.opf
            toc.ncx
            toc.xhtml
            book.css
            chapter1.xhtml
            ...
            images/
            fonts/
    """
    try:
        with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
            # mimetype MUST be first and UNCOMPRESSED
            zf.writestr(
                zipfile.ZipInfo("mimetype"),
                "application/epub+zip",
                compress_type=zipfile.ZIP_STORED,
            )

            # META-INF/container.xml
            zf.writestr("META-INF/container.xml", generate_container_xml())

            # OEBPS content files
            zf.writestr("OEBPS/content.opf", generate_content_opf(metadata, chapters, resources))
            zf.writestr("OEBPS/toc.ncx", generate_toc_ncx(metadata, chapters))

            # Determine CSS filename and content
            if metadata.css:
                css_filename = os.path.basename(metadata.css)
                try:
                    with open(metadata.css, "r", encoding="utf-8") as css_fh:
                        css_content = css_fh.read()
                except Exception:
                    css_content = generate_book_css()
                    css_filename = "book.css"
            else:
                css_filename = "book.css"
                css_content = generate_book_css()

            zf.writestr(f"OEBPS/toc.xhtml", generate_toc_xhtml(chapters, css_filename, metadata))
            zf.writestr(f"OEBPS/{css_filename}", css_content)

            # Cover page XHTML (only when a cover image is specified)
            if metadata.cover:
                zf.writestr("OEBPS/cover.xhtml", generate_cover_xhtml(metadata.cover, css_filename))

            # Chapter XHTML files
            for chapter in chapters:
                zf.writestr(f"OEBPS/{chapter.filename}", generate_xhtml_file(chapter, css_filename))

            # Resource files
            for resource in resources:
                arc_path = f"OEBPS/{resource.target_dir}{resource.filename}"
                zf.write(resource.file_path, arc_path)

    except Exception as exc:
        raise IOError(f"Failed to create EPUB package at '{output_path}': {exc}") from exc


# ---------------------------------------------------------------------------
# 9. Validator
# ---------------------------------------------------------------------------

def validate_xml(xml_content: str) -> Tuple[bool, Optional[str]]:
    """
    Validate XML well-formedness.

    Args:
        xml_content: XML document content

    Returns:
        Tuple of (is_valid, error_message)
    """
    # Strip DOCTYPE lines that ElementTree cannot handle
    lines = [ln for ln in xml_content.splitlines() if not ln.strip().startswith("<!DOCTYPE")]
    cleaned = "\n".join(lines)
    try:
        ET.fromstring(cleaned)
        return (True, None)
    except ET.ParseError as exc:
        return (False, str(exc))


def validate_epub_structure(epub_path: str) -> Tuple[bool, List[str]]:
    """
    Validate EPUB package structure.

    Args:
        epub_path: Path to .epub file

    Returns:
        Tuple of (is_valid, list of validation errors)

    Checks:
        - mimetype file exists and is first
        - mimetype content is exactly "application/epub+zip"
        - container.xml exists and is valid XML
        - content.opf exists and is valid XML
        - All manifest items exist in the ZIP
    """
    errors: List[str] = []

    try:
        with zipfile.ZipFile(epub_path, "r") as zf:
            names = zf.namelist()

            # 1. mimetype must exist and be the first file
            if not names or names[0] != "mimetype":
                errors.append("mimetype file is missing or is not the first file in the archive")
            else:
                # 2. mimetype content must be exactly "application/epub+zip"
                content = zf.read("mimetype").decode("utf-8")
                if content != "application/epub+zip":
                    errors.append(
                        f"mimetype content is '{content}', expected 'application/epub+zip'"
                    )

            # 3. META-INF/container.xml must exist and be valid XML
            if "META-INF/container.xml" not in names:
                errors.append("META-INF/container.xml is missing")
            else:
                container_xml = zf.read("META-INF/container.xml").decode("utf-8")
                valid, err = validate_xml(container_xml)
                if not valid:
                    errors.append(f"META-INF/container.xml is not valid XML: {err}")

            # 4. OEBPS/content.opf must exist and be valid XML
            if "OEBPS/content.opf" not in names:
                errors.append("OEBPS/content.opf is missing")
            else:
                opf_xml = zf.read("OEBPS/content.opf").decode("utf-8")
                valid, err = validate_xml(opf_xml)
                if not valid:
                    errors.append(f"OEBPS/content.opf is not valid XML: {err}")
                else:
                    # 5. All manifest items referenced in content.opf must exist in the ZIP
                    try:
                        root = ET.fromstring(opf_xml)
                        ns = {"opf": "http://www.idpf.org/2007/opf"}
                        for item in root.findall(".//opf:item", ns):
                            href = item.get("href")
                            if href:
                                arc_path = f"OEBPS/{href}"
                                if arc_path not in names:
                                    errors.append(
                                        f"Manifest item '{href}' referenced in content.opf"
                                        f" does not exist in the archive"
                                    )
                    except ET.ParseError:
                        pass  # already reported above

    except zipfile.BadZipFile as exc:
        errors.append(f"Not a valid ZIP/EPUB file: {exc}")
    except Exception as exc:
        errors.append(f"Unexpected error validating EPUB: {exc}")

    return (len(errors) == 0, errors)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]) or 0)
