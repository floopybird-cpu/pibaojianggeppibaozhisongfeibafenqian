"""Apply a provider's localized corrections to a previously saved stage."""
import copy
import json
import re


FIX_TOOL = {"type": "function", "function": {
    "name": "repair_worksheet_fields",
    "description": "只提交出错字段的更正。path 是 JSON Pointer，例如 /fields/0/unit；value_json 是新值的 JSON 编码。remove 时留空。",
    "parameters": {"type": "object", "properties": {"edits": {"type": "array", "minItems": 1, "items": {
        "type": "object", "properties": {"op": {"type": "string", "enum": ["add", "replace", "remove"]},
                                       "path": {"type": "string"}, "value_json": {"type": "string"}},
        "required": ["op", "path", "value_json"], "additionalProperties": False}}},
        "required": ["edits"], "additionalProperties": False}}}


def edit_fields(original, patch):
    """Apply atomically to a copy. A path may not escape the candidate or replace its root."""
    from .format_program import check_schema
    check_schema(patch, FIX_TOOL["function"]["parameters"], None, "字段更正")
    result = copy.deepcopy(original)
    for edit in patch["edits"]:
        path, op = edit["path"], edit["op"]
        if re.fullmatch(r"[A-Za-z_]\w*(?:(?:\.[A-Za-z_]\w*)|(?:\[\d+\]))*", path):
            path = "/" + "/".join(re.findall(r"[A-Za-z_]\w*|\d+", path))
        if not path.startswith("/") or re.search(r"~(?![01])", path):
            raise ValueError("字段更正路径无效：" + path)
        keys = [key.replace("~1", "/").replace("~0", "~") for key in path[1:].split("/")]
        parent = result
        for i, key in enumerate(keys):
            final = i == len(keys) - 1
            if isinstance(parent, list):
                if final and op == "add" and key == "-":
                    key = len(parent)
                elif re.fullmatch(r"0|[1-9]\d*", key):
                    key = int(key)
                else:
                    raise ValueError("数组下标无效：" + path)
                if key >= len(parent) + int(final and op == "add"):
                    raise ValueError("字段更正路径不存在：" + path)
            elif not isinstance(parent, dict) or (key not in parent and not (final and op == "add")):
                raise ValueError("字段更正路径不存在：" + path)
            if not final:
                parent = parent[key]
            elif op == "remove":
                del parent[key]
            else:
                value = json.loads(edit["value_json"])
                if isinstance(parent, list) and op == "add":
                    parent.insert(key, value)
                else:
                    parent[key] = value
    return result
