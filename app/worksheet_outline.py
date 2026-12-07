"""Plan independent measurement methods separately so an interrupted one cannot erase its siblings."""
import copy

from . import worksheet_evidence as evidence
from .format_program import check_schema
from .measurement_plan import bind_equation_outputs, validate_calculations, normalize_method_forms, validate_methods
from .storage import canonical
from .worksheet_submission import submit_record


def stage_tool(name, description, schema):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": schema}}


def build_outline(service, job, contract, instructions, context, catalog, options, saved, keep, check, prompt):
    method_schema = contract["properties"]["experiments"]["items"]
    names = ("id", "title", "purpose", "material_pages")
    directory_schema = copy.deepcopy(contract)
    directory_schema["properties"]["experiments"]["items"] = {
        "type": "object", "properties": {k: method_schema["properties"][k] for k in names},
        "required": list(names), "additionalProperties": False}
    key = "outline_directory"

    def directory_valid(value):
        methods = value["experiments"]
        if not methods or len({m["id"] for m in methods}) != len(methods):
            raise ValueError("测量方法目录为空或存在重名 id")
        for item in methods:
            if not item["material_pages"] or set(item["material_pages"]) - catalog.keys():
                raise ValueError(item["title"] + "的 material_pages 须引用所选讲义原页")
        for stage in value["stages"]:
            for point in stage["points"]:
                if set(point["sources"])-catalog.keys():
                    raise ValueError("阶段要点需引用选用的讲义页："+point["title"])
        if [s["key"] for s in value["stages"]] != ["prestudy", "procedure", "recording", "analysis"]:
            raise ValueError("stages 按 prestudy、procedure、recording、analysis 四阶段填写")

    def normalize_directory(value):
        from .worksheets import normalize_outline_kinds
        return normalize_outline_kinds(value)

    directory = saved(key)
    if directory is None:
        check()
        guide = ("按讲义实际内容列出独立方法、目的和完整页标签。相同方法的重复测量属于同一页。学生指定只做某一方法时只列该范围。"
                 "四阶段各简述知识、选材、诠释要点。此步只排目录；量表和公式由下一步按方法编写。"
                 "使用给定的 JSON 结构，实验 id 为稳定的英文标识。")
        directory = submit_record(service, job, stage_tool("submit_method_directory", guide, directory_schema),
            [{"role": "system", "content": guide}, {"role": "user", "content": context}],
            {**options, "_purpose": key, "_structured_output": True}, key, saved, keep, normalize=normalize_directory, accept=directory_valid)
    directory_valid(directory)
    methods = []
    for entry in directory["experiments"]:
        check()
        stage = "outline_method:" + entry["id"]
        method = saved(stage)
        if method is None:
            subset = {k: catalog[k] for k in entry["material_pages"]}
            meta = {k: v for k, v in entry.items() if k != "material_pages"}
            text = ("学生的要求：" + prompt + "\n当前方法：" + canonical(meta) + "\n同一实验的其它方法：" +
                    canonical([m["title"] for m in directory["experiments"] if m["id"] != entry["id"]]) +
                    "\n本方法选用的完整原页：\n" + evidence.texts(subset))
            images = evidence.image_blocks(service.app, subset, subset) if options.get("native_vision") else []
            content = [{"type":"text","text":text},*images] if images else text

            def validate(method):
                if method["id"] != entry["id"]:
                    raise ValueError("保留目录中的方法 id " + entry["id"])
                sources = method["material_pages"] + [i["source"] for i in method["targets"] + method["observables"]]
                sources += [k for eq in method["equations"] for k in [eq["source"], *eq["evidence_pages"]]]
                if not sources or set(sources) - catalog.keys():
                    raise ValueError("测量方法引用了选用讲义以外的原页")
                from .worksheet_conversions import bind_si_conversions
                adjusted=copy.deepcopy(method)
                bind_si_conversions(adjusted)
                bind_equation_outputs(adjusted)
                validate_calculations(adjusted, required=True)
                from .worksheet_literals import bind_literals
                from .worksheet_math import normalize_factors, parse, validate_expression
                from .measurement_plan import planned_calculations, target_outputs
                quantities={v["id"]:v for v in adjusted["observables"]}
                quantities.update((v["id"],v) for t in adjusted["targets"] for v in target_outputs(t))
                units={k:v["unit"] for k,v in quantities.items()}
                for key,(calc,eq) in planned_calculations(adjusted).items():
                    item={**quantities[key],**calc,"basis":{"page":eq["source"]}}
                    bind_literals(item,units,catalog)
                    for attr in ("expr","uncertainty"):
                        if item.get(attr):
                            validate_expression(normalize_factors(parse(item[attr], set(units))),units,item,
                                                {"unit_system":"SI","check_dimensions":True})
                validate_methods({"measurement_methods":[adjusted]})
            guide = ("仅提交当前方法的 observables、targets、equations 等测量定义。保留目录给定的 id，"
                     "课内量从实际读数推导。每个数值输入和 calculations 输出用 symbol 标明教材物理符号；不同物理量用下标区分。讲义给定的物性系数或仪器常数用独立的有符号参数，标明数值、单位和原页，算式引用参数名。圆周率用 pi。")
            method = submit_record(service, job, stage_tool("submit_single_method", guide, method_schema),
                [{"role":"system","content":instructions+"\n本阶段以如下提交要求为准："+guide},{"role":"user","content":content}],
                {**options,"_purpose":"worksheet_"+entry["id"],"_structured_output":True}, stage, saved, keep, normalize=normalize_method_forms, accept=validate)
        methods.append(method)
    complete = {**directory, "experiments": methods}
    check_schema(complete, contract, None, "实验草稿")
    return complete
