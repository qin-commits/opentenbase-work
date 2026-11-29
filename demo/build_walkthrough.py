"""Build a self-contained review page or export an original inspect response."""
import argparse
import json
import sys
from html import escape
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

DEMO = Path(__file__).resolve().parent
sys.path.insert(0, str(DEMO.parent / "skills/opentenbase-ops/scripts"))
from maintenance_check import maintenance_check
from snapshot_diff import compare

PHASES = {
    "node-before": "维护前", "node-stopped": "DN 已停止", "node-restored": "DN 已恢复",
    "cluster-before": "停机前", "cluster-stopped": "实例已停止",
    "work-before": "维护前", "work-during": "停机后", "work-after": "恢复后", "work-catalog": "停机后",
}
CASES = [
    ("停止数据节点", "node-before", "node-stopped"),
    ("恢复数据节点", "node-stopped", "node-restored"),
    ("核对维护前后", "node-before", "node-restored"),
    ("停止整个实例", "cluster-before", "cluster-stopped"),
]
STATE = {"running": "运行", "stopped": "停止", "unknown": "未知", None: "缺少明细"}
PLANE = {"control": "控制面", "catalog": "SQL 目录"}
AVAILABILITY = {"available": "可见", "summary_only": "仅有汇总", "unavailable": "不可用"}


def read_data():
    captures = {}
    events = {}
    for prefix, filename, labels in (
        ("node", "maintenance.jsonl", ("node-before", "node-stopped", "node-restored")),
        ("cluster", "acceptance.log", ("cluster-before", "cluster-stopped")),
        ("work", "maintenance-check.jsonl", ("work-before", "work-during", "work-after")),
    ):
        rows = []
        for number, line in enumerate((DEMO / "records" / filename).read_text(encoding="utf-8").splitlines(), 1):
            if line.startswith("{") or " ... {" in line:
                rows.append((number, json.loads(line[line.index("{"):])))
        observations = [(n, r["response"]) for n, r in rows if r.get("response", {}).get("operation") == "inspect"
                        and r.get("event") != "catalog_only_inspection"]
        if prefix == "work":
            partial, = [(n, r) for n, r in rows if r.get("event") == "catalog_only_inspection"]
            captures["work-catalog"] = partial[1]["response"], filename, partial[0]
        if len(observations) != len(labels) or any(not reply["ok"] for _, reply in observations):
            raise ValueError(f"{filename} 缺少预期的巡检记录")
        for label, (n, reply) in zip(labels, observations):
            captures[label] = (reply, filename, n)
        events[prefix] = rows
    verify_work_orders(captures, events["work"])
    return captures, events


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2)


def download(value, filename, title):
    href = "data:application/json;charset=utf-8," + quote(dump(value) + "\n", safe="")
    return f'<a class="download" href="{href}" download="{filename}.json">{title} ↓</a>'


def jobs_evidence(events, first, last, filename):
    # Include the action around each snapshot, including the SQL readback and idempotent retry.
    end = last
    following = next(((n, row) for n, row in events if n > last), None)
    if following:
        n, row = following
        if row.get("event") == "restored" or (
            row.get("name") == "stop" and row["response"]["result"].get("mode") == "unchanged"
        ):
            end = n
    details = []
    for n, row in events:
        if not first <= n <= end:
            continue
        reply = row.get("response", {})
        name = reply.get("operation")
        if name in ("start", "stop", "inspect", "nodes"):
            args = row.get("arguments", row.get("request", {}).get("arguments", {}))
            title = "otbctl " + name
            if "node" in args:
                title += " --node " + args["node"]
            if args.get("apply"):
                title += " --apply"
        elif row.get("event") == "restored":
            title = "恢复后的 DN 直接查询"
        else:
            continue
        details.append(f'<details><summary><code>{escape(title)}</code><small>行 {n}</small></summary>'
                       f'<pre>{escape(dump(row))}</pre></details>')
    return f'<p class="source">原始采集文件 <a href="records/{filename}">{filename}</a></p>' + "".join(details)


def state_bars(label, summary):
    bar = "".join(f'<i class="{s}" style="flex:{summary[s]}"></i>' for s in ("running", "stopped", "unknown") if summary[s])
    return (f'<div class="chartrow"><span>{label}</span><div class="bar" aria-hidden="true">{bar}</div>'
            f'<b>{summary["running"]}/{summary["total"]} 运行</b></div>')


def inventory(rows):
    body = []
    for row in rows:
        sources = "、".join(PLANE[s] for s in row["sources"])
        body.append(f'<tr><th>{escape(row["name"])}</th><td><code>{escape(row["endpoint"])}</code></td>'
                    f'<td>{STATE[row["state"]]}</td><td>{escape(row["type"] or "未知")}</td><td>{sources}</td></tr>')
    return ('<details><summary>查看对照时刻的节点清单</summary><div class="scroll"><table>'
            '<thead><tr><th>节点</th><th>端点</th><th>状态</th><th>类型</th><th>观测来源</th></tr></thead>'
            '<tbody>' + "".join(body) + '</tbody></table></div></details>')


def panel(i, case, captures, events):
    title, old, new = case
    a, file, start = captures[old]
    b, same_file, stop = captures[new]
    assert file == same_file
    diff = compare(a["result"], b["result"])
    verdict = {"changed": "观测到变化", "unchanged": "两次观测一致", "inconclusive": "证据不足"}[diff["verdict"]]
    metrics = []
    for source, coverage in diff["coverage"].items():
        plane = PLANE[source]
        origin = AVAILABILITY[coverage["before"]]
        destination = AVAILABILITY[coverage["after"]]
        n = sum(r["source"] == source for r in diff["changes"])
        desc = f"{n} 条变化" if coverage["comparable"] else "缺少一侧明细"
        metrics.append(f'<div class="metric"><span>{plane}</span><strong>{desc}</strong><small>{origin} → {destination}</small></div>')

    changes = []
    for row in diff["changes"]:
        if row["source"] == "control":
            previous, current = (STATE.get(row[k], row[k]) if row[k] is not None else "无此端点" for k in ("before", "after"))
        else:
            previous, current = (", ".join(row[k]) if row[k] is not None else "无此登记" for k in ("before", "after"))
        changes.append(f'<tr><th>{escape(row["name"])}</th><td><code>{escape(row["endpoint"])}</code></td>'
                       f'<td>{PLANE[row["source"]]}</td><td>{escape(previous)} → <b>{escape(current)}</b></td></tr>')
    table = ('<div class="scroll"><table><thead><tr><th>节点</th><th>端点</th><th>来源</th><th>观测变化</th></tr></thead>'
             '<tbody>' + "".join(changes) + '</tbody></table></div>') if changes else '<p class="blank">可比来源中没有节点变化。</p>'
    if not diff["coverage"]["catalog"]["comparable"]:
        table += '<p class="notice">本次 SQL 目录不可用。目录增删无法判定，控制面仍可报告节点停机。</p>'
    graphs = "".join(state_bars(label, diff["control_summary"][key]) for label, key in (("基线", "before"), ("对照", "after")))
    payload = {"ok": True, "operation": "compare", "result": diff}
    downloads = " ".join([download(a, "before", "基线 JSON"), download(b, "after", "对照 JSON"),
                          download(payload, "comparison", "比较结果")])
    return f'''<section class="case" id="case-{i}" aria-labelledby="title-{i}">
<div class="casehead"><div><div class="path">{PHASES[old]} <span>→</span> {PHASES[new]}</div>
<h2 id="title-{i}">{title}</h2></div><span class="verdict">{verdict}</span></div>
<div class="overview"><div class="chart"><h3>节点运行情况</h3>{graphs}
<div class="legend"><span>运行</span><span>停止</span></div></div><div class="metrics">{"".join(metrics)}</div></div>
<h3>节点差异</h3>{table}{inventory(b["result"]["nodes"])}<h3>原始请求与响应</h3>{jobs_evidence(events[old.split("-")[0]], start, stop, file)}
<div class="export"><div><h3>用 CLI 复核</h3><code>otbctl compare --before before.json --after after.json</code></div>
<div class="downloads">{downloads}</div></div></section>'''


REVIEW_PHASES = {"before": "work-before", "during": "work-during", "after": "work-after"}


class WorkOrder(NamedTuple):
    node: str
    during: str
    title: str
    verdict: str


WORK_ORDERS = {
    "dn0002": WorkOrder("dn0002", "work-during", "实际维护 DN", "met"),
    "cn0001": WorkOrder("cn0001", "work-during", "改为核对 CN", "violated"),
    "catalog-only": WorkOrder("dn0002", "work-catalog", "中途仅采集 SQL 目录", "inconclusive"),
}


def maintenance_request(captures, scenario="dn0002"):
    order = WORK_ORDERS[scenario]
    phases = dict(REVIEW_PHASES, during=order.during)
    args = {phase: captures[label][0]["result"] for phase, label in phases.items()}
    return {"operation": "maintenance-check", "arguments": dict(node=order.node, **args)}


def verify_work_orders(captures, rows):
    if not rows or rows[0][1].get("event") != "initialize" or rows[-1][1].get("event") != "pass":
        raise ValueError("维护验收实录缺少 MCP 会话起止记录")
    reviewed = [(i, event) for i, event in rows if event.get("name") == "maintenance-check"]
    recovered = [i for i, event in rows if event.get("event") == "restored"
                 and event.get("node") == "dn0002" and event.get("direct_sql") == 1]
    if (len(reviewed) != len(WORK_ORDERS) or len(recovered) != 1
            or not captures["work-during"][2] < captures["work-catalog"][2] < captures["work-after"][2]
            or not captures["work-after"][2] < recovered[0] < reviewed[0][0]):
        raise ValueError("缺少停机期间的采样、恢复后的 SQL 回读或验收工单")
    actions = [(i, event["name"]) for i, event in rows if event.get("name") in ("stop", "start")
               and event.get("arguments") == {"node": "dn0002", "apply": True}
               and event["response"]["result"].get("mode") == "applied"]
    if ([name for _, name in actions] != ["stop", "start"]
            or not captures["work-before"][2] < actions[0][0] < captures["work-during"][2]
            or not captures["work-catalog"][2] < actions[1][0] < captures["work-after"][2]):
        raise ValueError("节点启停动作与巡检顺序不一致")
    limited = captures["work-catalog"][0]["result"]["sources"]
    if limited["control"].get("error", {}).get("code") != "config" or not limited["catalog"]["ok"]:
        raise ValueError("缺少只采集到目录的原始证据")
    for (_, event), scenario in zip(reviewed, WORK_ORDERS):
        request = maintenance_request(captures, scenario)
        result = maintenance_check(**request["arguments"])
        if (event.get("arguments") != request["arguments"] or result["verdict"] != WORK_ORDERS[scenario].verdict
                or event.get("response") != {"ok": True, "operation": "maintenance-check", "result": result}):
            raise ValueError(f"{scenario} 的原始工单、巡检内容或 MCP 响应与复算不一致")


def work_order(captures, scenario):
    order = WORK_ORDERS[scenario]
    request = maintenance_request(captures, scenario)
    review = maintenance_check(**request["arguments"])
    checks = review["checks"]
    labels = {"met": "符合", "violated": "不符合", "inconclusive": "证据不足"}
    rows = []
    for phase, label in dict(REVIEW_PHASES, during=order.during).items():
        sample = checks["target_cycle"]["phases"][phase]
        matches = sample["matches"]
        states = "控制面不可用" if matches is None else "、".join(STATE[r["state"]] for r in matches)
        rows.append(f'<tr><th>{PHASES[label]}</th><td>{STATE[sample["expected"]]}</td><td>{states}</td>'
                    f'<td>第 {captures[label][2]} 行</td></tr>')
    metrics = []
    for key, label in (("other_control_nodes", "其他控制节点"), ("catalog", "SQL 目录登记")):
        check = checks[key]
        source = "catalog" if key == "catalog" else "control"
        visible = sum(v == "available" for v in review["coverage"][source].values())
        metrics.append(f'<div class="metric"><span>{label}</span><strong>{labels[check["verdict"]]}</strong>'
                       f'<small>{check["observed_endpoints"]} 个端点 · {visible}/3 次明细 · {len(check["exceptions"])} 项异常</small></div>')
    filename = f"maintenance-{scenario}"
    return f'''<article class="order" data-node="{scenario}">
<div class="casehead"><h3>工单目标 <code>{order.node}</code></h3><span class="verdict {review["verdict"]}">{labels[review["verdict"]]}</span></div>
<h3>目标节点的三次观测</h3><div class="scroll"><table><thead><tr><th>巡检阶段</th><th>计划状态</th><th>实测状态</th><th>原始记录</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>
<p class="source"><a href="records/maintenance-check.jsonl">查看本次 OpenTenBase V5.21 巡检与三次验收</a></p>
<div class="metrics review-metrics">{"".join(metrics)}</div>
<p>以上结论覆盖三次采样。两次巡检之间的服务可用性和停机时长需要连续观测。</p>
<details><summary>查看三项判定及端点证据</summary><pre>{escape(dump(review))}</pre></details>
<div class="export"><h3>用安装后的 CLI 复核</h3><code>otbctl invoke &lt; {filename}.json</code>
<div class="downloads">{download(request, filename, "下载本工单请求")}</div></div></article>'''


def review_panel(captures):
    options = "".join(f'<option value="{key}">{order.title}</option>' for key, order in WORK_ORDERS.items())
    orders = "".join(work_order(captures, scenario) for scenario in WORK_ORDERS)
    return (f'''<section class="case" aria-labelledby="review-heading"><h2 id="review-heading">单节点维护验收</h2>
<p>维护前后均为四个节点运行。可切换工单目标，也可查看同次停机中只有 CN 目录连接的观察者能确认什么。</p>
<label class="order-picker" for="review-node">选择验收条件
<select id="review-node">{options}</select></label>'''
            + orders + "</section>")


def build(captures, events):
    choices = []
    for i, name in enumerate(["单节点维护验收", *(case[0] for case in CASES)]):
        checked = " checked" if i == 0 else ""
        choices.append(f'<label><input type="radio" name="case" value="{i}"{checked}>'
                       f'<span>{name}<b aria-hidden="true">↗</b></span></label>')
    template = (DEMO / "templates/walkthrough.html").read_text(encoding="utf-8")
    return template.replace("<!--CHOICES-->", "".join(choices)).replace(
        "<!--PANELS-->", "\n".join([review_panel(captures)] + [panel(i, case, captures, events) for i, case in enumerate(CASES)]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--maintenance-request", nargs="?", const="dn0002", choices=WORK_ORDERS, help="从实录导出单节点工单的指定验收条件")
    output.add_argument("--snapshot", choices=PHASES, help="输出一份来自真实记录的 inspect JSON")
    args = parser.parse_args()
    captures, events = read_data()
    if args.snapshot:
        print(dump(captures[args.snapshot][0]))
    elif args.maintenance_request:
        print(dump(maintenance_request(captures, args.maintenance_request)))
    else:
        (DEMO / "单节点维护.html").write_text(build(captures, events), encoding="utf-8")
