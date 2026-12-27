import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { expect, it, vi } from "vitest";
import { registerComponentTools } from "../src/tools/component.js";
import { registerRoutingTools } from "../src/tools/routing.js";
import contracts from "../tests/fixtures/tool_contracts.json";

// The Python contracts replay this exact wire payload against the IPC board.
// Check the boundary independently so each language's CI job can run alone.
it.each(contracts)("$name forwards the contract through Zod", async ({ name, arguments: args }) => {
  const server = new McpServer({ name: "contracts", version: "1" });
  const bridge = vi.fn().mockResolvedValue({ success: true });
  registerComponentTools(server, bridge);
  registerRoutingTools(server, bridge);
  const client = new Client({ name: "contracts", version: "1" });
  const [input, output] = InMemoryTransport.createLinkedPair();
  await server.connect(output);
  try {
    await client.connect(input);
    const result = await client.callTool({ name, arguments: args });
    expect(result.isError, JSON.stringify(result.content)).toBeFalsy();
    expect(JSON.parse(JSON.stringify(bridge.mock.calls))).toEqual([[name, args]]);
  } finally {
    await client.close();
    await server.close();
  }
});
