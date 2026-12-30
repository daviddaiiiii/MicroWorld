import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdir, readFile, rename, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const UUID_V4 = /^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/i;

// Use the official DevKit's OAuth and identity verification. The access token
// lives only in this process and the approved child command's environment.
async function connect([kit, registrationPath, separator, command, ...args]) {
  if (!kit || !registrationPath || separator !== "--" || !command) {
    throw new Error("Usage: node chatgpt_connect.mjs DEVKIT REGISTRATION -- COMMAND [ARGS]");
  }
  const modulePath = resolve(kit, "packages/local/dist/oauth.js");
  const { authorize } = await import(pathToFileURL(modulePath).href);
  await mkdir(dirname(registrationPath), { recursive: true, mode: 0o700 });
  const registration = await readFile(registrationPath, "utf8").then(JSON.parse, (error) => {
    if (error.code !== "ENOENT") throw error;
    return { hostId: `urn:uuid:${randomUUID()}` };
  });
  // Preserve the host's UUID when migrating registrations made by the first launcher.
  if (typeof registration.hostId === "string" && UUID_V4.test(registration.hostId)) {
    registration.hostId = `urn:uuid:${registration.hostId}`;
  }
  async function saveRegistration() {
    const stage = `${registrationPath}.${randomUUID()}`;
    await writeFile(stage, JSON.stringify(registration), { flag: "wx", mode: 0o600 });
    await rename(stage, registrationPath);
  }
  await saveRegistration();
  const previous = registration.clientId ? {
    clientId: registration.clientId,
    subject: registration.subject,
  } : undefined;
  const deadline = AbortSignal.timeout(600_000);
  const account = await authorize(
    { appName: "OpenMHS", redirectPort: 0, sendHostId: true },
    previous, registration.hostId, deadline,
    { onRegistration: async (clientId) => {
      registration.clientId = clientId;
      await saveRegistration();
    } },
  ).catch((error) => {
    if (deadline.aborted) {
      throw new Error("OpenAI did not complete browser sign-in within 10 minutes. Start a fresh attempt.");
    }
    throw error;
  });
  if (!account.scopes.includes("chatgpt.tokens.use.direct") || !account.credentials?.accessToken) {
    throw new Error("The account did not grant ChatGPT plan usage to OpenMHS");
  }
  registration.subject = account.subject;
  await saveRegistration();
  const env = { ...process.env, OPENMHS_CHATGPT_ACCESS_TOKEN: account.credentials.accessToken };
  delete env.OPENAI_API_KEY;
  const child = spawn(command, args, { env, stdio: "inherit" });
  process.exitCode = await new Promise((accept, reject) => {
    child.once("error", reject);
    child.once("exit", (code) => accept(code ?? 1));
  });
}

connect(process.argv.slice(2)).catch((error) => {
  console.error(`OpenMHS sign-in stopped (${error.code || error.name}): ${error.message}`);
  process.exitCode = 1;
});
