"""Choose readable physical symbols and bind displayed constants to the executable quantities."""
import ast
import re

from .worksheet_math import expression_tree
from .worksheet_units import unit_expression

# Prefer the author's notation. These are conventional symbols for unnamed inputs,
# with the Chinese label preserving which reading the symbol means on this page.
QUANTITIES = (
    ("电阻率", "ρ"), ("导热系数", "λ"), ("折射率", "n"), ("波长", "λ"),
    ("采样间隔|时间间隔", r"\Delta t"), ("温差", r"\Delta T"),
    ("初温|起始温度|制冷前", "T_i"), ("末温|终温|结束.*温度", "T_f"),
    ("比热容|比热", "c"), ("热容", "C"), ("密度", "ρ"), ("体积", "V"),
    ("品质因数", "Q"), ("耦合系数", "k"), ("带宽", r"\Delta f"),
    ("热量|显热", "Q"), ("电功率|平均功率|瞬时功率", "P"), ("输入电功|总功|电功", "W"),
    ("制冷系数|效率", "η"), ("互感", "M"), ("自感|电感", "L"), ("电容", "C"),
    ("电阻", "R"), ("电压|电势差|电动势", "U"), ("电流", "I"),
    ("角频率", "ω"), ("频率", "f"), ("周期", "T"), ("相位|相角", "φ"),
    ("杨氏模量|弹性模量", "E"), ("应力", "σ"), ("应变", "ε"), ("波速|速度", "v"),
    ("波数", "k"), ("焦距", "f"), ("缝宽", "a"), ("直径", "d"), ("半径", "r"),
    ("面积", "A"), ("长度|间距|间长", "l"), ("厚度", "h"), ("温度|水温", "T"),
    ("时间|时刻", "t"), ("质量", "m"), ("拉力|载荷|力", "F"), ("角", "θ"),
)
UNITS = {"V":"U","A":"I","Ohm":"R","Hz":"f","m":"l","s":"t","K":"T","degC":"T",
         "J":"Q","W":"P","kg":"m","N":"F","Pa":"p","rad":"θ","deg":"θ","H":"L","F":"C"}


def id_symbol(key):
    greek = {"beta":"β","eta":"η","rho":"ρ","theta":"θ","phi":"φ","omega":"ω","lambda":"λ","tau":"τ","sigma":"σ"}
    stem, sep, sub = key.partition("_")
    if key=="delta_t":return r"\Delta t"
    if stem in greek:
        suffix = {"theory":"th","fit":"fit"}.get(sub,sub)
        return greek[stem] + ("_{"+suffix+"}" if sep and len(suffix)<=4 else "")
    match = re.fullmatch(r"([A-Za-z])([0-9]+)",key)
    if match:return match[1]+"_{"+match[2]+"}"
    if re.fullmatch(r"[A-Za-z](?:_[A-Za-z0-9]{1,3})?",key):return key
    return ""


def suggested_symbol(item):
    from .worksheet_units import dimension
    unit = unit_expression(item.get("unit",""))
    name = item["label"]
    if item.get("type")=="text" or unit=="1" and item.get("unit") in ("文字","文本"):
        return ""
    if unit=="1" and re.search(r"方向.*符号|符号.*方向",name):
        return "s"
    try:
        dim = dimension(unit)
    except (KeyError,ValueError,SyntaxError):
        return ""
    for native,symbol in (("V","U"),("A","I"),("Ohm","R"),("Ohm*m","ρ"),("F","C"),("H","L"),("kg/m**3","ρ"),("J/(kg*K)","c"),("m**2","A"),("m**3","V")):
        if dim == dimension(native):
            return "M" if native=="H" and "互感" in name else symbol
    if dim == dimension("m"):
        for word,symbol in (("波长","λ"),("焦距","f"),("直径","d"),("半径","r"),("缝宽","a"),("厚","h"),("位移","x"),("挠度","w"),("高度","h")):
            if word in name:return symbol
        return "l"
    if dim == dimension("s"):return "T" if "周期" in name else "t"
    if dim == dimension("J"):return "Q" if "热" in name else "W"
    if dim == dimension("W"):return "P"
    if dim == dimension("K"):return r"\Delta T" if "温差" in name else "T"
    for pattern, symbol in QUANTITIES:
        if re.search(pattern, name):
            return symbol
    return UNITS.get(unit, "")


def unused_symbol(preferred, taken):
    if preferred not in taken:
        return preferred
    i = 2
    while True:
        if re.search(r"_\{[^{}]+\}$",preferred):
            indexed = preferred[:-1] + "," + str(i) + "}"
        else:
            indexed = preferred + "_{" + str(i) + "}"
        if indexed not in taken:
            return indexed
        i += 1


def literal_key(node):
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "quantity" and len(node.args) == 2):
        return None
    try:
        value = ast.literal_eval(node.args[0])
        unit = ast.literal_eval(node.args[1])
    except (ValueError, TypeError, SyntaxError):
        return None
    if type(value) not in (float, int) or not isinstance(unit,str):
        return None
    return value,unit


def fixed_quantities(page, symbols):
    from .worksheet_units import equivalent_form
    from .worksheet_presentation import symbol_tex
    result = {}
    taken = set(symbols.values())
    items = [*page.get("results",[]), *(q for t in page.get("tables",[]) for q in t.get("derived",[]))]
    for item in items:
        for expr in (item.get("expr"),item.get("uncertainty")):
            if not expr:
                continue
            for node in ast.walk(expression_tree(expr)):
                key = literal_key(node)
                if key is None or key in result:
                    continue
                value,unit = key
                u = equivalent_form(unit)
                # Recognise the quantity from unit and physical context; a numeric
                # coincidence alone does not identify a material or a universal constant.
                evidence = " ".join([item["label"],item.get("note",""),*(v.get("quote","") for v in item.get("literal_sources",[])
                                    if v.get("value")==value and equivalent_form(v.get("unit",""))==u)])
                if u == equivalent_form("m/s") and "光速" in evidence:
                    name,base="真空光速","c"
                elif u == equivalent_form("J/K") and re.search("玻尔兹曼|Boltzmann",evidence,re.I):
                    name,base="玻尔兹曼常量","k_B"
                elif u == equivalent_form("J*s") and re.search("普朗克|Planck",evidence,re.I):
                    name,base=("约化普朗克常量",r"\hbar") if "约化" in evidence else ("普朗克常量","h")
                elif u == equivalent_form("C") and "元电荷" in evidence:
                    name,base="元电荷","e"
                elif u == equivalent_form("J/(kg*K)"):
                    name,base = "比热容","c"
                elif u == equivalent_form("kg/m**3"):
                    name,base = "质量密度","ρ"
                elif u == equivalent_form("m/s**2") and re.search("重力|载荷|自由落体",evidence) and 9.7 < value < 9.9:
                    name,base = "重力加速度","g"
                elif u == equivalent_form("V") and any(isinstance(n,ast.Call) and getattr(n.func,"id","") in ("log","ln","log10") for n in ast.walk(expression_tree(expr))):
                    name,base = "参考电压","U_0"
                else:
                    name,base = item["label"]+"所用定值","C"
                symbol = unused_symbol(symbol_tex(base) or base,taken)
                result[key] = {"symbol":symbol,"label":name,"unit":unit,"value":value}
                taken.add(symbol)
    return result


def constant_rows(page, state, symbols, constants):
    """Use the value used by the evaluator, including a student's parameter override."""
    import math
    from .worksheet_math import effective_fields
    from .worksheet_units import read_quantity
    rows = []
    values = effective_fields(page,state)
    for field in page.get("fields",[]):
        if not field.get("reference",{}).get("source_anchor"):
            continue
        value = read_quantity(values.get(field["id"],""),field["unit"])
        if math.isfinite(value):
            printed = field["reference"]["value"]
            if type(printed) is int and value == printed:
                value = printed
            rows.append({"symbol":symbols[field["id"]],"label":field["label"],"unit":field["unit"],"value":value})
    return [*rows,*constants.values()]


def parameter_tex(item):
    from .worksheet_output import literal
    unit = re.sub(r"\*\*(-?\d+)",r"^{\1}",unit_expression(item["unit"])).replace("*",r"\,")
    unit = unit.replace("Ohm",r"\Omega ").replace("degC",r"{}^\circ C")
    return item["symbol"]+"="+literal(item["value"])+(r"\,\mathrm{"+unit+"}" if unit not in ("","1") else "")
