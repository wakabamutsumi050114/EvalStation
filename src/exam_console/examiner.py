"""Read-only observations. No transcripts, sandbox file contents, credentials or log text."""
from datetime import datetime, timezone
import math
import re
from .station import _read

STEPS = ("creating","importing","checking","launching","selecting","sending","answering",
         "collecting","verifying","grading","cleaning")
FLAGS = ("created","imported","dsh_started","model_selected","prompt_sent","candidate_submitted",
         "on_time","verify_answers_ok","scoring_ok","destroy_ok","residue_ok","cleanup_ok")
MODELS = {"deepseek":"DeepSeek-V4.1-Flash · 1017 (Qwen)","step5":"Step 5 Preview","qwen4":"Qwen4-Max",
          "qwen38":"Qwen3.8-Flash","kimi31":"Kimi K3.1 Pro"}


def numeric(value):
    if type(value) in (int, float) and 0 <= value < 10**9 and math.isfinite(value):
        return value


def stamp(value):
    if isinstance(value, str):
        try:
            t = datetime.fromisoformat(value)
            if t.tzinfo:
                return t.astimezone(timezone.utc).isoformat()
        except (ValueError, OverflowError):
            pass


def review(root, run, interrupted=False):
    from .race import PAPERS, verified
    paper = run.get("paper")
    batch = run.get("id")
    rows = []
    valid = (isinstance(paper,str) and paper in PAPERS and re.fullmatch("[0-9a-f]{16}",str(batch))
             and isinstance(run.get("rows"),list) and type(run.get("minutes")) is int and 5 <= run["minutes"] <= 120)
    report = dict(schema=1, updated=datetime.now(timezone.utc).isoformat(), rows=rows)
    if not valid:
        return report
    report.update(batch=batch, paper=paper, minutes=run["minutes"], started=stamp(run.get("started")), ended=stamp(run.get("ended")))
    for row in run["rows"][:5]:
        if not isinstance(row,dict):
            continue
        sid, model, state = (row.get(k) for k in ("id","model","state"))
        if not isinstance(sid,str) or not re.fullmatch("es6-[a-f0-9]{16}",sid) or not isinstance(model,str) or (model not in MODELS and not re.fullmatch(r"api-[0-9a-f]{16}",model)):
            continue
        if state not in ("running","waiting","failed","stopped","skipped","done"):
            continue
        if interrupted and state in ("running","waiting"):
            state = "interrupted"
        base = root/"reports/evidence"/("arc-session-"+sid)
        folder = base/model
        session = _read(root/"state/sessions"/(sid+".json"),root)
        if session.get("session_id") != sid:
            session = {}
        sub = _read(root/"answers"/sid/"submission.json",root)
        if sub.get("session_id") != sid or sub.get("authoritative") is not True:
            sub = {}
        summary = _read(folder/"summary.json",root)
        if summary.get("session_id") != sid or summary.get("model_slug") != model:
            summary = {}
        progress = _read(folder/"progress.json",root)
        timer = _read(folder/"timer.json",root)
        step = progress.get("step")
        if step not in STEPS or state != "running":
            step = None
        flags = {k:summary[k] for k in FLAGS if type(summary.get(k)) is bool}
        label=row.get("label","")
        if type(label)!=str or not re.fullmatch(r"[\w .·()+-]{1,42}",label):
            label=model
        item = dict(id=sid, model=MODELS.get(model,label), state=state, step=step,
                    deadline=stamp(timer.get("deadline")) if step in ("sending","answering") and not sub else None,
                    stage_since=stamp(progress.get("time")) if step else None,
                    sent_at=stamp(timer.get("started")) if flags.get("prompt_sent") or step=="answering" else None,
                    frozen_at=stamp(sub.get("frozen_at")) if sub.get("mode")=="candidate" else None,
                    sandbox_updated=stamp(session.get("updated_at")) if step else None,
                    commands=numeric(session.get("exec_calls")), command_seconds=numeric(session.get("exec_seconds")),
                    duration_seconds=numeric(summary.get("duration_seconds")), checks=flags,
                    submission=sub.get("mode") if sub.get("mode") in ("candidate","operator") else None,
                    files=numeric(sub.get("file_count")), grade=None)
        if model.startswith("api-"):
            from .gateway import ERRORS
            item["engine"]="api"
            requested=row.get("requested_model","")
            if type(requested)==str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:+-]{0,119}",requested):
                item["requested_model"]=requested
            if row.get("effort") in ("default","low","medium","high"):
                item["effort"]=row["effort"]
            usage=summary.get("usage",{})
            if type(usage)==dict:
                item["usage"]={k:numeric(usage.get(k)) for k in ("requests","responses","reported","units","estimated_calls","unit_limit","request_limit")}
            for code in summary.get("errors",[]) if isinstance(summary.get("errors"),list) else []:
                if type(code)==str and code in ERRORS:
                    item["hint"]=ERRORS[code]
                    break
        rows.append(item)
        if state == "done":
            try:
                checked = verified(root,row,paper,_read(base/"summary.json",root))
                published = _read(root/"reports/rc6"/(sid+"-grade.json"),root)
                if checked and checked == published and checked["grade"] == row.get("grade"):
                    item["grade"] = checked["grade"]
            except (KeyError,TypeError,AttributeError,ValueError):
                pass
        if state == "failed":
            errors = summary.get("errors")
            messages = " ".join(x[:6000] for x in errors[:12] if isinstance(x,str)) if isinstance(errors,list) else ""
            cases = (
                ("TOOL_SURFACE_UNVERIFIED","未确认考生仅能使用五项考试工具，已停止发题。请核对 DSH 与考生插件。"),
                ("TTL_UNKNOWN","无法确认沙箱到期时间，未发题。请检查沙箱状态。"),
                ("TTL_TOO_SHORT","沙箱剩余时间不足以覆盖作答和 10 分钟收卷缓冲，未发题。"),
                ("SCORE_TIMEOUT","评分超时。答卷仍已封存，可复核本场。"),
                ("SCORE_OUTPUT_INVALID","评分器未生成有效的新报告，请核对本场封存答卷。"),
                ("EMPTY_SEAL","交卷已封存，但没有文件。已跳过评分。"),
                ("MISSING_PREDICTIONS","交卷缺少 predictions.json。请核对答卷路径，已跳过评分。"),
                ("EMPTY_PREDICTIONS","predictions.json 是空文件，已跳过评分。"),
                ("LATE_SEAL","答卷封存晚于截止时间，不计成绩。"),
                ("WORKSPACE_NOT_READY","DSH 工作区服务未就绪，请检查 workspaces 插件及其依赖。"),
                ("model click did not update trigger","选择后的模型或版本未得到确认，已停止发题。"),
                ("STATUS_TIMEOUT","状态检查超时，请确认 WSL 响应正常后再检查环境。"),
                ("STATUS_COMMAND_FAILED","沙箱状态命令失败，请检查服务是否可用。"),
                ("STATUS_NOT_ACTIVE_OR_MISMATCH","沙箱已结束或场次不符，请核对原场次。"),
                ("STATUS_INVALID_JSON","沙箱状态返回格式异常，请检查 WSL 桥接脚本。"),
                ("credential provisioning failed","考生凭据配置失败，请检查 DSH 凭据和文件权限。"),
                ("model selection failed","未确认模型选择，请核对该模型在 DSH 中是否可用。"),
                ("Chrome debug port","浏览器未正常启动或调试端口被占用。"),
                ("did not submit within","已到交卷时限，未按时收到考生提交。"),
                ("candidate port already","考生端口已被占用，请确认旧场次已结束。"),
                ("candidate launcher did not report","考生启动未完成，请先运行离线自检并核对 DSH 安装位置。"))
            for pattern,hint in cases:
                if pattern in messages:
                    item["hint"] = hint
                    break
        if state=="running" and step in ("answering","sending") and sub:
            item["step"]="collecting"
        grade = item["grade"]
        if grade:
            a,b,c,d = (grade[k] for k in ("passed_tasks","total_tasks","passed_test_inputs","total_test_inputs"))
            item["result"] = "graded"
            if paper == "MIDNIGHT-01":
                labels=dict(zip("ABCDE",["规律辨识","数据工程","反例测试","资源调度","证据判断"]))
                axes=grade["profile"]
                item["dimensions"]=labels
                item["assessment"]=f"本卷 {c}/100 分，完整答对 {a}/60 项。" + " ".join(
                    f"{labels[k]} {axes[k]}/20" for k in labels)
                item["assessment"]+="。缺答共 "+str(sum(grade["unattempted"].values()))+" 项。"
                strong=[labels[k] for k in labels if axes[k]>=16 and axes[k]>=max(axes.values())-1]
                item["assessment"]+=("建议优先试做"+"、".join(strong)+"。" if strong else "暂不据此指定主责。")
                continue
            item["assessment"] = f"按时主动交卷。整题通过 {a}/{b}（{a/b:.1%}），测试输入通过 {c}/{d}。"
            score = _read(folder/"score.json",root)
            tasks = score.get("task_results")
            if (isinstance(tasks,list) and len(tasks)==b and all(isinstance(x,dict) and
                    x.get("status") in ("pass","wrong","invalid","missing") for x in tasks)):
                counts = {k: sum(x["status"]==k for x in tasks) for k in ("pass","wrong","invalid","missing")}
                if counts["pass"]==a:
                    item["task_breakdown"] = counts
                    item["assessment"] += f" 结果不符 {counts['wrong']} 题，格式无效 {counts['invalid']} 题，缺答 {counts['missing']} 题。"
            item["assessment"] += " 仅评价本次公开卷表现。"
        elif state=="failed" and model.startswith("api-") and not item.get("usage",{}).get("responses") and item.get("usage",{}).get("requests"):
            item["result"]="unconfirmed"
            item["assessment"]="尝试调用，但未收到可用回复。用量待核对，不能评价模型能力。"
        elif state=="failed" and flags.get("prompt_sent") is False:
            item["result"] = "not_started"
            item["assessment"] = "尚未发题。此场不能评价模型能力。"
            errors = summary.get("errors")
            if isinstance(errors,list) and any(isinstance(s,str) and "NativeCommandError" in s and
                    "wsl.exe" in s and "status --session" in s for s in errors):
                item["cause"] = "wsl_status"
                item["hint"] = "旧版将 WSL 状态警告当成错误，请用新版的离线自检复核启动流程。"
        elif state=="failed" and flags.get("prompt_sent") is True and flags.get("candidate_submitted") is False:
            item["result"] = "no_submission"
            item["assessment"] = "已发题，未确认主动提交。需区分启动后的环境故障和作答超时，不能按零分处理。"
        elif state in ("failed","done","stopped","interrupted"):
            item["result"] = "ungraded"
            item["assessment"] = "缺少完整有效的成绩证据，不计分，不作能力判断。"
        else:
            item["result"] = "pending"
            item["assessment"] = "尚无正式成绩，仅报告可核实的进度。"
    return report
