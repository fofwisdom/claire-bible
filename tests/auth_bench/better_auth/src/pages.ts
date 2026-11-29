// Thin login and consent pages that show request details and forward signed oauth_query payloads to Better Auth without custom OAuth logic.

function escapeHtml(text: string): string {
  return text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

function isKoreanLocale(url: URL): boolean {
  const uiLocales = (url.searchParams.get("ui_locales") ?? "").toLowerCase();
  return uiLocales.split(/\s+/).some((tag) => tag === "ko" || tag.startsWith("ko-"));
}

export function renderLoginPage(url: URL, errorMessage?: string): Response {
  const oauthQuery = url.search.startsWith("?") ? url.search.slice(1) : "";
  const korean = isKoreanLocale(url);
  const title = korean ? "로그인" : "Sign in";
  const emailLabel = korean ? "이메일" : "Email";
  const passwordLabel = korean ? "비밀번호" : "Password";
  const submitLabel = korean ? "로그인" : "Sign in";
  const clientId = url.searchParams.get("client_id") ?? "";
  const errorHtml = errorMessage ? `<p role="alert" data-auth-error="true">${escapeHtml(errorMessage)}</p>` : "";
  const body = `<!doctype html><html lang="${korean ? "ko" : "en"}"><head><meta charset="utf-8"><title>${escapeHtml(title)}</title></head><body><main><h1>${escapeHtml(title)}</h1>${clientId ? `<p data-client-id="${escapeHtml(clientId)}">Client: ${escapeHtml(clientId)}</p>` : ""}${errorHtml}<form method="post" action="/login"><input type="hidden" name="oauth_query" value="${escapeHtml(oauthQuery)}"><label>${escapeHtml(emailLabel)} <input type="email" name="email" required></label><label>${escapeHtml(passwordLabel)} <input type="password" name="password" required></label><button type="submit">${escapeHtml(submitLabel)}</button></form></main></body></html>`;
  return new Response(body, {
    status: errorMessage ? 401 : 200,
    headers: {
      "content-type": "text/html; charset=utf-8",
      "cache-control": "no-store",
    },
  });
}

export function renderConsentPage(url: URL, clientName: string, errorMessage?: string): Response {
  const oauthQuery = url.search.startsWith("?") ? url.search.slice(1) : "";
  const clientId = url.searchParams.get("client_id") ?? "";
  const scopeRaw = url.searchParams.get("scope") ?? "";
  const scopes = scopeRaw.split(/\s+/).filter(Boolean);
  const korean = isKoreanLocale(url);
  const title = korean ? "권한 동의" : "Authorize application";
  const approveLabel = korean ? "허용" : "Allow";
  const denyLabel = korean ? "거부" : "Deny";
  const scopeItems = scopes.map((scope) => `<li data-scope="${escapeHtml(scope)}">${escapeHtml(scope)}</li>`).join("");
  const errorHtml = errorMessage ? `<p role="alert" data-auth-error="true">${escapeHtml(errorMessage)}</p>` : "";
  const body = `<!doctype html><html lang="${korean ? "ko" : "en"}"><head><meta charset="utf-8"><title>${escapeHtml(title)}</title></head><body><main><h1>${escapeHtml(title)}</h1><p data-client-name="${escapeHtml(clientName)}" data-client-id="${escapeHtml(clientId)}">${escapeHtml(clientName)} (${escapeHtml(clientId)})</p><ul data-requested-scopes="${escapeHtml(scopes.join(" "))}">${scopeItems}</ul>${errorHtml}<form method="post" action="/consent"><input type="hidden" name="oauth_query" value="${escapeHtml(oauthQuery)}"><button type="submit" name="accept" value="true">${escapeHtml(approveLabel)}</button><button type="submit" name="accept" value="false">${escapeHtml(denyLabel)}</button></form></main></body></html>`;
  return new Response(body, {
    status: errorMessage ? 400 : 200,
    headers: {
      "content-type": "text/html; charset=utf-8",
      "cache-control": "no-store",
    },
  });
}

function appendSetCookies(target: Headers, source: Headers): void {
  const getSetCookie = (source as Headers & { getSetCookie?: () => string[] }).getSetCookie;
  if (typeof getSetCookie === "function") {
    for (const cookie of getSetCookie.call(source)) {
      target.append("set-cookie", cookie);
    }
    return;
  }
  const single = source.get("set-cookie");
  if (single) {
    target.append("set-cookie", single);
  }
}

export async function handleLoginPost(req: Request, authHandler: (req: Request) => Promise<Response>, baseUrl: string): Promise<Response> {
  const form = await req.formData();
  const email = String(form.get("email") ?? "").trim();
  const password = String(form.get("password") ?? "");
  const oauthQuery = String(form.get("oauth_query") ?? "");
  const payload: Record<string, string> = { email, password };
  if (oauthQuery) {
    payload.oauth_query = oauthQuery;
  }
  const innerReq = new Request(`${baseUrl}/api/auth/sign-in/email`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "origin": baseUrl,
      "cookie": req.headers.get("cookie") ?? "",
    },
    body: JSON.stringify(payload),
  });
  const authRes = await authHandler(innerReq);
  const data = await authRes.json().catch(() => ({} as Record<string, unknown>));
  if (!authRes.ok) {
    const pageUrl = new URL(`${baseUrl}/login${oauthQuery ? `?${oauthQuery}` : ""}`);
    const message = typeof data.message === "string" ? data.message : typeof data.error_description === "string" ? data.error_description : "Sign-in failed";
    return renderLoginPage(pageUrl, message);
  }
  const headers = new Headers({ "cache-control": "no-store" });
  appendSetCookies(headers, authRes.headers);
  if (data.redirect === true && typeof data.url === "string") {
    headers.set("location", data.url);
    return new Response(null, { status: 302, headers });
  }
  return new Response(JSON.stringify(data), { status: 200, headers: new Headers([...headers.entries(), ["content-type", "application/json"]]) });
}

export async function handleConsentGet(req: Request, authHandler: (req: Request) => Promise<Response>, baseUrl: string): Promise<Response> {
  const url = new URL(req.url);
  const clientId = url.searchParams.get("client_id") ?? "";
  let clientName = clientId;
  if (clientId) {
    const infoReq = new Request(`${baseUrl}/api/auth/oauth2/public-client?client_id=${encodeURIComponent(clientId)}`, {
      method: "GET",
      headers: {
        "cookie": req.headers.get("cookie") ?? "",
      },
    });
    const infoRes = await authHandler(infoReq);
    if (infoRes.ok) {
      const info = await infoRes.json().catch(() => ({} as Record<string, unknown>));
      if (typeof info.client_name === "string" && info.client_name) {
        clientName = info.client_name;
      } else if (typeof info.name === "string" && info.name) {
        clientName = info.name;
      }
    }
  }
  return renderConsentPage(url, clientName);
}

export async function handleConsentPost(req: Request, authHandler: (req: Request) => Promise<Response>, baseUrl: string): Promise<Response> {
  const form = await req.formData();
  const acceptRaw = String(form.get("accept") ?? "false").toLowerCase();
  const accept = acceptRaw === "true" || acceptRaw === "1" || acceptRaw === "allow";
  const oauthQuery = String(form.get("oauth_query") ?? "");
  const payload: Record<string, unknown> = { accept };
  if (oauthQuery) {
    payload.oauth_query = oauthQuery;
  }
  const innerReq = new Request(`${baseUrl}/api/auth/oauth2/consent`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "origin": baseUrl,
      "cookie": req.headers.get("cookie") ?? "",
    },
    body: JSON.stringify(payload),
  });
  const authRes = await authHandler(innerReq);
  const data = await authRes.json().catch(() => ({} as Record<string, unknown>));
  if (!authRes.ok) {
    const pageUrl = new URL(`${baseUrl}/consent${oauthQuery ? `?${oauthQuery}` : ""}`);
    const message = typeof data.error_description === "string" ? data.error_description : typeof data.message === "string" ? data.message : "Consent request failed";
    return renderConsentPage(pageUrl, pageUrl.searchParams.get("client_id") ?? "", message);
  }
  const headers = new Headers({ "cache-control": "no-store" });
  appendSetCookies(headers, authRes.headers);
  if (typeof data.url === "string") {
    headers.set("location", data.url);
    return new Response(null, { status: 302, headers });
  }
  return new Response(JSON.stringify(data), { status: 200, headers: new Headers([...headers.entries(), ["content-type", "application/json"]]) });
}
