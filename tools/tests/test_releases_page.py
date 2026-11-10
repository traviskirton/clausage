"""tools/releases-page.py: the release-notes markdown it turns into the releases page and the Sparkle headline."""
import importlib.util
import pathlib
import unittest

TOOLS = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("releases_page", TOOLS / "releases-page.py")
releases_page = importlib.util.module_from_spec(spec)
spec.loader.exec_module(releases_page)


class VersionKeyTests(unittest.TestCase):
    def test_sorts_numerically(self):
        self.assertEqual(releases_page.version_key("0.0.12"), (0, 0, 12))
        self.assertEqual(sorted(["0.0.9", "0.0.12", "0.0.10", "1.0"], key=releases_page.version_key),
                         ["0.0.9", "0.0.10", "0.0.12", "1.0"])


class InlineTests(unittest.TestCase):
    def test_escapes_then_marks_up(self):
        self.assertEqual(releases_page.inline("Fish & chips <3"), "Fish &amp; chips &lt;3")
        self.assertEqual(releases_page.inline('Say "hi"'), 'Say "hi"')       # quotes stay: it's element text
        self.assertEqual(releases_page.inline("**Keep history** in `Settings`"), "<b>Keep history</b> in <code>Settings</code>")
        self.assertEqual(releases_page.inline("**a<b** and **c**"), "<b>a&lt;b</b> and <b>c</b>")


class HeadlineTests(unittest.TestCase):
    def test_first_line_that_is_not_a_bullet(self):
        self.assertEqual(releases_page.headline("\n\nThe menu bar sticks to the main course.\n\n- One\n- Two\n"),
                         "The menu bar sticks to the main course.")
        self.assertEqual(releases_page.headline("- Only\n- bullets\n"), "")
        self.assertEqual(releases_page.headline(""), "")


class BodyTests(unittest.TestCase):
    def test_paragraphs_and_one_list_per_run_of_bullets(self):
        md = "Headline.\n\n- **One**\n- Two\n\nAfter.\n- Three"
        self.assertEqual(releases_page.body(md), "\n".join([
            '<p class="prose">Headline.</p>',
            '<ul class="roomy">\n<li><b>One</b></li>\n<li>Two</li>\n</ul>',
            '<p class="prose">After.</p>',
            '<ul class="roomy">\n<li>Three</li>\n</ul>',
        ]))

    def test_committed_notes_have_a_headline(self):
        """release.sh sends each version's headline to Sparkle as the update's description."""
        notes = sorted((TOOLS.parent / "release-notes").glob("*.md"))
        self.assertTrue(notes)
        for p in notes:
            with self.subTest(note=p.name):
                releases_page.version_key(p.stem)
                text = p.read_text().replace(releases_page.MARK, "")
                self.assertTrue(releases_page.headline(text))


if __name__ == "__main__":
    unittest.main()
