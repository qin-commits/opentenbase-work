"""Render the live_mcp --ddl trace and its independent row checks as an offline report."""
import json
from collections import Counter
from html import escape
from pathlib import Path

DEMO = Path(__file__).resolve().parent
LABELS = ("建表后", "同一分片键写入 8 行", "追加 15 个不同键")


def format_json(value):
    return escape(json.dumps(value, ensure_ascii=False, indent=2))


def details(title, line, value):
    return (f'<details><summary>{title} <small>原始记录第 {line} 行</small></summary>'
            f'<pre>{format_json(value)}</pre></details>')


def read_events(path):
    lines = enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
    return [(n, json.loads(line)) for n, line in lines]


def model_response(events, first, last):
    answers = [(n, r) for n, r in events if first < n < last and r["event"] == "answer"]
    if not answers:
        return ""
    (line, record), = answers
    facts = json.loads(record["model_text"])
    if facts != record["verified_facts"]:
        raise ValueError("模型原答与验收记录不一致")
    if facts["status"] == "unsupported":
        summary = "工具没有执行计数，模型将总行数与最多节点均保留为 null。"
    elif facts["total_rows"] == 0:
        summary = "模型报告 0 行，最多节点名单为空。"
    else:
        ids = "、".join(str(node) for node in facts["largest_node_ids"])
        summary = f'模型报告 {facts["total_rows"]} 行，最多行的节点 ID 为 {ids}。'
    return '<p class="model">' + escape(summary) + '</p>' + details("查看模型原答与核对结果", line, record)


def render(events):
    if not events or events[-1][1].get("event") != "pass":
        raise ValueError("需要完整的 live_mcp --ddl 验收记录")
    observations = [(n, r) for n, r in events if r.get("name") == "table-placement" and r["event"] == "mcp"]
    checks = [(n, r) for n, r in events if r["event"] == "placement_check"]
    if len(observations) != 4 or len(checks) != 2:
        raise ValueError("缺少空表、两次写入、复制表或逐行对照")
    sections = []
    keys = Counter()
    for i, (title, (n, call)) in enumerate(zip(LABELS, observations)):
        report = call["response"]["result"]
        nodes = report["nodes"]
        total = report["total_rows"]
        if (report["status"] != "counted" or total != sum(node["rows"] for node in nodes)
                or call["arguments"] != observations[0][1]["arguments"] or (i == 0 and total != 0)):
            raise ValueError("节点计数与汇总不一致")
        trace = details("查看 MCP 工具响应", n, call)
        if i:
            line, evidence = checks[i - 1]
            inserted = [1] * 8 if i == 1 else list(range(2, 17))
            keys.update(inserted)
            if evidence["inserted_keys"] != inserted or Counter(key for key, node in evidence["rows"]) != keys:
                raise ValueError("写入的键无法与该阶段的逐行读回对应")
            counts = Counter(node for key, node in evidence["rows"])
            if not n < line < observations[i + 1][0] or counts != {r["node_id"]: r["rows"] for r in nodes if r["rows"]}:
                raise ValueError("逐行 SQL 与对应阶段的统计不一致")
            trace += details("查看独立 SQL 与逐行结果", line, evidence)
        rows = []
        for node in nodes:
            name = escape(node["name"] or "未登记")
            pct = node["share_pct"]
            share = "不适用" if pct is None else (
                f'<meter aria-hidden="true" min="0" max="100" value="{pct}"></meter> {pct:g}%')
            rows.append(f'<tr><th>{name}</th><td><code>{escape(str(node["node_id"]))}</code></td><td>{node["rows"]}</td>'
                        f'<td>{share}</td></tr>')
        sections.append(f'<section><div class="heading"><h2>{title}</h2><p><b>{total}</b> 行</p></div>'
                        '<div class="scroll"><table><thead><tr><th>数据节点</th><th>节点 ID</th><th>行数</th>'
                        '<th>可见行占比</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>'
                        + trace + model_response(events, n, observations[i + 1][0]) + '</section>')
    line, replica = observations[-1]
    result = replica["response"]["result"]
    if (result["locator"], result["status"]) != ("R", "unsupported"):
        raise ValueError("缺少复制表的分类结果")
    checks_html = '<h2>复制表的返回</h2><p>目录分布代码为 R，工具返回 unsupported 并省略行数。</p>'
    checks_html += details("查看复制表响应", line, replica)
    checks_html += model_response(events, line, events[-1][0])
    template = (DEMO / "templates/placement.html").read_text(encoding="utf-8")
    return template.replace("<!--STAGES-->", "\n".join(sections)).replace("<!--CHECKS-->", checks_html)


if __name__ == "__main__":
    page = render(read_events(DEMO / "records/placement.jsonl"))
    (DEMO / "分片落点.html").write_text(page, encoding="utf-8")
