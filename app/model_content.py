"""Adapt provider content at the wire boundary; never present reasoning as an answer."""
import copy
import json


def argument_text(value):
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if isinstance(value, str):
        return value
    raise ValueError("工具参数须为 JSON 对象或其文本表示")


def _body(value):
    if isinstance(value, dict):
        value = value.get("value", value.get("text"))
    if not isinstance(value, str):
        raise ValueError("模型文本块缺少文本")
    return value


def content_channels(message):
    """Return separate assistant text, reasoning, refusal and native continuation data."""
    if not isinstance(message, dict):
        raise ValueError("模型消息结构无效")
    out = dict(message)
    visible, thinking, refused, annotations = [], [], [], []
    details = out.pop("reasoning_details", None)
    if details is None:
        details = []
    elif isinstance(details, dict):
        details = [details]
    elif isinstance(details, list):
        details = list(details)
    if not isinstance(details, list) or any(not isinstance(d, dict) for d in details):
        raise ValueError("模型推理续接信息结构无效")

    def collect(value, channel):
        if value is None:
            return
        if isinstance(value, str):
            channel.append(value)
            return
        for block in value if isinstance(value, list) else [value]:
            if isinstance(block, str):
                channel.append(block)
                continue
            if not isinstance(block, dict):
                raise ValueError("模型内容块缺少类型")
            kind = block.get("type", "")
            if kind in ("text", "output_text", "input_text", "summary_text", "reasoning_text") or (not kind and "text" in block):
                target = thinking if kind in ("summary_text", "reasoning_text") else channel
                target.append(_body(block["text"]))
                annotations.extend(block.get("annotations") or [])
            elif kind in ("thinking", "reasoning", "reasoning_content", "reasoning.text", "reasoning.summary", "reasoning.summary_text") or (
                    not kind and channel is thinking and any(k in block for k in ("summary","thinking","reasoning","content"))):
                nested = next((block[k] for k in ("thinking", "reasoning", "text", "summary", "content") if block.get(k) is not None), None)
                collect(nested, thinking)
                if block.get("signature") or block.get("encrypted_content"):
                    details.append(copy.deepcopy(block))
            elif kind in ("redacted_thinking", "reasoning.encrypted", "thinking_signature", "reasoning_signature"):
                details.append(copy.deepcopy(block))
            elif kind == "refusal":
                refused.append(_body(block.get("refusal", block.get("text"))))
            elif kind in ("citation", "url_citation", "annotation"):
                annotations.append(copy.deepcopy(block))
            else:
                raise ValueError("未支持的模型内容块类型：" + str(kind))

    content = out.pop("content", None)
    reasoning = out.pop("reasoning_content", None)
    alias = out.pop("reasoning", None)
    collect(reasoning if reasoning not in (None, "", []) else alias, thinking)
    collect(out.pop("thinking", None), thinking)
    collect(content, visible)
    collect(out.pop("refusal", None), refused)
    if visible or content is not None:
        out["content"] = "".join(visible)
    if thinking:
        out["reasoning_content"] = "".join(thinking)
    if refused:
        out["refusal"] = "".join(refused)
    if details:
        out["reasoning_details"] = details
    if annotations:
        out["annotations"] = [*(out.get("annotations") or []), *annotations]
    return out


def merge_reasoning_details(prior, items, snapshot):
    if snapshot:
        return copy.deepcopy(items)
    result = copy.deepcopy(prior)
    for pos, item in enumerate(items):
        index = item.get("index", pos)
        target = next((d for i, d in enumerate(result) if d.get("index", i) == index
                       and d.get("type") == item.get("type") and not (d.get("id") and item.get("id") and d["id"] != item["id"])), None)
        if target is None:
            result.append(copy.deepcopy(item))
            continue
        for key, value in item.items():
            if key in ("text", "summary", "data", "thinking") and isinstance(value, str) and isinstance(target.get(key), str):
                target[key] += value
            elif value is not None:
                target[key] = copy.deepcopy(value)
    return result
