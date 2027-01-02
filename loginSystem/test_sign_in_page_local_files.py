"""The sign-in page loads nothing from another site: it has to work where the browser cannot reach public CDNs."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / 'loginSystem/templates/loginSystem/login.html').read_text()
LOADED = re.findall(r"""<(?:script|link|img|iframe)\b[^>]*?\b(?:src|href)\s*=\s*["']([^"']+)["']""", PAGE)
STATIC = re.findall(r"""{%\s*static\s+'([^']+)'\s*%}""", PAGE)


class LocalFilesTests(unittest.TestCase):
    def test_no_script_style_picture_or_frame_comes_from_another_site(self):
        outside = [address for address in LOADED if re.match(r'(?:https?:)?//', address)]
        self.assertEqual([], outside)
        self.assertTrue(LOADED)

    def test_the_styles_of_the_page_load_nothing_from_another_site_either(self):
        for name in STATIC:
            if name.endswith('.css'):
                text = (ROOT / 'baseTemplate/static' / name).read_text(errors='replace')
                self.assertEqual([], re.findall(r"""(?:@import|url\()\s*["']?(?:https?:)?//[^)"'\s]+""", text), name)

    def test_every_file_the_page_names_is_shipped_with_the_panel(self):
        for name in STATIC:
            found = [app for app in ('baseTemplate', 'loginSystem') if (ROOT / app / 'static' / name).is_file()]
            self.assertTrue(found, name)

    def test_the_page_uses_the_panel_s_own_copy_of_the_script_library(self):
        self.assertIn("{% static 'baseTemplate/angularjs.1.6.5.js' %}", PAGE)
        library = PAGE.index("baseTemplate/angularjs.1.6.5.js")
        self.assertLess(library, PAGE.index("loginSystem/login-system.js"))
        self.assertIn('AngularJS v1.6.5', (ROOT / 'baseTemplate/static/baseTemplate/angularjs.1.6.5.js').read_text(errors='replace')[:200])

    def test_the_sign_in_script_needs_no_second_library(self):
        script = (ROOT / 'loginSystem/static/loginSystem/login-system.js').read_text(errors='replace')
        self.assertIn("angular.module('loginSystem', [])", script)
        self.assertNotIn('$routeProvider', script)


if __name__ == '__main__':
    unittest.main()
