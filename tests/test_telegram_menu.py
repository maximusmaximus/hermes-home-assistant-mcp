import importlib.util
import os
import unittest

MENU_PATH = os.path.join(os.path.dirname(__file__), "..", "bin", "telegram-menu.py")
spec = importlib.util.spec_from_file_location("telegram_menu", MENU_PATH)
tg_menu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tg_menu)


class TestTelegramMenu(unittest.TestCase):
    def test_unescape_text_removes_literal_slashes(self):
        raw = r"Line 1\n\nLine 2\tTab"
        clean = tg_menu.unescape_text(raw)
        self.assertEqual(clean, "Line 1\n\nLine 2\tTab")
        self.assertNotIn(r"\n", clean)

    def test_studio_suite_persistent_keyboard(self):
        kb = tg_menu.build_persistent_keyboard(studio_suite=True)
        self.assertTrue(kb["resize_keyboard"])
        self.assertTrue(kb["is_persistent"])
        flat = [btn["text"] for row in kb["keyboard"] for btn in row]
        self.assertIn("🏥 HA Status", flat)
        self.assertIn("🖼️ Immich & People", flat)
        self.assertIn("🤖 Venice Models", flat)

    def test_inline_keyboard_clamps_64_bytes_and_urls(self):
        long_cb = "x" * 100
        kb = tg_menu.build_inline_keyboard(
            [f"Run:{long_cb}", "Open Immich:https://immich.example.com"], cols=2
        )
        row = kb["inline_keyboard"][0]
        self.assertLessEqual(len(row[0]["callback_data"].encode("utf-8")), 64)
        self.assertEqual(row[1]["url"], "https://immich.example.com")


if __name__ == "__main__":
    unittest.main()
