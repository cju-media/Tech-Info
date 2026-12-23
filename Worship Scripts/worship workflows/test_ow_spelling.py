import os
import tempfile
import unittest

import pikepdf

import ow_pdf_text
import ow_spelling


def page(pdf, lines, first=32, widths=None):
    font = pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Font, Subtype=pikepdf.Name.TrueType, BaseFont=pikepdf.Name('/AAAAAB+Test'),
        Encoding=pikepdf.Name.MacRomanEncoding, FirstChar=first, LastChar=255, Widths=pikepdf.Array(widths or [500] * 224)))
    out = b'BT /F1 1 Tf 12 0 0 12 0 0 Tm ET\n'
    for x, y, text in lines:
        out += b'q BT 12 0 0 12 %d %d Tm /F1 1 Tf (%s) Tj ET Q\n' % (x, y, text.encode('mac_roman'))
    pdf.add_blank_page(page_size=(612, 792))
    p = pdf.pages[-1]
    p.obj.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
    p.obj.Contents = pdf.make_stream(out)


class SpellingTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path, self.fixed = (os.path.join(self.folder.name, n) for n in ('ow.pdf', 'fixed.pdf'))

    def save(self, lines, **kwargs):
        pdf = pikepdf.new()
        page(pdf, lines, **kwargs)
        pdf.save(self.path)

    def runs(self):
        pdf = pikepdf.open(self.fixed)
        return ow_pdf_text.Page(pdf, pdf.pages[0]).runs

    def test_the_rest_of_the_line_moves_and_other_lines_do_not(self):
        self.save([(72, 700, 'laid in a manager,'), (180, 700, ' here'), (72, 680, 'the next line')])
        made, missed = ow_pdf_text.fix(self.path, self.fixed, [('in a manager', 'in a manger')])
        self.assertEqual((len(made), missed), (1, []))
        self.assertEqual(ow_spelling.read(self.fixed), ['laid in a manger, here the next line'])
        self.assertEqual([round(r.x) for r in self.runs()], [72, 174, 72])

    def test_a_right_aligned_name_keeps_its_edge(self):
        self.save([(72, 700, 'Introit'), (400, 700, 'BYRDSON, X'), (412, 680, 'BYRDSONG'), (406, 660, 'BYRDSONGS')])
        ow_pdf_text.fix(self.path, self.fixed, [('BYRDSON,', 'BYRDSONG,')])
        name = [r for r in self.runs() if r.y == 700][-1]
        self.assertEqual(round(name.x + name.width), 460)

    def test_a_missing_letter_changes_nothing(self):
        widths = [500] * 224
        widths[ord('q') - 32] = 0
        self.save([(72, 700, 'awareness peaked')], widths=widths)
        made, missed = ow_pdf_text.fix(self.path, self.fixed, [('peaked', 'piqued')])
        self.assertEqual(made, [])
        self.assertIn('“q”', missed[0][2])
        self.assertFalse(os.path.exists(self.fixed))

    def test_only_clear_mistakes_are_corrected(self):
        self.save([(72, 700, 'Truly we recieve this gift in the kindom'), (72, 680, 'with Jon Smyth and and all who prayed')])
        found = [dict(wrong='Truly we recieve this', right='Truly we receive this', kind='spelling', sure=True),
                 dict(wrong='in the kindom', right='in the kingdom', kind='spelling', sure=True),
                 dict(wrong='with Jon Smyth', right='with Jon Smith', kind='spelling', sure=True),
                 dict(wrong='Smyth and and all', right='Smyth and all', kind='typo', sure=True),
                 dict(wrong='who prayed', right='that prayed', kind='wording', sure=False),
                 dict(wrong='not in the text', right='is not in the text', kind='typo', sure=True)]
        made, ask = ow_spelling.check(self.path, self.fixed, gemini=lambda pages, keep: found)
        self.assertEqual([m[1] for m in made], ['Truly we receive this', 'Smyth and all'])
        self.assertEqual([a[1] for a in ask], ['with Jon Smith', 'that prayed'])
        self.assertEqual(ow_spelling.read(self.fixed), ['Truly we receive this gift in the kindom with Jon Smyth and all who prayed'])
        text = ow_spelling.message('x.pdf', made, ask)
        self.assertIn('“who prayed” → “that prayed”', text)

    def test_a_known_mistake_needs_no_gemini_answer(self):
        self.save([(72, 700, 'Dr. Ianthi Marini')])
        made, _ = ow_spelling.check(self.path, self.fixed, gemini=lambda pages, keep: [])
        self.assertEqual(made, [('Ianthi', 'Ianthe')])


if __name__ == '__main__':
    unittest.main()
