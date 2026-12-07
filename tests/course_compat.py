"""Focused offline regressions for typed completions and restartable worksheet stages."""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.model_stream import ChatChoice, consume_sse
from app.tool_receipts import project_empty_extras, strict_declarations
from app.worksheet_repairs import edit_fields
from app.worksheet_submission import submit_record
from app.worksheet_math import validate_page, compute


class Compatibility(unittest.TestCase):
    def test_typed_stream_and_snapshot_keep_reasoning_out_of_tool(self):
        blocks=[{"type":"thinking","thinking":"思考"}, {"type":"text","text":{"value":"结果"}}]
        detail={"index":0,"type":"reasoning.encrypted","data":"opaque"}
        tool={"id":"f","type":"function","function":{"name":"record","arguments":{"x":3}}}
        message={"content":blocks,"reasoning_details":[detail],"tool_calls":[tool]}
        static=ChatChoice(0)
        static.update({"message":message,"finish_reason":"tool_calls"},{})
        event={"choices":[{"delta":message,"finish_reason":"tool_calls"}]}
        chunks=[("data: "+json.dumps(event)+"\n\ndata: [DONE]\n\n").encode()]
        stream=consume_sse(chunks,"chat",lambda *_:None,{})["choices"][0]["message"]
        self.assertEqual(stream,static.result()["message"])
        self.assertEqual(stream["content"],"结果")
        self.assertEqual(stream["reasoning_content"],"思考")
        self.assertEqual(stream["reasoning_details"],[detail])
        self.assertEqual(json.loads(stream["tool_calls"][0]["function"]["arguments"]),{"x":3})

    def test_optional_null_is_omission_but_required_null_is_invalid(self):
        schema={"type":"object","properties":{"x":{"type":"number"},"label":{"type":"string"}},"required":["x"],"additionalProperties":False}
        tools=[{"type":"function","function":{"name":"data","parameters":schema}}]
        self.assertEqual(project_empty_extras({"x":None,"label":None},schema)[0],{"x":None})
        declared=strict_declarations(tools)[0]["function"]["parameters"]
        self.assertIn({"type":"null"},declared["properties"]["label"]["anyOf"])
        self.assertEqual(declared["properties"]["x"],{"type":"number"})

    def test_field_patch_is_atomic_and_responds_to_validation_paths(self):
        original={"pages":[{"id":"a","unit":"wrong"},{"id":"b"}]}
        patch={"edits":[{"op":"replace","path":"pages[0].unit","value_json":'"V"'}]}
        self.assertEqual(edit_fields(original,patch)["pages"][0]["unit"],"V")
        patch["edits"].append({"op":"remove","path":"/pages/12","value_json":""})
        with self.assertRaises(ValueError):edit_fields(original,patch)
        self.assertEqual(original["pages"][0]["unit"],"wrong")

    def test_repair_then_resume_keeps_other_fields_and_stages(self):
        blobs={};states={"page:other":{"valid":True}}; tools_used=[]
        def blob(value):
            key=str(len(blobs));blobs[key]=value;return key
        runtime=SimpleNamespace(blob=blob,read_blob=blobs.__getitem__,event=lambda *_:None)
        def complete(conversation,tools,options):
            name=tools[0]["function"]["name"];tools_used.append(name)
            if len(tools_used)==1:value={"title":"保存这段","number":"错"}
            elif len(tools_used)==2:raise TimeoutError("连接断开")
            else:value={"edits":[{"op":"replace","path":"/number","value_json":"4"}]}
            return {"role":"assistant","content":json.dumps(value)},{}
        service=SimpleNamespace(agent=SimpleNamespace(runtime=runtime,client=SimpleNamespace(complete=complete)))
        tool={"function":{"name":"page","parameters":{"type":"object","properties":{"title":{"type":"string"},"number":{"type":"number"}},"required":["title","number"]}}}
        args=(service,None,tool,[{"role":"user","content":"制作测量页"}],{},"page:a",states.get,states.__setitem__)
        with self.assertRaises(TimeoutError):submit_record(*args)
        self.assertEqual(submit_record(*args),{"title":"保存这段","number":4})
        self.assertEqual(tools_used,["page","repair_worksheet_fields","repair_worksheet_fields"])
        self.assertEqual(states["page:other"],{"valid":True})

    def test_documented_length_conversions_and_decimal_pi_compile_to_si(self):
        import ast
        import math
        from app.worksheet_conversions import bind_si_conversions
        from app.worksheet_math import normalize_factors, parse, validate_expression
        method = {"observables":[{"id":"width","label":"宽度","unit":"mm"},
                                 {"id":"length","label":"长度","unit":"mm"}],
                  "equations":[{"bindings":"宽取width，长取length；二者以mm录入，分别除以1000换算为m。",
                                "calculations":[{"id":"shape","expr":"3.141592653589793 * (width/1000)**2 / (length/1000)"}]}]}
        bind_si_conversions(method)
        expr = method["equations"][0]["calculations"][0]["expr"]
        node = normalize_factors(parse(expr, {"width","length"}))
        validate_expression(node, {"width":"mm","length":"mm"}, {"unit":"m","label":"几何因子"},
                            {"unit_system":"SI","check_dimensions":True})
        self.assertIn("pi", ast.unparse(node))
        result=compute({"fields":method["observables"],"tables":[],
                        "results":[{"id":"shape","label":"几何因子","unit":"m","expr":ast.unparse(node)}],
                        "unit_system":"SI"}, {"fields":{"width":6,"length":250}})
        self.assertAlmostEqual(result[0]["value"], math.pi*.006**2/.25)

    def test_physical_notation_constants_and_legacy_decimals(self):
        from app.worksheet_output import formula
        from app.worksheet_presentation import equation_symbols, row_equation
        from app.worksheet_notation import fixed_quantities, constant_rows
        root=ROOT/"presets/course"
        page=next(m["page"] for m in json.loads((root/"thermal.json").read_bytes())["methods"] if m["page"]["id"]=="tec_cooling")
        from app.course_presets import bind_course_parameters
        bind_course_parameters(page,{"pages":[1]},{1:"test-source"})
        symbols=equation_symbols(page)
        constants=fixed_quantities(page,symbols)
        items=constant_rows(page,{},symbols,constants)
        self.assertTrue({("c",4200),("ρ",1000)} <= {(r["symbol"],r["value"]) for r in items})
        q=next(r for r in page["results"] if r["id"]=="Q_absorb")
        tex=row_equation(q,{},symbols,constants)
        self.assertIn("ρ",tex)
        self.assertNotIn("4200",tex)
        self.assertNotIn(r"\text{",tex)
        self.assertNotIn("196133",formula("196133*x/20000"))
        self.assertIn("9.80665",formula("196133*x/20000"))
        self.assertIn(r"\pi",formula("3141592653589793*x/1000000000000000"))

    def test_one_native_page_per_course_has_a_known_physics_result(self):
        root=ROOT/"presets"/"course"
        catalog=json.loads((root/"catalog.json").read_text("utf8"))
        self.assertEqual(len(catalog["courses"]),6)
        courses={file:json.loads((root/file).read_text("utf8")) for file in catalog["courses"]}
        for course in courses.values():
            for method in course["methods"]:
                validate_page({**method["page"],"sources":["p"]})
                self.assertTrue(method["concept"] and method["purpose"])
        def value(course,page,result,fields,table=None,rows=()):
            spec=next(m["page"] for m in courses[course+".json"]["methods"] if m["page"]["id"]==page)
            from app.course_presets import bind_course_parameters
            bind_course_parameters(spec,{"pages":[1]},{1:"source"})
            out=compute(spec,{"fields":fields,"tables":{table:{"rows":list(rows)}} if table else {}})
            return next(v["value"] for v in out if v["id"]==result)
        self.assertAlmostEqual(value("wireless","exp_four_terminal","four_R",{"four_current":0.2,"four_voltage":4}),0.02)
        self.assertAlmostEqual(value("rlc","damping_oscillation","rc",{"L_val":10,"C_val":1}),200)
        self.assertAlmostEqual(value("thermal","tec_cooling","Q_absorb",{"volume_V":200,"T_i":25,"T_f":20}),4200)
        self.assertAlmostEqual(value("dispersion","prism_minimum_deviation","n_yellow",
                                    {"prism_apex_angle":60,"phi0":0,"phi_yellow":40}),1.532088886,places=7)
        self.assertAlmostEqual(value("optics","michelson_air","n_air",{"wavelength":500,"cell_length":50,"pressure_atm":100000},
                                    "air_runs",[{"n_fr":10,"p_change":50000}]),1.0001)
        self.assertAlmostEqual(value("mechanics","f_vs_n","v_slope",{"L":0.5},
                                   "f_n_table",[{"N":1,"f":100},{"N":2,"f":200},{"N":3,"f":300}]),100)


if __name__ == "__main__":
    unittest.main()
