"""参考文献单独处理:从送给引擎的 PDF 里拿掉,逐条翻译,再排回每条原文的位置,保证和英文版一样逐条分行。"""
import json
import logging
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

log = logging.getLogger("refs")
SUPER = str.maketrans("0123456789-−–+n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁻⁻⁺ⁿ")
ITALIC = re.compile(r"ital|obl", re.I)


@dataclass
class Line:
    page: int
    col: int
    x0: float
    x1: float
    y: float      # 基线
    size: float
    text: str     # 斜体用 <i></i> 标出

    @property
    def plain(self):
        return re.sub(r"</?i>", "", self.text)


@dataclass
class Entry:
    number: int
    lines: list = field(default_factory=list)

    @property
    def text(self):
        out = ""
        for line in self.lines:
            t = line.text.strip()
            if not out:
                out = t
            elif re.search(r"[a-z]-(</i>)?$", out) and re.match(r"(<i>)?[a-z]", t):
                out = re.sub(r"-(</i>)?$", r"\1", out) + t  # 行末断词
            elif re.search(r"(https?:|doi)\S*[/.\-_]$", out):
                out += t
            else:
                out += " " + t
        return re.sub(r"</i>(\s*)<i>", r"\1", re.sub(r"^\s*\[\d+\]\s*", "", out)).strip()

    def segments(self):
        """同一页同一栏的连续行是一段;跨栏、跨页的条目有多段。"""
        segs = []
        for line in self.lines:
            if segs and (segs[-1][0].page, segs[-1][0].col) == (line.page, line.col):
                segs[-1].append(line)
            else:
                segs.append([line])
        return segs


def page_lines(page):
    width, raw = page.rect.width, []
    for block in page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE)["blocks"]:
        for l in block.get("lines", []):
            spans = [s for s in l["spans"] if s["text"]]
            if abs(l["dir"][1]) > 0.01 or not "".join(s["text"] for s in spans).strip():
                continue
            main = max(spans, key=lambda s: len(s["text"].strip()) * s["size"])
            text = ""
            for s in spans:
                t = s["text"]
                if s["flags"] & 1 and s["size"] < 0.85 * main["size"]:
                    t = t.translate(SUPER) if re.fullmatch(r"\s*[\d\-−–+n]+\s*", t) else t
                text += f"<i>{t}</i>" if ITALIC.search(s["font"]) or s["flags"] & 2 else t
            col = 0 if (l["bbox"][0] + l["bbox"][2]) / 2 < width / 2 or l["bbox"][2] - l["bbox"][0] > 0.6 * width else 1
            raw.append(Line(page.number, col, l["bbox"][0], l["bbox"][2], main["origin"][1], main["size"], text))
    raw.sort(key=lambda l: (l.col, l.y, l.x0))
    lines = []  # 编号和正文、行内上下标常被分成几个碎片,按基线合并
    for l in raw:
        p = lines[-1] if lines else None
        if p and p.col == l.col and abs(p.y - l.y) < 0.45 * max(p.size, l.size):
            a, b = (p, l) if p.x0 <= l.x0 else (l, p)
            big = p if p.x1 - p.x0 >= l.x1 - l.x0 else l
            lines[-1] = Line(p.page, p.col, a.x0, max(a.x1, b.x1), big.y, big.size,
                             a.text + (" " if b.x0 - a.x1 > 0.15 * big.size else "") + b.text)
        else:
            lines.append(l)
    return lines


def find(doc):
    """返回所有 [1] [2] ... 形式的参考文献条目;识别不可靠时返回空,交给引擎处理。"""
    lines = [l for p in doc if not p.rotation for l in page_lines(p)]
    heads = [i for i, l in enumerate(lines)
             if re.fullmatch(r"([IVX\d]+\.)?references?[:.]?", re.sub(r"\s", "", l.plain), re.I)]
    result = []
    for h, start in enumerate(heads):
        stop = heads[h + 1] if h + 1 < len(heads) else len(lines)
        entries, orphans = [], []
        for l in lines[start + 1:stop]:
            m = re.match(r"\s*\[(\d+)\]", l.plain)
            last = entries[-1].lines[-1] if entries else None
            same_size = last and abs(l.size - last.size) < 0.12 * last.size
            if m and int(m[1]) == len(entries) + 1 and (not last or same_size):
                # 换栏后、下一条之前紧挨着的行,是上一条的后半截
                tail, below = [], l
                for o in reversed(orphans):
                    if (o.page, o.col) != (l.page, l.col) or not 0 < below.y - o.y < 1.9 * l.size \
                            or abs(o.size - l.size) > 0.12 * l.size or o.x0 < l.x0 - 2:
                        break
                    tail.insert(0, o)
                    below = o
                if entries and (last.page, last.col) != (l.page, l.col):
                    entries[-1].lines += tail
                entries.append(Entry(int(m[1]), [l]))
                orphans = []
            elif last and not orphans and same_size and (l.page, l.col) == (last.page, last.col) \
                    and 0 < l.y - last.y < 1.9 * last.size and l.x0 >= entries[-1].segments()[-1][0].x0 - 2:
                entries[-1].lines.append(l)
            else:
                orphans.append(l)
        if len(entries) >= 3 and max(len(e.lines) for e in entries) <= 12:
            result += entries
    return result


def seg_rect(seg):
    return pymupdf.Rect(min(l.x0 for l in seg) - 1, seg[0].y - 0.95 * seg[0].size,
                        max(l.x1 for l in seg) + 1, seg[-1].y + 0.35 * seg[-1].size)


def erase(path, entries):
    """从送给引擎的 PDF 里去掉参考文献。"""
    doc = pymupdf.open(path)
    pages = set()
    for e in entries:
        for l in e.lines:
            doc[l.page].add_redact_annot(pymupdf.Rect(l.x0 - 1, l.y - 0.5 * l.size, l.x1 + 1, l.y - 0.05 * l.size), fill=False)
            pages.add(l.page)
    for n in pages:
        doc[n].apply_redactions(images=0, graphics=0, text=0)
    data = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    Path(path).write_bytes(data)


def only_refs(pdf, entries):
    """原文的副本,只留下参考文献,用来补回左边的英文页。"""
    doc = pymupdf.open(pdf)
    for n in {l.page for e in entries for l in e.lines}:
        page = doc[n]
        rects = [seg_rect(s) for e in entries for s in e.segments() if s[0].page == n]
        box = page.rect
        ys = sorted({box.y0, box.y1, *(r.y0 for r in rects), *(r.y1 for r in rects)})
        for y0, y1 in zip(ys, ys[1:]):
            x = box.x0
            for r in sorted((r for r in rects if r.y0 < y1 and r.y1 > y0), key=lambda r: r.x0) + [None]:
                right = r.x0 if r else box.x1
                gap = pymupdf.Rect(x + 0.5, y0 + 1.5, right - 0.5, y1 - 1.5)
                if not gap.is_empty and gap.width > 0 and gap.height > 0:
                    page.add_redact_annot(gap, fill=False)
                x = max(x, r.x1) if r else x
        page.apply_redactions(images=1, graphics=2, text=0)
        for a in list(page.annots() or []):
            page.delete_annot(a)
    return doc


def translate(entries, url, key, model, system, language, timeout=600):
    """返回 {序号: 译文};失败的条目保留英文。"""
    chinese = language == "Simplified Chinese"
    prompt = (system + "\n\nTranslate each bibliography entry in the JSON object below into " + language + ". "
              "Return only a JSON object with the same keys. Translate the paper title, and dates and volume/issue/page "
              "wording" + (" (e.g. 第 44 卷，第 12 期，第 3253–3263 页，2009 年 12 月)" if chinese else "") + ". Keep person names, URLs, DOIs, numbers "
              "and abbreviations unchanged, " + ("translate \"et al.\" as 等" if chinese else "keep \"et al.\"") + ", keep journal and conference names in English "
              "exactly as written, and keep the <i></i> tags around them.\n\n")

    def one(batch):
        body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt + json.dumps(
            {str(i): entries[i].text for i in batch}, ensure_ascii=False, indent=1)}]}).encode()
        req = urllib.request.Request(url.rstrip("/") + "/chat/completions", body, {
            "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                text = json.load(r)["choices"][0]["message"]["content"]
            got = json.loads(text[text.index("{"):text.rindex("}") + 1])
            return {i: got[str(i)].strip() for i in batch if isinstance(got.get(str(i)), str) and got[str(i)].strip()}
        except Exception:
            log.exception("reference batch failed, keeping English")
            return {}

    batches = [range(i, min(i + 12, len(entries))) for i in range(0, len(entries), 12)]
    out = {}
    with ThreadPoolExecutor(4) as pool:
        for part in pool.map(one, batches):
            out.update(part)
    return out


class Typesetter:
    def __init__(self, lang):
        path = Path.home() / ".cache/babeldoc/fonts/SourceHanSerifCN-Regular.ttf"
        self.main = pymupdf.Font(fontfile=str(path)) if path.exists() else pymupdf.Font("china-s")
        self.italic = pymupdf.Font("tiit")
        self.other = pymupdf.Font("tiro")
        if not lang.startswith("zh"):  # 西文译文用西文字体
            self.main, self.other = self.other, self.main

    def font(self, ch, italic):
        if italic and ord(ch) < 0x250 and self.italic.has_glyph(ord(ch)):
            return self.italic
        if not self.main.has_glyph(ord(ch)) and self.other.has_glyph(ord(ch)):
            return self.other
        return self.main

    def tokens(self, text):
        """拆成不可再断开的小段 [(字符, 是否斜体), ...]。"""
        chars, italic = [], False
        for part in re.split(r"(</?i>)", text):
            if part in ("<i>", "</i>"):
                italic = part == "<i>"
            else:
                chars += [(c, italic) for c in re.sub(r"\s+", " ", part)]
        out = []
        for c in chars:
            prev = out[-1][-1][0] if out else ""
            wide, pwide = ord(c[0]) > 0x2E7F, bool(prev) and ord(prev) > 0x2E7F
            glue = prev and prev != " " and c[0] != " " and (
                c[0] in "，。、；：？！）】》”’,.;:)]" or prev in "（【《“‘([" or (
                    not wide and not pwide and not (prev in "/-_" and c[0] != "/" and len(out[-1]) > 3
                                                    and "".join(k for k, _ in out[-1][-2:]) != "//")))
            if glue:
                out[-1].append(c)
            else:
                out.append([c])
        return out

    def layout(self, tokens, size, widths):
        """widths(k) 给出第 k 行的宽度。"""
        lines, x = [[]], 0
        for t in tokens:
            w = sum(self.font(c, i).text_length(c, size) for c, i in t)
            hang = self.main.text_length(t[-1][0], size) / 2 if t[-1][0] in "，。、；：" else 0
            if lines[-1] and x + w - hang > widths(len(lines) - 1) and t[0][0] != " ":
                lines.append([])
                x = 0
            if t[0][0] == " " and not lines[-1]:
                continue
            lines[-1] += t
            x += w
        return lines

    def draw(self, pages, entry, text, right):
        segs = entry.segments()
        slots = []  # 每一行译文的位置:(页, x, 基线, 宽)
        first = segs[0][0]
        label = f"[{entry.number}]"
        for size in [first.size * k for k in (0.97, 0.92, 0.87, 0.82, 0.77, 0.7, 0.6, 0.5)]:
            slots = []
            for n, seg in enumerate(segs):
                body = min((l.x0 for l in seg[1:] if not re.match(r"\s*\[\d+\]", l.plain)), default=None) if n == 0 else min(l.x0 for l in seg)
                lab = self.main.text_length(label + " ", size)
                edge = right[(seg[0].page, seg[0].col)]
                pitch = (seg[-1].y - seg[0].y) / (len(seg) - 1) if len(seg) > 1 else 1.15 * first.size
                step = min(pitch, max(1.15 * size, pitch * size / first.size))
                count = int((seg[-1].y - seg[0].y) / step + 0.05) + 1
                for k in range(count):
                    x = body if body is not None else seg[0].x0
                    if n == 0 and k == 0:
                        x = max(x, seg[0].x0 + lab)
                    slots.append((seg[0].page, x, seg[0].y + k * step, edge - x))
            lines = self.layout(self.tokens(text), size, lambda k: slots[min(k, len(slots) - 1)][3])
            if len(lines) <= len(slots):
                break
        else:
            log.warning("reference %s does not fit", label)
        writers = {}
        def put(page, x, y, run):
            tw = writers.setdefault(page, pymupdf.TextWriter(pages[page].rect))
            i = 0
            while i < len(run):
                f, j = self.font(*run[i]), i
                while j < len(run) and self.font(*run[j]) is f:
                    j += 1
                s = "".join(c for c, _ in run[i:j])
                tw.append((x, y), s, font=f, fontsize=size)
                x += f.text_length(s, size)
                i = j
        put(first.page, first.x0, first.y, [(c, False) for c in label])
        for line, (page, x, y, _) in zip(lines, slots):
            put(page, x, y, line)
        for n, tw in writers.items():
            tw.write_text(pages[n])


def selected(pages, total):
    if not pages:
        return set(range(total))
    out = set()
    for part in pages.split(","):
        a, dash, b = part.strip().partition("-")
        out |= set(range(int(a or 1) - 1, int(b or total) if dash else int(a)))
    return out


def put_back(dual, pdf, entries, translated, target, pages=None, lang="zh-CN"):
    """把英文补回左页,译文排到右页。"""
    out, original = pymupdf.open(dual), only_refs(pdf, entries)
    if len(out) != len(original):
        raise ValueError("page count differs")
    chosen = selected(pages, len(original))
    used = {l.page for e in entries for l in e.lines}
    right = {}
    for e in entries:
        for l in e.lines:
            right[l.page, l.col] = max(right.get((l.page, l.col), 0), l.x1)
    sheet = pymupdf.open()
    for p in original:
        sheet.new_page(width=p.rect.width, height=p.rect.height)
    blank = [sheet[n] for n in range(len(sheet))]  # 新增页面会让之前拿到的页面对象失效
    setter = Typesetter(lang)
    for i, e in enumerate(entries):
        if e.lines[0].page in chosen:
            setter.draw(blank, e, translated.get(i, e.text), right)
    sheet.subset_fonts()
    for n in used:
        page, w, h = out[n], original[n].rect.width, original[n].rect.height
        if abs(page.rect.width - 2 * w) > 2:
            raise ValueError("unexpected page size")
        left, r = pymupdf.Rect(0, 0, w, h), pymupdf.Rect(w, 0, 2 * w, h)
        page.show_pdf_page(left, original, n)
        page.show_pdf_page(r, sheet if n in chosen else original, n)
    out.save(target, garbage=3, deflate=True)
