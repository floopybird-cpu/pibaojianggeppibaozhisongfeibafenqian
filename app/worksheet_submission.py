"""Submit one stage, preserving validated stages and the exact candidate being corrected."""
import copy

from .format_program import check_schema
from .storage import canonical
from .tool_receipts import named_parameters, project_empty_extras
from .worksheet_repairs import FIX_TOOL, edit_fields


class SubmissionIncomplete(ValueError):
    """The model returned, but this stage has no valid structured result."""


def submit_record(service, job, tool, messages, options, step, saved, keep, normalize=None, accept=None, continuation=None):
    from .worksheets import decode_json

    runtime = service.agent.runtime
    schema = tool["function"]["parameters"]
    label = {"outline": "实验草稿", "source_relations": "讲义核对结果", "method": "方法修改"}.get(step, "测量页")
    if step.startswith("interaction"):
        label = "本次答复"
    key = step + ":submission"
    checkpoint = saved(key) or {}
    conversation = runtime.read_blob(checkpoint["messages"]) if checkpoint.get("messages") else copy.deepcopy(messages)
    reply = runtime.read_blob(checkpoint["reply"]) if checkpoint.get("reply") else None
    base = runtime.read_blob(checkpoint["patch_base"]) if checkpoint.get("patch_base") else None
    def validate(candidate):
        value = named_parameters(candidate, schema)
        if normalize is not None:
            value = normalize(value)
        value, _ = project_empty_extras(value, schema)
        check_schema(value, schema, None, label)
        if accept is not None:
            accept(value)
        return value

    if base is not None and reply is None:
        try:
            value = validate(base)
        except (ValueError, TypeError, KeyError, AttributeError):
            pass
        else:
            keep(step, value)
            runtime.event(job, "worksheet_checkpoint_accepted", {"step":step,"candidate":checkpoint["patch_base"]})
            return value
    for attempt in range(2):
        if job is not None and service.store.one("SELECT cancel FROM jobs WHERE id=?", (job,))["cancel"]:
            raise InterruptedError("已取消")
        active_tool = FIX_TOOL if base is not None else tool
        if reply is None:
            reply, usage = service.agent.client.complete(conversation, tools=[active_tool],
                options={**options, "native_search": False, "_stream": options.get("_stream", True), "_stage_request": True})
            checkpoint = {**checkpoint, "messages": runtime.blob(conversation), "reply": runtime.blob(reply), "usage": usage}
            keep(key, checkpoint)
        calls = reply.get("tool_calls") or []
        candidate = None
        try:
            name = active_tool["function"]["name"]
            if calls and (len(calls) != 1 or calls[0].get("function", {}).get("name") != name):
                raise ValueError("本阶段须提交一次 " + name)
            text = calls[0]["function"]["arguments"] if calls else reply.get("content") or ""
            raw = decode_json(text)
            candidate = edit_fields(base, raw) if base is not None else raw
            value = validate(candidate)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            error = str(exc)
        else:
            keep(step, value)
            runtime.event(job, "worksheet_submission_accepted", {
                "step": step, "receipt": checkpoint["reply"], "after_format_feedback": bool(attempt or base is not None)})
            return value

        runtime.event(job, "worksheet_submission_invalid", {
            "step": step, "receipt": checkpoint["reply"], "error": error, "automatic_correction": attempt == 0})
        # Keep even an invalid first model draft; an interrupted correction resumes on this candidate.
        if isinstance(candidate, dict) and candidate and candidate.keys() & schema.get("properties", {}).keys():
            base = candidate
        action = ("调用 repair_worksheet_fields，只提交需要增删改的字段。下标从 0 开始，字符串的新值也要加 JSON 引号。"
                  if base is not None else "按原工具结构重新提交，保留材料与有效判断。")
        feedback = canonical({"status": "invalid_arguments", "error": error, "action": action,
                              "required_top_level_fields": schema.get("required", [])})
        conversation.append(copy.deepcopy(reply))
        if calls:
            for call in calls:
                conversation.append({"role": "tool", "tool_call_id": call["id"], "content": feedback})
        else:
            conversation.append({"role": "user", "content": "【宿主提交格式反馈】" + feedback})
        if continuation and not any(m.get("role") == "user" and m.get("content") == continuation for m in conversation):
            conversation.append({"role": "user", "content": continuation})
        checkpoint = {"messages": runtime.blob(conversation), "reply": None}
        if base is not None:
            checkpoint["patch_base"] = runtime.blob(base)
        keep(key, checkpoint)
        reply = None
        if attempt == 1:
            hint = "可以重试本次操作。" if step.startswith("interaction") or step == "method" else "可以在当前实验说“继续生成”接续。"
            raise SubmissionIncomplete(label + "仍需更正：" + error + "。已有进度已保存。" + hint)
