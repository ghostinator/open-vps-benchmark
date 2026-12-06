import json, pathlib, sys, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'client'))
import benchmark  # noqa: E402


class HomePage(unittest.TestCase):
    def test_every_public_server_the_client_contacts_is_named_on_the_home_page(self):
        page = (ROOT / 'api' / 'web' / 'app.js').read_text(encoding='utf-8')
        missing = [host for host in sorted(benchmark.PUBLIC_HOSTS | {'stat.ripe.net'}) if host not in page]
        self.assertEqual(missing, [])
        self.assertEqual(len(benchmark.PUBLIC_HOSTS), 6, 'the home page says six: update its text')


if __name__ == '__main__':
    unittest.main()
