"""Reconcile a collector trace with independent byte reads and render an offline report."""
import base64
import json
from html import escape
from pathlib import Path

DEMO = Path(__file__).resolve().parent
RECORD = DEMO/"records/log-follow.jsonl"
BENCHMARK = DEMO/"records/log-follow-benchmark.json"
STAGES = {"baseline":"记录当前末尾","first":"读取第一条","retry":"重试同一游标","resume":"重启 MCP 后续读",
          "idle":"空闲轮询","stale":"轮转后提交旧游标","new_file":"从新文件头恢复"}


def reconcile(trace):
    if not trace or trace[0]["event"]!="begin" or trace[-1]["event"]!="pass":
        raise ValueError("验收记录不完整")
    marker = trace[0]["marker"]
    rotated = trace[-1]["rotated"]
    if trace[-1]["marker"] != marker or type(rotated) is not bool:
        raise ValueError("记录首尾不一致")
    pages = [(i,r) for i,r in enumerate(trace,1) if r["event"]=="page"]
    stages = list(STAGES) if rotated else list(STAGES)[:5]
    if [r["stage"] for _,r in pages] != stages:
        raise ValueError("缺少必要阶段或阶段顺序错误")
    results = {r["stage"]:r["result"] for _,r in pages}
    expected_inputs = {"baseline":"end","first":results["baseline"]["next_cursor"],
                       "retry":results["baseline"]["next_cursor"],"resume":results["first"]["next_cursor"],
                       "idle":results["resume"]["next_cursor"],"stale":results["idle"]["next_cursor"],"new_file":"begin"}
    counts = {"baseline":0,"first":1,"retry":1,"resume":1,"idle":0,"stale":0,"new_file":1}
    for _,page in pages:
        stage, result = page["stage"],page["result"]
        if (page["arguments"]!={"cursor":expected_inputs[stage],"contains":marker,"lines":1}
                or len(result["records"])!=counts[stage]):
            raise ValueError("游标传递、过滤条件或返回条数不符")
        if stage == "stale":
            if result["status"]!="reset_required" or result["reason"]!="replaced" or result["next_cursor"] is not None:
                raise ValueError("轮转应明确报告文件替换")
            continue
        if (result["status"]!="ok" or not 0<=result["start_offset"]<=result["next_offset"]<=result["snapshot_bytes"]
                or result["skipped_oversize"] or not result["next_cursor"]):
            raise ValueError("游标页无效")
        if stage!="new_file" and result["source_id"]!=results["baseline"]["source_id"]:
            raise ValueError("轮转前文件身份改变")
        for record in result["records"]:
            if not result["start_offset"]<=record["start"]<record["end"]<=result["next_offset"]:
                raise ValueError("返回行超出游标区间")
    if (results["baseline"]["next_offset"]!=results["baseline"]["snapshot_bytes"]
            or not results["first"]["has_more"] or results["idle"]["has_more"]
            or results["first"]["records"]!=results["retry"]["records"]
            or results["first"]["next_cursor"]!=results["retry"]["next_cursor"]
            or results["resume"]["start_offset"]!=results["first"]["next_offset"]
            or results["idle"]["start_offset"]!=results["resume"]["next_offset"]):
        raise ValueError("重试或续读偏移不一致")
    sessions = [i for i,r in enumerate(trace,1) if r["event"]=="session"]
    steps = {r["stage"]:i for i,r in pages}
    if len(sessions)!=2 or not sessions[0]<steps["baseline"]<steps["retry"]<sessions[1]<steps["resume"]:
        raise ValueError("缺少 MCP 重启证据")
    if rotated and (results["stale"]["source_id"]!=results["new_file"]["source_id"]
                    or results["new_file"]["source_id"]==results["baseline"]["source_id"]
                    or results["new_file"]["start_offset"]!=0):
        raise ValueError("新文件身份或读取起点不符")
    native = [r for r in trace if r["event"]=="bytes"]
    numbered = ["first","resume"] + (["new_file"] if rotated else [])
    if [r["number"] for r in native]!=list(range(1,len(numbered)+1)):
        raise ValueError("缺少原文件读回证据")
    first_file = trace[0]["collector"]["file"]
    last_file = first_file
    if rotated:
        rotation, = [r for r in trace if r["event"]=="rotation"]
        if rotation["old_file"]!=first_file or not rotation["new_file"]:
            raise ValueError("收集器文件名不符")
        last_file = rotation["new_file"]
    for evidence,stage in zip(native,numbered):
        result = results[stage]
        row, = result["records"]
        raw = base64.b64decode(evidence["raw_base64"],validate=True)
        if (evidence["source_id"]!=result["source_id"] or evidence["start"]!=row["start"]
                or evidence["end"]!=row["end"] or len(raw)!=row["end"]-row["start"]
                or evidence["file"]!=Path(last_file if stage=="new_file" else first_file).name
                or not raw.endswith(b"\n") or b"\n" in raw[:-1]
                or raw[:-1].removesuffix(b"\r").decode("utf-8","replace")!=row["text"]
                or f'{marker} / {evidence["number"]} 中文' not in row["text"]):
            raise ValueError("告警原文、文件身份或字节区间不符")
    consumers = [r for r in trace if r["event"]=="consumer"]
    wanted = ["baseline","first","resume"] + (["stale","new_file"] if rotated else [])
    if [r["stage"] for r in consumers]!=wanted:
        raise ValueError("缺少检查点客户端的运行记录")
    saved = None
    for run in consumers:
        stage = run["stage"]
        output = run["output"]
        if stage=="stale":
            if run["exit"]!=4 or run["checkpoint"]!=saved or [r["event"] for r in output]!=["reset_required"]:
                raise ValueError("轮转时未保留原检查点")
        else:
            kinds = ["reset_required","page"] if stage=="new_file" else ["page"]
            if run["exit"]!=0 or [r["event"] for r in output]!=kinds:
                raise ValueError("检查点客户端事件顺序错误")
            result = output[-1]["result"]
            if (result["records"]!=results[stage]["records"] or result["source_id"]!=results[stage]["source_id"]
                    or (stage!="baseline" and result["next_cursor"]!=results[stage]["next_cursor"])
                    or run["checkpoint"]!={"version":1,"cursor":result["next_cursor"]}):
                raise ValueError("JSON 调用的记录、游标或检查点与实测不符")
            saved = run["checkpoint"]
        if stage in ("stale","new_file") and output[0]!={"event":"reset_required","reason":"replaced",
                                                         "source_id":results["stale"]["source_id"]}:
            raise ValueError("检查点客户端与 MCP 对文件替换的判断不一致")
    return pages,native


def code(value):
    return escape(json.dumps(value,ensure_ascii=False,indent=2))


def build(trace, benchmark):
    pages,native = reconcile(trace)
    rows,details = [],[]
    for line,page in pages:
        stage = page["stage"]
        r = page["result"]
        offset = "—" if stage=="stale" else f'{r["start_offset"]:,} → {r["next_offset"]:,}'
        state = "需重定位" if stage=="stale" else ("可继续" if r["has_more"] else "本页已读完")
        rows.append(f'<tr><th scope="row"><a href="#{stage}">{STAGES[stage]}</a></th>'
                    f'<td>{offset}</td><td>{len(r["records"])}</td><td>{state}</td></tr>')
        details.append(f'<details id="{stage}"><summary>{STAGES[stage]} · 实录第 {line} 行</summary><pre>{code(page)}</pre></details>')
    for line,run in enumerate(trace,1):
        if run["event"]=="consumer":
            details.append(f'<details><summary>检查点客户端 · {STAGES[run["stage"]]} · 实录第 {line} 行</summary>'
                           f'<pre>{code(run)}</pre></details>')
    witnesses = []
    for row in native:
        raw = base64.b64decode(row["raw_base64"])
        text = raw[:-1].removesuffix(b"\r").decode("utf-8","replace")
        witnesses.append(f'<details><summary>告警 {row["number"]} · {len(raw)} 字节 · [{row["start"]}, {row["end"]})</summary>'
                         f'<p><code>{escape(row["file"])}</code></p><pre>{escape(text)}</pre><pre>{raw.hex(" ")}</pre></details>')
    idle = benchmark["idle"]
    comparison = (f'在 {benchmark["seed_bytes"]//1048576} MiB 的固定文件上，建立游标后连续轮询 {benchmark["idle_polls"]} 次。'
                  f'尾部检索读取了 {idle["logs"]["read_bytes"]:,} 字节，游标续读读取了 {idle["log-follow"]["read_bytes"]:,} 字节。'
                  f'首次定位另读 {benchmark["cursor_setup_read_bytes"]} 字节。数值统计 Python 文件读取接口实际返回的字节。')
    return ((DEMO/"templates/log_follow.html").read_text(encoding="utf-8").replace("<!--ROWS-->","".join(rows))
            .replace("<!--DETAILS-->","".join(details)).replace("<!--BYTES-->","".join(witnesses))
            .replace("<!--BENCH-->",comparison))


if __name__=="__main__":
    trace = [json.loads(l) for l in RECORD.read_text(encoding="utf-8").splitlines()]
    (DEMO/"日志续读.html").write_text(build(trace,json.loads(BENCHMARK.read_text(encoding="utf-8"))),encoding="utf-8")
