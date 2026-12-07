"""Regression tests for section boundaries, checkpoint reuse and searchable context."""
import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app.textbook_sections import SectionReader, make_sections, meaningful_bookmarks
from app.knowledge_index import focused_anchors


class SectionTests(unittest.TestCase):
    def test_read_windows_do_not_become_cards(self):
        cache={}; calls=[]
        unit={"chapter":"第四章","title":"§2 模型及其应用","first":3,"last":13}
        def read(name,schema,instructions,content):
            calls.append(name)
            ns=content[-1]["numbers"] if isinstance(content,list) else list(range(3,14))
            note=dict(title="暂题",summary="关于模型及其边界。",terms=["词"],knowledge="结论依赖前提。",
                      conditions=["线性响应"],observable="响应",domain="自然科学",pages=ns,
                      parts=[dict(heading="推导",explanation="给出条件与解释。",pages=ns)])
            return {"notes":[note],"skipped":[]} if isinstance(content,list) else note
        def receipt(k,fn):
            if k not in cache:cache[k]=fn()
            return cache[k]
        flow=SectionReader(ROOT/"formats"/"knowledge",{"sha":"fixed","name":"教材"},read,receipt,
                           lambda ns:[{"numbers":ns}])
        result=flow.read(unit)
        self.assertEqual(calls,["read_book_section","read_book_section","assemble_book_section"])
        self.assertEqual(result["note"]["title"],unit["title"])
        self.assertEqual(result["note"]["pages"],list(range(3,14)))
        self.assertEqual(flow.read(unit),result)
        self.assertEqual(len(calls),3)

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
