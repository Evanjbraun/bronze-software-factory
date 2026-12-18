import unittest

from sample.text import slugify


class SlugifyTest(unittest.TestCase):
    def test_lowercases_and_joins_words_with_hyphens(self):
        self.assertEqual(slugify("Lake House Weekend"), "lake-house-weekend")

    def test_drops_punctuation(self):
        self.assertEqual(slugify("Cabins & Cottages!"), "cabins-cottages")

    def test_collapses_whitespace_and_trims(self):
        self.assertEqual(slugify("  Two   Spaces  "), "two-spaces")

    def test_keeps_digits(self):
        self.assertEqual(slugify("Room 101"), "room-101")

    def test_strips_accents(self):
        self.assertEqual(slugify("Café Déjà Vu"), "cafe-deja-vu")
