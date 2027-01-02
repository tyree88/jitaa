import re
import unittest
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"


class PublicDocsTests(unittest.TestCase):
    def test_no_page_links_to_a_missing_file(self):
        for page in DOCS.rglob("*.md"):
            for target in re.findall(r"\]\(([^)\s#:]+)(?:#[^)\s]*)?\)", page.read_text()):
                with self.subTest(page=page.relative_to(ROOT), target=target):
                    self.assertTrue((page.parent / unquote(target)).exists())

    def test_the_tutorials_show_the_code_of_their_programs(self):
        programs = [path.read_text() for path in (ROOT / "examples/tutorials").glob("*.py")]
        blocks = [block for page in (DOCS / "tutorials").glob("*.md")
                  for block in re.findall(r"```python\n(.*?)```", page.read_text(), re.S)]
        self.assertTrue(blocks)
        for block in blocks:
            with self.subTest(block=block):
                self.assertTrue(any(block in program for program in programs))


if __name__ == "__main__":
    unittest.main()
