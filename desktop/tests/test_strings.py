import unittest

from desktop.strings import TEXTS, text


class StringsTests(unittest.TestCase):
    def test_turkish_covers_every_native_text(self):
        self.assertEqual(set(TEXTS["tr"]), set(TEXTS["en"]))

    def test_unknown_language_falls_back_to_english(self):
        self.assertEqual(text("de", "tray.quit"), "Quit")

    def test_charge_messages_have_distinct_turkish_and_english_labels(self):
        from desktop.battery_osd import LABELS
        self.assertEqual(LABELS["charging"][:2], ("Charging", "Şarj oluyor"))
        self.assertEqual(LABELS["unplugged"][:2], ("Charger disconnected", "Şarj bağlantısı kesildi"))

    def test_script_header_keeps_literal_path_braces(self):
        header = text("tr", "script.header", path=r"C:\{x}\a.py", sha256="0" * 64)
        self.assertIn(r"C:\{x}\a.py", header)


if __name__ == "__main__":
    unittest.main()
