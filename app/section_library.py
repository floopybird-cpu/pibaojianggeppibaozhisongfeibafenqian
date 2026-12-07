"""Store one discoverable revision for a complete textbook section."""
import json
import re
import sqlite3
from pathlib import Path

from . import knowledge_index as kb
from .knowledge_catalog import node
from .knowledge_workflow import STRING, array, record
from .storage import canonical, digest, now
from .textbook_sections import OUTLINE_RECIPE, RECIPE, SectionReader, pdf_pages
from .worksheet_evidence import image_blocks


def section_key(sid, unit):
    return sid, RECIPE, unit["chapter"], unit["title"], unit["first"],unit["last"]


def remember_outline(store, sid, outline):
    store.execute("INSERT OR REPLACE INTO kb_section_outlines VALUES(?,?,?)",(sid,RECIPE,canonical(outline)))


def publish_section(app, source, unit, note, *, subject=None):
    store=app.store
    sid=source["id"]
    key=section_key(sid,unit)
    saved=store.one("SELECT object_id FROM kb_section_units WHERE source_id=? AND recipe=? AND chapter=? AND title=? AND first_page=? AND last_page=?",key)
    if saved:return saved["object_id"]
    identity=None
    if note:
        book=Path(source["name"]).stem
        with store.transaction() as conn:
            domain=subject or note["domain"]
            root="自然科学" if subject or not re.search(r"数学|计算|工程|技术",domain) else ("工程与技术" if re.search(r"工程|技术",domain) else "数学与计算")
            path=(["物理学",subject,book] if subject else [book])
            if unit["chapter"]!=book:
                path.append(unit["chapter"])
            category=node(conn,root,path)
        anchors={n:app.materials.make_anchor(sid,n)["id"] for n in sorted(set(note["pages"]))}
        claims=[dict(text=p["heading"]+"\n"+p["explanation"],sources=[anchors[n] for n in dict.fromkeys(p["pages"])],
                     status="source_supported") for p in note["parts"]]
        terms=list(dict.fromkeys([*note["terms"], unit["chapter"], *(p["heading"] for p in note["parts"])]))
        content=dict(title=unit["title"],definition=note["knowledge"],search_summary=note["summary"],search_terms=terms,
                     conditions=note["conditions"],observables=[note["observable"]] if note["observable"] else [],
                     claims=claims,sources=list(anchors.values()),domains=[subject or note["domain"]],category_ids=[category],
                     formula_refs=[],prerequisites=[],measurement_relations=[],error_relations=[])
        origin=(sid,digest(canonical(key)))
        def existing_origin():
            return store.one("SELECT object_id FROM kb_notes WHERE source_id=? AND identity=?",origin)
        saved_origin=existing_origin()
        if saved_origin:
            obj=store.object(saved_origin["object_id"])
        else:
            gateway=app.gateway
            prior=getattr(gateway._workflow,"knowledge_origin",None)
            gateway._workflow.knowledge_origin=origin
            try:
                obj=gateway.apply("SciencePoint",content)
            except sqlite3.IntegrityError:
                winner=existing_origin()
                if not winner:raise
                obj=store.object(winner["object_id"])
            finally:
                gateway._workflow.knowledge_origin=prior
        identity=obj["id"]
        with store.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO kb_topics VALUES(?,?,?)",(sid,category,unit["chapter"]))
            conn.execute("INSERT OR IGNORE INTO kb_topic_members VALUES(?,?,?,?,?,?)",
                         (sid,identity,obj["revision"],category,identity,"core"))
            kb.index_topics(conn)
    store.execute("INSERT OR IGNORE INTO kb_section_units VALUES(?,?,?,?,?,?,?)",(*key,identity))
    return identity


def retire_covered_fragments(store, ids):
    """Supersede only fully represented, unedited auto-generated revisions; historical pins remain readable."""
    with store.transaction() as conn:
        for identity in set(filter(None,ids)):
            conn.execute("""INSERT OR IGNORE INTO kb_grouped_legacy
                SELECT o.id,o.revision FROM objects o JOIN revisions r ON r.object_id=o.id AND r.revision=o.revision
                WHERE o.id=? AND r.human_baseline IS NULL AND json_array_length(r.sources)>0
                AND NOT EXISTS (SELECT 1 FROM kb_section_units u WHERE u.object_id=o.id)
                AND NOT EXISTS (SELECT 1 FROM json_each(r.sources) ref JOIN anchors a ON a.id=ref.value
                    WHERE NOT EXISTS (SELECT 1 FROM kb_section_units u WHERE u.source_id=a.source_id
                        AND u.object_id IS NOT NULL AND a.page BETWEEN u.first_page AND u.last_page))""",(identity,))


def interactive_reader(flow,job,source,opts):
    store=flow.store
    package=Path(flow.app.registry.owner("SciencePoint")["directory"])
    def pages(numbers):
        if source["kind"]=="pdf":
            return pdf_pages(store.asset_path(source["original"]),numbers,opts.get("native_vision",True))
        blocks=[]
        for n in numbers:
            row=store.one("SELECT text,image FROM pages WHERE source_id=? AND number=?",(source["id"],n))
            blocks.append({"type":"text","text":f"文件第 {n} 页\n"+row["text"]})
            if row["image"] and opts.get("native_vision",True):
                blocks.extend(image_blocks(flow.app,{str(n):row},[str(n)]))
            elif row["image"] and not row["text"].strip():
                raise ValueError(f"第 {n} 页为图像，请开启原生图像后续读")
        return blocks
    def cache(key,generate):
        cached=store.one("SELECT response FROM kb_batches WHERE fingerprint=?",(key,))
        if cached:return json.loads(cached["response"])
        value=generate()
        store.execute("INSERT OR IGNORE INTO kb_batches VALUES(?,?,?)",(key,job,canonical(value)))
        return value
    def ask(step,schema,instructions,content):
        return flow.ask(job,step,schema,instructions,content,{**opts,"_stage_request":True,"_stream":True})
    return SectionReader(package,source,ask,cache,pages,lambda:flow.check(job))


def resolve_outline(store,source,reader,vision=True):
    sid=source["id"]
    cached=store.one("SELECT outline FROM kb_section_outlines WHERE source_id=? AND recipe=?",(sid,RECIPE))
    if cached:return json.loads(cached["outline"])
    old=store.one("SELECT outline FROM kb_section_outlines WHERE source_id=? AND recipe=?",(sid,OUTLINE_RECIPE))
    if old:
        outline=json.loads(old["outline"])
        remember_outline(store,sid,outline)
        return outline
    total=store.one("SELECT COUNT(*) n FROM pages WHERE source_id=?",(sid,))["n"]
    outline=reader.outline(total,store.asset_path(source["original"]),vision=vision)
    remember_outline(store,sid,outline)
    return outline


def choose_units(flow,job,source,outline,terms,subject,opts):
    # The model sees only the book's chapter/section titles. Original pages are
    # opened for a selected section, including related material in that section.
    candidates=[{"id":str(i),"chapter":u["chapter"],"section":u["title"]} for i,u in enumerate(outline)]
    labels={"request":subject,"terms":terms,"sections":candidates}
    key=digest(canonical([RECIPE,"select",source["sha"],labels]))
    receipt=flow.store.one("SELECT response FROM kb_batches WHERE fingerprint=?",(key,))
    if receipt:
        result=json.loads(receipt["response"])
    else:
        result=flow.ask(job,"choose_book_sections",record(ids=array(STRING)),
            "根据请求与教材目录选直接相关的完整小节，必要时选相邻的理论前提。id 须来自候选，无相关章节可以返回空。",canonical(labels),opts)
        if not set(result["ids"])<={c["id"] for c in candidates}:
            raise ValueError("模型选择了目录以外的章节")
        flow.store.execute("INSERT OR IGNORE INTO kb_batches VALUES(?,?,?)",(key,job,canonical(result)))
    return [outline[int(i)] for i in dict.fromkeys(result["ids"])]


def ingest(flow,job,sources,topic,plan,pages_filter,opts):
    store=flow.store
    requested=set(pages_filter or [])
    work=[]
    for item in sources:
        sid=item["id"]
        choices=[t for t in plan if sid in t["source_ids"]]
        if topic and not choices:continue
        src=store.one("SELECT id,sha,name,kind,original FROM sources WHERE id=?",(sid,))
        reader=interactive_reader(flow,job,src,opts)
        all_units=resolve_outline(store,src,reader,opts.get("native_vision",True))
        scope=store.one("SELECT first_page,last_page FROM kb_book WHERE source_id=?",(sid,))
        units=all_units if not topic or any(t["coverage"]=="whole" for t in choices) else [
            u for t in choices for u in choose_units(flow,job,src,all_units,t["terms"],t["subject"],opts)]
        seen=set()
        for u in units:
            lo,hi=u["first"],u["last"]
            if scope and scope["first_page"] is not None:
                lo=max(lo,scope["first_page"]);hi=min(hi,scope["last_page"])
            if hi<lo or (requested and not any(lo<=n<=hi for n in requested)):continue
            adjusted={**u,"first":lo,"last":hi}
            key=section_key(sid,adjusted)
            if key not in seen:
                work.append((src,reader,adjusted));seen.add(key)
    if not work:raise ValueError("当前主题与有效页段内没有匹配的教材章节")
    pages=set();reused=set();ids=set()
    for i,(src,reader,u) in enumerate(work,1):
        flow.check(job)
        key=section_key(src["id"],u)
        found=store.one("SELECT object_id FROM kb_section_units WHERE source_id=? AND recipe=? AND chapter=? AND title=? AND first_page=? AND last_page=?",key)
        covered={(src["id"],n) for n in range(u["first"],u["last"]+1)}
        pages.update(covered)
        if found:
            oid=found["object_id"];reused.update(covered)
        else:
            value=reader.read(u)
            flow.check(job)
            oid=publish_section(flow.app,src,u,value["note"])
        if oid:ids.add(oid)
        with store.transaction() as conn:
            conn.executemany("INSERT OR IGNORE INTO kb_done VALUES(?,?,?,?)",
                [(src["id"],n,RECIPE,job) for n in range(u["first"],u["last"]+1)])
        store.execute("UPDATE jobs SET progress=?,updated=? WHERE id=?",(int(i*100/len(work)),now(),job))
    for sid in {src["id"] for src,_,_ in work}:
        retire_covered_fragments(store,[row["object_id"] for row in store.all("SELECT object_id FROM kb_notes WHERE source_id=?",(sid,))])
    return dict(pages=len(pages),reused_pages=len(reused),sections=len(work),entries=sorted(ids))
