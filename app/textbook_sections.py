"""The published section is the unit of knowledge. Request windows never create cards."""
import base64
import io
import re
from pathlib import Path

from .knowledge_workflow import INTEGER, NOTE, STRING, array, record
from .storage import canonical, digest

RECIPE = "textbook-sections-1"
MARKS = record(headings=array(record(kind={"type":"string","enum":["chapter","section","omit"]},
                                    title=STRING, page=INTEGER)))
FRONT = record(contents_pages=array(INTEGER), body_visible={"type":"boolean"},
               numbered_file_page=INTEGER, printed_page=INTEGER)
READ = record(notes={**array(NOTE), "maxItems":1}, skipped=array(record(page=INTEGER,reason=STRING)))
SKIP = re.compile(r"^(?:本章(?:提要|小结|要点)|思考题|习题(?:答案)?|练习|索引|参考文献|index\b|references\b|exercises\b|answers\b)",re.I)


def clean_title(value):
    return " ".join(str(value).encode("utf8","ignore").decode().split())


def meaningful_bookmarks(document):
    entries = [(level, clean_title(title), page) for level,title,page,*_ in document.get_toc()]
    usable = [(level,title,page) for level,title,page in entries
              if 1 <= page <= len(document) and re.search(r"[A-Za-z\u3400-\u9fff]{2}",title)
              and not re.fullmatch(r"(?:page|p|页|第)?[\s\d.～–—\-至页]+|封面|书名页|目录|cover",title,re.I)]
    levels = sorted({level for level,_,_ in usable})
    if not levels or len(usable) < 2:
        return []
    if sum(level==levels[0] for level,_,_ in usable)==1 and len(levels)>1:
        levels = levels[1:]
    result = []
    for level,title,page in usable:
        if level not in levels[:2]:
            continue
        kind = "omit" if SKIP.match(title) else "chapter" if level==levels[0] else "section"
        result.append(dict(kind=kind,title=title,page=page))
    return result if any(m["kind"]=="chapter" for m in result) else []


def make_sections(marks, last, name):
    """Keep a shared boundary page on both sides when the next heading starts mid-page."""
    marked_sections = any(m["kind"]=="section" and "§" in m["title"] for m in marks)
    cleaned = []
    for mark in marks:
        if marked_sections and mark["kind"]=="section" and re.match(r"^\s*[*＊]?\s*\d+[.．]\d+",mark["title"]):
            continue
        title = clean_title(mark["title"])
        n = mark["page"]
        if type(n) is not int or not 1 <= n <= last or not title:
            raise ValueError(f"教材目录含无效标题或起页 {title!r} ({n!r})")
        row = dict(kind=mark["kind"], title=title, page=n)
        if row in cleaned[-2:]:
            continue
        if cleaned and n < cleaned[-1]["page"]:
            raise ValueError(f"教材目录页序倒退：{cleaned[-1]['title']} → {title}，请核对目录")
        cleaned.append(row)
    if not cleaned:
        return [dict(chapter=name, title=name, first=1, last=last)]
    # A short introduction or appendix may enumerate individual definitions
    # below its title. Keep those internal when the book marks main sections with §.
    if marked_sections:
        chapter_name=""
        grouped=[]
        for row in cleaned:
            if row["kind"]=="chapter":
                chapter_name=row["title"]
            if (row["kind"]=="section" and "§" not in row["title"] and
                    re.search(r"附录|appendix|绪论|引言|前言",chapter_name,re.I)):
                continue
            grouped.append(row)
        cleaned=grouped
    sections = []
    chapter = name
    for i,m in enumerate(cleaned):
        next_mark = cleaned[i+1] if i+1<len(cleaned) else None
        if m["kind"]=="omit":
            if (chapter!=name and re.search(r"本章提要|章末小结|本章小结|chapter (?:summary|review)",m["title"],re.I)
                    and not re.search(r"附录|appendix",chapter,re.I)):
                stopping=next((x for x in cleaned[i+1:] if x["kind"]!="omit" or
                               re.search(r"参考文献|索引|答案|references|index|answers",x["title"],re.I)),None)
                end=stopping["page"]-1 if stopping and stopping["page"]>m["page"] else m["page"]
                sections.append(dict(chapter=chapter,title=chapter+" · 章末回顾",first=m["page"],last=end,role="review"))
            continue
        start = m["page"]
        if m["kind"]=="chapter":
            chapter=m["title"]
            if next_mark and next_mark["kind"]=="section":
                continue
        elif i and cleaned[i-1]["kind"]=="chapter":
            start=cleaned[i-1]["page"]
        end=next_mark["page"] if next_mark else last
        sections.append(dict(chapter=chapter,title=m["title"],first=start,last=end))
    for i,s in enumerate(sections):
        s["previous"] = sections[i-1]["title"] if i else ""
        s["next"] = sections[i+1]["title"] if i+1<len(sections) else ""
    return sections


def pdf_pages(path, numbers, vision=True):
    """Read original PDF pages on demand, including scanned figures and formulas."""
    import pymupdf
    from PIL import Image
    blocks = []
    with pymupdf.open(path) as doc:
        for n in numbers:
            page=doc[n-1]
            content=page.get_text(sort=True).encode("utf8","ignore").decode()
            blocks.append({"type":"text","text":f"PDF 第 {n} 页\n{content}"})
            if not vision:
                if len(content.strip())<25:
                    raise ValueError(f"PDF 第 {n} 页是扫描图，请开启原生图像后继续")
                continue
            if len(content.strip())>=80 and not page.get_images() and not re.search(r"[=∫∑∂]|fig(?:ure)?[ .]|图",content,re.I):
                continue
            scale=min(2.3,1500/max(page.rect.width,page.rect.height))
            pix=page.get_pixmap(matrix=pymupdf.Matrix(scale,scale),colorspace=pymupdf.csRGB,alpha=False)
            buf=io.BytesIO()
            Image.frombytes("RGB",(pix.width,pix.height),pix.samples).save(buf,"JPEG",quality=82)
            data=base64.b64encode(buf.getvalue()).decode("ascii")
            blocks.append({"type":"image_url","image_url":{"url":"data:image/jpeg;base64,"+data}})
    return blocks


def overview_pages(path, numbers, vision):
    """Small page previews identify printed contents without reading the book body twice."""
    import pymupdf
    from PIL import Image, ImageDraw
    parts=[]
    with pymupdf.open(path) as doc:
        for group in chunks(numbers,4):
            sheet=Image.new("RGB",(1000,1380),"white") if vision else None
            labels=[]
            for i,n in enumerate(group):
                page=doc[n-1]
                original=page.get_text(sort=True).encode("utf8","ignore").decode()
                labels.append(f"PDF {n}: "+original[:180])
                if sheet:
                    pix=page.get_pixmap(matrix=pymupdf.Matrix(1,1),colorspace=pymupdf.csRGB,alpha=False)
                    thumb=Image.frombytes("RGB",(pix.width,pix.height),pix.samples)
                    thumb.thumbnail((490,650))
                    x=(i%2)*500;y=(i//2)*690
                    sheet.paste(thumb,(x,y+25))
                    ImageDraw.Draw(sheet).text((x+3,y+4),f"PDF {n}",fill="black")
            parts.append({"type":"text","text":"\\n".join(labels)})
            if sheet:
                b=io.BytesIO();sheet.save(b,"JPEG",quality=82)
                parts.append({"type":"image_url","image_url":{"url":"data:image/jpeg;base64,"+base64.b64encode(b.getvalue()).decode()}})
    return parts


def chunks(numbers, width):
    for i in range(0,len(numbers),width):
        yield numbers[i:i+width]


class SectionReader:
    """Shared by interactive ingestion and preparation of course libraries."""
    def __init__(self, package, source, ask, cache, pages, check=lambda:None):
        self.package=Path(package)
        self.source=source
        self.ask=ask
        self.cache=cache
        self.pages=pages
        self.check=check

    def request(self, name, prompt_file, schema, identity, message, validate):
        self.check()
        instructions=(self.package/prompt_file).read_text("utf8")
        key=digest(canonical([RECIPE,self.source["sha"],name,instructions,identity]))
        def generate():
            value=self.ask(name,schema,instructions,message())
            validate(value)
            return value
        result=self.cache(key,generate)
        validate(result)
        return result

    def headings(self, numbers, printed=False):
        mode="印刷目录，以印刷页码定位" if printed else "正文，以标明的 PDF 文件页序定位；请忽略目录中的预告和页眉"
        def validate(result):
            for m in result["headings"]:
                if m["kind"] not in ("chapter","section","omit") or not clean_title(m["title"]) or type(m["page"]) is not int:
                    raise ValueError("目录标题或页码无效")
                if m["page"]<1 or (not printed and m["page"] not in numbers):
                    raise ValueError("目录使用了未经提供的文件页")
        result=self.request("read_book_headings","section_outline.md",MARKS,[numbers,mode],
            lambda:[{"type":"text","text":self.source["name"]+"。"+mode},*self.pages(numbers)],validate)
        return result["headings"]

    def printed_contents(self, path, total, vision):
        toc=[]
        for batch in chunks(list(range(1,total+1)),8):
            def validate(value):
                if not set(value["contents_pages"])<=set(batch):
                    raise ValueError("目录定位引用了缩览范围之外的页")
                n=value["numbered_file_page"];printed=value["printed_page"]
                if type(n) is not int or type(printed) is not int or (n and (n not in batch or not 1<=printed<=total)):
                    raise ValueError("正文印刷页码定位无效")
            located=self.request("locate_printed_contents","section_outline.md",FRONT,batch,
                lambda:[{"type":"text","text":"辨认这一批缩览里真正列出章、节、页码的目录页，填写其 PDF 页序 contents_pages；看到正文即设 body_visible=true。只在正文能辨认阿拉伯数字印刷页码时填对应的 PDF 页序及印刷页码，不清楚时两个数都填 0。不要从页序推测印刷页码。"},*overview_pages(path,batch,vision)],validate)
            toc.extend(located["contents_pages"])
            # Prefaces and title pages can look like prose. Confirm a numbered
            # body page before deciding that the book has no printed contents.
            if located["body_visible"] and located["numbered_file_page"]:
                if not toc:return None
                if sorted(set(toc))!=list(range(min(toc),max(toc)+1)):return None
                offset=located["numbered_file_page"]-located["printed_page"]
                return min(toc),max(toc),offset
        return None

    def outline(self, total, path=None, contents=None, vision=True):
        if not contents and path and Path(path).suffix.lower()==".pdf":
            import pymupdf
            with pymupdf.open(path) as doc:
                bookmarks=meaningful_bookmarks(doc)
            if bookmarks:
                return make_sections(bookmarks,total,self.source["name"])
            contents=self.printed_contents(path,total,vision)
        if contents:
            lo,hi,offset=contents
            marks=[]
            for batch in chunks(list(range(lo,hi+1)),2):
                marks.extend({**m,"page":m["page"]+offset} for m in self.headings(batch,True))
            if not marks or not any(m["kind"]=="chapter" for m in marks):
                raise ValueError("未能在印刷目录辨认章节")
            return make_sections(marks,total,self.source["name"])
        marks=[]
        for batch in chunks(list(range(1,total+1)),8):
            marks.extend(self.headings(batch))
        return make_sections(marks,total,self.source["name"])

    @staticmethod
    def validate_part(result, pages):
        # A long section's other windows are outside this receipt. An explicit
        # "not supplied in this batch" for one of them is not a skipped source page.
        result["skipped"]=[s for s in result["skipped"] if s["page"] in pages or
                           not re.search(r"未提供|未给出|不在本批|非本批|不属于本批",s.get("reason",""))]
        notes=result["notes"]
        if not isinstance(notes,list) or len(notes)>1:
            raise ValueError("一节只允许一个完整说明")
        addressed=set()
        for n in notes:
            if not all(isinstance(n.get(k),str) and n[k].strip() for k in ("title","summary","knowledge","domain")):
                raise ValueError("本节缺少标题、简介或正文")
            if not n["terms"] or not n["parts"]:
                raise ValueError("本节应有检索词和带原页的讲解")
            cited=set(n["pages"])
            for part in n["parts"]:
                direct=part["pages"]
                if (not part["heading"].strip() or not part["explanation"].strip() or not direct
                        or any(type(page) is not int or page not in pages for page in direct)):
                    raise ValueError("讲解段没有相应原页")
                cited.update(direct)
            # Some providers list only the overview pages at the top. Keep the
            # exact in-window pages independently cited by the explanatory parts.
            if any(type(page) is not int or page not in pages for page in cited):
                raise ValueError("本节引用了本批以外的原页")
            n["pages"]=sorted(cited)
            addressed.update(cited)
        for skip in result["skipped"]:
            if not skip["reason"].strip():raise ValueError("未注明跳页原因")
            addressed.add(skip["page"])
        if not addressed.issubset(pages) or (not notes and addressed != set(pages)):
            raise ValueError("原页处理回执与所给页段不一致")
        if not notes and any(re.search(r"(?:本页|原页图像|本批图像|扫描图)(?:本身)?(?:缺失|不可见|模糊到无法辨认)|未收到(?:任何)?(?:原页|图像)",s["reason"]) for s in result["skipped"]):
            raise ValueError("模型未能辨认本节原页，已保留可接续进度")

    def read(self, unit):
        numbers=list(range(unit["first"],unit["last"]+1))
        context={"file":self.source["name"],**unit}
        inputs=[]
        for group in chunks(numbers,8):
            def message():
                info=canonical({**context,"本次原页":group})
                return [{"type":"text","text":info+("\n本条是章末回顾。概括本章各节如何衔接和习题强调的适用条件，题目不逐题摘录、解答或另建知识。" if unit.get("role")=="review" else "")+"\nnotes 至多一条，给出本批所有承载本节知识的文件页。其余页列入 skipped 并说明原因。"},*self.pages(group)]
            packet=self.request("read_book_section","textbook_reader.md",READ,[unit,group],message,
                lambda r:self.validate_part(r,group))
            inputs.append(packet)
        partials=[p["notes"][0] for p in inputs if p["notes"]]
        skipped=[s for p in inputs for s in p["skipped"]]
        if not partials:return {"note":None,"skipped":skipped}
        if len(partials)==1:
            note=partials[0]
        else:
            cited=sorted(set(n for p in partials for n in p["pages"]))
            def check_merge(note):
                self.validate_part({"notes":[note],"skipped":[]},cited)
            note=self.request("assemble_book_section","section_synthesis.md",NOTE,[unit,digest(canonical(partials))],
                lambda:canonical({"section":context,"parts":partials,"source_pages":cited}),check_merge)
        # The printed heading is a stable navigation key. Subconcepts remain searchable.
        terms=list(dict.fromkeys([*note["terms"],unit["chapter"],*(p["heading"] for p in note["parts"])]))
        return {"note":{**note,"title":unit["title"],"terms":terms},"skipped":skipped}
