// Benchmark administrative helper API protected by constant-time bearer comparison against BETTER_AUTH_ADMIN_TOKEN.
import { DatabaseSync, backup } from "node:sqlite";
import type { SidecarConfig } from "./auth.ts";

function constantTimeEqual(a: string, b: string): boolean {
  const enc = new TextEncoder();
  const ab = enc.encode(a);
  const bb = enc.encode(b);
  if (ab.length !== bb.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < ab.length; i += 1) {
    diff |= ab[i] ^ bb[i];
  }
  return diff === 0;
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "content-type": "application/json",
      "cache-control": "no-store",
    },
  });
}

function getBackupPath(dbPath: string): string {
  return `${dbPath}.backup.sqlite`;
}

let cachedAdminCookie = "";

// deno-lint-ignore no-explicit-any
async function ensureAdminHeaders(auth: any, db: DatabaseSync, baseUrl: string): Promise<Headers> {
  if (cachedAdminCookie) {
    return new Headers({ cookie: cachedAdminCookie, origin: baseUrl });
  }
  const adminEmail = "bench-admin@claire.local";
  const adminPassword = `${crypto.randomUUID()}-${crypto.randomUUID()}`;
  const existing = db.prepare("SELECT id FROM user WHERE email = ?").get(adminEmail) as { id: string } | undefined;
  if (!existing) {
    await auth.api.createUser({
      body: {
        email: adminEmail,
        password: adminPassword,
        name: "Bench Admin",
        role: "admin",
      },
    });
  } else {
    const ctx = await auth.$context;
    const hash = await ctx.password.hash(adminPassword);
    await ctx.internalAdapter.updatePassword(existing.id, hash);
  }
  const loginRes = await auth.handler(
    new Request(`${baseUrl}/api/auth/sign-in/email`, {
      method: "POST",
      headers: { "content-type": "application/json", origin: baseUrl },
      body: JSON.stringify({ email: adminEmail, password: adminPassword }),
    }),
  );
  if (!loginRes.ok) {
    throw new Error(`Admin sign-in failed: ${loginRes.status}`);
  }
  const setCookie = loginRes.headers.get("set-cookie") ?? "";
  cachedAdminCookie = setCookie.split(";")[0];
  return new Headers({
    cookie: cachedAdminCookie,
    origin: baseUrl,
  });
}

// deno-lint-ignore no-explicit-any
export async function handleAdminRequest(req: Request, auth: any, db: DatabaseSync, config: SidecarConfig): Promise<Response> {
  const authHeader = req.headers.get("authorization") ?? "";
  const token = authHeader.toLowerCase().startsWith("bearer ") ? authHeader.slice(7).trim() : "";
  if (!token || !constantTimeEqual(token, config.adminToken)) {
    return jsonResponse(401, { error: "unauthorized" });
  }
  if (req.method !== "POST") {
    return jsonResponse(405, { error: "method_not_allowed" });
  }

  const pathname = new URL(req.url).pathname;
  try {
  const body = await req.json().catch(() => ({} as Record<string, unknown>));

  if (pathname === "/bench/admin/seed") {
    const usersInput = Array.isArray(body.users) ? body.users : [];
    const resourcesInput = Array.isArray(body.resources) ? body.resources : [];
    const clientsInput = Array.isArray(body.clients) ? body.clients : [];

    const createdUsers: Record<string, string> = {};
    for (const item of usersInput) {
      if (!item || typeof item !== "object") continue;
      const u = item as Record<string, unknown>;
      const email = String(u.email ?? "").trim();
      const password = String(u.password ?? "");
      const name = String(u.name ?? email);
      if (!email || !password) continue;
      const existing = db.prepare("SELECT id FROM user WHERE email = ?").get(email) as { id: string } | undefined;
      if (existing) {
        createdUsers[email] = existing.id;
      } else {
        const res = await auth.api.createUser({
          body: { email, password, name, role: "user" },
        });
        createdUsers[email] = res.user.id;
      }
    }

    const headers = await ensureAdminHeaders(auth, db, config.baseUrl);
    for (const rawResource of resourcesInput) {
      const identifier = String(rawResource ?? "").trim().replace(/\/+$/, "");
      if (!identifier) continue;
      const existing = db.prepare("SELECT id FROM oauthResource WHERE identifier = ?").get(identifier) as { id: string } | undefined;
      if (!existing) {
        await auth.api.adminCreateOAuthResource({
          headers,
          body: {
            identifier,
            name: identifier,
            allowed_scopes: ["openid", "profile", "email", "offline_access", "readonly", "write"],
          },
        }).catch(() => null);
      }
    }

    const createdClients: Record<string, { client_id: string; client_secret?: string }> = {};
    for (const item of clientsInput) {
      if (!item || typeof item !== "object") continue;
      const c = item as Record<string, unknown>;
      const key = String(c.key ?? c.client_name ?? "client");
      const clientName = String(c.client_name ?? key);
      const clientPayload: Record<string, unknown> = {
        client_name: clientName,
        application_type: c.application_type === "web" ? "web" : "native",
        token_endpoint_auth_method: typeof c.token_endpoint_auth_method === "string" ? c.token_endpoint_auth_method : "none",
        skip_consent: Boolean(c.skip_consent),
        enable_end_session: c.enable_end_session !== false,
        require_pkce: c.require_pkce !== false,
      };
      if (Array.isArray(c.redirect_uris) && c.redirect_uris.length > 0) {
        clientPayload.redirect_uris = c.redirect_uris;
      }
      if (Array.isArray(c.post_logout_redirect_uris) && c.post_logout_redirect_uris.length > 0) {
        clientPayload.post_logout_redirect_uris = c.post_logout_redirect_uris;
      }
      if (typeof c.backchannel_logout_uri === "string" && c.backchannel_logout_uri) {
        clientPayload.backchannel_logout_uri = c.backchannel_logout_uri;
      }
      if (Array.isArray(c.grant_types) && c.grant_types.length > 0) {
        clientPayload.grant_types = c.grant_types;
      }
      if (typeof c.scope === "string" && c.scope) {
        clientPayload.scope = c.scope;
      }
      if (Array.isArray(c.client_credentials_scopes) && c.client_credentials_scopes.length > 0) {
        clientPayload.client_credentials_scopes = c.client_credentials_scopes;
      }
      if (Array.isArray(c.resources) && c.resources.length > 0) {
        clientPayload.resources = c.resources;
      }
      const registered = await auth.api.adminCreateOAuthClient({ headers, body: clientPayload });
      createdClients[key] = {
        client_id: registered.client_id,
        client_secret: registered.client_secret,
      };
    }

    return jsonResponse(200, { ok: true, users: createdUsers, clients: createdClients });
  }

  if (pathname === "/bench/admin/resources") {
    const identifier = String(body.identifier ?? "").trim().replace(/\/+$/, "");
    if (!identifier) {
      return jsonResponse(400, { error: "missing_identifier" });
    }
    const existing = db.prepare("SELECT id FROM oauthResource WHERE identifier = ?").get(identifier) as { id: string } | undefined;
    if (!existing) {
      const headers = await ensureAdminHeaders(auth, db, config.baseUrl);
      await auth.api.adminCreateOAuthResource({
        headers,
        body: {
          identifier,
          name: identifier,
          allowed_scopes: ["openid", "profile", "email", "offline_access", "readonly", "write"],
        },
      });
    }
    return jsonResponse(200, { ok: true, identifier });
  }

  if (pathname === "/bench/admin/users/disable" || pathname === "/bench/admin/users/enable" || pathname === "/bench/admin/users/delete") {
    const email = String(body.email ?? "").trim();
    if (!email) {
      return jsonResponse(400, { error: "missing_email" });
    }
    const userRow = db.prepare("SELECT id FROM user WHERE email = ?").get(email) as { id: string } | undefined;
    if (!userRow) {
      return jsonResponse(404, { error: "user_not_found" });
    }
    const headers = await ensureAdminHeaders(auth, db, config.baseUrl);
    if (pathname.endsWith("/disable")) {
      await auth.api.banUser({ headers, body: { userId: userRow.id, banReason: "bench_disabled" } });
      await auth.api.revokeUserSessions({ headers, body: { userId: userRow.id } });
      return jsonResponse(200, { ok: true, action: "disabled", user_id: userRow.id });
    }
    if (pathname.endsWith("/enable")) {
      await auth.api.unbanUser({ headers, body: { userId: userRow.id } });
      return jsonResponse(200, { ok: true, action: "enabled", user_id: userRow.id });
    }
    await auth.api.revokeUserSessions({ headers, body: { userId: userRow.id } });
    await auth.api.removeUser({ headers, body: { userId: userRow.id } });
    return jsonResponse(200, { ok: true, action: "deleted", user_id: userRow.id });
  }

  if (pathname === "/bench/admin/backup") {
    const backupPath = getBackupPath(config.dbPath);
    await Deno.remove(backupPath).catch(() => null);
    db.exec("PRAGMA wal_checkpoint(TRUNCATE);");
    await backup(db, backupPath);
    const stat = await Deno.stat(backupPath);
    return jsonResponse(200, { ok: stat.size > 0, backup_bytes: stat.size, backup_path: backupPath });
  }

  if (pathname === "/bench/admin/restore-probe") {
    const backupPath = getBackupPath(config.dbPath);
    const probeDb = new DatabaseSync(backupPath, { readOnly: true });
    try {
      const integrityRow = probeDb.prepare("PRAGMA integrity_check;").get() as { integrity_check: string } | undefined;
      const userCount = (probeDb.prepare("SELECT count(*) AS cnt FROM user").get() as { cnt: number }).cnt;
      const clientCount = (probeDb.prepare("SELECT count(*) AS cnt FROM oauthClient").get() as { cnt: number }).cnt;
      const jwksCount = (probeDb.prepare("SELECT count(*) AS cnt FROM jwks").get() as { cnt: number }).cnt;
      return jsonResponse(200, {
        ok: integrityRow?.integrity_check === "ok",
        integrity: integrityRow?.integrity_check ?? "unknown",
        counts: { user: userCount, oauthClient: clientCount, jwks: jwksCount },
      });
    } finally {
      probeDb.close();
      await Deno.remove(backupPath).catch(() => null);
    }
  }

  return jsonResponse(404, { error: "not_found" });
  } catch (err) {
    console.error("Admin endpoint error:", pathname, err instanceof Error ? err.stack : err);
    const message = err instanceof Error ? `${err.message} ${err.stack ?? ""}` : JSON.stringify(err);
    return jsonResponse(500, { error: "admin_internal_error", message });
  }
}
