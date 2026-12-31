import { expect, it, vi } from "vitest";
import { z } from "zod";
import { registerComponentTools } from "../src/tools/component.js";

it("validates edit_component and forwards the complete request", async () => {
  const tool = vi.fn();
  const dispatch = vi.fn().mockResolvedValue({ success: true });
  registerComponentTools(
    { tool } as unknown as Parameters<typeof registerComponentTools>[0],
    dispatch,
  );
  const [, , shape, handler] = tool.mock.calls.find(([name]) => name === "edit_component")!;
  const schema = z.object(shape);
  expect((await handler(schema.parse({ reference: "R1" }))).isError).toBe(true);
  expect(schema.safeParse({ reference: "R1", newReference: "R 2" }).success).toBe(false);
  expect(schema.safeParse({ reference: "R1", value: " " }).success).toBe(false);
  expect(dispatch).not.toHaveBeenCalled();
  for (const data of [
    { reference: "R1", newReference: "R2", value: "22k" },
    { reference: "R1", footprint: "Lib:R", value: "33k" },
  ]) {
    await handler(schema.parse(data));
    expect(dispatch).toHaveBeenLastCalledWith("edit_component", expect.objectContaining(data));
  }
});
