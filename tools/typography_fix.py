"""
typography_fix.py — Apply smart quotes and punctuation normalization to a markdown file.

Usage:
    python src/typography_fix.py input.md              # overwrites in place
    python src/typography_fix.py input.md -o output.md # writes to new file
"""

import argparse
import sys
from epub_converter import apply_smart_quotes, normalize_punctuation


def main():
    parser = argparse.ArgumentParser(
        description="Apply smart quotes and punctuation normalization to a markdown file."
    )
    parser.add_argument("input_file", help="Path to the input .md file")
    parser.add_argument("-o", "--output", default=None,
                        help="Output file path (default: overwrite input)")
    args = parser.parse_args()

    try:
        with open(args.input_file, "r", encoding="utf-8") as f:
            content = f.read()
    except FileNotFoundError:
        print(f"Error: File not found: {args.input_file}", file=sys.stderr)
        sys.exit(1)
    except UnicodeDecodeError as e:
        print(f"Error: Encoding error reading file: {e}", file=sys.stderr)
        sys.exit(1)

    content = apply_smart_quotes(content)
    content = normalize_punctuation(content)

    output_path = args.output or args.input_file
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(content)

    print(f"Written to '{output_path}'.")


if __name__ == "__main__":
    main()
