"""Deterministic checks for acceptance criteria.

A reviewer that only reads code invents results. These checks turn the
checkable part of a criterion into evidence before any model is asked, so the
loop verifies what it can verify mechanically and asks for judgement only
where it cannot.

A check that cannot be decided mechanically returns None and is never reported
as a pass: silence is not evidence.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from typing import Any, List

from orchestrator import verification

APP_JS = """\
import { products } from '../api/products.js';

const cart = {};

function addToCart(id) {
  if (!cart[id]) cart[id] = { quantity: 0 };
  cart[id].quantity += 1;
}

products.forEach((p) => {
  const card = document.createElement('div');
  card.innerHTML = `<h3>${p.name}</h3>
    <button data-id="${p.id}">Add to Cart</button>`;
  document.getElementById('product-list').appendChild(card);
});

renderProducts();
"""


class CriterionCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def _write(self, relative, content):
        path = os.path.join(self.tmp, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return relative

    def test_a_file_exists_criterion_is_decided(self):
        self._write("src/components/app.js", APP_JS)
        check = verification.check_criterion(
            "src/components/app.js exists", workspace=self.tmp, files=[]
        )
        self.assertTrue(check.ok)

    def test_a_missing_file_criterion_fails_with_evidence(self):
        check = verification.check_criterion(
            "src/components/app.js exists", workspace=self.tmp, files=[]
        )
        self.assertFalse(check.ok)
        self.assertTrue(check.evidence)

    def test_a_contains_criterion_is_decided_against_the_file(self):
        self._write("src/components/app.js", APP_JS)
        check = verification.check_criterion(
            "app.js contains an Add to Cart button",
            workspace=self.tmp, files=["src/components/app.js"],
        )
        self.assertTrue(check.ok)

    def test_a_contains_criterion_that_is_false_fails(self):
        self._write("src/components/app.js", APP_JS)
        check = verification.check_criterion(
            "app.js contains a checkout form",
            workspace=self.tmp, files=["src/components/app.js"],
        )
        self.assertFalse(check.ok)
        self.assertIn("checkout", check.evidence)

    def test_an_import_criterion_is_decided(self):
        self._write("src/components/app.js", APP_JS)
        check = verification.check_criterion(
            "app.js imports the catalogue from products.js",
            workspace=self.tmp, files=["src/components/app.js"],
        )
        self.assertTrue(check.ok)

    def test_a_count_criterion_is_decided(self):
        self._write(
            "src/api/products.js",
            "export const products = [\n"
            + "".join(
                "  { id: 'p%d', name: 'n', price: 1 },\n" % i for i in range(6)
            )
            + "];\n",
        )
        check = verification.check_criterion(
            "the catalogue contains at least 6 products",
            workspace=self.tmp, files=["src/api/products.js"],
        )
        self.assertTrue(check.ok)

    def test_a_count_criterion_that_falls_short_fails(self):
        self._write(
            "src/api/products.js",
            "export const products = [\n"
            "  { id: 'p1', name: 'n', price: 1 },\n];\n",
        )
        check = verification.check_criterion(
            "the catalogue contains at least 6 products",
            workspace=self.tmp, files=["src/api/products.js"],
        )
        self.assertFalse(check.ok)
        self.assertIn("6", check.evidence)

    def test_a_function_definition_criterion_is_decided(self):
        self._write("src/api/greeting.py", "def greet(name):\n    return name\n")
        check = verification.check_criterion(
            "greeting.py defines a greet function",
            workspace=self.tmp, files=["src/api/greeting.py"],
        )
        self.assertTrue(check.ok)

    def test_a_unique_id_criterion_catches_duplicates(self):
        self._write(
            "src/api/products.js",
            "export const products = [\n"
            "  { id: 'p1', name: 'a' },\n"
            "  { id: 'p1', name: 'b' },\n"
            "  { id: 'p2', name: 'c' },\n];\n",
        )
        check = verification.check_criterion(
            "every product has a unique id",
            workspace=self.tmp, files=["src/api/products.js"],
        )
        self.assertFalse(check.ok)
        self.assertIn("duplicate", check.evidence.lower())

    def test_an_opinion_criterion_is_not_reported_as_a_pass(self):
        check = verification.check_criterion(
            "the layout looks good on mobile",
            workspace=self.tmp, files=[],
        )
        self.assertIsNone(check.ok, "an undecidable criterion must not be a pass")
        self.assertEqual(check.kind, "unverified")

    def test_a_criterion_with_no_files_still_returns_a_check(self):
        check = verification.check_criterion(
            "the cart total updates", workspace=self.tmp, files=[]
        )
        self.assertIn(check.kind, ("unverified", "not-found"))


class NeedlePhrasingTests(unittest.TestCase):
    """A planner's prose around a literal must not become part of the search.

    Regression: a criterion like ``contains the literal 'const menuItems'``
    used to search for the filler word and the lower-cased quotes, so correct
    work failed its mechanical check on every rework attempt.
    """

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.tmp = self.tmpdir.name
        with open(os.path.join(self.tmp, "app.js"), "w", encoding="utf-8") as handle:
            handle.write(
                "const menuItems = [];\n"
                "document.addEventListener('submit', () => {});\n"
            )
        with open(os.path.join(self.tmp, "page.html"), "w", encoding="utf-8") as handle:
            handle.write(
                '<section id="menu"></section>'
                '<section id="contact"></section>'
                '<form id="contact-form"><input></form>'
            )

    def _check(self, criterion: str, files: List[str]) -> Any:
        return verification.check_criterion(criterion, workspace=self.tmp, files=files)

    def test_a_quoted_literal_matches_despite_filler_words(self) -> None:
        check = self._check(
            "app.js contains the literal 'const menuItems'", ["app.js"]
        )
        self.assertTrue(check.ok)
        self.assertIn("menuitems", check.evidence.lower())

    def test_a_camel_case_identifier_still_matches(self) -> None:
        check = self._check("app.js contains an addEventListener call", ["app.js"])
        self.assertTrue(check.ok, check.evidence)

    def test_several_named_literals_must_all_be_present(self) -> None:
        check = self._check(
            'page.html contains the sections id="menu" and id="contact"',
            ["page.html"],
        )
        self.assertTrue(check.ok, check.evidence)
        self.assertIn("menu", check.evidence)

    def test_a_named_literal_that_is_absent_fails(self) -> None:
        check = self._check('page.html contains the literal id="nope"', ["page.html"])
        self.assertFalse(check.ok)

    def test_a_quantity_phrase_is_not_treated_as_a_literal(self) -> None:
        check = self._check("menu.json contains at least 3 menu entries", [])
        self.assertIsNone(check.ok, "a count the checker cannot take is unverified")

    def test_a_single_quoted_literal_with_an_equals_sign(self) -> None:
        check = self._check('page.html contains the literal id="menu"', ["page.html"])
        self.assertTrue(check.ok, check.evidence)

    def test_prose_before_a_trailing_literal_is_not_searched(self) -> None:
        # "contains a form with id=..." means the attribute, not the sentence.
        check = self._check(
            'page.html contains a form with id="contact-form"', ["page.html"]
        )
        self.assertTrue(check.ok, check.evidence)
        self.assertIn('id="contact-form"', check.evidence)

    def test_the_evidence_never_claims_a_hit_the_verdict_denies(self) -> None:
        # Regression: the case-insensitive fallback used to label a miss as
        # "found in (case-insensitively)", so a rework loop was told the
        # needle was present while the check failed.
        check = self._check('page.html contains the literal id="absent"', ["page.html"])
        self.assertFalse(check.ok)
        self.assertIn("not found", check.evidence)


class DescriptiveContainsTests(unittest.TestCase):
    """A "contains <description>" criterion must never become a false failure.

    Regression from a live run on 2026-12-07: the planner wrote "contains a
    short haiku about a cat", the checker grepped for that literal phrase, the
    worker delivered a real haiku, and the run stopped after two identical
    rework failures. Descriptive objects are prose: they stay unverified for
    human review instead of failing correct work.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def _write(self, relative, content):
        path = os.path.join(self.tmp, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return relative

    def test_a_descriptive_phrase_stays_unverified(self):
        haiku = "A cat naps in the sun\nWhiskers twitch in warm light\nPurring fades the day"
        self._write("notes/haiku.txt", haiku)
        check = verification.check_criterion(
            "notes/haiku.txt contains a short haiku about a cat",
            workspace=self.tmp,
            files=["notes/haiku.txt"],
        )
        self.assertIsNone(check.ok)
        self.assertEqual(check.kind, "unverified")
        self.assertIn("describes content", check.evidence)

    def test_a_literal_multi_word_phrase_is_still_searched(self):
        self._write("site.css", "body { color: #111; }\n/* dark theme */\n")
        check = verification.check_criterion(
            "site.css contains dark theme",
            workspace=self.tmp,
            files=["site.css"],
        )
        self.assertTrue(check.ok)
        self.assertEqual(check.kind, "met")

    def test_a_real_missing_literal_still_fails(self):
        self._write("app.js", "const x = 1;\n")
        check = verification.check_criterion(
            "app.js contains dark theme",
            workspace=self.tmp,
            files=["app.js"],
        )
        self.assertFalse(check.ok)
        self.assertEqual(check.kind, "unmet")


class ColonListAndNumeralTests(unittest.TestCase):
    """A live run failed on both shapes: "includes sections: A, B, C" grepped
    for the bare word "sections", and "a three-item menu list" trimmed down to
    the numeral "three". Both failed correct work on every attempt."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = self.tmpdir.name
        self.addCleanup(self.tmpdir.cleanup)

    def _write(self, body: str) -> List[str]:
        path = os.path.join(self.tmp, "index.html")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(body)
        return ["index.html"]

    def test_colon_list_names_are_checked_individually(self):
        files = self._write("<h1>Overview</h1><h2>Hero Section</h2><p>Footer</p>")
        check = verification.check_criterion(
            "Document includes sections: Overview, Hero Section, Footer",
            workspace=self.tmp, files=files,
        )
        self.assertTrue(check.ok)
        self.assertEqual(check.kind, "met")

    def test_colon_list_reports_the_missing_names(self):
        files = self._write("<h1>Overview</h1><h2>Hero Section</h2>")
        check = verification.check_criterion(
            "Document includes sections: Overview, Hero Section, Footer",
            workspace=self.tmp, files=files,
        )
        self.assertFalse(check.ok)
        self.assertIn("footer", check.evidence.lower())

    def test_a_bare_count_word_is_not_a_literal(self):
        files = self._write("<ul><li>tuna</li><li>salmon</li><li>cream</li></ul>")
        check = verification.check_criterion(
            "File contains a three-item menu list",
            workspace=self.tmp, files=files,
        )
        self.assertIsNone(check.ok, "a count word must never fail correct work")
        self.assertEqual(check.kind, "unverified")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()