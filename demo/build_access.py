"""Reconcile the access-review MCP trace with native reads and render the offline course report."""
import json
from html import escape
from pathlib import Path

import access_review

DEMO = Path(__file__).resolve().parent
RECORD = DEMO / "records/access.jsonl"
LABELS = {
    "baseline": "尚未授权", "two_sources": "直接授权与组授权并存", "grant_option_revoked": "回收转授权",
    "direct_revoked": "回收直接 SELECT", "inheritance_blocked": "中间组改为 NOINHERIT",
    "public_grant": "授予 PUBLIC", "schema_blocked": "回收模式 USAGE", "public_revoked": "回收 PUBLIC 授权",
    "owner": "检查新的表所有者", "owner_select_revoked": "所有者回收自己的 SELECT", "superuser": "检查超级用户",
}
ROUTES = {"direct": "直接", "inherited": "继承", "public": "PUBLIC", "membership_only": "仅成员关系"}


def reconcile(trace):
    if not trace or trace[0]["event"] != "begin" or trace[-1]["event"] != "pass":
        raise ValueError("验收记录不完整")
    if trace[-1]["database"] != trace[0]["target"]["database"]:
        raise ValueError("记录首尾的目标库不同")
    stages = []
    for i, event in enumerate(trace):
        if event["event"] != "observation":
            continue
        report, probe = event["report"], trace[i + 1]
        target = trace[0]["target"]
        if (any(report[k] != target[k] for k in ("database", "schema", "table", "privilege"))
                or any(type(report[k]) is not bool for k in access_review.FLAGS)
                or event["privilege_check_by"] != trace[0]["operator"]):
            raise ValueError("观测目标、检查人或权限类型不一致")
        if (report["status"] != "explained"
                or event["privilege_check"]["effective"] is not report["effective"]
                or probe.get("event") != "sql" or probe["role"] != report["role"] or probe["database"] != report["database"]
                or probe["statement"] != 'SELECT id FROM "audit"."ledger"'):
            raise ValueError("权限证据与实际查询无法对应")
        read = probe["exit"] == 0
        if (read and probe["output"] != "7") or (not read and probe["sqlstate"] != "42501"):
            raise ValueError("实读没有返回预期数据或权限诊断")
        if read != (report["effective"] and report["schema_usage"]):
            raise ValueError("课程表的实读与表权限、模式权限不一致")
        stages.append((event["stage"], i + 1, report, probe, read))
    if [s[0] for s in stages] != list(LABELS):
        raise ValueError("验收阶段不完整或顺序有误")
    return stages


def code(value):
    return escape(json.dumps(value, ensure_ascii=False, indent=2))


def badge(value, yes, no):
    label, klass = (yes, "yes") if value else (no, "no")
    return f'<span class="{klass}">{label}</span>'


def delegation_evidence(trace):
    actions = [(i, r) for i, r in enumerate(trace) if r["event"] == "delegation"]
    if [(r["action"], r["exit"]) for _, r in actions] != [("grant", 0), ("revoke", 0), ("grant", 4)]:
        raise ValueError("转授操作记录不完整")
    source = trace[0]["target"]
    recipient = actions[0][1]["target"]
    if recipient["role"] == source["role"] or recipient != dict(source, role=recipient["role"]):
        raise ValueError("转授的对象与工单不一致")
    output = []
    for i, action in actions:
        if action["role"] != source["role"] or action["target"] != recipient:
            raise ValueError("转授的授予方或接收方发生变化")
        reply = action["reply"]
        index = i + 1
        if action["action"] == "grant" and action["exit"] == 0:
            item = trace[index]
            expected_entry = dict(via="direct", grantee=recipient["role"], grantor=source["role"], grantable=False)
            if (item["event"] != "recipient" or item["report"]["entries"] != [expected_entry]
                    or any(item["report"][k] != v for k, v in recipient.items())):
                raise ValueError("接收方 ACL 与转授记录不符")
            index += 1
        probe = trace[index]
        allowed = action["action"] == "grant" and action["exit"] == 0
        if (reply["operation"] != action["action"] or reply["ok"] is not (action["exit"] == 0)
                or probe["event"] != "sql" or probe["database"] != source["database"]
                or probe["role"] != recipient["role"] or probe["statement"] != 'SELECT id FROM "audit"."ledger"'
                or ((probe["exit"], probe["output"], probe["sqlstate"]) !=
                    ((0, "7", None) if allowed else (1, "", "42501")))):
            raise ValueError("接收方实读或工具结果与转授记录不符")
        if action["exit"] and reply["error"]["details"] != {"native_exit": 0, "sqlstate": "01007"}:
            raise ValueError("缺少转授失败的原生告警")
        output.append((i + 1, trace[i:index + 1]))
    return output


def build(trace):
    rows, details = [], []
    observations = reconcile(trace)
    for stage, line, report, probe, read in observations:
        label = LABELS[stage]
        origins = "、".join(ROUTES[k] for k in dict.fromkeys(e["via"] for e in report["entries"])) or "无匹配项"
        if report["superuser"]:
            origins += " · 超级用户"
        if report["ownership"]:
            origins += " · 所有者权限"
        rows.append(f'<tr><th scope="row"><a href="#{stage}">{label}</a></th>'
                    f'<td>{badge(report["effective"], "有", "无")}</td><td>{badge(report["grant_option"], "有", "无")}</td>'
                    f'<td>{badge(report["schema_usage"], "有", "无")}</td><td>{badge(read, "读回 7", "42501")}</td><td>{origins}</td></tr>')
        details.append(f'<details id="{stage}"><summary>{label}<small>第 {line}、{line+1} 行</small></summary>'
                       f'<p>检查角色 <code>{escape(report["role"])}</code></p><h3>MCP 权限解释及独立布尔检查</h3>'
                       f'<pre>{code(trace[line-1])}</pre><h3>以该角色实际执行的 SQL</h3><pre>{code(probe)}</pre></details>')
    answers = []
    cases = [i for i, r in enumerate(trace) if r["event"] == "agent_case"]
    stages = {stage: report for stage, _, report, _, _ in observations}
    for start, stop in zip(cases, cases[1:] + [len(trace)]):
        stage = trace[start]["stage"]
        report = stages[stage]
        target = {key: report[key] for key in trace[0]["target"]}
        calls = {}
        observed = False
        answered = False
        for i, record in enumerate(trace[start + 1:stop], start + 2):
            if record["event"] == "mcp_prompt" and record["arguments"] != target:
                raise ValueError("模型工单目标与观测对象不一致")
            if record["event"] == "tool_call" and record["name"] == "privilege-explain":
                calls[record["id"]] = {"schema": "public", **json.loads(record["arguments"])}
            if record["event"] == "tool_result" and record["payload"]["ok"]:
                if calls.get(record["id"]) != target or record["payload"]["result"] != report:
                    raise ValueError("模型使用的工具输入或观测与实测不一致")
                observed = True
            if record["event"] == "answer":
                facts = access_review.verify(record["model_text"], {"privilege-explain": report})
                if not observed or answered or facts != record["verified_facts"]:
                    raise ValueError("模型原答缺少对应的工具证据")
                answers.append(f'<details><summary>{LABELS[stage]}<small>第 {i} 行</small></summary>'
                               f'<pre>{escape(record["model_text"])}</pre></details>')
                answered = True
        if not answered:
            raise ValueError("模型工单缺少原答")
    forwarding = []
    for title, (line, records) in zip(("持有转授权时授予 SELECT", "收回接收方的 SELECT", "失去转授权后再次尝试"),
                                      delegation_evidence(trace)):
        forwarding.append(f'<details><summary>{title}<small>第 {line}–{line+len(records)-1} 行</small></summary>'
                          f'<pre>{code(records)}</pre></details>')
    model = ("<section><h2>模型工单原答</h2>" + "".join(answers) + "</section>") if answers else ""
    template = (DEMO / "templates/access.html").read_text(encoding="utf-8")
    return template.replace("<!--ROWS-->", "".join(rows)).replace("<!--DETAILS-->", "".join(details)).replace("<!--MODEL-->", model).replace("<!--FORWARD-->", "".join(forwarding))


if __name__ == "__main__":
    events = [json.loads(line) for line in RECORD.read_text(encoding="utf-8").splitlines()]
    (DEMO / "权限复核.html").write_text(build(events), encoding="utf-8")
