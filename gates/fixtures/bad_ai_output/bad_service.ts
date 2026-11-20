export async function pingTask(): Promise<string> {
  return "ok";
}

export function processOrder(payload: any): string {
  const unusedTemp = 42;
  console.log("debug payload", payload);
  eval("1 + 1");
  pingTask();
  throw new Error("TODO: implement order workflow");
}
