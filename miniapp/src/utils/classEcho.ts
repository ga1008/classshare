import { request } from "./api";

export const base = "/api/classecho/v1";
export interface EchoDevice {
  device_id: string;
  label: string;
  created: number;
  expires: number;
  public_device: boolean;
}
export interface Approval {
  ticket: string;
  name: string;
  role: "teacher" | "student";
  label: string;
  expires: number;
  created: number;
}
export function parseEchoQR(text: string) {
  const match = /^classecho:v1:([A-Za-z0-9_-]{32})$/.exec(text);
  if (!match || match[0] !== text) throw new Error("请扫描课声登录码");
  return match[1];
}

export async function inspectEchoCode(text: string): Promise<Approval> {
  const ticket = parseEchoQR(text);
  const details = await request<Omit<Approval, "ticket">>({
    path: base + "/device-login/inspect", method: "POST", data: { ticket },
  });
  return { ...details, ticket };
}

export function decideEchoLogin(item: Approval, allow: boolean, pin: string, password: string) {
  if (allow && !/^[0-9]{6}$/.test(pin)) throw new Error("请输入电脑上的六位核对码");
  if (allow && item.role === "student" && !password) throw new Error("请核验平台密码");
  return request<{ approved: boolean }>({
    path: base + "/device-login/confirm", method: "POST",
    data: { ticket: item.ticket, allow, pin: allow ? pin : "",
      ...(allow && item.role === "student" ? { password } : {}) },
  });
}
