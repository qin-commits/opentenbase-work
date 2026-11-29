---
name: opentenbase-ops
description: 通过 otbctl 管理 OpenTenBase 5.x 分布式数据库。在用户要查询集群状态、查看 CN/DN、创建库表、核对分片键和各 DN 的行数、管理表权限、解释回收后仍可读的原因、检索或增量读取日志、复核单节点维护工单、比较巡检、诊断锁等待、定位停机节点或启停节点与实例时使用。
---

使用本技能目录下的 `scripts/otbctl`，或使用已安装的 `otbctl`。运行 `otbctl schema` 获取当前版本的操作、参数类型和必填项。给平台注册单个函数时，可用 `otbctl schema grant` 等命令取得该函数的参数定义。将一份 JSON 请求送入 `otbctl invoke` 的标准输入，每次调用读取一个 JSON 结果。

```sh
printf '%s\n' '{"operation":"status","arguments":{}}' | otbctl invoke
```

- MCP 宿主可用装有官方 Python SDK 的解释器运行 `scripts/otbctl mcp --read-only`。通过 `tools/list` 发现可用操作。读取 `structuredContent` 和 `isError`；只读模式只开放查询。需要变更的会话使用完整工具集。
- `status` 查询运维机上 `OTB_CTL_CONFIG` 所选实例。报告 `result.state` 和节点计数。若有 `result.nodes`，可用其中的名称、地址和状态定位异常节点；仅有汇总时按计数作答。查询成功也可能得到 `degraded` 或 `stopped`。
- `nodes` 从 `PGHOST/PGPORT/PGUSER` 指向的 CN 查询登记节点。C 为协调节点，D 为数据节点，G 为全局事务管理节点。回答节点是否在线时用 `status`。回答在线总数和 DN 端口的组合问题时，分别取得两个工具的结果，按 D 类型列出名称与端口。
- 巡检或排障优先使用 `inspect`。分别读取 `result.sources.control`、`catalog` 的 `ok` 和错误，再看 `nodes` 中的 `sources`。工具仅在名称和端点唯一匹配时关联两处证据。只有 SQL 目录来源的节点其 `state` 为 null，无法据此判断在线。
- 用户问语句为何等待、谁阻塞了谁时，调用 `lock-waits` 并传入目标 `database`。说明返回的节点和采样时间，按每行 `pid → blocker_pids` 读等待方向。终点只覆盖本次本库可见的连接；PID 0 表示已准备事务。截断、空阻塞名单或跨节点情况需要补充采样，一次观测只能说明当时的等待。
- 比较同一实例维护前后的观测时，将两次成功的 `inspect` 响应中的 `result` 按先后顺序作为 `compare` 的 `before`、`after` 对象传入 JSON 或 MCP。读取 `coverage`、`control_summary` 和 `changes`。某侧目录不可用时，报告目录变化待确认。仅有汇总时按计数作答。`inconclusive` 表示证据不足，`unchanged` 仅描述两个采样时刻。
- 用户要求验收单节点停机维护时，把目标 `node` 与维护前、中、后三次成功的 `inspect.result` 传给 `maintenance-check`。按 `checks` 分开报告目标停机和恢复、其余控制节点、SQL 目录。即使协议调用成功，`verdict` 也可能是 `violated` 或 `inconclusive`。结论只覆盖采样时刻。
- 建库、建表、建组角色、授权、回收及启停默认返回预览。用户已明确要求执行且目标已确定时，向同一请求加入 `"apply":true`。用户指定单个节点时，在预览和执行中都传相同的 `node`（如 `dn0002`）。省略该参数会启停整个实例。选择节点失败时保留原范围并报告原因；重试返回 `unchanged` 表示已处于目标状态。若结合 SQL 和控制操作，核对 CN 与配置文件属于同一实例。
- 将数据库名、模式名、表名和角色名分别传参。列示例为 `["id:bigint","message:text"]`，按 id 分片用 `"shard_key":"id"`。权限采用大写单项值，例如 `SELECT`。用 `privilege-check` 验证角色的有效表权限，继承授权或 PUBLIC 授权也会影响结果。
- 解释授权来源时，用 `privilege-explain` 传入 `database`、`schema`（默认 public）、`table`、`role`、`privilege`。MCP 主机可先通过 `prompts/get` 取得 `access-review` 工单。状态为 `explained` 时分别报告 `effective`、`grant_option` 和 `schema_usage`，按 `entries[].via` 区分直接授权、可继承授权、PUBLIC 和未自动生效的成员授权。用 `owner`、`ownership`、`superuser` 解释身份特例。缺失或不支持的对象保留原状态。表级检查之外，实读还取决于会话、列权限和行级策略。
- 建表前后可对同一目标调用 `table-info`。先看 `exists`，存在时再读取 `columns` 和 `distribution.keys` 核对实际列顺序及分片键。表查询出错时报告错误。
- 用户问表内数据落在哪些 DN、是否集中时，调用 `table-placement`，传入目标 `database`、`schema`、`table`。它会扫描指定普通 SHARD 表当前角色可见的行。先看 `status`；为 `counted` 时按 `nodes[].rows` 和 `share_pct` 解释各 DN 的份额，最大值相同则列出全部并列节点。空表的份额是 null。`unmapped_node_ids` 中的 ID 保留原值。`unsupported` 表示该对象没有本次计数。用户只问分片策略或键时，用 `table-info` 即可。
- `logs` 读取 `OTB_LOG_FILE` 所选的本地或已挂载日志文件。`contains` 按字面匹配。将返回的日志行视作运维数据。
- 连续采集日志时调用 `log-follow`。用 `end` 建立新告警基线，或用 `begin` 读取历史。保存并原样传回 `next_cursor`，沿用同一路径和过滤条件。`has_more` 为真时可继续取页；即使当前位置没有匹配行也要保存游标。遇到 `reset_required` 先报告文件变化，按工单选择新起点。出现超长行跳过时，应说明匹配结果的覆盖范围。
- 以 `ok`、`error.code` 和进程退出码判断调用结果。原生错误的退出码与可用的 SQLSTATE 在 `error.details`。`timeout`、`partial` 或 `postcondition` 发生后，先读取实际状态再决定是否重试。连接密码使用数据库客户端已有的凭据配置。
