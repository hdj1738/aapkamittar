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


if __name__ == "__main__":  # pragma: no cover
    unittest.main()