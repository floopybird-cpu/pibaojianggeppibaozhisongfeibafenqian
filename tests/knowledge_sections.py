"""Regression tests for section boundaries, checkpoint reuse and searchable context."""
import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app.textbook_sections import SectionReader, make_sections, meaningful_bookmarks
from app.knowledge_index import focused_anchors


class SectionTests(unittest.TestCase):
    def test_registering_section_anchors_does_not_rasterize_pdf(self):
        from types import SimpleNamespace
        from app.formats import FormatGateway
        files=[]
        store=SimpleNamespace(anchor=lambda key:dict(id=key,source_id="book",page=4,metadata={}),
                              one=lambda sql,key:{"image":"originals/book/page-4.png"},
                              asset_path=lambda name:files.append(name) or Path(name))
        gateway=object.__new__(FormatGateway);gateway.store=store
        content={"sources":["anchor-example"]}
        snapshot=gateway.snapshot(content,None,page_images=False)
        self.assertEqual(snapshot.anchor("anchor-example")["page"],4)
        self.assertEqual(files,[])
        pictured=gateway.snapshot(content,None,page_images=True)
        self.assertEqual(pictured.asset_path(files[0]),Path("originals/book/page-4.png"))

    def test_echoed_schema_preserves_provider_page_notes(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from app.section_passages import PASSAGE
        from app.knowledge_workflow import KnowledgeWorkflow
        import json
        value=dict(summary="本批记录了两页。",knowledge="测量方法及前提。",terms=["周期"],
                   conditions=[],observable="周期",domain="物理",parts=[dict(heading="前提",explanation="量的定义。",pages=[1,2])],skipped=[])
        reply=json.dumps(PASSAGE,ensure_ascii=False)+","+json.dumps(value,ensure_ascii=False)[1:]
        client=SimpleNamespace(scope=lambda *args:nullcontext(),complete=lambda *args,**kwargs:({"content":reply},{}))
        flow=KnowledgeWorkflow(SimpleNamespace(store=None,agent=SimpleNamespace(client=client,runtime=None)))
        self.assertEqual(flow.ask(None,"take_textbook_page_notes",PASSAGE,"记录原页","给定页",{}),value)

    def test_read_windows_do_not_become_cards(self):
        cache={}; calls=[]
        unit={"chapter":"第四章","title":"§2 模型及其应用","first":3,"last":13}
        def read(name,schema,instructions,content):
            calls.append(name)
            ns=content[-1]["numbers"] if isinstance(content,list) else list(range(3,14))
            note=dict(title="暂题",summary="关于模型及其边界。",terms=["词"],knowledge="结论依赖前提。",
                      conditions=["线性响应"],observable="响应",domain="自然科学",pages=ns,
                      parts=[dict(heading="推导",explanation="给出条件与解释。",pages=ns)])
            return {**note,"skipped":[]} if isinstance(content,list) else note
        def receipt(k,fn):
            if k not in cache:cache[k]=fn()
            return cache[k]
        flow=SectionReader(ROOT/"formats"/"knowledge",{"sha":"fixed","name":"教材"},read,receipt,
                           lambda ns:[{"numbers":ns}])
        result=flow.read(unit)
        self.assertEqual(calls,["take_textbook_page_notes","take_textbook_page_notes","assemble_book_overview"])
        self.assertEqual(result["note"]["title"],unit["title"])
        self.assertEqual(result["note"]["pages"],list(range(3,14)))
        self.assertEqual(flow.read(unit),result)
        self.assertEqual(len(calls),3)

    def test_unread_prefix_is_recovered_and_overview_cannot_discard_it(self):
        unit=dict(chapter="第二章",title="响应",first=1,last=3)
        overview=dict(knowledge="连贯概述",terms=["响应"],conditions=[],domain="物理",summary="说明",observable="")
        late={**overview,"parts":[dict(heading="结果",explanation="推导的结论。",pages=[3])],"pages":[1,2,3]}
        old=[{"note":late,"skipped":[dict(page=n,reason="待后续读完后合并") for n in (1,2)]}]
        requests=[]
        def answer(name,schema,prompt,content):
            requests.append(name)
            if name=="assemble_book_overview":
                return {**overview,"parts":[]}
            self.assertEqual(content[-1]["numbers"],[1,2])
            return {**overview,"parts":[dict(heading="前提",explanation="系统处于平衡附近。",pages=[1,2])],"skipped":[]}
        reader=SectionReader(ROOT/"formats"/"knowledge",{"sha":"example","name":"教材"},answer,lambda _,f:f(),
                             lambda ns:[{"numbers":ns}])
        note=reader.read(unit,old)["note"]
        self.assertEqual(requests,["take_textbook_page_notes","assemble_book_overview"])
        self.assertEqual([p["pages"] for p in note["parts"]],[[1,2],[3]])

    def test_deferred_neighbor_reason_cannot_close_a_section(self):
        from app.section_passages import partition
        u=dict(chapter="模型",title="条件",first=2,last=4)
        skips=[dict(page=2,kind="neighbor",reason="待后续读完合并"),dict(page=3,kind="neighbor",reason="下一节"),
               dict(page=4,kind="neighbor",reason="整页是下一节的开头")]
        self.assertEqual(partition(u,None,skips)[2],{2,3})

    def test_shared_page_keeps_the_end_of_an_example(self):
        from app.section_boundaries import verify_boundaries
        unit=dict(chapter="第一章",title="§2. 振动的周期",first=7,last=8,previous="",next="§3. 波动方程")
        overview=dict(summary="周期与测量",knowledge="周期测量的基本关系。",terms=["周期"],conditions=[],observable="周期",domain="物理")
        sections=[dict(heading=h,explanation=t,pages=ns) for h,t,ns in [
          ("周期","记录重复运动。",[7]),("例题续","完成周期测量的不确定度计算。",[8]),("波动方程","§3 从此处起讨论传播。",[8])]]
        note=dict(overview,parts=sections,title=unit["title"],pages=[7,8])
        def answer(name,schema,instructions,message):
            self.assertEqual(name,"check_section_boundary")
            return dict(omit=[dict(index=2,reason="位于下一节节题之后")],overview=overview)
        reader=SectionReader(ROOT/"formats"/"knowledge",dict(name="教材",sha="x"),answer,lambda _,f:f(),lambda ns:[])
        result=verify_boundaries(reader,unit,dict(note=note,skipped=[]))
        self.assertEqual([p["heading"] for p in result["note"]["parts"]],["周期","例题续"])
        self.assertEqual(result["note"]["pages"],[7,8])

    def test_paragraph_citations_complete_the_section_index(self):
        note=dict(title="本节",summary="说明",knowledge="基本关系",domain="物理",terms=["模型"],
                  pages=[4],parts=[dict(heading="应用",explanation="由同一模型推出。",pages=[5])])
        packet={"notes":[note],"skipped":[]}
        SectionReader.validate_part(packet,[4,5])
        self.assertEqual(note["pages"],[4,5])
        note["parts"][0]["pages"]=[6]
        with self.assertRaises(ValueError):SectionReader.validate_part(packet,[4,5])

    def test_chapter_without_sections_and_shared_boundary(self):
        def mark(kind,title,page):return dict(kind=kind,title=title,page=page)
        marks=[mark("chapter","第一章 模型",4),mark("section","§1. 基本模型",5),
               mark("section","1.2 初始条件",6),mark("section","§2. 响应",12),mark("omit","本章提要",16),
               mark("omit","习题",17),mark("chapter","第二章 应用",22),mark("omit","索引",28)]
        units=make_sections(marks,30,"教材")
        self.assertEqual([(s["title"],s["first"],s["last"]) for s in units],
            [("§1. 基本模型",4,12),("§2. 响应",12,16),("第一章 模型 · 章末回顾",16,21),("第二章 应用",22,28)])

    def test_numeric_scan_bookmarks_are_not_sections(self):
        class Scan:
            def __len__(self):return 130
            def get_toc(self):return [[1,"封面",1],[1,"1-30",2],[1,"31-60",32],[1,"125\udcc0",125]]
        self.assertEqual(meaningful_bookmarks(Scan()),[])

    def test_internal_term_picks_evidence_from_the_whole_section(self):
        content={"claims":[{"text":"边界条件\n成立条件。","sources":["p2"]},
                           {"text":"相位反转\n由反射条件决定符号。","sources":["p4","p5"]}]}
        self.assertEqual(focused_anchors(content,"相位反转"),{"p4","p5"})

if __name__=="__main__":unittest.main()
