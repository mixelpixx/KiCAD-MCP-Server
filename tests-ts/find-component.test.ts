import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { expect, it, vi } from "vitest";
import { registerComponentTools } from "../src/tools/component.js";

it("forwards the find_component footprint filter through MCP", async () => {
  const server = new McpServer({ name: "test", version: "1" });
  const backend = vi.fn().mockResolvedValue({ success: true, components: [] });
  registerComponentTools(server, backend);
  const client = new Client({ name: "test", version: "1" });
  const [a, b] = InMemoryTransport.createLinkedPair();
  await server.connect(a);
  await client.connect(b);
  try {
    const args = { reference: "R", value: "10K", footprint: "0603" };
    await client.callTool({ name: "find_component", arguments: args });
    expect(backend).toHaveBeenCalledWith("find_component", args);
  } finally {
    await client.close();
    await server.close();
  }
});
