// HTTP entrypoint for the Better Auth benchmark sidecar running on Deno + node:sqlite.
import { createBetterAuthRuntime, loadConfig } from "./auth.ts";
import { handleAdminRequest } from "./admin_api.ts";
import { handleConsentGet, handleConsentPost, handleLoginPost, renderLoginPage } from "./pages.ts";

const config = loadConfig();
const { auth, db } = await createBetterAuthRuntime(config);

Deno.serve({ hostname: config.host, port: config.port }, async (req: Request): Promise<Response> => {
  const url = new URL(req.url);
  const { pathname } = url;

  if (pathname === "/health" && req.method === "GET") {
    return new Response(JSON.stringify({ ok: true, service: "better-auth" }), {
      status: 200,
      headers: { "content-type": "application/json", "cache-control": "no-store" },
    });
  }

  if (pathname === "/login") {
    if (req.method === "GET") {
      return renderLoginPage(url);
    }
    if (req.method === "POST") {
      return await handleLoginPost(req, (inner) => auth.handler(inner), config.baseUrl);
    }
    return new Response("Method Not Allowed", { status: 405 });
  }

  if (pathname === "/consent") {
    if (req.method === "GET") {
      return await handleConsentGet(req, (inner) => auth.handler(inner), config.baseUrl);
    }
    if (req.method === "POST") {
      return await handleConsentPost(req, (inner) => auth.handler(inner), config.baseUrl);
    }
    return new Response("Method Not Allowed", { status: 405 });
  }

  if (pathname.startsWith("/bench/admin/")) {
    return await handleAdminRequest(req, auth, db, config);
  }

  if (pathname.startsWith("/api/auth/") || pathname.startsWith("/.well-known/")) {
    return await auth.handler(req);
  }

  return new Response(JSON.stringify({ error: "not_found" }), {
    status: 404,
    headers: { "content-type": "application/json" },
  });
});
