import { describe, expect, it, vi } from "vitest";
import { decideEchoLogin, inspectEchoCode, parseEchoQR } from "../src/utils/classEcho";
import { request } from "../src/utils/api";

vi.mock("../src/utils/api", () => ({ request: vi.fn() }));

const item = { role: "student" as const, ticket: "a".repeat(32), name: "S", expires: 0, created: 0, label: "Lab" };

describe("ClassEcho approval", () => {
  it("does not navigate arbitrary input or automatically confirm", async () => {
    for (const text of ["https://example.invalid", "classecho:v1:123", "classecho:v1:" + item.ticket + "\n"]) {
      expect(() => parseEchoQR(text)).toThrow();
    }
    vi.mocked(request).mockResolvedValueOnce(item);
    expect(await inspectEchoCode("classecho:v1:" + item.ticket)).toEqual(item);
    expect(request).toHaveBeenCalledTimes(1);
    expect(request).toHaveBeenLastCalledWith(expect.objectContaining({ path: "/api/classecho/v1/device-login/inspect" }));
  });
  it("requires verification and discards password when declining", () => {
    expect(() => decideEchoLogin(item, true, "123456", "")).toThrow();
    expect(() => decideEchoLogin(item, true, "", "demo")).toThrow();
    decideEchoLogin(item, false, "123456", "demo");
    expect(request).toHaveBeenLastCalledWith(expect.objectContaining({data:{allow:false,pin:"",ticket:item.ticket}}));
  });
});
