"""Change a few letters inside an Order of Worship PDF, in place.

The OWs come out of Pages/Word through macOS, which places every run of text by itself, in fonts
that hold only the letters used. replace() swaps the letters in the run that has them, in the same
font, and moves the rest of that line to fit (or sets the line very slightly tighter when it is
already full). Nothing else on the page is touched. When a letter isn't in the PDF's own copy of
the font, or a line would have to be squeezed visibly, it says so and changes nothing.
"""
import difflib
import re

import pikepdf

SQUEEZE = 0.035         # a full line may be set this much tighter or looser, no more
SAME = {"'": '’', '`': '‘', '"': '”', '“': '”', '\xa0': ' ', '\u2010': '-', '\u2011': '-'}
LIGATURES = {'ﬁ': 'fi', 'ﬂ': 'fl', 'ﬀ': 'ff', 'ﬃ': 'ffi', 'ﬄ': 'ffl'}


class CannotFix(Exception):
    """This correction can't be made in the PDF; it has to be made in the original document."""


class Font:
    def __init__(self, name, font):
        self.name, self.base = name, str(font.get('/BaseFont', '')).split('+')[-1]
        self.simple = str(font.get('/Subtype')) in ('/TrueType', '/Type1')
        self.bytes = 1 if self.simple else 2
        self.known = self.simple or str(font.get('/Encoding', '')) == '/Identity-H'
        first = int(font.get('/FirstChar', 0))
        self.widths = {first + n: float(w) for n, w in enumerate(font.get('/Widths', []))}
        self.default = 0
        if not self.simple and self.known:
            inner = font.DescendantFonts[0]
            self.default = float(inner.get('/DW', 1000))
            listed, i = list(inner.get('/W', [])), 0
            while i < len(listed):  # "c [w w ...]" or "c1 c2 w"
                if isinstance(listed[i + 1], pikepdf.Array):
                    self.widths.update({int(listed[i]) + n: float(w) for n, w in enumerate(listed[i + 1])})
                    i += 2
                else:
                    self.widths.update({c: float(listed[i + 2]) for c in range(int(listed[i]), int(listed[i + 1]) + 1)})
                    i += 3
        self.decode = {}
        if self.simple and str(font.get('/Encoding', '')) in ('/MacRomanEncoding', '/WinAnsiEncoding'):
            codec = 'mac_roman' if 'Mac' in str(font.Encoding) else 'cp1252'
            for code in range(32, 256):
                self.decode[code] = bytes([code]).decode(codec, 'replace')
        if '/ToUnicode' in font:
            cmap = bytes(font.ToUnicode.read_bytes()).decode('latin-1')
            for block in re.findall(r'beginbfchar(.*?)endbfchar', cmap, re.S):
                for a, b in re.findall(r'<(\w+)>\s*<(\w+)>', block):
                    self.decode[int(a, 16)] = bytes.fromhex(b).decode('utf-16-be', 'replace')
            for block in re.findall(r'beginbfrange(.*?)endbfrange', cmap, re.S):
                for a, b, c in re.findall(r'<(\w+)>\s*<(\w+)>\s*<(\w+)>', block):
                    for n, code in enumerate(range(int(a, 16), int(b, 16) + 1)):
                        self.decode[code] = chr(int(c, 16) + n)
        self.codes = {}
        for code, text in self.decode.items():
            if self.width(code) > 0:
                self.codes.setdefault(text, code)

    def width(self, code):
        return self.widths.get(code, self.default)

    def split(self, data):
        return [int.from_bytes(data[i:i + self.bytes], 'big') for i in range(0, len(data), self.bytes)]

    def code(self, char):
        """The byte for a letter, or None if this copy of the font doesn't have it."""
        return self.codes.get(char)


class Run:
    """One Tj/TJ: letters as [byte, kern after it], its text matrix, and where that is set."""
    def __init__(self, font, matrix, scale, chars, lead, spacing, word, show, block, line, tf):
        self.font, self.matrix, self.scale, self.chars = font, matrix, scale, chars
        self.lead, self.spacing, self.word, self.show, self.tf = lead, spacing, word, show, tf
        self.block = block  # the BT it is in
        self.line = line    # the line matrix there, for a Td that comes after it
        self.changed = False

    @property
    def x(self):
        return self.matrix[4] * self.scale[0] + self.scale[4]

    @property
    def y(self):
        return self.matrix[5] * self.scale[3] + self.scale[5]

    @property
    def size(self):
        return abs(self.matrix[3] * self.scale[3]) * self.tf

    @property
    def across(self):
        return self.matrix[0] * self.scale[0]

    @property
    def width(self):
        return self.across * (-self.lead / 1000 * self.tf + sum(
            ((self.font.width(c) - kern) / 1000) * self.tf + self.spacing
            + (self.word if c == 32 and self.font.simple else 0) for c, kern in self.chars))


def multiply(a, b):
    return [a[0]*b[0] + a[1]*b[2], a[0]*b[1] + a[1]*b[3], a[2]*b[0] + a[3]*b[2], a[2]*b[1] + a[3]*b[3],
            a[4]*b[0] + a[5]*b[2] + b[4], a[4]*b[1] + a[5]*b[3] + b[5]]


class Page:
    def __init__(self, pdf, page):
        self.pdf, self.page = pdf, page
        self.ops = list(pikepdf.parse_content_stream(page))
        resources = page.obj.get('/Resources') or page.resources
        self.fonts = {k: Font(k, v) for k, v in (resources.get('/Font') or {}).items()}
        self.runs, self.changed = [], False
        self.read()

    def read(self):
        ctm, stack, block = [1, 0, 0, 1, 0, 0], [], 0
        font, size, spacing, word, leading, plain = None, 1.0, 0.0, 0.0, 0.0, True
        line = matrix = [1, 0, 0, 1, 0, 0]
        for i, (operands, operator) in enumerate((o.operands, str(o.operator)) for o in self.ops):
            if operator == 'q':
                stack.append((ctm, font, size, spacing, word, leading, plain))
            elif operator == 'Q' and stack:
                ctm, font, size, spacing, word, leading, plain = stack.pop()
            elif operator == 'cm':
                ctm = multiply([float(v) for v in operands], ctm)
            elif operator == 'BT':
                block, line = i, [1, 0, 0, 1, 0, 0]
                matrix = line
            elif operator == 'Tf':
                font, size = self.fonts.get(str(operands[0])), float(operands[1])
            elif operator == 'Tc':
                spacing = float(operands[0])
            elif operator == 'Tw':
                word = float(operands[0])
            elif operator == 'TL':
                leading = float(operands[0])
            elif operator in ('Tz', 'Ts'):
                plain = float(operands[0]) == (100 if operator == 'Tz' else 0)
            elif operator == 'Tm':
                line = matrix = [float(v) for v in operands]
            elif operator in ('Td', 'TD', 'T*'):
                x, y = (float(v) for v in operands) if operands else (0.0, -leading)
                if operator == 'TD':
                    leading = -y
                line = matrix = multiply([1, 0, 0, 1, x, y], line)
            elif operator in ("'", '"'):
                font = None  # not used by these PDFs; leave whatever follows alone
            elif operator in ('Tj', 'TJ') and font and font.known and plain:
                chars, lead = [], 0.0
                for item in ([operands[0]] if operator == 'Tj' else operands[0]):
                    if isinstance(item, pikepdf.String):
                        chars += [[c, 0.0] for c in font.split(bytes(item))]
                    elif chars:
                        chars[-1][1] += float(item)
                    else:
                        lead += float(item)
                run = Run(font, list(matrix), ctm, chars, lead, spacing, word, i, block, line, size)
                # Only upright text can be moved safely.
                if chars and not (matrix[1] or matrix[2] or ctm[1] or ctm[2]):
                    self.runs.append(run)
                matrix = multiply([1, 0, 0, 1, run.width / (run.across or 1), 0], matrix)

    def text(self):
        """(text, [(run, letter) or None for each character]); lines are joined with a space."""
        out, where, last = '', [], None
        for run in self.runs:
            if last:
                gap = run.x - (last.x + last.width)
                if abs(run.y - last.y) > 1 or gap > 0.15 * run.size or gap < -run.size:
                    out, where = out + ' ', where + [None]
            for n, (code, _) in enumerate(run.chars):
                for char in LIGATURES.get(run.font.decode.get(code, '\ufffd'), run.font.decode.get(code, '\ufffd')):
                    out, where = out + SAME.get(char, char), where + [(run, n)]
            last = run
        # one space for any run of spaces
        keep = [i for i, c in enumerate(out) if c != ' ' or i == 0 or out[i - 1] != ' ']
        return ''.join(out[i] for i in keep), [where[i] for i in keep]

    def line_of(self, run):
        """The runs beside this one on its line, up to a gap wide enough to be another column."""
        beside = sorted((r for r in self.runs if abs(r.y - run.y) < 1), key=lambda r: r.x)
        inked = [r for r in beside if any(r.font.decode.get(c, ' ').strip() for c, _ in r.chars)]
        groups = [[]]
        for r in beside:
            before = [g for g in groups[-1] if g in inked]
            if r in inked and before and r.x - (before[-1].x + before[-1].width) > 1.5 * run.size:
                groups.append([])
            groups[-1].append(r)
        return next(g for g in groups if run in g)

    def edges(self, line):
        inked = [r for r in line if any(r.font.decode.get(c, ' ').strip() for c, _ in r.chars)] or line
        last = inked[-1]
        trailing = 0
        for code, kern in reversed(last.chars):
            if last.font.decode.get(code, ' ').strip():
                break
            trailing += last.across * last.font.width(code) / 1000 * last.tf
        return inked[0].x, last.x + last.width - trailing

    def replace(self, wrong, right, only=None):
        """Every 'wrong' on this page becomes 'right'. Returns how many were changed."""
        done, start = 0, 0
        wrong, right = (re.sub(r'\s+', ' ', ''.join(SAME.get(c, c) for c in s)) for s in (wrong, right))
        while True:
            text, where = self.text()
            at = text.find(wrong, start)
            if at < 0:
                return done
            if only is None or only(text, at):
                self.change(text, where, at, wrong, right)
                done += 1
            start = at + len(right)

    def change(self, text, where, at, wrong, right):
        steps = [s for s in difflib.SequenceMatcher(None, wrong, right, autojunk=False).get_opcodes() if s[0] != 'equal']
        jobs = []
        for _, a, b, c, d in reversed(steps):
            old = [w for w in where[at + a:at + b]]
            if any(w is None for w in old):
                raise CannotFix('it runs across two lines')
            if old:
                run, first = old[0]
                if any(w[0] is not run for w in old):
                    # Give the new letters to the first run; the others only lose theirs.
                    parts = {}
                    for r, n in old:
                        parts.setdefault(id(r), (r, []))[1].append(n)
                    parts = list(parts.values())
                    for r, ns in reversed(parts[1:]):
                        jobs.append((r, ns[0], ns[-1] + 1, ''))
                    jobs.append((run, first, parts[0][1][-1] + 1, right[c:d]))
                    continue
                jobs.append((run, first, old[-1][1] + 1, right[c:d]))
            else:
                before = where[at + a - 1] if at + a else None
                if before is None:
                    after = where[at + a]
                    if after is None:
                        raise CannotFix('there is no text beside it')
                    jobs.append((after[0], after[1], after[1], right[c:d]))
                else:
                    jobs.append((before[0], before[1] + 1, before[1] + 1, right[c:d]))
        # Everything is checked before anything is changed.
        ready = []
        for run, a, b, new in jobs:
            codes = [run.font.code(char) if char != '’' else run.font.code('’') or run.font.code("'") for char in new]
            if None in codes:
                missing = new[codes.index(None)]
                raise CannotFix(f'“{missing}” is not in this PDF’s {run.font.base}')
            ready.append((run, a, b, codes))
        lines, seen = [], set()
        for run, *_ in ready:
            line = self.line_of(run)
            if id(line[0]) not in seen:
                seen.add(id(line[0]))
                lines.append((line, self.edges(line), self.shape(line)))
        widths = {id(r): r.width for line, _, _ in lines for r in line}
        backup = [(r, [list(c) for c in r.chars], list(r.matrix)) for line, _, _ in lines for r in line]
        for run, a, b, codes in ready:
            kern = run.chars[b - 1][1] if b > a else 0.0
            new = [[c, 0.0] for c in codes]
            if new and b > a:
                new[-1][1] = kern
            run.chars[a:b] = new
        try:
            for line, edges, shape in lines:
                self.settle(line, edges, shape, widths)
        except CannotFix:
            for r, chars, matrix in backup:
                r.chars, r.matrix = chars, matrix
            raise
        for line, _, _ in lines:
            for r in line:
                r.changed = True
        self.changed = True

    def shape(self, line):
        """How the line is set: 'left', 'center', 'right', or 'full' (both edges are shared)."""
        left, right = self.edges(line)
        others, seen = [], set()
        for r in self.runs:
            if id(r) in seen:
                continue
            group = self.line_of(r)
            seen.update(id(g) for g in group)
            others.append(self.edges(group))
        self.limit = max([e[1] for e in others if sum(abs(e[1] - o[1]) < 3 for o in others) > 1] or [right])
        lefts = sum(abs(e[0] - left) < 1 for e in others)
        rights = sum(abs(e[1] - right) < 1 for e in others)
        middle = sum(abs(sum(e) - left - right) < 2 and abs(e[0] - left) > 3 for e in others)
        if lefts > 2 and rights > 2:
            return 'full'
        if middle > max(lefts, rights) - 1 and middle:
            return 'center'
        if rights > lefts and rights > 1:
            return 'right'
        return 'left'

    def settle(self, line, edges, shape, widths):
        """Move the line's runs so the letters still meet, and it stays where it was set."""
        moved = 0.0
        for r in line:
            self.slide(r, moved)
            moved += r.width - widths[id(r)]
        left, right = edges
        if shape == 'center':
            for r in line:
                self.slide(r, -moved / 2)
        elif shape == 'right':
            for r in line:
                self.slide(r, -moved)
        beside = [r.x for r in self.runs if r not in line and abs(r.y - line[0].y) < 1 and r.x > right]
        limit = min([max(self.limit, right)] + [x - 3 for x in beside])
        if shape == 'full' and moved or (shape == 'left' and right + moved > limit + 0.5):
            target = right if shape == 'full' else limit
            factor = (target - left) / (right + moved - left)
            if shape == 'full' and abs(factor - 1) > SQUEEZE and moved < 0:
                return          # simply shorter
            if abs(factor - 1) > SQUEEZE:
                raise CannotFix('the line has no room for it')
            for r in line:
                r.matrix[4] = (left + (r.x - left) * factor - r.scale[4]) / r.scale[0]
                r.matrix[0] *= factor

    @staticmethod
    def slide(run, by):
        run.matrix[4] += by / run.scale[0]

    def save(self):
        if not self.changed:
            return
        # Text can follow on from the run before it, so a whole BT...ET is placed anew together.
        blocks = {run.block for run in self.runs if run.changed}
        number = lambda v: int(v) if v % 1 == 0 else round(v, 5)
        new = {}
        for run in self.runs:
            if run.block not in blocks:
                continue
            items, part = ([number(run.lead)] if run.lead else []), b''
            for code, kern in run.chars:
                part += code.to_bytes(run.font.bytes, 'big')
                if kern:
                    items += [pikepdf.String(part), number(kern)]
                    part = b''
            if part:
                items.append(pikepdf.String(part))
            place = lambda m: pikepdf.ContentStreamInstruction([number(v) for v in m], pikepdf.Operator('Tm'))
            show = ([items[0]], 'Tj') if len(items) == 1 else ([pikepdf.Array(items)], 'TJ')
            new[run.show] = [pikepdf.ContentStreamInstruction(show[0], pikepdf.Operator(show[1]))]
            before = next(i for i in range(run.show - 1, -1, -1) if str(self.ops[i].operator) in (
                'Tm', 'Td', 'TD', 'T*', 'Tj', 'TJ', 'BT'))
            if str(self.ops[before].operator) == 'Tm':  # two in a row read as a gap to some programs
                new[before] = [place(run.matrix)]
            else:
                new[run.show].insert(0, place(run.matrix))
            after = next((str(op.operator) for op in self.ops[run.show + 1:] if str(op.operator) in (
                'Tm', 'Td', 'TD', 'T*', 'Tj', 'TJ', 'ET')), 'ET')
            if after in ('Td', 'TD', 'T*'):
                new[run.show].append(place(run.line))  # what they are measured from
        self.ops = [o for i, op in enumerate(self.ops) for o in new.get(i, [op])]
        self.page.obj.Contents = self.pdf.make_stream(pikepdf.unparse_content_stream(self.ops))


def fix(source, target, corrections):
    """Make each (wrong, right) in the PDF `source` and save it as `target`, if any could be made.

    Returns (made, not made), as [(wrong, right, how many)] and [(wrong, right, reason)].
    """
    made, missed = [], []
    with pikepdf.open(source) as pdf:
        pages = [Page(pdf, page) for page in pdf.pages]
        for wrong, right in corrections:
            count, reason = 0, None
            for page in pages:
                try:
                    count += page.replace(wrong, right)
                except CannotFix as e:
                    reason = str(e)
            if count:
                made.append((wrong, right, count))
            if reason or not count:
                missed.append((wrong, right, reason or 'not found as plain text in the PDF'))
        for page in pages:
            page.save()
        if made:
            pdf.save(target)
    return made, missed
