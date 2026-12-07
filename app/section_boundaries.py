"""Resolve signs of a printed heading change on a shared source page."""
import re
from difflib import SequenceMatcher

from .knowledge_workflow import INTEGER, STRING, array, record
from .section_passages import OVERVIEW, partition
from .storage import canonical, digest


BOUNDARY=record(omit=array(record(index=INTEGER,reason=STRING)),overview=OVERVIEW)
SHIFT=re.compile(r"(?:本页|同页|上半|下半|页首|页末|开头|后半|前半).{0,16}(?:前一?节|上一?节|下一?节|另[一节])|属于.{0,10}(?:前节|下节|邻节)|节题出现|进入[下新]一?节|承接前节")
NUMBER=re.compile(r"§\s*(\d+)")


def suspicious(unit, note, candidates):
    current=NUMBER.search(unit["title"])
    for i,near in candidates.items():
        part=note["parts"][i]
        heading=part["heading"]; text=heading+" "+part["explanation"][:210]
        if SHIFT.search(text):return True
        numbers=NUMBER.findall(text)
        if current and any(k!=current.group(1) for k in numbers):return True
        neighbor=unit.get(near,"")
        if not neighbor:continue
        neighbor=re.sub(r"^[§*\s.\d．]+","",neighbor)
        shared=SequenceMatcher(None,heading,neighbor,autojunk=False).find_longest_match()
        if shared.size>=4:
            phrase=heading[shared.a:shared.a+shared.size]
            if phrase not in unit["title"]:return True
    return False


def verify_boundaries(reader,unit,packet):
    note=packet.get("note")
    if not note:return packet
    edges={}
    if unit.get("previous"):edges[unit["first"]]="previous"
    if unit.get("next"):edges[unit["last"]]="next"
    candidates={i:edges[p["pages"][0]] for i,p in enumerate(note["parts"])
                if len(set(p["pages"]))==1 and p["pages"][0] in edges}
    if not candidates or not suspicious(unit,note,candidates):return packet
    pages=sorted({note["parts"][i]["pages"][0] for i in candidates})
    def message():
        info={"book":reader.source["name"],"unit":unit,"candidate_indices":list(candidates),
              "paragraphs":[[i,p["heading"],p["explanation"],p["pages"]] for i,p in enumerate(note["parts"])]}
        return [{"type":"text","text":canonical(info)},*reader.pages(pages)]
    def validate(result):
        for v in result["omit"]:
            if type(v["index"]) is not int or v["index"] not in candidates or not v["reason"].strip():
                raise ValueError("共页核对包含无依据的段落")
        if result["omit"] and not all(result["overview"].get(k) for k in ("summary","knowledge","terms","domain")):
            raise ValueError("缺少核对后的本节导言")
    result=reader.request("check_section_boundary","section_boundary.md",BOUNDARY,[unit,digest(canonical(note["parts"]))],message,validate)
    removed={v["index"]:v["reason"] for v in result["omit"]}
    if not removed:return packet
    parts=[p for i,p in enumerate(note["parts"]) if i not in removed]
    if not parts:raise ValueError("整节讲解位于相邻节，需核对本节原页")
    cited=sorted({n for p in parts for n in p["pages"]})
    skipped=list(packet["skipped"])
    for n in set(note["pages"])-set(cited):
        why=next(reason for i,reason in removed.items() if n in note["parts"][i]["pages"])
        skipped.append(dict(page=n,kind="neighbor",reason=why))
    overview=result["overview"]
    updated={k:overview[k] for k in OVERVIEW["properties"]}
    terms=list(dict.fromkeys([*updated["terms"],unit["chapter"],*(p["heading"] for p in parts)]))
    note={**updated,"title":unit["title"],"terms":terms,"parts":parts,"pages":cited}
    if partition(unit,note,skipped)[2]:raise ValueError("核对后出现失去出处的原页")
    return {"note":note,"skipped":skipped}
