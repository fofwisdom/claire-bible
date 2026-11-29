// Better Auth sidecar configuration with SQLite storage, MCP OAuth 2.1, CIMD, Admin, and optional Agent Auth (v1.0-draft).
import { DatabaseSync } from "node:sqlite";
import { betterAuth } from "better-auth";
import { getMigrations } from "better-auth/db/migration";
import { admin, jwt } from "better-auth/plugins";
import { mcp } from "@better-auth/mcp";
import { cimd } from "@better-auth/cimd";
import { fetchClientMetadataResource } from "@better-auth/cimd/node";
import { agentAuth } from "@better-auth/agent-auth";

export interface SidecarConfig {
  host: string;
  port: number;
  baseUrl: string;
  secret: string;
  adminToken: string;
  dbPath: string;
  mcpResource: string;
}

export function loadConfig(): SidecarConfig {
  const host = Deno.env.get("HOST") ?? "0.0.0.0";
  const port = Number(Deno.env.get("PORT") ?? "8787");
  const baseUrl = (Deno.env.get("BETTER_AUTH_URL") ?? `http://127.0.0.1:${port}`).replace(/\/+$/, "");
  const secret = Deno.env.get("BETTER_AUTH_SECRET") ?? "";
  const adminToken = Deno.env.get("BETTER_AUTH_ADMIN_TOKEN") ?? "";
  const dbPath = Deno.env.get("BETTER_AUTH_DB_PATH") ?? "/data/better-auth.sqlite";
  const mcpResource = (Deno.env.get("BETTER_AUTH_MCP_RESOURCE") ?? "http://127.0.0.1:19001/mcp").replace(/\/+$/, "");
  if (!secret || secret.length < 32) {
    throw new Error("BETTER_AUTH_SECRET must have at least 32 characters");
  }
  if (!adminToken) {
    throw new Error("BETTER_AUTH_ADMIN_TOKEN must be set");
  }
  return { host, port, baseUrl, secret, adminToken, dbPath, mcpResource };
}

export async function createBetterAuthRuntime(config: SidecarConfig) {
  const db = new DatabaseSync(config.dbPath);
  db.exec("PRAGMA journal_mode = WAL;");
  db.exec("PRAGMA foreign_keys = ON;");

  const auth = betterAuth({
    database: db,
    baseURL: config.baseUrl,
    secret: config.secret,
    telemetry: { enabled: false },
    trustedOrigins: [config.baseUrl],
    emailAndPassword: {
      enabled: true,
      autoSignIn: false,
    },
    plugins: [
      jwt(),
      admin(),
      mcp({
        loginPage: "/login",
        consentPage: "/consent",
        resource: config.mcpResource,
        scopes: ["openid", "profile", "email", "offline_access", "readonly", "write"],
        allowInsecureRedirectUri: (url: URL) => url.hostname === "127.0.0.1" || url.hostname === "localhost",
        allowDynamicClientRegistration: false,
        clientPrivileges: ({ user }) => (user as { role?: string }).role === "admin",
        resourcePrivileges: ({ user }) => (user as { role?: string }).role === "admin",
      }),
      cimd({
        fetchClientMetadataResource,
        metadataProfile: "mcp-2026-07-28",
      }),
      // Experimental draft plugin (@better-auth/agent-auth 0.6.2, Agent Auth Protocol v1.0-draft).
      agentAuth({
        providerName: "claire-auth-bench",
      }),
    ],
  });

  const migrations = await getMigrations(auth.options);
  await migrations.runMigrations();

  return { auth, db };
}
