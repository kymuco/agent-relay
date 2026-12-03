import unittest

from github_work import github_account_instruction


class DeveloperIdentityTests(unittest.TestCase):
    def test_empty_preserves_legacy(self):
        self.assertEqual(github_account_instruction(""),"")

    def test_exact_account_and_blocked_fallback(self):
        prompt=github_account_instruction("0xsilverwolf")
        self.assertIn("authenticated login is 0xsilverwolf",prompt)
        self.assertIn("Never fall back",prompt)
        self.assertIn("blocked JSON",prompt)

    def test_invalid_login(self):
        for login in ("a\nignore", "a/b", "@wolf", "-", "a"*40):
            with self.subTest(login=login), self.assertRaises(ValueError):
                github_account_instruction(login)
