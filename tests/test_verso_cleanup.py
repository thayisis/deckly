"""Regression coverage for duplicated and empty verso display fragments."""

import copy
import unittest

from engine import render_blocks


def line(text, **kwargs):
    return dict(kind="text", text=text, indent=0, level=0, **kwargs)


def bullet(text, **kwargs):
    return line(text, bullet=True, bullet_text="•", **kwargs)


class VersoCleanupTests(unittest.TestCase):
    def setUp(self):
        self.phrase = "forces de cohésion, qui s’opposent à la déformation"
        self.heading = bullet(
            "Forces intermoléculaires/interatomique : " + self.phrase,
            restored_source_title=True,
            source_id="source",
        )
        self.pressure = [
            bullet("Pression absolue = pression réelle = pression surface + pression relative"),
            bullet("Dans ce cours, « pression hydrostatique » signifie pression absolue"),
            bullet("Car les différences de pression restent identiques quelle que soit la convention"),
            bullet("Rappel :"),
        ]

    def test_exact_definition_duplicate_and_source_unchanged(self):
        blocks = [self.heading, line(self.phrase)]
        original = copy.deepcopy(blocks)
        self.assertEqual(render_blocks(blocks).count(self.phrase), 1)
        self.assertEqual(blocks, original)
        self.assertEqual(
            render_blocks([
                self.heading,
                line("forces de cohésion, qui"),
                line("s’opposent à la déformation", continuation=True),
            ]).count(self.phrase),
            1,
        )
        self.assertEqual(render_blocks([self.heading, bullet(self.phrase)]).count(self.phrase), 2)
        self.assertEqual(render_blocks([self.heading, copy.deepcopy(self.heading)]).count(self.phrase), 1)

    def test_empty_trailing_heading_only(self):
        self.assertNotIn("Rappel :", render_blocks(self.pressure))
        self.assertNotIn("Rappel :", render_blocks(self.pressure + [line("")]))
        self.assertIn("pression relative", render_blocks(self.pressure))
        self.assertIn("Rappel :", render_blocks([bullet("Rappel :")]))
        self.assertIn("Rappel :", render_blocks(self.pressure[:-1] + [line("Rappel :", bullet=True, bullet_text="3.")]))

    def test_preserve_formula_images_clozes_and_scientific_symbols(self):
        self.assertIn("Rappel :", render_blocks(self.pressure + [line("p = ρgh")]))
        image = dict(kind="image", media_name="formula.png", source_id="image", bbox=(0, 0, 20, 20), indent=0)
        output = render_blocks(self.pressure + [image])
        self.assertIn("Rappel :", output)
        self.assertIn("formula.png", output)
        deletion = "{{c1::" + self.phrase + "}}"
        self.assertIn(deletion, render_blocks([self.heading, line(deletion)]))
        self.assertEqual(render_blocks([line("pression p = ρgh"), line("pression p = ρgH")]).count("pression p ="), 2)
        self.assertEqual(render_blocks([line("m = ρV"), line("m = ρV")]).count("m = ρV"), 2)


if __name__ == "__main__":
    unittest.main()
