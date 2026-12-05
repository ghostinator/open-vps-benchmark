"""The web UI's plain-language names must keep up with the metric registry."""
import pathlib, re, unittest

from api.models import METRICS

JS = (pathlib.Path(__file__).resolve().parents[1] / 'api/web/app.js').read_text()


def block(name):
    return re.search(rf'const {name} = \{{(.*?)\}};', JS, re.S).group(1)


class Names(unittest.TestCase):
    def test_every_metric_value_and_location_has_a_name(self):
        for metric, spec in METRICS.items():
            public = re.match(r'network_public_([a-z]+)_', metric)
            self.assertRegex(block('CITIES' if public else 'METRIC_NAMES'), rf'\b{public.group(1) if public else metric}:')
            for key in spec['values']:
                self.assertRegex(block('VALUE_NAMES'), rf"\b{re.sub('^(read|write)_', '', key)}:")

    def test_no_markup_injection_or_inline_style(self):
        for banned in ('innerHTML', 'insertAdjacentHTML', "setAttribute('style'", 'style:'):
            self.assertNotIn(banned, JS)


if __name__ == '__main__':
    unittest.main()
