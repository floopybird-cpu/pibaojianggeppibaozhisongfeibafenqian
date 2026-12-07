"""A request records what its pages teach; only the host commits a whole section."""
import re

from .knowledge_workflow import INTEGER, PART, STRING, array, record
from .storage import canonical, digest

OVERVIEW=record(summary=STRING,knowledge=STRING,terms=array(STRING),conditions=array(STRING),observable=STRING,domain=STRING)
DISPOSITION=record(page=INTEGER,kind={"type":"string","enum":["neighbor","blank","front_back","exercises"]},reason=STRING)
PASSAGE=record(**OVERVIEW["properties"],parts=array(PART),skipped=array(DISPOSITION))
DEFERRED=re.compile(r"暂不|暂缓|待.{0,20}(?:合并|接续|续读|给出|提供|后续|读完)|尚未(?:完整|读完|结束)|缺少后续|未全部|本批仅|仅提供|仅见|未提供|下一批|整节.{0,7}再|无法(?:读取|辨认)|看不清")


def skip_kind(item, unit):
    reason=item.get("reason","").strip()
    n=item["page"]
    if not reason:return ""
    kind=item.get("kind")
    if not kind:
        if DEFERRED.search(reason):return ""
        if re.search(r"空白页|完全空白",reason):kind="blank"
        elif re.search(r"索引|版权|纯目录",reason):kind="front_back"
        elif re.search(r"习题|思考题|练习题",reason):kind="exercises"
        elif re.search(r"邻节|前一节|上一节|下一节|下节|其他小节|不属于|进入§|下一章|下一附录|本章提要",reason):kind="neighbor"
    if kind=="neighbor" and n not in (unit["first"],unit["last"]):return ""
    if kind=="exercises" and unit.get("role")!="review" and not re.search(r"习题|练习|思考题",reason):return ""
    if kind and DEFERRED.search(reason) and re.search(r"暂不|暂缓|待.{0,12}(?:合并|读完)|下一批",reason):return ""
    return kind if kind in ("neighbor","blank","front_back","exercises") else ""


def partition(unit,note,skipped):
    allowed=set(range(unit["first"],unit["last"]+1))
    cited=set()
    if note:
        for part in note["parts"]:
            if not part["heading"].strip() or not part["explanation"].strip() or not part["pages"]:
                raise ValueError("讲解段缺少内容或原页")
            if any(type(n) is not int or n not in allowed for n in part["pages"]):
                raise ValueError("讲解段引用了本节范围外的页")
            cited.update(part["pages"])
    exempt={}
    for item in skipped:
        n=item["page"]
        if n in allowed and n not in cited and (kind:=skip_kind(item,unit)):
            exempt[n]={"page":n,"kind":kind,"reason":item["reason"]}
    return cited,exempt,allowed-cited-set(exempt)


def ordered_parts(notes):
    unique={}
    for note in notes:
        for part in note["parts"]:
            key=(part["heading"].strip(),part["explanation"].strip())
            unique.setdefault(key,set()).update(part["pages"])
    return sorted([{"heading":h,"explanation":e,"pages":sorted(ns)} for (h,e),ns in unique.items()],
                  key=lambda p:p["pages"][0])


def read_section(reader,unit,previous=None):
    from .textbook_sections import chunks
    required=set(range(unit["first"],unit["last"]+1))
    notes=[];exempt={};covered=set()
    def accept(note, skipped):
        pages,omitted,_=partition(unit,note,skipped)
        if note and pages:
            notes.append({**note,"pages":sorted(pages)})
        exempt.update(omitted)
        covered.update(pages|omitted.keys())
    for packet in previous or ():
        accept(packet.get("note"),packet.get("skipped",[]))
    # The store sees a section only after every in-range page has an accounting.
    while missing:=sorted(required-covered):
        # Do not mix non-contiguous gaps in a single printed derivation.
        runs=[]
        for n in missing:
            if not runs or runs[-1][-1]+1!=n:runs.append([])
            runs[-1].append(n)
        for run in runs:
            for group in chunks(run,8):
                area={"book":reader.source["name"],"chapter":unit["chapter"],"section":unit["title"],
                      "previous":unit.get("previous",""),"next":unit.get("next",""),"section_start":unit["first"],
                      "section_end":unit["last"],"pages_in_this_request":group}
                if unit.get("role"):area["role"]=unit["role"]
                def message():
                    return [{"type":"text","text":canonical(area)+"\n请现在记录上述各页能见的讲解和原式，后续页另有读取任务。"},*reader.pages(group)]
                def check(value):
                    if not isinstance(value["parts"],list) or not isinstance(value["skipped"],list):
                        raise ValueError("缺少本批讲解或页别")
                    for part in value["parts"]:
                        if not set(part["pages"])<=set(group):raise ValueError("讲解引用了本批未提供的原页")
                    note=value if value["parts"] else None
                    if note and not all(isinstance(value[k],str) and value[k].strip() for k in ("knowledge","summary","domain")):
                        raise ValueError("本批缺少物理关系或说明")
                    pages,omitted,_=partition(unit,note,[s for s in value["skipped"] if s["page"] in group])
                    if not (set(group)&(pages|omitted.keys())):raise ValueError("本批教学页仍没有取得讲解，保留进度供接续")
                value=reader.request("take_textbook_page_notes","section_passage.md",PASSAGE,[unit,group],message,check)
                accept(value if value["parts"] else None,[s for s in value["skipped"] if s["page"] in group])
    parts=ordered_parts(notes)
    direct=sorted({n for part in parts for n in part["pages"]})
    disposition=[v for k,v in sorted(exempt.items()) if k not in direct]
    if not parts:
        if unit.get("role")!="review":raise ValueError("整节没有可归档的教材讲解")
        return {"note":None,"skipped":disposition}
    if len(notes)==1:
        overview={k:notes[0][k] for k in OVERVIEW["properties"]}
    else:
        inputs=[{"main":n["knowledge"],"conditions":n["conditions"],"subtopics":[p["heading"] for p in n["parts"]],
                 "terms":n["terms"],"pages":n["pages"]} for n in notes]
        inputs.sort(key=lambda n:n["pages"][0])
        def check_overview(value):
            if not value["knowledge"].strip() or not value["summary"].strip() or not value["terms"]:raise ValueError("整节导言缺少内容")
        overview=reader.request("assemble_book_overview","section_synthesis.md",OVERVIEW,[unit,digest(canonical(inputs))],
            lambda:canonical({"section":unit,"ordered_readings":inputs}),check_overview)
    overview={k:overview[k] for k in OVERVIEW["properties"]}
    terms=list(dict.fromkeys([*overview["terms"],*(t for n in notes for t in n["terms"]),unit["chapter"],*(p["heading"] for p in parts)]))
    note={**overview,"title":unit["title"],"terms":terms,"parts":parts,"pages":direct}
    if partition(unit,note,disposition)[2]:raise ValueError("章节仍有未处理教学页")
    return {"note":note,"skipped":disposition}
