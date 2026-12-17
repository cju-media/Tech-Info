import unittest

from sync_tech_links import cell_links, collect

DOC = 'https://docs.google.com/document/d/abc/edit'


class CellLinks(unittest.TestCase):
    def test_whole_cell_chip(self):
        cell = {'formattedValue': 'AV Flow',
                'chipRuns': [{'chip': {'richLinkProperties': {'uri': DOC}}}]}
        self.assertEqual(cell_links(cell), [{'text': 'AV Flow', 'url': DOC}])

    def test_chip_between_text(self):
        cell = {'formattedValue': '2 mics\nAV Flow\nDI',
                'chipRuns': [{}, {'startIndex': 7, 'chip': {'richLinkProperties': {'uri': DOC}}},
                             {'startIndex': 14}]}
        self.assertEqual(cell_links(cell), [{'text': 'AV Flow', 'url': DOC}])

    def test_linked_word_after_emoji_with_formatting_change(self):
        link = {'link': {'uri': DOC}}
        cell = {'formattedValue': '🎤 see plot now',
                'textFormatRuns': [{'format': {}}, {'startIndex': 3, 'format': link},
                                   {'startIndex': 6, 'format': link},
                                   {'startIndex': 11, 'format': {}}]}
        self.assertEqual(cell_links(cell), [{'text': 'see plot', 'url': DOC}])

    def test_hyperlink_formula(self):
        self.assertEqual(cell_links({'formattedValue': 'Plot', 'hyperlink': DOC}),
                         [{'text': 'Plot', 'url': DOC}])

    def test_ignores_plain_text_and_non_web_links(self):
        self.assertEqual(cell_links({'formattedValue': '2 mics'}), [])
        self.assertEqual(cell_links({'formattedValue': 'x', 'hyperlink': 'mailto:a@b.c'}), [])


class Collect(unittest.TestCase):
    def test_keeps_only_rows_with_links(self):
        row = [{'formattedValue': 'FR 12/18/2026'}, {'formattedValue': 'Winter Sing'}] + [{}] * 7
        rows = [{}, {'values': row + [{'formattedValue': '2 mics'}]},
                {'values': row + [{'formattedValue': 'Plot', 'hyperlink': DOC}]}]
        self.assertEqual(collect(rows), [{
            'date': 'FR 12/18/2026', 'event': 'Winter Sing', 'tech': 'Plot',
            'links': [{'text': 'Plot', 'url': DOC}]}])


if __name__ == '__main__':
    unittest.main()
