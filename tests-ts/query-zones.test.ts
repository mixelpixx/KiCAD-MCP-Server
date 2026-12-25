import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { expect, it, vi } from "vitest";
import { registerRoutingTools } from "../src/tools/routing.js";

it("forwards the query_zones mil bounding box through MCP", async () => {
  const server = new McpServer({ name: "test", version: "1" });
  const backend = vi.fn().mockResolvedValue({ success: true, zones: [] });
  registerRoutingTools(server, backend);
  const client = new Client({ name: "test", version: "1" });
  const [a, b] = InMemoryTransport.createLinkedPair();
  await server.connect(a);
  await client.connect(b);
  try {
    const args = { boundingBox: { x1: 0, y1: 0, x2: 1000, y2: 1000, unit: "mil" } };
    await client.callTool({ name: "query_zones", arguments: args });
    expect(backend).toHaveBeenCalledWith("query_zones", args);
  } finally {
    await client.close();
    await server.close();
  }
});
