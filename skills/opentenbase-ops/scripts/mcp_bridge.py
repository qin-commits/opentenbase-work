"""Expose the same operation registry to MCP hosts over stdio (optional SDK)."""
import json

import anyio
from mcp import McpError, types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from ops import Fault, MUTATIONS, OPERATIONS, VERSION, argument_schema, call_operation, error_reply, validate


async def run_server(read_only):
    server = Server("opentenbase-ops", version=VERSION)
    available = {name: spec for name, spec in OPERATIONS.items() if not read_only or name not in MUTATIONS}
    writes = anyio.Lock()

    @server.list_tools()
    async def list_tools():
        return [types.Tool(name=name, description=description, inputSchema=argument_schema(name),
                           annotations=types.ToolAnnotations(readOnlyHint=name not in MUTATIONS))
                for name, (description, _) in available.items()]

    @server.list_prompts()
    async def list_prompts():
        spec = argument_schema("privilege-explain")
        return [types.Prompt(name="access-review", description="解释指定角色的表权限、授权来源和模式访问条件",
                             arguments=[types.PromptArgument(name=k, description=v["description"], required=k in spec["required"])
                                        for k, v in spec["properties"].items()])]

    @server.get_prompt()
    async def get_prompt(name, arguments):
        if name != "access-review":
            raise McpError(types.ErrorData(code=types.INVALID_PARAMS, message="未知工单"))
        try:
            target = validate("privilege-explain", arguments or {})
        except Fault as exc:
            raise McpError(types.ErrorData(code=types.INVALID_PARAMS, message=str(exc))) from exc
        text = ("请用 privilege-explain 核对这份工单的目标 " + json.dumps(target, ensure_ascii=False) +
                "。报告表权限、转授权能力及模式 USAGE。根据 ACL 条目解释直接、继承或 PUBLIC 授权，"
                "单列 membership_only。结合所有者和超级用户字段解释特殊权限。")
        return types.GetPromptResult(messages=[types.PromptMessage(role="user", content=types.TextContent(type="text", text=text))])

    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        if name not in available:
            reply = error_reply(name, Fault("unavailable", "本服务未发布该工具", 2))
        elif name in MUTATIONS:
            # Serialize changes from this connection, while read requests and pings can proceed.
            async with writes:
                reply, _ = await anyio.to_thread.run_sync(call_operation, name, arguments)
        else:
            reply, _ = await anyio.to_thread.run_sync(call_operation, name, arguments)
        return types.CallToolResult(isError=not reply["ok"], structuredContent=reply,
                                    content=[types.TextContent(type="text", text=json.dumps(reply, ensure_ascii=False))])

    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def serve(read_only):
    anyio.run(run_server, read_only)
    return 0
