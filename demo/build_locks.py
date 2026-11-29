"""Reconcile the course lock queue and render the offline walkthrough."""
import json
from html import escape
from pathlib import Path

import lock_review

DEMO = Path(__file__).resolve().parent
RECORD = DEMO / "records/locks.jsonl"
NAMES = {"holder": "先行查询", "maintenance": "维护事务", "reader": "后续查询"}
STAGES = {
    "clear": ("建立连接", "三个会话均已连接，尚未请求实验表的关系锁。"),
    "held": ("先行查询持锁", "先行查询已经读到 7。其事务保持打开，AccessShareLock 仍在。"),
    "writer_wait": ("维护事务排队", "维护事务请求 AccessExclusiveLock，与先行查询持有的 AccessShareLock 冲突。"),
    "queue": ("后续查询排队", "两次查询请求的 AccessShareLock 彼此兼容。后续查询仍须等排在前面的维护事务，维护事务又在等先行查询。"),
    "handoff": ("维护取得锁", "先行查询回滚后，维护事务已经获得独占锁。后续查询继续等待，链终点随之改变。"),
    "reader_resumed": ("后续查询恢复", "维护事务回滚后，后续查询读回了 7，其事务仍持有 AccessShareLock。"),
    "finished": ("事务结束", "后续查询也已回滚，三个会话在实验表上的关系锁均已释放。"),
}
SHARE, EXCLUSIVE = "AccessShareLock", "AccessExclusiveLock"


def stages(trace):
    if not trace or trace[0]["event"] != "begin" or trace[-1] != {"event":"pass", "database":trace[0]["database"]}:
        raise ValueError("验收记录首尾不完整")
    clients, = [r["pids"] for r in trace if r["event"] == "clients"]
    if set(clients) != set(NAMES) or not all(type(p) is int and p > 0 for p in clients.values()) or len(set(clients.values())) != 3:
        raise ValueError("会话 PID 不完整")
    h, m, r = (clients[k] for k in NAMES)
    expected = [
        ([], {}, []), ([(h, SHARE, True)], {}, []),
        ([(h, SHARE, True), (m, EXCLUSIVE, False)], {m:[h]}, [h]),
        ([(h, SHARE, True), (m, EXCLUSIVE, False), (r, SHARE, False)], {m:[h], r:[m]}, [h]),
        ([(m, EXCLUSIVE, True), (r, SHARE, False)], {r:[m]}, [m]),
        ([(r, SHARE, True)], {}, []), ([], {}, []),
    ]
    samples = [(i, row) for i, row in enumerate(trace, 1) if row["event"] == "observation"]
    if [row["stage"] for _, row in samples] != list(STAGES):
        raise ValueError("锁队列阶段缺失或顺序错误")
    for (_, sample), (locks, edges, ends) in zip(samples, expected):
        report = sample["result"]
        rows = sample["native_rows"]
        if (report["database"] != trace[0]["database"] or sample["database"] != report["database"]
                or report["node"] != samples[0][1]["result"]["node"] or report["truncated"] is not False
                or report["other_blocker_pids"] or report["prepared_transaction_blocker"] is not False):
            raise ValueError("采样范围不一致")
        if (any(type(row["granted"]) is not bool for row in rows)
                or sorted((row["pid"], row["mode"], row["granted"]) for row in rows) != sorted(locks)):
            raise ValueError("原生 pg_locks 与实验阶段不符")
        waiters = report["waiters"]
        expected_requests = {pid: mode for pid, mode, granted in locks if not granted}
        if (report["waiter_count"] != len(edges) or len(waiters) != len(edges)
                or {w["pid"]: w["blocker_pids"] for w in waiters} != edges or report["terminal_blocker_pids"] != ends
                or any(w["requests"] != [{"lock_type":"relation", "mode":expected_requests[w["pid"]]}] for w in waiters)):
            raise ValueError("工具报告与实际锁队列不符")
    return clients, samples


def original_answer(trace, report, next_sample, stage):
    starts = [i for i, r in enumerate(trace) if r["event"] == "agent_case" and r["stage"] == stage]
    if not starts:
        return ""
    start, = starts
    end, = [i for i, r in enumerate(trace) if r["event"] == "agent_done" and r["stage"] == stage]
    if start >= end or trace[start]["database"] != report["database"]:
        raise ValueError("模型工单范围错误")
    trace = trace[start + 1:end]
    answers = [r for r in trace if r["event"] == "answer"]
    session, = [r for r in trace if r["event"] == "session"]
    answer, = answers
    if session["environment"] != "configured-cluster" or "lock-waits" not in session["tools"] or "stop" in session["tools"]:
        raise ValueError("模型连接与真实只读工单不符")
    calls = {r["id"] for r in trace if r["event"] == "tool_call" and r["name"] == "lock-waits"
             and json.loads(r["arguments"]) == {"database": report["database"]}}
    def same_queue(other):
        return (isinstance(other, dict) and report["sampled_at"] <= other["sampled_at"] <= next_sample["sampled_at"]
                and other == dict(report, sampled_at=other["sampled_at"]))
    if not any(r["id"] in calls and same_queue(r["payload"].get("result")) for r in trace if r["event"] == "tool_result"):
        raise ValueError("模型没有读取对应队列")
    if lock_review.verify(answer["model_text"], {"lock-waits": report}) != answer["verified_facts"]:
        raise ValueError("模型原答与核对记录不符")
    return '<details><summary>本地千问的工单原答</summary><pre>' + escape(answer["model_text"]) + '</pre></details>'


def code(obj):
    return escape(json.dumps(obj, ensure_ascii=False, indent=2))


def prepared_panel(trace, clients):
    samples = [(i, r) for i, r in enumerate(trace, 1) if r["event"] in ("prepared_wait", "prepared_released")]
    if not samples:
        return ""
    (line, held), (last, released) = samples
    waiting = held["result"]
    ready = released["result"]
    reader = clients["reader"]
    raw = held["native_rows"]
    if (held["event"] != "prepared_wait" or released["event"] != "prepared_released"
            or waiting["database"] != trace[0]["database"] or released["gid"] != held["gid"]
            or ready["database"] != waiting["database"] or ready["node"] != waiting["node"]
            or not any(r["pid"] is None and r["granted"] is True and r["mode"] == EXCLUSIVE for r in raw)
            or not any(r["pid"] == reader and r["granted"] is False and r["mode"] == SHARE for r in raw)
            or waiting["waiter_count"] != 1 or waiting["waiters"] != [
                {"pid": reader, "requests": [{"lock_type": "relation", "mode": SHARE}], "blocker_pids": [0]}]
            or waiting["prepared_transaction_blocker"] is not True or waiting["terminal_blocker_pids"] != []
            or ready["waiter_count"] != 0 or ready["waiters"] or ready["prepared_transaction_blocker"] is not False):
        raise ValueError("已准备事务的原生锁、阻塞 PID 或释放结果不一致")
    answer = original_answer(trace, waiting, ready, "prepared")
    return (f'<section class="extra"><h2>阻塞 PID 为 0 时，谁持有锁？</h2>'
            f'<p>已准备事务保留了独占锁。pg_locks 将持锁进程列为 null，读请求 {reader} 的阻塞者列表为 [0]。'
            '观察角色读到了准备事务标志，当前库的会话终点为空。实验管理员回滚对应的准备事务后，'
            '查询恢复并读到 7，准备阶段插入的 99 也随之回滚。</p>'
            f'<details><summary>准备与释放 · 实录第 {line}、{last} 行</summary><pre>{code(held)}\n{code(released)}</pre></details>'
            f'{answer}</section>')


def build(trace):
    clients, samples = stages(trace)
    by_pid = {pid:k for k, pid in clients.items()}
    by_stage = {sample["stage"]: sample["result"] for _, sample in samples}
    tabs, panels = [], []
    for line, sample in samples:
        stage = sample["stage"]
        title, description = STAGES[stage]
        report = sample["result"]
        tabs.append(f'<a href="#{stage}">{title}</a>')
        native = {row["pid"]: row for row in sample["native_rows"]}
        waits = {r["pid"]: r["blocker_pids"] for r in report["waiters"]}
        rows = []
        for key, name in NAMES.items():
            pid = clients[key]
            held = native.get(pid)
            mode = held["mode"] if held else "—"
            state = ("已获得" if held["granted"] else "等待中") if held else "无请求"
            affected = "、".join(f'{NAMES[by_pid[p]]} ({p})' for p in waits.get(pid, [])) or "—"
            rows.append(f'<tr><th scope="row">{name} <small>{pid}</small></th><td>{mode}</td>'
                        f'<td class="{"waiting" if pid in waits else ""}">{state}</td><td>{affected}</td></tr>')
        ends = "、".join(f'{NAMES[by_pid[p]]} ({p})' for p in report["terminal_blocker_pids"]) or "无"
        detail = (f'<details><summary>原生表锁与 MCP 响应 · 实录第 {line} 行</summary>'
                  f'<pre>{code(sample)}</pre></details>')
        answer = ""
        control = ""
        if stage == "queue":
            answer = original_answer(trace, report, by_stage["handoff"], stage)
            for observation in trace:
                if observation["event"] == "cluster_status" and observation["stage"] == stage:
                    reply = observation["response"]
                    if reply["operation"] != "status" or reply["ok"] is not True:
                        raise ValueError("无法核对队列采样时的控制面")
                    status = reply["result"]
                    control = (f'<details><summary>控制面同时报告 {int(status["running"])} / {int(status["total"])} 个节点运行</summary>'
                               f'<pre>{code(reply)}</pre></details>')
        panels.append(f'<section id="{stage}" class="panel"><h2>{title}</h2><p>{description}</p>'
                      f'<p class="count">等待会话 <b>{report["waiter_count"]}</b>　链终点 <b>{ends}</b></p>'
                      '<div class="scroll" tabindex="0" aria-label="会话锁明细"><table><thead><tr><th>会话 / PID</th>'
                      '<th>实验表上的锁模式</th><th>授予状态</th><th>阻塞它的会话</th></tr></thead>'
                      f'<tbody>{"".join(rows)}</tbody></table></div>{detail}{control}{answer}</section>')
    template = (DEMO / "templates/locks.html").read_text(encoding="utf-8")
    return (template.replace("<!--TABS-->", "".join(tabs)).replace("<!--PANELS-->", "".join(panels))
            .replace("<!--PREPARED-->", prepared_panel(trace, clients)))


if __name__ == "__main__":
    trace = [json.loads(line) for line in RECORD.read_text(encoding="utf-8").splitlines()]
    (DEMO / "锁等待.html").write_text(build(trace), encoding="utf-8")
