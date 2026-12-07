"""Install course-authored sources into a separate student library. Existing measurements stay with their experiment."""
import copy
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from . import knowledge_index as kb
from .storage import canonical, now


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _mark(store, key, value):
    store.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("course/" + key, value))


def _existing(store, key):
    row = store.one("SELECT value FROM meta WHERE key=?", ("course/" + key,))
    return row["value"] if row else None


def _attach_original(app, spec, source, folder):
    store = app.store
    destination = store.originals / source / "original.pdf"
    file = folder / spec["name"]
    indexed = _existing(store, "original/" + source)
    if not file.is_file() or (indexed and destination.is_file()):
        return
    import pymupdf
    with file.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != spec["sha"]:
            raise ValueError("课程资料与预设使用的版本不一致：" + spec["name"])
    destination.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as temp:
        tmp = Path(temp.name)
    try:
        shutil.copyfile(file, tmp)
        if indexed:
            os.replace(tmp,destination)
            return
        with pymupdf.open(tmp) as doc:
            if len(doc) != spec["pages"]:
                raise ValueError("课程原件页数不一致：" + spec["name"])
            rows = [(page.get_label() or str(i), page.get_text(sort=True),
                     str(Path("originals") / source / ("page-%d.png" % i)), "[]", source, i)
                    for i, page in enumerate(doc, 1)]
        os.replace(tmp, destination)
        with store.transaction() as conn:
            conn.executemany("UPDATE pages SET label=?,text=?,image=?,warnings=? WHERE source_id=? AND number=?", rows)
            conn.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("course/original/" + source, spec["sha"]))
    finally:
        tmp.unlink(missing_ok=True)


def _sources(app, catalog, folder):
    store = app.store
    ids = {}
    for key, spec in catalog.items():
        if Path(spec["name"]).name != spec["name"]:
            raise ValueError("课程文件名无效")
        known = store.one("SELECT id FROM sources WHERE sha=?", (spec["sha"],))
        sid = known["id"] if known else "src-" + spec["sha"][:20]
        ids[key] = sid
        if not known:
            warning = canonical(["配套 PDF 可从课程原件包打开。"])
            with store.transaction() as conn:
                conn.execute("INSERT INTO sources(id,sha,name,kind,original,created,metadata) VALUES(?,?,?,?,?,?,?)",
                    (sid, spec["sha"],spec["name"],"pdf",str(Path("originals") / sid / "original.pdf"), now(),
                     canonical({"origin":"课程预设","course_original":True})))
                conn.executemany("INSERT INTO pages VALUES(?,?,?,?,?,?)",
                    [(sid, i, str(i), "", None, warning) for i in range(1, spec["pages"] + 1)])
            kb.set_scope(store, sid, 1, spec["pages"], spec["role"])
        _attach_original(app, spec, sid, folder)
    return ids


def _knowledge(app, batch, ids):
    store = app.store
    key = "note/" + batch["id"]
    cached = _existing(store, key)
    sid = ids[batch["source"]]
    if batch.get("section"):
        from .section_library import publish_section
        source=store.one("SELECT id,name FROM sources WHERE id=?",(sid,))
        oid=publish_section(app,source,batch["section"],batch["note"],subject=batch["subject"])
        if oid and batch.get("checked_annotations"):
            from .knowledge_notes import install_checked_annotations
            install_checked_annotations(store,oid,sid,batch["checked_annotations"])
        if oid and oid!=cached:_mark(store,key,oid)
        return oid
    if cached:return cached
    note = batch["note"]
    anchors = {n:app.materials.make_anchor(sid, n)["id"] for n in note["pages"]}
    subject = batch["subject"]
    with store.transaction() as conn:
        from .knowledge_seed import physics_id
        parent = physics_id(conn)
        category = "course-" + hashlib.sha256(subject.encode()).hexdigest()[:20]
        conn.execute("INSERT OR IGNORE INTO categories(id,parent,name,domain) VALUES(?,?,?,?)",
                     (category,parent,subject,"自然科学"))
    claims = [{"text":p["heading"] + "\n" + p["explanation"], "sources":[anchors[n] for n in p["pages"]],
               "status":"source_supported"} for p in note["parts"]]
    content = {"title":note["title"], "search_summary":note["summary"], "search_terms":note["terms"],
               "definition":note["knowledge"], "conditions":note["conditions"], "observables":[note["observable"]],
               "claims":claims or [{"text":note["knowledge"],"sources":list(anchors.values()),"status":"source_supported"}], "sources":list(anchors.values()), "domains":[subject],"category_ids":[category],
               "formula_refs":[], "prerequisites":[], "measurement_relations":[], "error_relations":[]}
    obj = app.gateway.import_knowledge("SciencePoint", content)
    _mark(store, key, obj["id"])
    return obj["id"]


def _measurement_method(page, entry, tags, links):
    from .worksheet_math import expression_tree, CONSTANTS
    from .worksheet_units import quantity_names
    observed, goals, calculations = [], [], []
    def observed_item(item, shape, deps=None):
        value={"id":item["id"],"label":item["label"],"unit":item["unit"],"form":shape,
               "meaning":item.get("hint") or item.get("note") or item["label"],"source":tags[0]}
        if item.get("symbol"):value["symbol"]=item["symbol"]
        if deps:value["derived_from"]=deps
        observed.append(value)
    for field in page["fields"]:
        linked=links.get(field["id"])
        observed_item(field,"constant" if linked or field.get("reference") else "observation" if field.get("type")=="text" else "reading",
                      [linked] if linked else None)
    derived=[]
    for tab in page["tables"]:
        for column in tab["columns"]:
            observed_item(column,"observation" if column.get("type")=="text" else "series")
        derived.extend(tab.get("derived", []))
    for item in derived + page["results"]:
        calculation={"id":item["id"],"expr":item["expr"]}
        if item.get("symbol"):calculation["symbol"]=item["symbol"]
        if item.get("uncertainty"):calculation["uncertainty"]=item["uncertainty"]
        calculations.append(calculation)
    for item in derived:
        observed_item(item,"series",sorted(quantity_names(expression_tree(item["expr"])) - CONSTANTS.keys()))
    for item in page["results"]:
        goals.append({"id":item["id"],"label":item["label"],"unit":item["unit"],"kind":"computed",
                      "meaning":item.get("note") or item["label"],"source":tags[0]})
    if not goals:
        goals=[{"id":page["id"]+"_record","label":page["title"],"unit":"文字","kind":"observation",
                "meaning":entry["purpose"],"source":tags[0]}]
    equations=[{"relation":entry["concept"],"conditions":entry["interpretation"],"source":tags[0],"evidence_pages":tags,
                "targets":[v["id"] for v in goals if v["kind"]=="computed"],"bindings":"输入量采用控件所列单位，计算时由工作台统一换算到国际单位制。",
                "calculations":calculations}] if calculations else []
    return {"id":page["id"],"title":page["title"],"purpose":entry["purpose"],"targets":goals,
            "observables":observed,"equations":equations}


def _points(entry):
    page=entry["page"]
    labels=[f["label"] for f in page["fields"]]+[t["title"] for t in page["tables"]]
    results="、".join(r["label"] for r in page["results"])
    for key,kind,text in (("prestudy","fact",entry["concept"]),("procedure","procedure",entry["purpose"]),
                          ("recording","procedure","记录"+"、".join(labels)),("analysis","procedure",
                           ("求取"+results) if results else "比较记录的条件与观察现象")):
        yield key,{"title":page["title"],"knowledge":[{"kind":kind,"text":text}],
                   "material_plan":("采用本页工作台计算定义。" if entry.get("generated_source") else "采用本方法所列课程讲义原页。"),"interpretations":
                   [{"question":entry["purpose"],"emphasis":entry["interpretation"]}] if key=="analysis" else []}


def bind_course_parameters(page, entry, anchors):
    for field in page["fields"]:
        if "preset_value" not in field:
            continue
        value = field.pop("preset_value")
        number, quote = entry.get("parameter_sources",{}).get(field["id"],(entry["pages"][0],""))
        field["reference"] = {"value":value,"source_anchor":anchors[number],"quote":quote}


def _install_experiment(app, course, ids, notes, previous_knowledge=()):
    from .experiment_drafts import PHASES
    from .worksheet_math import validate_page
    store = app.store
    key = "experiment/" + course["id"]
    eid = _existing(store, key)
    current = app.worksheets.current(eid) if eid else None
    def fingerprint(value):
        return hashlib.sha256(canonical(value).encode("utf8")).hexdigest()
    grade=fingerprint({k:v for k,v in course.items() if k!="knowledge"})
    prior_hashes={grade,fingerprint(course)}
    if previous_knowledge:
        prior_hashes.add(fingerprint({**course,"knowledge":previous_knowledge}))
    tracked = _existing(store, "revision/"+course["id"])
    references = [{"id":notes[k], "revision":store.object(notes[k])["revision"]} for k in course["knowledge"]]
    if current:
        previous = json.loads(tracked) if tracked else {"worksheet":1,"draft":1}
        managed=previous.get("managed")
        if managed is None:
            managed=[_existing(store,"note/"+k) for k in (previous_knowledge or course["knowledge"])]
        assigned=store.experiment(eid)["knowledge_refs"]
        if any(ref["id"] in managed for ref in assigned):
            keep=[ref for ref in assigned if ref["id"] not in managed]
            refs={r["id"]:r for r in [*references,*keep]}
            if list(refs.values())!=assigned:
                store.execute("UPDATE experiments SET knowledge_refs=? WHERE id=?",(canonical(list(refs.values())),eid))
        current_draft = app.agent.experiment_drafts.current(eid)
        if previous.get("hash") in prior_hashes:
            _mark(store,"revision/"+course["id"],canonical({**previous,"hash":grade,"managed":[r["id"] for r in references]}))
            return
        if (current["revision"]!=previous["worksheet"] or not current_draft or current_draft["revision"]!=previous["draft"]):
            return
    selected = [ids[key] for key in course["materials"]]
    if not eid:
        exp = store.create_experiment(course["title"], course["goal"], "微积分、线性代数、高中物理", selected,
                                      notes="选用本课程讲义。实际装置或测量步骤有调整时，可在对话中说明。")
        eid = exp["id"]
        _mark(store, key, eid)
    if not current:
        store.execute("UPDATE experiments SET knowledge_refs=? WHERE id=?", (canonical(references), eid))
    pages, methods, all_sources = [], [], []
    stages = {k:{"key":k, "title":t, "scope":"developed", "points":[]} for k,t in PHASES.items()}
    for entry in course["methods"]:
        sid = ids[entry["source"]]
        source_index = {f"D{selected.index(sid)+1}p{n}":app.materials.make_anchor(sid,n)["id"] for n in entry["pages"]}
        tags = list(source_index)
        anchors = list(source_index.values())
        all_sources.extend(anchors)
        page = copy.deepcopy(entry["page"])
        links = page.pop("preset_links", {})
        page["sources"] = anchors
        bind_course_parameters(page,entry,dict(zip(entry["pages"],anchors)))
        for item in page["results"]:
            item["source_anchor"] = anchors[0]
        validate_page(page)
        pages.append(page)
        method = _measurement_method(page,entry,tags,links)
        method.update(material_pages=tags, source_index=source_index)
        for item in method["observables"] + method["targets"] + method["equations"]:
            item["source"] = tags[0]
        for eq in method["equations"]:
            eq["evidence_pages"] = tags
        methods.append(method)
        for phase, point in _points(entry):
            stages[phase]["points"].append({**point, "id":phase + "_" + page["id"],"sources":anchors})
    sources = list(dict.fromkeys(all_sources))
    draft = app.agent.experiment_drafts.current(eid)
    content = {"title":course["title"]+"实验草稿","purpose":course["goal"],
               "source_strategy":("依据工作台源码列出测量关系。" if course.get("generated_source") else "取课程讲义的实验要求、原式和数据记录方法，所列教材用于解释物理原理。"),
               "request":{"initial":"编制"+course["title"]+"课内实验预设","selected_sources":selected,"answers":[]},
               "stages":list(stages.values()),"sources":sources,"measurement_methods":methods}
    if not draft or current:
        revision = {"object_id":draft["id"],"base_revision":draft["revision"]} if draft else {}
        draft = app.gateway.apply("ExperimentDraft",content,experiment_id=eid,**revision)
    revision = {"object_id":current["id"],"base_revision":current["revision"]} if current else {}
    current = app.gateway.apply("ExperimentWorksheet", {"title":course["title"]+" · 数据处理台","sources":sources,
                      "draft_ref":{"id":draft["id"],"revision":draft["revision"]},"pages":pages},experiment_id=eid,**revision)
    _mark(store,"revision/"+course["id"],canonical({"hash":grade,"worksheet":current["revision"],"draft":draft["revision"],"managed":[r["id"] for r in references]}))


def library_name(directory):
    local = Path(directory)
    index = _json(local/"presets"/"course"/"catalog.json")
    if index.get("format") == 2 and not (local/"课程知识库"/"catalog.json").is_file():
        return "课程计算数据"
    return "课程实验数据"


def _source_from_workbench(app, course):
    """Provide a real, locally readable definition when the optional source index is absent."""
    title = course["title"] + " · 工作台计算定义.md"
    texts = ["# " + entry["page"]["title"] + "\n\n" + entry["purpose"] + "\n\n" +
             entry["concept"] + "\n\n" + entry["interpretation"] for entry in course["methods"]]
    for i,entry in enumerate(course["methods"]):
        for field in entry["page"]["fields"]:
            if "preset_value" in field:
                texts[i] += "\n" + field["label"] + " = " + str(field["preset_value"]) + " " + field["unit"]
    raw = ("# " + course["title"] + "\n\n" + "\n\n".join(texts)).encode("utf8")
    digest = hashlib.sha256(raw).hexdigest()
    key = "definition/" + course["id"]
    store = app.store
    sid = "src-" + digest[:20]
    if not store.one("SELECT id FROM sources WHERE id=?", (sid,)):
        folder = store.originals/sid
        folder.mkdir(exist_ok=True)
        path = folder/"original.md"
        path.write_bytes(raw)
        with store.transaction() as conn:
            conn.execute("INSERT INTO sources(id,sha,name,kind,original,created,metadata) VALUES(?,?,?,?,?,?,?)",
                         (sid,digest,title,"md",str(path.relative_to(store.authority)),now(),canonical({"origin":"工作台源码"})))
            conn.executemany("INSERT INTO pages VALUES(?,?,?,?,?,?)",
                             [(sid,n,str(n),page,None,"[]") for n,page in enumerate(texts,1)])
    course.update(materials=[key],knowledge=[],generated_source=True)
    for n,entry in enumerate(course["methods"],1):
        entry.update(source=key,pages=[n],generated_source=True)
    return key,sid


def install(app, directory, originals):
    directory = Path(directory)
    catalog = _json(directory/"catalog.json")
    courses = []
    for filename in catalog["courses"]:
        if Path(filename).name != filename:
            raise ValueError("实验预设文件名无效")
        courses.append(_json(directory/filename))
    version = catalog.get("format")
    notes = {}
    previous={}
    if version == 1:
        ids = _sources(app, catalog["sources"], Path(originals))
        entries = _json(directory/"knowledge.json")
    elif version == 2:
        companion = directory.parents[1]/"课程知识库"
        if not (companion/"catalog.json").is_file():
            for course in courses:
                key,sid = _source_from_workbench(app,course)
                _install_experiment(app,course,{key:sid},notes)
            return
        index = _json(companion/"catalog.json")
        if index.get("format") != 1:
            raise ValueError("请使用与本课程版配套的知识库")
        ids = _sources(app, index["sources"], Path(originals))
        entries = _json(companion/"knowledge.json")
        from .section_library import remember_outline
        for book,outline in index.get("textbook_sections",{}).items():
            remember_outline(app.store,ids[book],outline)
        previous=index.get("previous_knowledge",{})
        for course in courses:
            ref = index["courses"][course["id"]]
            course.update(materials=ref["materials"],knowledge=ref["knowledge"])
            for method in course["methods"]:
                method.update(ref["methods"][method["page"]["id"]])
    else:
        raise ValueError("无法读取此课程预设版本")
    for entry in entries:
        notes[entry["id"]] = _knowledge(app,entry,ids)
    if previous:
        from .section_library import retire_covered_fragments
        retire_covered_fragments(app.store,[_existing(app.store,"note/"+k) for keys in previous.values() for k in keys])
    for course in courses:
        _install_experiment(app,course,ids,notes,previous.get(course["id"],()))
