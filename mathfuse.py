"""翻译前预处理:把行内公式(带下标的变量、上划线、行内分式)各自合成一个字形。

排版引擎移动文字时不会移动上划线和分数线,也会把 CK_REF 拆成两行。
合成之后每个公式是一个整体(线条也画在字形里),引擎只能整体搬动。页面外观不变。
任何一页只要解析结果对不上就保持原样,不会损坏内容。
"""
import io
import logging
import re
from dataclasses import dataclass, field

import freetype
import pymupdf
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.ttGlyphPen import TTGlyphPen

log = logging.getLogger(__name__)
UPM = 2000
FONT_NAME = "ZTFuseMath"  # 名字含 Math,引擎据此认作公式字体
RES_NAME = "ZTFuse"
MATHY = re.compile(r"ital|obli|slant|mi\d*$|cmmi|cmsy|rtxmi|txsy|math|symbol|-i$|,i", re.I)

TOKEN = re.compile(
    rb"(?P<ws>[\x00\t\n\x0c\r ]+)|(?P<com>%[^\r\n]*)|(?P<dict><<|>>)"
    rb"|(?P<hex><[0-9A-Fa-f\s]*>)|(?P<str>\()|(?P<arr>[\[\]])|(?P<name>/[^\x00\t\n\x0c\r ()<>\[\]{}/%]*)"
    rb"|(?P<num>[+-]?(?:\d+\.?\d*|\.\d+)(?![^\x00\t\n\x0c\r ()<>\[\]{}/%]))"
    rb"|(?P<op>[^\x00\t\n\x0c\r ()<>\[\]{}/%]+)")
ESC = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}


class Unsupported(Exception):
    pass


def mul(a, b):
    return (a[0]*b[0]+a[1]*b[2], a[0]*b[1]+a[1]*b[3], a[2]*b[0]+a[3]*b[2], a[2]*b[1]+a[3]*b[3],
            a[4]*b[0]+a[5]*b[2]+b[4], a[4]*b[1]+a[5]*b[3]+b[5])


def inv(m):
    d = m[0]*m[3]-m[1]*m[2]
    if abs(d) < 1e-12:
        raise Unsupported("singular matrix")
    a, b, c, e = m[3]/d, -m[1]/d, -m[2]/d, m[0]/d
    return (a, b, c, e, -(m[4]*a+m[5]*c), -(m[4]*b+m[5]*e))


def apply(m, x, y):
    return m[0]*x+m[2]*y+m[4], m[1]*x+m[3]*y+m[5]


def read_string(data, i):
    out, depth = bytearray(), 1
    while depth:
        c = data[i:i+1]
        if not c:
            raise Unsupported("unterminated string")
        i += 1
        if c == b"\\":
            n = data[i:i+1]
            if n in ESC:
                out += ESC[n]
                i += 1
            elif m := re.compile(rb"[0-7]{1,3}").match(data, i):
                out.append(int(m[0], 8) & 255)
                i = m.end()
            elif n in b"\r\n":
                i += 2 if data[i:i+2] == b"\r\n" else 1
            else:
                out += n
                i += 1
            continue
        depth += (c == b"(") - (c == b")")
        if depth:
            out += c
    return bytes(out), i


def operations(data):
    """产出 (操作符, 操作数, 起点, 终点)。"""
    i, stack, arrays, start, depth = 0, [], [], None, 0
    while i < len(data):
        m = TOKEN.match(data, i)
        if not m:
            raise Unsupported("token")
        kind, begin, i = m.lastgroup, i, m.end()
        if kind in ("ws", "com"):
            continue
        if start is None:
            start = begin
        if kind == "op" and m[0] not in (b"true", b"false", b"null"):
            if m[0] == b"BI":
                end = re.compile(rb"[\s]EI(?=[\s]|$)").search(data, i)
                if not end:
                    raise Unsupported("inline image")
                i = end.end()
            yield m[0], stack, start, i
            stack, arrays, start = [], [], None
            continue
        if kind == "str":
            value, i = read_string(data, i)
        elif kind == "hex":
            h = re.sub(rb"\s", b"", m[0][1:-1])
            value = bytes.fromhex((h + b"0" * (len(h) % 2)).decode())
        elif kind == "num":
            value = float(m[0])
        elif kind == "name":
            value = m[0].decode("latin1")
        elif kind == "arr":
            if m[0] == b"[":
                arrays.append(stack)
                stack = []
                continue
            if not arrays:
                raise Unsupported("array")
            value, stack = stack, arrays.pop()
        else:
            value = m[0]
        stack.append(value)


class Font:
    def __init__(self, doc, info):
        self.xref, self.name = info[0], info[3].split("+")[-1]
        self.mathy = bool(MATHY.search(self.name))
        self.wide = info[2] == "Type0"
        self.ok = info[2] in ("Type1", "TrueType", "MMType1", "Type0")
        self.widths, self.default = {}, 0.0
        self.face = None
        if self.wide:
            if doc.xref_get_key(self.xref, "Encoding")[1] != "/Identity-H":
                self.ok = False
                return
            sub = int(re.search(r"(\d+) 0 R", doc.xref_get_key(self.xref, "DescendantFonts")[1])[1])
            if doc.xref_get_key(self.xref, "DescendantFonts")[0] == "xref":
                sub = int(re.search(r"(\d+) 0 R", doc.xref_object(sub))[1])
            dw = doc.xref_get_key(sub, "DW")
            self.default = float(dw[1]) if dw[0] in ("int", "float") else 1000.0
            self._wide_widths(self._array(doc, sub, "W"))
        else:
            first = doc.xref_get_key(self.xref, "FirstChar")
            arr = self._array(doc, self.xref, "Widths")
            if first[0] != "int" or not arr:
                self.ok = False
                return
            self.widths = {int(first[1])+i: float(w) for i, w in enumerate(arr.strip("[] \n").split())}
        buffer = doc.extract_font(self.xref)[3]
        if not buffer:
            self.ok = False
            return
        try:
            self.face = freetype.Face(io.BytesIO(buffer))
        except freetype.FT_Exception:
            self.ok = False

    @staticmethod
    def _array(doc, xref, key):
        kind, value = doc.xref_get_key(xref, key)
        if kind == "xref":
            value = doc.xref_object(int(value.split()[0]))
        return "" if kind == "null" else value

    def _wide_widths(self, text):
        t = re.findall(r"\[|\]|[-\d.]+", text)[1:-1]
        i = 0
        while i < len(t):
            if t[i+1] == "[":
                j = t.index("]", i)
                for k, w in enumerate(t[i+2:j]):
                    self.widths[int(t[i])+k] = float(w)
                i = j+1
            else:
                for c in range(int(t[i]), int(t[i+1])+1):
                    self.widths[c] = float(t[i+2])
                i += 3

    def codes(self, s):
        return [s[i]*256+s[i+1] for i in range(0, len(s)-1, 2)] if self.wide else list(s)

    def encode(self, codes):
        return b"".join(c.to_bytes(2 if self.wide else 1, "big") for c in codes)

    def width(self, code):
        return self.widths.get(code, self.default) / 1000

    def outline(self, gid, pen, m):
        """把字形轮廓按矩阵 m(em 坐标 -> 目标坐标)画进 pen。"""
        self.face.load_glyph(gid, freetype.FT_LOAD_NO_SCALE | freetype.FT_LOAD_NO_BITMAP)
        k = 1 / self.face.units_per_EM
        def p(v):
            return apply(m, v.x*k, v.y*k)
        state = {"open": False}
        def move(a, _):
            if state["open"]:
                pen.closePath()
            state["open"] = True
            pen.moveTo(p(a))
        self.face.glyph.outline.decompose(
            None, move_to=move, line_to=lambda a, _: pen.lineTo(p(a)),
            conic_to=lambda a, b, _: pen.qCurveTo(p(a), p(b)),
            cubic_to=lambda a, b, c, _: pen.curveTo(p(a), p(b), p(c)))
        if state["open"]:
            pen.closePath()


@dataclass(eq=False)
class Glyph:
    op: int
    item: int      # TJ 数组里的第几个字符串
    pos: int       # 字符串里的第几个字
    code: int
    font: Font
    trm: tuple     # em -> 页面坐标
    adv: float     # 页面坐标里的前进宽度
    size: float    # 页面上的实际字号
    char: str = ""
    gid: int = 0

    @property
    def x(self): return self.trm[4]
    @property
    def y(self): return self.trm[5]
    @property
    def end(self): return self.x + self.adv


@dataclass
class Rule:
    op: int
    x0: float
    x1: float
    y: float
    w: float


@dataclass
class Show:
    start: int
    end: int
    items: list
    font: Font
    res: str
    size: float
    tc: float
    tw: float
    glyphs: list = field(default_factory=list)


def interpret(data, fonts):
    ctm, saved, glyphs, shows, rules = (1, 0, 0, 1, 0, 0), [], [], {}, []
    st = dict(font=None, res="", size=0.0, tc=0.0, tw=0.0, th=1.0, tl=0.0, rise=0.0, mode=0, lw=1.0)
    tm = tlm = (1, 0, 0, 1, 0, 0)
    path = []
    for n, (op, a, start, end) in enumerate(operations(data)):
        if op == b"q":
            saved.append((ctm, dict(st)))
        elif op == b"Q":
            if saved:
                ctm, st = saved.pop()
        elif op == b"cm":
            ctm = mul(tuple(a), ctm)
        elif op == b"w":
            st["lw"] = a[0]
        elif op == b"gs":
            pass
        elif op in (b"m", b"l", b"re"):
            path.append((op, a, ctm))
        elif op in (b"c", b"v", b"y", b"h", b"W", b"W*"):
            path.append((op, a, ctm))
        elif op in (b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"n"):
            r = None
            if op == b"S" and [p[0] for p in path] == [b"m", b"l"]:
                (x0, y0), (x1, y1) = apply(ctm, *path[0][1]), apply(ctm, *path[1][1])
                r = (min(x0, x1), max(x0, x1), y0, y1, st["lw"]*abs(ctm[3]))
            elif op in (b"f", b"F", b"f*") and [p[0] for p in path] == [b"re"]:
                x, y, w, h = path[0][1]
                (x0, y0), (x1, y1) = apply(ctm, x, y), apply(ctm, x+w, y+h)
                r = (min(x0, x1), max(x0, x1), (y0+y1)/2, (y0+y1)/2, abs(y1-y0))
            if r and abs(r[2]-r[3]) < 0.05 and r[4] < 1.2 and 2 < r[1]-r[0] < 160:
                rules.append(Rule(n, r[0], r[1], r[2], max(r[4], 0.3)))
                shows[n] = (start, end)
            path = []
        elif op == b"BT":
            tm = tlm = (1, 0, 0, 1, 0, 0)
        elif op == b"Tf":
            st.update(font=fonts.get(a[0][1:]), res=a[0], size=a[1])
        elif op == b"Tc":
            st["tc"] = a[0]
        elif op == b"Tw":
            st["tw"] = a[0]
        elif op == b"Tz":
            st["th"] = a[0]/100
        elif op == b"TL":
            st["tl"] = a[0]
        elif op == b"Ts":
            st["rise"] = a[0]
        elif op == b"Tr":
            st["mode"] = a[0]
        elif op in (b"Td", b"TD"):
            if op == b"TD":
                st["tl"] = -a[1]
            tm = tlm = mul((1, 0, 0, 1, a[0], a[1]), tlm)
        elif op == b"Tm":
            tm = tlm = tuple(a)
        elif op == b"T*":
            tm = tlm = mul((1, 0, 0, 1, 0, -st["tl"]), tlm)
        elif op in (b"Tj", b"TJ", b"'", b'"'):
            if op in (b"'", b'"'):
                if op == b'"':
                    st["tw"], st["tc"] = a[0], a[1]
                tm = tlm = mul((1, 0, 0, 1, 0, -st["tl"]), tlm)
            f = st["font"]
            if f is None or not (f.widths or f.default):
                continue  # 如 IEEE 下载水印的 Helvetica:没有宽度表,不参与合成
            items = a[0] if op == b"TJ" else [a[-1]]
            show = Show(start, end, items, f, st["res"], st["size"], st["tc"], st["tw"])
            for i, it in enumerate(items):
                if isinstance(it, float):
                    tm = mul((1, 0, 0, 1, -it/1000*st["size"]*st["th"], 0), tm)
                    continue
                for j, code in enumerate(f.codes(it)):
                    base = mul(tm, ctm)
                    trm = mul((st["size"]*st["th"], 0, 0, st["size"], 0, st["rise"]), base)
                    tx = (f.width(code)*st["size"] + st["tc"]
                          + (st["tw"] if code == 32 and not f.wide else 0))*st["th"]
                    g = Glyph(n, i, j, code, f, trm, tx*base[0], abs(trm[3]))
                    tm = mul((1, 0, 0, 1, tx, 0), tm)
                    if st["mode"] != 3:
                        glyphs.append(g)
                        if op in (b"Tj", b"TJ"):
                            show.glyphs.append(g)
            shows[n] = show
    return glyphs, shows, rules


def match_trace(page, glyphs):
    """用 MuPDF 的结果核对位置,同时取得每个字的 Unicode 和字形编号。"""
    to_pdf = ~page.transformation_matrix
    table = {}
    for span in page.get_texttrace():
        if span["type"] == 3:
            continue
        for uni, gid, origin, _ in span["chars"]:
            p = pymupdf.Point(origin) * to_pdf
            table.setdefault((round(p.x), round(p.y)), []).append((p.x, p.y, uni, gid))
    missed = 0
    for g in glyphs:
        best = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for c in table.get((round(g.x)+dx, round(g.y)+dy), ()):
                    d = abs(c[0]-g.x)+abs(c[1]-g.y)
                    if d < 0.15 and (best is None or d < best[0]):
                        best = (d, c)
        if best and best[1][3] >= 0:
            g.char, g.gid = chr(best[1][2]) if best[1][2] > 0 else "", best[1][3]
        else:
            missed += 1
    if missed > 0.02*len(glyphs)+2:
        raise Unsupported(f"{missed}/{len(glyphs)} glyph positions differ")


def find_clusters(glyphs, rules):
    good = [g for g in glyphs if g.char and g.font.ok and g.font.face
            and abs(g.trm[1]) < 1e-3 and abs(g.trm[2]) < 1e-3 and g.trm[0] > 0 and g.trm[3] > 0]
    order = {id(g): i for i, g in enumerate(good)}
    owner, clusters = {}, []

    def claim(members, rule=None):
        old = {owner[id(g)] for g in members if id(g) in owner}
        if any(clusters[k][1] for k in old):
            return
        for k in old:
            members = members + [g for g in clusters[k][0] if g not in members]
            clusters[k] = ([], [])
        members = list(dict.fromkeys(members))  # 同一个字只画一次
        members.sort(key=lambda g: order[id(g)])
        span = order[id(members[-1])] - order[id(members[0])]
        if span != len(members)-1:  # 必须在内容流里连续,否则会打乱阅读顺序
            inside = good[order[id(members[0])]:order[id(members[-1])]+1]
            if any(g not in members and g.char.strip() for g in inside):
                return
            members = inside
        for g in members:
            owner[id(g)] = len(clusters)
        clusters.append((members, [rule] if rule else []))

    # 1. 变量 + 下标/上标:斜体或数学字体的短串,后面紧跟更小且错位的字
    i = 0
    while i < len(good):
        b = good[i]
        if not (b.font.mathy and b.char.strip() and (b.char.isalpha() or ord(b.char) > 0x2000)):
            i += 1
            continue
        j = i+1
        while (j < len(good) and good[j].font.mathy and good[j].char.isalpha()
               and abs(good[j].y-b.y) < 0.1 and abs(good[j].size-b.size) < 0.2
               and -1.5 < good[j].x-good[j-1].end < 0.12*b.size):
            j += 1
        k = j
        while (k < len(good) and good[k].size < 0.85*b.size and good[k].char.strip()
               and 0.4 < abs(good[k].y-b.y) < 0.7*b.size
               and -0.8*b.size < good[k].x-good[k-1].end < 0.25*b.size):
            k += 1
        if k > j and j-i <= 4 and k-j <= 8:
            claim(good[i:k])
        i = max(k, j)

    # 2. 上划线和行内分式
    for r in rules:
        near = [g for g in good if abs(g.y-r.y) < 16 and g.char.strip()]
        def covered(g):
            return r.x0-1.2 <= g.x and g.end <= r.x1+1.8
        below = [g for g in near if covered(g) and 0 < r.y-g.y < 1.25*g.size]
        if below:  # 下标比主字低,用主字的字号决定范围
            base = max(g.size for g in below)
            below = [g for g in near if covered(g) and 0 < r.y-g.y < 1.25*base]
        above = [g for g in near if covered(g) and -0.35*g.size < g.y-r.y < 0.75*g.size
                 and g not in below]
        if not below or max(g.size for g in below) > 14:
            continue
        def isolated(row):
            ys = {round(g.y, 1) for g in row if g.size == max(h.size for h in row)}
            return not any(round(g.y, 1) in ys and not covered(g)
                           and r.x0-12 < g.end and g.x < r.x1+12 for g in near)
        cover = lambda row: (max(g.end for g in row)-min(g.x for g in row)) / (r.x1-r.x0)
        if above and isolated(above) and isolated(below) and max(cover(above), cover(below)) > 0.75:
            claim(above+below, r)                      # 分式
        elif cover(below) > 0.7 and r.y-max(g.y for g in below) < 1.1*max(g.size for g in below):
            claim(below, r)                            # 上划线
    # 过长的合成字形无法换行,也超出字体坐标范围
    return [(m, r) for m, r in clusters if m and m[0].size > 0
            and max(g.end for g in m)-min(g.x for g in m) < 12*max(g.size for g in m)
            and max(g.end for g in m)-m[0].x < 14*m[0].size]


class Fuser:
    def __init__(self):
        self.glyphs, self.names, self.text, self.index = {}, [".notdef"], [""], {}
        pen = TTGlyphPen(None)
        self.glyphs[".notdef"], self.metrics = pen.glyph(), {".notdef": (0, 0)}

    def add(self, members, rules):
        """合成一个字形,返回 (编号, 以首字坐标系 em 为单位的宽度)。"""
        back = inv(members[0].trm)
        key = (tuple((g.font.xref, g.gid, *(round(v, 2) for v in mul(g.trm, back))) for g in members),
               tuple(tuple(round(v, 2) for v in (*apply(back, r.x0, r.y), *apply(back, r.x1, r.y))) for r in rules))
        if key in self.index:
            return self.index[key]
        tt = TTGlyphPen(None)
        pen = Cu2QuPen(tt, max_err=0.8)
        scale = (UPM, 0, 0, UPM, 0, 0)
        for g in members:
            g.font.outline(g.gid, pen, mul(mul(g.trm, back), scale))
        for r in rules:
            (x0, y0), (x1, y1) = (apply(mul(back, scale), x, y) for x, y in
                                  ((r.x0, r.y-r.w/2), (r.x1, r.y+r.w/2)))
            pen.moveTo((x0, y0)); pen.lineTo((x0, y1)); pen.lineTo((x1, y1)); pen.lineTo((x1, y0)); pen.closePath()
        gid, name = len(self.names), f"f{len(self.names)}"
        width = max([apply(back, g.end, g.y)[0] for g in members] + [apply(back, r.x1, r.y)[0] for r in rules])
        self.names.append(name)
        self.text.append("".join(g.char for g in members))
        self.glyphs[name] = tt.glyph()
        self.metrics[name] = (round(width*UPM), 0)
        self.index[key] = gid, round(width*UPM)/UPM
        return self.index[key]

    def build(self):
        fb = FontBuilder(UPM, isTTF=True)
        fb.setupGlyphOrder(self.names)
        fb.setupCharacterMap({0xE000+i: n for i, n in enumerate(self.names) if i})
        fb.setupGlyf(self.glyphs)
        glyf = fb.font["glyf"]
        fb.setupHorizontalMetrics({n: (w, getattr(glyf[n], "xMin", 0) or 0) for n, (w, _) in self.metrics.items()})
        fb.setupHorizontalHeader(ascent=int(0.75*UPM), descent=-int(0.25*UPM))
        fb.setupNameTable({"familyName": FONT_NAME, "styleName": "Regular", "psName": FONT_NAME,
                           "fullName": FONT_NAME, "uniqueFontIdentifier": FONT_NAME})
        fb.setupOS2(sTypoAscender=int(0.75*UPM), sTypoDescender=-int(0.25*UPM),
                    usWinAscent=int(0.75*UPM), usWinDescent=int(0.25*UPM))
        fb.setupPost()
        out = io.BytesIO()
        fb.save(out)
        return out.getvalue()


def num(v):
    return (b"%.4f" % v).rstrip(b"0").rstrip(b".") or b"0"


def rewrite(data, shows, clusters, fuser):
    first, member, drop = {}, set(), set()
    for members, rules in clusters:
        if any(not isinstance(shows[g.op], Show) or not any(g is h for h in shows[g.op].glyphs) for g in members):
            continue
        first[id(members[0])] = fuser.add(members, rules)
        member.update(id(g) for g in members)
        drop.update(r.op for r in rules)
    edits = [(*shows[n], None) for n in drop]
    for show in shows.values():
        if isinstance(show, Show) and any(id(g) in member for g in show.glyphs):
            edits.append((show.start, show.end, show))
    out, at = [], 0
    for start, end, show in sorted(edits, key=lambda e: e[0]):
        out.append(data[at:start])
        at = end
        if show is None:
            out.append(b" n ")
            continue
        by = {(g.item, g.pos): g for g in show.glyphs}
        size, parts, codes = show.size, [], []
        def flush_codes():
            if codes:
                parts.append(b"<" + show.font.encode(codes).hex().encode() + b">")
                codes.clear()
        def flush():
            flush_codes()
            if parts:
                out.append(b"[" + b"".join(parts) + b"]TJ ")
                parts.clear()
        out.append(b" ")
        for i, it in enumerate(show.items):
            if isinstance(it, float):
                flush_codes()
                parts.append(num(it) + b" ")
                continue
            for j, code in enumerate(show.font.codes(it)):
                g = by.get((i, j))
                if g is None or id(g) not in member:
                    codes.append(code)
                    continue
                space = show.tw if code == 32 and not show.font.wide else 0
                advance = show.font.width(code) + (show.tc+space)/size
                if id(g) in first:
                    gid, width = first[id(g)]
                    flush()
                    out.append(b"/%s %s Tf 0 Tc 0 Tw [<%04x>%s]TJ %s %s Tf %s Tc %s Tw " % (
                        RES_NAME.encode(), num(size), gid, num(1000*(width-advance)),
                        show.res.encode("latin1"), num(size), num(show.tc), num(show.tw)))
                else:
                    flush_codes()
                    parts.append(num(-1000*advance) + b" ")
        flush()
    out.append(data[at:])
    return b"".join(out)


def set_unicode(doc, page, fuser):
    """让合成字形复制出来仍是原来的文字(如 CKS)。"""
    xref = next(f[0] for f in page.get_fonts(True) if f[4] == RES_NAME)
    rows = [b"<%04x> <%s>" % (i, t.encode("utf-16-be").hex().encode()) for i, t in enumerate(fuser.text) if i and t]
    blocks = [b"%d beginbfchar\n%s\nendbfchar" % (len(rows[i:i+100]), b"\n".join(rows[i:i+100]))
              for i in range(0, len(rows), 100)]
    cmap = (b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            b"/CIDSystemInfo <</Registry(Adobe)/Ordering(UCS)/Supplement 0>> def\n"
            b"/CMapName /Adobe-Identity-UCS def /CMapType 2 def\n"
            b"1 begincodespacerange <0000> <ffff> endcodespacerange\n"
            + b"\n".join(blocks) + b"\nendcmap end end")
    new = doc.get_new_xref()
    doc.update_object(new, "<<>>")
    doc.update_stream(new, cmap)
    doc.xref_set_key(xref, "ToUnicode", f"{new} 0 R")


def fuse(source, target):
    """处理 source,写到 target。返回合成的公式个数(0 表示没有写出文件)。"""
    doc = pymupdf.open(source)
    fuser, fonts, changed, total = Fuser(), {}, [], 0
    for page in doc:
        try:
            if page.rotation:
                raise Unsupported("rotated page")
            table = {}
            for info in page.get_fonts(True):
                if info[-1] == 0:
                    if info[0] not in fonts:
                        fonts[info[0]] = Font(doc, info)
                    table[info[4]] = fonts[info[0]]
            data = page.read_contents()
            glyphs, shows, rules = interpret(data, table)
            match_trace(page, glyphs)
            clusters = find_clusters(glyphs, rules)
            if clusters:
                new = rewrite(data, shows, clusters, fuser)
                changed.append((page.number, new))
                total += len(clusters)
        except Exception as e:  # 这一页保持原样
            log.warning("mathfuse: page %s unchanged: %s: %s", page.number+1, type(e).__name__, e)
    if not changed:
        return 0
    buffer = fuser.build()
    for number, new in changed:
        page = doc[number]
        page.insert_font(fontname=RES_NAME, fontbuffer=buffer)
        xref = doc.get_new_xref()
        doc.update_object(xref, "<<>>")
        doc.update_stream(xref, new)
        page.set_contents(xref)
    set_unicode(doc, doc[changed[0][0]], fuser)
    doc.save(target, garbage=1, deflate=True)
    log.info("mathfuse: %s formulas, %s pages", total, len(changed))
    return total
