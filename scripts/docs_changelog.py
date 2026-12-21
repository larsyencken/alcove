#!/usr/bin/env python3
"""Write docs/changelog.md from the changelog in README.md, the only copy we edit.

Run by `make docs`, `make docs-build` and the Docs workflow.
"""

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
README_URL = "https://github.com/larsyencken/alcove"


def docs_changelog(readme: str) -> str:
    _, section = readme.split("\n## Changelog\n")
    section = re.split(r"^## ", section, flags=re.MULTILINE)[0]

    # the docs' Markdown needs four spaces to nest a list, where GitHub needs two
    section = re.sub(r"^( +)", r"\1\1", section, flags=re.MULTILINE)

    # links are relative to the README, or to a heading in it
    section = section.replace("](docs/", "](").replace("](#", f"]({README_URL}#")

    return f"# Changelog\n\n{section.strip()}\n"


if __name__ == "__main__":
    readme = (ROOT / "README.md").read_text()
    (ROOT / "docs" / "changelog.md").write_text(docs_changelog(readme))
