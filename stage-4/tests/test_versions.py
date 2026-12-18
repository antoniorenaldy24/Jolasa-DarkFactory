import unittest

from versions import order


class VersionTests(unittest.TestCase):
    def assert_invalid(self, ecosystem, *versions):
        for text in versions:
            with self.subTest(ecosystem=ecosystem, version=text):
                with self.assertRaises(ValueError):
                    order(ecosystem, text)

    def assert_ordered(self, ecosystem, versions):
        parsed = [order(ecosystem, text) for text in versions]
        self.assertEqual(parsed, sorted(parsed))
        self.assertEqual(len(parsed), len(set(parsed)))

    def test_plain_grammar_and_component_order(self):
        self.assertEqual(order("plain", "0.0.0"), (0, 0, 0))
        self.assertLess(order("plain", "1.9.9"), order("plain", "1.10.0"))
        self.assert_invalid("plain", "1.0", "01.0.0", "1.0.0 ", "1.0.0.0",
                            "1000000000.0.0", "1.0.0+build", "é.0.0", "1" * 65)

    def test_wren_grammar(self):
        for text in ("1.4.0", "1.4.0-rc.2", "1.4.0+exp.7", "1.4.0-rc.2+exp.7",
                     "1.4.0-alpha-beta.x+0000000000.01"):
            self.assertIsInstance(order("wren", text), tuple)
        self.assert_invalid("wren", "1.4", "01.4.0", "1.4.0-", "1.4.0+",
                            "1.4.0-rc..2", "1.4.0-rc_2", "1.4.0-01",
                            "1.4.0-0000000000", "1.4.0+exp..7")

    def test_wren_order_and_build_equivalence(self):
        self.assert_ordered("wren", [
            "1.0.0-alpha", "1.0.0-alpha.beta", "1.0.0-alpha.1", "1.0.0-beta",
            "1.0.0-rc.1", "1.0.0-2", "1.0.0-10", "1.0.0", "1.0.1",
        ])
        self.assertLess(order("wren", "1.0.0-alpha"), order("wren", "1.0.0-1"))
        self.assertEqual(order("wren", "1.0.0-rc.2+exp.7"), order("wren", "1.0.0-rc.2"))

    def test_heron_grammar(self):
        for text in ("2.0", "1.4.2", "1!0.3", "2.0rc1", "2.0.post3", "3.1.dev0",
                     "0.0.0.0.0"):
            self.assertIsInstance(order("heron", text), tuple)
        self.assert_invalid("heron", "01!2.0", "2.0.0.0.0.0", "2.0post1", "2.0.post",
                            "2.0a01", "2.0rc01", "2.0rc1.post2", "2.0.dev0rc1", "!2.0")

    def test_heron_order_and_equivalence(self):
        self.assert_ordered("heron", [
            "0!2.0.dev0", "2.0a1", "2.0a2", "2.0b1", "2.0rc1", "2.0",
            "2.0.post1", "2.0.post2", "2.1", "1!0.0",
        ])
        self.assertEqual(order("heron", "2.0"), order("heron", "0!2.0.0.0"))
        self.assertLess(order("heron", "2.0.dev99"), order("heron", "2.0a0"))

    def test_crane_grammar(self):
        for text in ("1.2", "1.2-3", "2:0.9~rc1-1", "1.10+dfsg.1", "01.002-0003",
                     "0:1.0-0"):
            self.assertIsInstance(order("crane", text), tuple)
        self.assert_invalid("crane", "a1.2", ".1.2", "1.2-", "1.2-a_b", "01:1.2",
                            "1.1234567890", "1.2-1234567890", ":1.2", "1.2--3")

    def test_crane_order_and_equivalence(self):
        self.assert_ordered("crane", [
            "0:1.0~rc1", "1.0", "1.0a", "1.0.", "1.0+", "1.1", "2:0.0",
        ])
        self.assertEqual(order("crane", "1.0"), order("crane", "0:1.0-0"))
        self.assertEqual(order("crane", "1.0002-03"), order("crane", "1.2-3"))
        self.assertLess(order("crane", "1.0-1"), order("crane", "1.0-2"))
        self.assertLess(order("crane", "1.0A"), order("crane", "1.0a"))


if __name__ == "__main__":
    unittest.main()
