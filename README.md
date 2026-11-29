# OpenTenBase 社区 CLI 与 Agent 技能包

`otbctl` 提供 19 个工具，涵盖 17 项 OpenTenBase 运维操作、双快照对比和三阶段维护验收。命令行、JSON 和 MCP 共用同一实现。管理员可以先预览变更，再查询数据库核对结果。Agent 可以发现工具、读取参数定义，并从结构化返回值区分输入错误、执行失败和集群降级。

| 真实集群上验证的问题 | 观测结果 | 离线演示 |
|---|---|---|
| Agent 重启后能接着读 CN 告警吗？ | 同一游标重试返回同一字节区间。重启后继续读取第二条告警，收集器轮转后旧游标报告文件替换。 | [日志续读与原文字节](demo/日志续读.html) |
| 两次查询都只读同一张表，后来的查询为什么被阻塞？ | 中间排队的维护事务请求独占锁。先行事务释放后，等待链终点转移到维护会话。 | [三会话锁等待](demo/锁等待.html) |
| 回收个人 SELECT 后为什么仍然能读？ | 角色继续通过组获得表权限。随后仅撤销模式 USAGE，实读就返回 `42501`。 | [11 次权限复核](demo/权限复核.html) |
| 分片表里的行实际落在哪个 DN？ | 两台 DN 分别承载 16 行和 7 行，MCP 统计与独立 SQL 相符。 | [分片落点](demo/分片落点.html) |
| 单独停止并恢复 `dn0002` 后，怎样验证工单？ | 三次巡检显示该 DN 在原端点运行、停止、恢复。其余三个控制节点状态及四个目录端点的登记均一致。 | [巡检变更分析](demo/单节点维护.html) · [模型原答](demo/records/incident.jsonl) · [基础运维中文字幕](demo/运维演示字幕.html) |

| 作业提交项 | 入口 | 可以复核的内容 |
|---|---|---|
| 工具代码 | [CLI](skills/opentenbase-ops/scripts/otbctl) · [原生操作](skills/opentenbase-ops/scripts/ops.py) · [MCP 服务](skills/opentenbase-ops/scripts/mcp_bridge.py) · [Agent Skill](skills/opentenbase-ops/SKILL.md) | 三种调用方式共享操作、参数校验及返回值 |
| 测试 case | [命令行](tests/test_cli.py) · [安装校验](tests/test_install.py) · [维护工单判定](tests/test_maintenance_check.py) · [单节点与巡检](tests/test_node_ops.py) · [异常与边界](tests/test_boundaries.py) · [MCP 协议](tests/test_mcp.py) · [分片落点](tests/test_placement.py) · [插件扩展](tests/test_extension.py) · [日志续读与并发](tests/test_log_follow.py) · [收集器真机验收](tests/live_log_follow.py) · [锁等待](tests/test_lock_waits.py) · [三会话实测](tests/live_locks.py) · [权限来源](tests/test_acl.py) · [权限实读](tests/live_acl.py) · [真实 CLI](tests/live_acceptance.py) · [真实 MCP](tests/live_mcp.py) | 安装、预览与执行、故障恢复、权限复查及扩展后的调用 |
| 使用说明 | 本文 · [空白虚拟机部署脚本](demo/lab/bootstrap-ubuntu.sh) | 从零建立实例、连接已有实例、注册工具、接入本地模型 |
| 演示记录 | [中文字幕演示](demo/运维演示字幕.html) · [SRT 字幕](demo/运维演示.srt) · [真实验收报告](demo/真实集群验收.md) · [单节点 MCP](demo/records/maintenance.jsonl) · [整集群与聚合 SQL](demo/records/acceptance.log) · [离线重放](demo/演示记录.md) | 原始请求、返回、模型答案与状态变化 |

## 五分钟复现

在解压后的项目根目录运行。Python 3.9+ 标准库即可运行 CLI、JSON 入口和离线演示，无需数据库或网络。离线脚本在临时目录模拟原生工具，并对 22 步请求逐项断言。

```bash
python3 -m unittest discover -s tests -v
python3 demo/replay.py
./skills/opentenbase-ops/scripts/otbctl table-create \
  --database course_ops --table events --column id:bigint --column message:text --shard-key id
```

也可以亲自选择操作。在项目根目录输入 `python3 demo/practice.py`，再逐行输入下列内容。命令和 JSON 共用本次会话的临时状态，`exit` 后自动清理。练习环境会将技能安装到临时目录，`--apply` 也只作用于该环境。

```text
inspect
stop --node dn01
stop --node dn01 --apply
{"operation":"inspect","arguments":{}}
start --node dn01 --apply
exit
```

若只需核对随包附上的真实日志，可运行 `python3 -m unittest discover -s tests -p test_records.py -v`。它匹配模型请求与工具响应、比较单 DN 演练前后的端点，并复核整实例重启前后的逐键分布和转授权失败结果。[记录核对用例](tests/test_records.py)

运行全部测试（含真实 MCP 客户端和服务端进程）需要 Python 3.10+ 及官方 SDK，下例以 Python 3.12 为例。仅使用标准库时，unittest 会标出依赖 SDK 的跳过项。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r skills/opentenbase-ops/scripts/requirements-mcp.txt
.venv/bin/python -m unittest discover -s tests -v
```

从提交包解压后，macOS 14.5、Ubuntu 22.04.5 和 Ubuntu 26.04.1 的完整套件各通过 137 项。macOS 的 Python 3.9.6 标准库模式通过 120 项，跳过 17 项依赖 MCP SDK 的用例。[测试结果摘要](demo/records/tests.log)

重新提交作业时，可在项目根目录运行 `python3 demo/package_submission.py ../course-submission.zip`。打包器按清单选取源码、用例、说明及实录，固定 ZIP 内的路径、时间和入口权限。项目根目录的虚拟环境、临时巡检文件及 Python 缓存均不在清单内。输出会显示文件数和 SHA-256，可在解压后再次打包核对。[打包器](demo/package_submission.py) · [重建用例](tests/test_submission.py)

## 用真实记录复核一次维护

先复核一张单节点维护工单。下列命令从随包的 V5.21 维护实录导出三份巡检，作为一个 JSON 请求传给 CLI。可以直接在无集群的电脑上运行。

```bash
python3 demo/build_walkthrough.py --maintenance-request | ./skills/opentenbase-ops/scripts/otbctl invoke
```

默认工单以 `dn0002` 为目标，总判定为 `met`。在同一命令的 `--maintenance-request` 后加 `cn0001` 可以复算对照工单。三份输入巡检完全相同，但 CN 全程运行，另一个节点曾停止，总判定为 `violated`。选择 `catalog-only` 会改用另一位观察者在同次停机期间取得的巡检。该进程配置了 CN 连接，缺少 `OTB_CTL_CONFIG`，仍能证实目录一致，整体判定为 `inconclusive`。三份工单的请求和返回均可逐条复核。[真机 MCP 实录](demo/records/maintenance-check.jsonl)

实际 DN 工单的三项验收条件如下。

| 返回字段 | 验收条件 | 这份工单的实测证据 |
|---|---|---|
| `checks.target_cycle` | 每次均能唯一定位目标，端点一致，三次状态依次为运行、停止、运行 | `127.0.0.1:11009` 在三份控制面明细中均可见 |
| `checks.other_control_nodes` | 其余控制节点的名称、端点与已知状态一致 | 共 3 个端点，变化清单为空 |
| `checks.catalog` | 三次目录中的节点名、端点、类型及重复登记数量一致 | 共 4 个端点，停止期间 DN 仍在目录中 |

如果任何一项有反证，总判定为 `violated`。尚无反证且缺少必要明细时为 `inconclusive`。控制面只返回汇总时仍可能排除计划状态，例如维护中已明确报告全部节点运行。查看 `coverage` 可定位缺失的采样阶段，`exceptions` 的 `observations` 中值为 `null` 表示该次完整明细里没有这个端点，缺少阶段键表示该来源当时没有明细。一次成功的工具调用可能产生上述任一判定。三次巡检支持验收采样时的状态，停机持续时间需要额外的时间记录。

在自己的实例上，可分别用 `otbctl inspect` 保存维护前、停机后和恢复后的输出，再运行下列命令。JSON 和 MCP 的同名参数直接接收三份 `result` 对象。未记录实例名时，需要由采集方确认三次观测属于同一实例。

```bash
otbctl maintenance-check --node dn0002 --before before.json --during during.json --after after.json
```

在项目根目录运行下面三行，即可导出单节点维护的两次巡检，用 CLI 独立计算差异。整个过程只读取实录，无需数据库或网络。

```bash
python3 demo/build_walkthrough.py --snapshot node-before > before.json
python3 demo/build_walkthrough.py --snapshot node-stopped > after.json
./skills/opentenbase-ops/scripts/otbctl compare --before before.json --after after.json
```

| 两份快照 | 预期结果 | 能确认什么 |
|---|---|---|
| `node-before` → `node-stopped` | `changed`，1 条变化 | `dn0002` 从运行变为停止，端点为 `127.0.0.1:11009`，SQL 登记仍在 |
| `node-stopped` → `node-restored` | `changed`，1 条变化 | 同一 DN 恢复运行 |
| `node-before` → `node-restored` | `unchanged`，0 条变化 | 两个时刻的节点状态和目录登记一致，中间的停机可从前两组看到 |
| `cluster-before` → `cluster-stopped` | `changed`，4 条变化 | 控制面记录四个节点停止，停机后的 SQL 目录不可用 |

`compare` 按节点名与端点配对，分别对照控制状态与 SQL 目录。查看 `coverage` 可知两侧是否都有明细。控制面仅返回计数时，可从 `control_summary` 识别汇总变化。缺少明细且已有证据未显示变化时返回 `inconclusive`。两侧均提供实例名且名称不同时，工具返回输入错误。名称缺失时，调用方应从采集配置确认两份巡检来自同一实例。

CLI 的两个文件参数均可读取成功的 `inspect` 完整响应或其中的 `result`。通过 JSON 或 MCP 调用时，将两份 `result` 对象分别放入 `arguments.before` 和 `arguments.after`。使用上面的文件运行等价的 JSON 请求：

```bash
python3 - <<'PY' | ./skills/opentenbase-ops/scripts/otbctl invoke
import json
from pathlib import Path

args = {key: json.loads(Path(key + ".json").read_text())["result"] for key in ("before", "after")}
print(json.dumps({"operation": "compare", "arguments": args}))
PY
```

交互页可展开每组原始调用、查看采集文件行号，并下载两份输入及计算结果。运行 `python3 demo/build_walkthrough.py` 可从随包记录重新生成页面。[离线巡检变更分析](demo/单节点维护.html) · [对比实现](skills/opentenbase-ops/scripts/snapshot_diff.py) · [对比用例](tests/test_snapshot_diff.py) · [只读 MCP 的四次实际比较响应](demo/records/comparison.jsonl)

## 安装与接入

```bash
./install.sh
./install.sh --check
export PATH="$HOME/.local/bin:$PATH"
otbctl --version
otbctl --help
otbctl schema
```

安装脚本把技能包复制到 `~/.agents/skills/opentenbase-ops`，并在 `~/.local/bin` 创建命令链接。自定义目录可用 `OTB_SKILLS_DIR` 和 `OTB_BIN_DIR`。已有同名目标时安装程序会提示另选目录。用与安装时相同的目录变量运行 `./install.sh --check`，可逐份核对随包文件内容及命令链接。安装器和作业打包器共用技能文件清单，包含 `scripts/` 以及扩展所用的 `references/`、`assets/`、`agents/`。校验成功退出 0，缺失或版本不符退出 1，参数错误退出 2。校验在未安装时也只读取目标。支持 Agent Skills 的平台可直接导入整个 `skills/opentenbase-ops/`。在 Codex 新会话中可以输入「用 $opentenbase-ops 查看练习集群状态，告诉我在线、停止和未知节点各有几个」。

对只支持进程工具的平台，注册 `otbctl invoke`，把 `otbctl schema` 的输出用作请求校验规则，向标准输入写入一个 UTF-8 JSON 对象后关闭输入。stdout 返回一份 JSON。schema 为 JSON Schema 2020-12，涵盖每个操作独立的参数、必填项和枚举。平台注册单独函数时，可用 `otbctl schema grant` 获取授权操作的对象型参数定义，再将平台传入的参数包装成 `{"operation":"grant","arguments":{…}}`。请求上限为 64 KiB，同一 JSON 对象的键名须唯一。平台需让工具进程继承下述环境配置。

```bash
printf '%s\n' '{"operation":"nodes","arguments":{}}' | otbctl invoke
printf '%s\n' '{"operation":"grant","arguments":{"database":"course_ops","table":"events","role":"course_reader","privilege":"SELECT"}}' | otbctl invoke
```

第二条返回授权 SQL 预览。执行同一请求时在 `arguments` 中加入 `"apply":true`。CLI 对应开关为 `--apply`。

## 接入 MCP 主机

使用上节装有 SDK 的 Python 启动 `otbctl mcp`。以下是采用 `mcpServers` 配置格式的示例。把 Python、脚本与环境变量的路径换成运维机的实际值，并让宿主以有权访问该实例的系统账户启动。项目自带的客户端也能独立验证这一接入方式。[本地模型客户端](demo/agent.py) · [协议测试](tests/test_mcp.py)

```json
{
  "mcpServers": {
    "opentenbase": {
      "command": "/opt/course-submission/.venv/bin/python",
      "args": ["/opt/course-submission/skills/opentenbase-ops/scripts/otbctl", "mcp", "--read-only"],
      "env": {
        "PGHOST": "127.0.0.1", "PGPORT": "11003", "PGUSER": "opentenbase",
        "OTB_CTL_CONFIG": "/opt/otb-course/instance/cluster.ini",
        "OTB_CTL": "/opt/otb-course/native/bin/opentenbase_ctl",
        "OTB_PSQL": "/opt/otb-course/native/bin/psql",
        "OTB_LOG_FILE": "/home/opentenbase/run/instance/course_lab/cn0001/data/pg_ctl_start.log"
      }
    }
  }
}
```

服务通过标准输入输出完成握手。`tools/list` 返回参数定义，`tools/call` 返回 `structuredContent`、文本副本和 `isError`。只读模式发布并执行 `status`、`nodes`、`inspect`、`compare`、`maintenance-check`、`table-info`、`table-placement`、`privilege-check`、`privilege-explain`、`lock-waits`、`logs` 和 `log-follow`，收到写操作时返回 `unavailable`。需要变更时移除 `--read-only`，七个变更工具仍默认预览。同一连接的变更请求串行执行，耗时的原生命令在工作线程运行。

## 从零部署课程实例

已在全新 Ubuntu 22.04.5 ARM64 虚拟机上按下列脚本完成构建。实测资源为 5 vCPU、5 GiB 内存、14 GiB 虚拟磁盘。脚本需要能 sudo 的普通用户、网络、空闲的 `/opt/otb-course` 目录及未使用的 `opentenbase` 账户。它会安装编译依赖、校验两份源码包的 SHA-256，配置实验账户到本机的 SSH 并启动四个节点。编译日志在 `/opt/otb-course/build/`。[部署脚本](demo/lab/bootstrap-ubuntu.sh)

将提交包解压到各级目录均允许实验账户读取的位置，例如 `/opt/course-submission`（此目录应直接包含 README.md），在项目根目录运行：

```bash
bash demo/lab/bootstrap-ubuntu.sh
sudo -iu opentenbase
cd /opt/course-submission
source /opt/otb-course/instance/env.sh
./install.sh
export PATH="$HOME/.local/bin:$PATH"
otbctl status
otbctl nodes
```

虚拟机内如需运行 MCP，可将虚拟环境放在实验账户的主目录，运行 `python3 -m venv ~/mcp-venv`、`~/mcp-venv/bin/python -m pip install -r skills/opentenbase-ops/scripts/requirements-mcp.txt`。下文提及的 `.venv/bin/python` 对应这个解释器。

## 连接已有的练习集群

以下为示例值，请替换为同一实例的实际信息。控制操作需要 OpenTenBase 5.x 的 `opentenbase_ctl` 和部署时的实例 INI，由能管理该实例的系统账户运行。该版本的原生工具显式接收 `-c` 时可能将配置文件路径写入运行账户的 `~/.bashrc`。SQL 操作需要 OpenTenBase 的 `psql`、可达的 CN 和适当的数据库权限。按原生包说明设置 `PATH` 与所需的动态库路径。

```bash
export PGHOST=cn01.example.edu PGPORT=11003 PGUSER=opentenbase
export OTB_CTL_CONFIG=/data/opentenbase/opentenbase_config.ini
export OTB_LOG_FILE=/data/logs/cn01/current.log
# 可选，原生工具不在 PATH 时指定绝对路径
export OTB_CTL=/data/opentenbase/bin/opentenbase_ctl
export OTB_PSQL=/data/opentenbase/bin/psql
# 每次调用一个原生进程的最长秒数，默认 60，可设 1 至 3600
export OTB_TIMEOUT=120
```

使用集群已有的 libpq 凭据配置，例如权限为 0600 的 `~/.pgpass`。CLI 使用 `psql -w` 以支持无人值守调用。建库、建角色、读节点目录时连接维护库 `postgres`，建表和表授权连接请求指定的数据库。建库需 CREATEDB 等相应权限，建角色需 CREATEROLE 等相应权限，建表与授权由具备模式创建权限和表授权能力的账户执行。建分片表的实例还需具备可用的数据节点组和分片配置。

## 核心命令对照

社区 V5.21 的控制命令在当前工作目录的 `logs/` 写自己的运行日志，连 `status` 也会使用该目录。CLI 会先准备它。如果启动目录无法容纳日志，CLI 会改用 `$XDG_STATE_HOME/opentenbase-ops/logs/`，默认路径为 `~/.local/state/opentenbase-ops/logs/`。如需固定位置，设置 `OTB_CTL_WORKDIR`，原生工具将在其 `logs/` 下写入。相对的 `OTB_CTL` 可执行文件路径仍按调用者启动位置解析。`OTB_LOG_FILE` 单独指定供 `otbctl logs` 查询的节点日志。[只读提交目录的现场复测](demo/records/controller-workdir.log)

| 任务 | CLI 示例 | 原生行为 |
|---|---|---|
| 集群状态 | `otbctl status` | `opentenbase_ctl status -c <实例配置>`，统计 running、stopped、unknown |
| 联合巡检 | `otbctl inspect` | 分别采集控制面运行状态和 SQL 登记拓扑，按名称与端点匹配 |
| 锁等待 | `otbctl lock-waits --database course_ops` | 在连接节点上从 pg_locks 查找该库的等待请求，用 pg_blocking_pids 查询阻塞者 |
| 维护工单验收 | `otbctl maintenance-check --node dn0002 --before before.json --during during.json --after after.json` | 从三份巡检分别核对目标、其他节点和目录登记 |
| 巡检对比 | `otbctl compare --before before.json --after after.json` | 本地对照两次巡检的运行状态和目录登记 |
| 节点查看 | `otbctl nodes` | 从 CN 查询 `pg_catalog.pgxc_node` 的名称、类型、主机、端口 |
| 创建库 | `otbctl db-create --database course_ops --apply` | `CREATE DATABASE` |
| 创建分布表 | `otbctl table-create --database course_ops --table events --column id:bigint --column message:text --shard-key id --apply` | `CREATE TABLE ... DISTRIBUTE BY SHARD ("id")` |
| 核对表结构 | `otbctl table-info --database course_ops --table events` | 从 CN 的系统目录读取列顺序、类型、非空标志和有序分布键。表不存在时返回 `exists=false` |
| 核对数据落点 | `otbctl table-placement --database course_ops --table events` | 在一个只读事务内读取表的承载 DN 和每个 DN 的实际可见行数 |
| 创建授权角色 | `otbctl role-create --role course_reader --apply` | `CREATE ROLE ... NOLOGIN` |
| 授予表权限 | `otbctl grant --database course_ops --table events --role course_reader --privilege SELECT --apply` | `GRANT SELECT ON TABLE` |
| 核对有效权限 | `otbctl privilege-check --database course_ops --table events --role course_reader --privilege SELECT` | `has_table_privilege` |
| 解释权限来源 | `otbctl privilege-explain --database course_ops --table events --role course_reader --privilege SELECT` | 读取目标表 ACL、角色继承、模式 USAGE、所有者和转授权能力 |
| 回收表权限 | `otbctl revoke --database course_ops --table events --role course_reader --privilege SELECT --apply` | `REVOKE SELECT ON TABLE` |
| 增量读取日志 | `otbctl log-follow --cursor end --contains WARNING` | 取得当前文件末尾的游标，后续用同一过滤条件读取新增的完整物理行 |
| 查节点日志 | `otbctl logs --contains WARNING --lines 10` | 从运维机本地或挂载的 `OTB_LOG_FILE` 末尾筛选 |
| 单节点停机与恢复 | `otbctl stop --node dn0002 --apply`，恢复时使用 `start --node dn0002 --apply` | 选定唯一节点，原生 `-n dn0002` 限定目标，前后核对全体节点 |
| 停止集群 | `otbctl stop --apply` | `opentenbase_ctl stop -c <实例配置>`，然后查询状态 |
| 启动集群 | `otbctl start --apply` | `opentenbase_ctl start -c <实例配置>`，然后查询状态 |

`status` 的总数可以包括 GTM 和备节点，`nodes` 反映 SQL 目录登记的拓扑。实测 V5.21 的目录包含 C（CN）、D（DN）和 G（GTM）。原生工具输出明细且明细与汇总一致时，`status` 还返回按名称和地址排序的 `result.nodes`。有 `instance`、`version` 时可用其标识实例。CN 停机时可通过控制面查询状态。`status` 返回 `running`、`stopped`、`degraded` 或 `unknown`。空实例或所有节点状态未知时返回 `unknown`。

`inspect` 的 `sources.control` 和 `sources.catalog` 分别标记两次采集的结果。只有名称与端点同时匹配且记录唯一时，才把控制状态与目录类型放入同一行。一侧不可用时，另一侧的结果仍可读，缺失字段为 null。两侧都失败时退出 4，原始分类随 `error.details.sources` 返回。两次采样间节点状态可能变化。

`start/stop --node` 接收单个 `cn`、`dn` 或 `gtm` 加数字的节点名。预览无需数据库。执行时先在完整状态明细中定位唯一目标，再检查原生工具仅处理 1 个节点，并核对其余节点前后状态。目标已在请求状态时返回 `mode=unchanged`。缺少明细、名称不存在或有歧义时返回 `precondition`。省略 `--node` 表示整个实例。

表默认位于 `public`，支持 `--schema`。标识符为不超过 63 字节的小写 ASCII 字母、数字和下划线，首字符为字母或下划线。列类型支持 integer、bigint、text、boolean、date、timestamp。省略分片键时采用数据库默认分布策略。权限支持 SELECT、INSERT、UPDATE、DELETE。重复创建已存在对象时保留数据库错误，避免把不同结构的既有表视作本次建表成功。回收直接授权后，角色仍可能通过组或 PUBLIC 获得权限。

`logs` 从指定普通文件的末尾分块向前搜索，最多扫描 1 MiB，匹配数达到要求就停止。窗口左侧截断的残行会被跳过，文件结尾尚无换行符的文本也可匹配，`--contains` 是区分大小写的字面子串。`--lines` 为 1–200，默认 20。结果按原日志时间顺序返回，`window_truncated=true` 表示更早的文件内容超出本次搜索窗口。日志轮转后应将配置指向当前文件或稳定的链接。

## 增量日志与断点续读

值班员要查最近的几条告警，可用 `logs`。Agent 需要记住上一次处理位置时，用 `log-follow` 查询 `OTB_LOG_FILE` 指向的普通文件。宿主通过 CLI、JSON 或只读 MCP 传递同一个游标。日志内容只作为采集数据。

```bash
otbctl log-follow --cursor end --contains WARNING
echo '{"operation":"log-follow","arguments":{"cursor":"begin","contains":"WARNING","lines":2}}' | otbctl invoke
```

`begin` 从文件头开始，`end` 在当时的末尾建立基线。在下一次请求中原样传回 `result.next_cursor`，沿用同一配置路径和 `contains`；`lines` 可以改变。每行的 `[start,end)` 是原文件的字节区间，包含行尾。返回文本会去掉 LF 和紧邻它的 CR。UTF-8 的无效字节用替换字符显示。CSV 日志中的多行字段会按物理行返回。

| 工具结果 | 宿主如何处理 |
|---|---|
| `has_more=true` | 当前采样文件中还有数据。即使当前页没有匹配行，也可提交新游标继续读取。 |
| `has_more=false` | 保存游标，待文件有新内容时再轮询。`waiting_for_newline=true` 表示尚在等待行结束。在半行中使用 `end` 建立基线时，该行的续写会随旧内容一起跳过。 |
| `skipped_oversize>0` | 该页跨过了超长物理行的结尾。每页最多扫描 256 KiB，单行限 16 KiB（LF 之前的字节数）。超长行不参与匹配，排查遗漏时可按原文件复核。 |
| `status=reset_required` | `replaced` 表示文件身份改变，`truncated` 表示文件缩至游标之前或读取中缩短，`rewritten` 表示内容校验不再匹配或读时检测到改写。此次返回零行和空游标，记录事件后显式选择新起点。 |

**让检查点跨进程保存。** 在运维机上运行下例，之后重复同一命令即可从保存位置继续。示例每次最多输出 8 页 JSONL。首次采集历史内容可选 `--initial begin`。验证已安装的 CLI 时将 `OTB_LIVE_CLI` 设为其绝对路径。[检查点客户端](demo/follow_logs.py)

```bash
python3 demo/follow_logs.py --checkpoint ./cn-warning.cursor --initial end --contains WARNING
```

客户端先输出并刷新一页，再原子替换检查点文件。多个本地进程争用同一检查点时，后来的进程会报告占用。若在输出后、保存前中断，重试可能再次交付这一页。客户端默认在检测到文件变化时保留原检查点并退出 4。确认接收新文件后，使用同一命令并加 `--on-reset begin` 或 `--on-reset end`。已从配置路径移走的旧文件需要通过日志归档补采。游标使用设备号、inode 和检查点附近的字节摘要辨认变化；同一 inode 重写后若长度及取样字节都相同，仍可能无法辨认。

**验证。** 随包页面保留了 CN 告警、游标重试、MCP 重启和原文件字节。8 MiB 对照实验中，12 次空闲轮询的增量读取共取得 1,536 字节，首次建立游标另取 128 字节。计量口径是 Python 文件读取接口返回的字节数。运行 `python3 demo/benchmark_logs.py` 可复算该实验。[收集器实录](demo/日志续读.html) · [性能对照记录](demo/records/log-follow-benchmark.json)

在能够读取当前 CN 收集器文件的练习机上，运行 `.venv/bin/python tests/live_log_follow.py` 会用数据库会话写入两条带唯一标记的告警。加 `--rotate` 会调用 `pg_rotate_logfile()`，需要相应数据库权限，且收集器须切换到新文件。课程部署脚本按秒命名日志。验收脚本在临时目录更新一个稳定的日志链接，比较 CLI 检查点与 MCP 的输出，再按偏移独立读回原文。离线复核用 `python3 demo/build_log_follow.py`。[原始 JSONL](demo/records/log-follow.jsonl)

## 锁等待诊断

节点在线，SQL 也可能卡在锁队列中。在连接目标 CN 的运维机上运行以下任一调用。返回的 `node` 标出取样节点，`sampled_at` 是数据库开始执行诊断语句的 UTC 时间。

```bash
otbctl lock-waits --database course_ops
echo '{"operation":"lock-waits","arguments":{"database":"course_ops"}}' | otbctl invoke
```

从每个 `waiters[].pid` 沿 `blocker_pids` 读取等待方向。`requests` 给出锁类型和请求模式。阻塞者可能已经持有冲突锁，也可能是正在队首等待冲突锁的会话。`terminal_blocker_pids` 列出本次观测中属于该库、阻塞了其他人且自身没有待授予请求的 PID。实录中两名查询者都请求 AccessShareLock，后来的查询仍在维护事务后排队。先行事务回滚后，可直接看到链终点变为维护事务。[逐阶段切换等待链](demo/锁等待.html) · [原生 SQL 与 MCP 返回](demo/records/locks.jsonl)

| 返回情况 | 如何解释 |
|---|---|
| `waiter_count=0` | 本次在当前连接节点、目标库没有采到待授予的重量级锁。该值只覆盖这一类等待。 |
| 等待行的 `blocker_pids=[]` | 原生锁列表和逐 PID 阻塞查询分时采集，锁可能已经释放。保留这条等待请求并重新采样。 |
| 阻塞 PID 为 `0` | 锁管理器以 0 表示已准备事务，无法凭它识别具体事务。`other_blocker_pids` 列出采样中无法与本库活动会话匹配的正 PID。 |
| `truncated=true` | 总数覆盖本次采到的全部等待 PID。按 PID 取前 128 个查询阻塞者，工具把链终点置为 null，避免用局部图推断完整结果。 |

一次调用执行一条只读目录查询，返回的 PID 仅在所属节点及相应会话存续期间有意义。短时间内出现互相等待的边时，另取样并结合数据库死锁日志核对。本工具覆盖当前节点的锁管理器，跨 DN 的等待需要各节点的独立观测。

**复现。** 打开离线页面，或运行 `python3 demo/build_locks.py` 从提交记录重建页面。连接已部署的课程实例后，下列第一条以当前连接身份诊断已有库。第二条验收命令需要可以创建库、角色和切换角色的实验管理员。它仅在随机命名的临时库中建立分片表、用三个真实 psql 事务排队，记录读回值后释放事务并清理。`--prepared` 额外准备一笔临时事务，验证原生函数用 PID 0 标识阻塞，按本次生成的 GID 回滚并复查数据。此项需要实例启用两阶段提交。去掉 `--prepared` 可只复现三会话队列，去掉 `--agent` 则可独立验证数据库与 MCP。模型工单使用下文配置的本地模型服务。

```bash
.venv/bin/python demo/agent.py --locks course_ops
.venv/bin/python tests/live_locks.py --agent --prepared
```

## 权限复核

值班时先确定数据库、模式、表、角色和要检查的一项权限。在已配置 CN 连接的运维机上，下面两种调用检查同一目标。每次在只读事务中执行一条目录查询，审计角色可以在没有目标模式 USAGE 的情况下查到表 ACL。

```bash
otbctl privilege-explain --database course_ops --schema public --table events --role course_reader --privilege SELECT
echo '{"operation":"privilege-explain","arguments":{"database":"course_ops","schema":"public","table":"events","role":"course_reader","privilege":"SELECT"}}' | otbctl invoke
```

| 结果字段 | 读法 |
|---|---|
| `effective`、`grant_option` | 当前角色是否拥有该项表权限、是否能把它授予他人。两者分别由数据库判断。实录还包含转授、回收及再次转授失败时，接收方实际读表的结果。 |
| `schema_usage` | 当前角色是否有该模式的 USAGE。样例中 PUBLIC 仍有表 SELECT 时，撤掉 USAGE 就会使按名称读取表的查询返回 `42501`。 |
| `entries` | 每行给出授权人、获授权人及转授权标志。`direct`、`inherited`、`public` 分别对应直接授权、可继承的组授权及 PUBLIC。`membership_only` 表示目标角色属于该组，但这条授权当前没有自动传递给它。 |
| `owner`、`ownership`、`superuser` | 所有者、目标角色与所有者的关系及超级用户标志。普通所有者回收自身 SELECT 后，仍保有转授该权限的能力。 |
| `acl_origin` | `default` 表示目录中的表 ACL 为空值，使用该类对象的内建 ACL 展开。`explicit` 表示目录保存了 ACL。两者都描述本次观测。 |

角色或关系缺失时，`status=not_found` 随附两项存在性标志。支持普通表、分区表、视图、物化视图和外部表的表级 ACL；序列等其他关系返回 `unsupported`。连接失败由顶层 `error` 报告。实际业务查询还可能受列级授权、行级策略、数据库 CONNECT 和会话角色影响。返回的继承条目标出获授权的组，具体中间成员链可结合角色目录核查。

**Agent 调用。** MCP 客户端用 `prompts/list` 发现 `access-review`，用 `prompts/get` 传入与工具相同的目标参数取得工单，再调用只读工具。启动下文的本地模型后，第一条命令可在离线数据库替身中练习直接授权。第二条用于课程集群，以具备创建库、角色和切换角色权限的实验管理员运行。它创建随机命名的库与五个 NOLOGIN 角色，以受限角色查询目录，以被检查角色实读，最后清理这些对象。去掉 `--agent` 可单独验证数据库和 MCP。

```bash
.venv/bin/python demo/agent.py --fixture --access postgres public events reader SELECT
.venv/bin/python tests/live_acl.py --agent
```

无数据库时，运行 `python3 demo/build_access.py` 可从随包实录重建页面。运行 `python3 -m unittest discover -s tests -p test_access_records.py -v` 可独立核对角色、授权变更、读回值和模型工单。[逐阶段对照](demo/权限复核.html) · [原始记录](demo/records/access.jsonl) · [目录查询实现](skills/opentenbase-ops/scripts/plugins/privilege_explain.py)

## 从分片键追到实际行数

实机演示中，23 行数据分别落在 `dn0001`（16 行）和 `dn0002`（7 行）。本地 Qwen2.5-1.5B 在独立只读 MCP 会话中返回总数 23、最大行数节点 ID `277862793`。页面同时保留逐行 SQL、模型原答及来源行号。运行 `python3 demo/build_placement.py` 可从实录重新核对逐行结果并生成页面。[离线查看实录](demo/分片落点.html) · [重启与权限验收](demo/records/placement-cycle.log)

在连接该表的运维环境中运行。第一条命令查询列和分片键，第二条会完整扫描指定普通 SHARD 表在当前角色下可见的行。模式默认为 `public`。

```bash
otbctl table-info --database course_ops --table events
otbctl table-placement --database course_ops --table events
```

工具在同一个 CN 连接中开启只读可重复读事务，并对目标关系取得 ACCESS SHARE 锁。它读取 `pgxc_class` 登记的承载节点，在当前表上按系统列 `xc_node_id` 分组计数。查询只统计该表自身，子表需要按名称单独查询。大表扫描的时间取决于数据量与集群负载。

| 返回字段 | 如何解读 |
|---|---|
| `status` | `counted` 表示查询完成。对复制表等其他分布方式返回 `unsupported`，省略计数字段 |
| `nodes[].rows`、`share_pct` | 每个节点的可见行数和占总行数的百分比，百分比保留两位小数。空表总数为 0，百分比为 null |
| `catalog_members`、`nodes_with_rows` | 当前表在目录登记的承载 DN 数，以及实际读到行的 DN 数。登记成员可以有零行 |
| `unmapped_node_ids` | 实际读到行但未能映射到表成员名称的 ID。其行数仍计入总数 |
| `error.details.sqlstate` | 表不存在或权限不足时保留数据库诊断，可用于区分缺表、缺权限与空表 |

用 `otbctl schema table-placement` 获取参数。MCP 只读会话也会发布此工具。随包本地模型客户端支持 `--placement DATABASE SCHEMA TABLE`，会核对模型回答的总行数与并列最多的节点。[分片工具实现](skills/opentenbase-ops/scripts/plugins/table_placement.py)

要在本机演练空表，可以把下面两条命令送入隔离练习环境。模拟数据节点返回 0 行。两台真实 DN 的非空样本可以逐行复核。[分片落点演示](demo/分片落点.html) · [实际 MCP 请求与响应](demo/records/placement.jsonl)

```bash
python3 demo/practice.py <<'EOF'
table-create --database postgres --table events --column id:bigint --shard-key id --apply
table-placement --database postgres --table events
exit
EOF
```

## 结果与异常

普通执行返回 `{"ok":true,"operation":"…","result":{…}}`。预览返回 `mode=preview`，SQL 变更成功返回 `mode=applied`。控制工具的退出码和汇总都通过，且复查状态符合请求时，才报告启停成功。

| 退出码 | JSON 字段 | 调用方处理 |
|---|---|---|
| 0 | `ok=true` | 读取 result。状态查询同时查看 state |
| 2 | `error.code=input` | 检查请求结构、对象名、参数类型或枚举 |
| 3 | `error.code=config` | 检查所需环境变量、可执行文件和本地文件权限 |
| 4 | `native / protocol / privilege / partial / precondition / postcondition / unavailable / timeout` | 检查原生命令、输出格式或真实状态；先核实已生效的部分，再决定是否重试 |

`error.details.sqlstate` 携带数据库返回的 SQLSTATE，`native_exit` 保存原生退出码。重复建库为 `42P04`。授予或回收权限时，数据库若报告 `01007` 或 `01006`，即使 psql 正常退出，CLI 也会以 `privilege` 报告变更未完全生效。CLI 会在这两种授权操作的子进程中显式启用 WARNING，并保留调用方的其他连接选项。

启停会检查 `[Result]` 中的失败计数，随后用一次状态查询核对目标状态和节点总数。复查失败时，`error.details` 保留已收到的执行汇总。每个原生子进程分别受 `OTB_TIMEOUT` 限制，超时后终止本地进程组。远端操作可能仍在进行。

## 测试与真机验收

离线测试通过临时目录中的两个原生命令替身检验原生 argv、SQL、目标数据库、状态和退出码；协议测试使用官方 SDK 对接实际运行的 stdio 服务。测试包含安装后调用、全部变更的预览、授权回收、重复建库、错误输入、部分节点失败、状态复核未达标、超时及日志读取边界。演示重放程序对每一步都检查预期结果。`demo/演示记录.md` 来自这一离线环境，真实实例的独立输出见 [V5.21 验收记录](demo/真实集群验收.md)。

在已启动的 OpenTenBase 5.x 分布式练习实例上，按需要选择下列验收方式。脚本使用项目内 CLI；如需验收安装后的命令，设置 `OTB_LIVE_CLI` 为其绝对路径。

```bash
python3 tests/live_acceptance.py
python3 tests/live_acceptance.py --ddl
python3 tests/live_acceptance.py --ddl --cycle --acl-warning
```

- 默认执行只读验收，要求实例全部在线且目录包含 CN 与 DN。配置了日志文件时也验证读取。
- `--ddl` 创建带随机后缀的库和角色，核对重复建库的 SQLSTATE，创建分片表、写入 16 行、逐键读取所在 DN，通过跨 DN 的 `GROUP BY xc_node_id` 独立核对分布，并验证授权和回收。测试结束时清理本次成功创建的对象。
- `--cycle` **停止并启动整个实例**。仅在允许中断服务的练习窗口使用。验收会检查停机时的 CN 查询失败，再逐键核对重启后的数据、各 DN 的聚合计数与有效权限。部署脚本按运行节点实际配置登记转发端口，实验中的 `57P01` 排查和复测见[真实集群报告](demo/真实集群验收.md)。
- `--acl-warning` 需要运行账户可切换到新建的组角色。脚本使用只具备 SELECT 权限的角色尝试转授权，检查 SQLSTATE 和接收方最终权限。

原始请求、响应及退出码记录在标准输出，测试汇总写入标准错误。若要保存合并记录，可在所选验收命令末尾加 `> acceptance.log 2>&1`。

## MCP 与模型实操

已配置真实实例时，先在运维账户的 shell 加载连接环境。下列三条命令逐步增加验收范围，最后一条会**短暂停止并恢复指定的 DN**。脚本通过 MCP 的 `inspect` 核对控制面与 SQL 目录，再经 MCP 完成预览、定向停机、重复请求与恢复。最后直接在目标 DN 执行 `SELECT 1`。整集群启停使用上一节单独的 `--cycle` 选项。

```bash
.venv/bin/python tests/live_mcp.py
.venv/bin/python tests/live_mcp.py --ddl
.venv/bin/python tests/live_mcp.py --ddl --drill-node dn0002
```

模型演示使用 llama.cpp b12756 及 Qwen2.5-1.5B-Instruct 的 Q4_K_M 权重。下载后可用 `shasum -a 256` 或 `sha256sum` 核对文件，实测摘要为 `6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e`。[固定版本的 GGUF](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/blob/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf) · [llama.cpp b12756](https://github.com/ggml-org/llama.cpp/releases/tag/b12756)

在运维机上用两个终端分别运行服务与客户端。模型在另一台宿主机时，可用 SSH 端口转发使运维机从回环地址访问它。客户端只连接本机地址。

```bash
# 终端一：将模型文件路径换成实际下载位置
llama-server -m /path/to/qwen2.5-1.5b-instruct-q4_k_m.gguf -a otb-local \
  --jinja --host 127.0.0.1 --port 8088 -c 8192 --parallel 1

# 终端二：在项目根目录，按需要选择真实或模拟数据库
.venv/bin/python demo/agent.py
.venv/bin/python demo/agent.py --fixture
.venv/bin/python demo/agent.py --incident
.venv/bin/python demo/agent.py --placement course_ops public events
```

要复现分片演示，可以在已启动本地模型的练习环境中运行 `.venv/bin/python tests/live_mcp.py --ddl --placement-agent`。脚本创建临时库，在三次采样间写入数据，逐行检查实际节点，并分别让模型查询空表、已写入的分片表和复制表。最后清理临时库。直接运行 `demo/agent.py --placement` 时只读指定对象。标准库模式可独立重放随包证据，运行 `python3 -m unittest discover -s tests -p test_placement_records.py -v`。

默认工单让模型分别采集 `status` 和 `nodes`。故障工单 `--incident` 使用只读 `inspect`，只观察当前状态。为复现停机现场，可在专用实验实例上先用 `otbctl stop --node dn0002 --apply` 停止 DN，工单完成后用 `start --node dn0002 --apply` 恢复它。[实例清单工单](demo/records/inventory.jsonl) · [故障工单](demo/records/incident.jsonl)

清单、故障、分片、权限和锁等待工单均从 MCP 发布列表选取所需工具。锁等待工单将目标库绑定到本次请求，并按工具返回核对等待数量、终点 PID 以及准备事务标志。分片工单按行数降序展示明细和最大行数，结果核对覆盖空表、实际行数和当前对象无法统计三种情况。输出 schema 用观测到的数量限定名单长度，程序再逐项检查答案。故障工单的 `model_text` 是模型原答，`node_evidence` 是程序从工具返回中附上的端点与目录匹配情况。自由问答可用 `--question` 探索十二个只读工具，输出模型原文。标准输出可重定向为 JSONL。

## 扩展一个目录查询插件

`table-info` 是随技能包交付的例子。它用一次目录查询取得元数据，实际表的分布代码和分片键可与建表请求独立对照。[插件实现](skills/opentenbase-ops/scripts/plugins/table_info.py)

1. 在 `scripts/plugins/` 新建 Python 模块，设置 `DESCRIPTION` 和 `ARGUMENTS`。从共享的 `FIELDS` 选择参数，包含用于连接路由的 `database`。例如数据库名查询只需 `("database",)`。
2. 实现 `statement(args)` 生成固定用途的 SELECT，及 `result(args, output)` 解析结果。参数进入插件前已经过 CLI 共用的校验。需要同一连接内的多条查询时，可像 `table-placement` 一样声明 `PSQL_SCRIPT = True`，由 `psql -f -` 从标准输入读取插件内置脚本。
3. 在 `plugins/__init__.py` 显式导入并登记 `CATALOG_PLUGINS["database-name"] = database_name`。将修改后的技能安装到新位置，`otbctl schema database-name` 可查看参数。CLI、JSON 和 MCP 自动发现该查询，SQL 客户端会设置只读事务默认值。

扩展用例现场生成并安装 `database-name` 插件，随后通过安装目录中的命令验证参数发现、目标数据库和结果。[可运行的扩展示例](tests/test_extension.py) · [插件登记表](skills/opentenbase-ops/scripts/plugins/__init__.py)

## 原生命令的版本依据

本作业以社区仓库提交 `b2b129b35b58855ea0017650ab2abce192a4d93c` 为依据。上游部署示例使用 5.21.8；控制工具参数、状态汇总、目录字段及分片 DDL 可按下列固定版本复核。

- [社区中文部署与连接说明](https://github.com/OpenTenBase/OpenTenBase/blob/b2b129b35b58855ea0017650ab2abce192a4d93c/README_ZH.md)
- [opentenbase_ctl 命令说明](https://github.com/OpenTenBase/OpenTenBase/blob/b2b129b35b58855ea0017650ab2abce192a4d93c/contrib/opentenbase_ctl/README.md) · [启停与状态汇总实现](https://github.com/OpenTenBase/OpenTenBase/blob/b2b129b35b58855ea0017650ab2abce192a4d93c/contrib/opentenbase_ctl/src/cluster/cluster.cpp)
- [pgxc_node 目录字段](https://github.com/OpenTenBase/OpenTenBase/blob/b2b129b35b58855ea0017650ab2abce192a4d93c/src/include/catalog/pgxc_node.h) · [社区分片表回归 SQL](https://github.com/OpenTenBase/OpenTenBase/blob/b2b129b35b58855ea0017650ab2abce192a4d93c/src/test/regress/sql/xl_create_table.sql)
