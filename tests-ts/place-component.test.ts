import { expect, it, vi } from "vitest";
import { z } from "zod";
import { registerComponentTools } from "../src/tools/component.js";

function placement() {
  const tool = vi.fn();
  const dispatch = vi.fn().mockResolvedValue({ success: true });
  registerComponentTools(
    { tool } as unknown as Parameters<typeof registerComponentTools>[0],
    dispatch,
  );
  const [, , shape, handler] = tool.mock.calls.find(([name]) => name === "place_component")!;
  return { dispatch, invoke: (input: unknown) => handler(z.object(shape).parse(input)) };
}

it("passes both forms of placement through without stripping fields", async () => {
  const { dispatch, invoke } = placement();
  for (const input of [
    { componentId: "Lib:R", position: { x: 0, y: 1, unit: "inch" }, value: "10k" },
    { footprint: "Lib:R", x: 20, y: 0, unit: "mil", boardPath: "a.kicad_pcb" },
  ]) {
    await invoke(input);
    expect(dispatch).toHaveBeenLastCalledWith("place_component", input);
  }
});

it("rejects incomplete or conflicting placement parameters before dispatch", async () => {
  const { dispatch, invoke } = placement();
  for (const input of [
    { x: 1, y: 2 },
    { footprint: "Lib:R", y: 2 },
    { componentId: "Lib:C", footprint: "Lib:R", x: 1, y: 2 },
    { componentId: "Lib:R", position: { x: 1, y: 2 }, x: 1 },
  ]) {
    expect((await invoke(input)).isError).toBe(true);
  }
  expect(dispatch).not.toHaveBeenCalled();
});
