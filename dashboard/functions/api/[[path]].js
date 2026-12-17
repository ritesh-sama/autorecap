// Pages Function: proxies /api/* to the AutoRecap API Worker so the dashboard
// and API share ONE browser origin (cookies, OAuth redirects — no CORS).
//
// Preferred: service binding named API (see dashboard/wrangler.toml).
// Fallback:  plain fetch to the API_BASE_URL var.
//
// redirect:'manual' is essential: the OAuth flow relies on 302 redirects
// (→ accounts.google.com, → /?google=connected) passing through untouched.

export async function onRequest(context) {
  const { request, env } = context;
  const url = new URL(request.url);

  // Tell the Worker the real site origin (it builds OAuth redirect_uris from it).
  const headers = new Headers(request.headers);
  headers.set('X-Forwarded-Origin', url.origin);
  const fwd = new Request(request, { headers });

  let res;
  if (env.API && typeof env.API.fetch === 'function') {
    res = await env.API.fetch(fwd, { redirect: 'manual' });
  } else if (env.API_BASE_URL) {
    const target = env.API_BASE_URL.replace(/\/+$/, '') + url.pathname + url.search;
    // new Request(url, request) copies method/headers/body faithfully.
    res = await fetch(new Request(target, fwd), { redirect: 'manual' });
  } else {
    return new Response('API not configured: set the API binding or API_BASE_URL var', { status: 502 });
  }

  // Relay status/headers/body (Set-Cookie passes through → session cookie is
  // attributed to the Pages origin, which is exactly what we want).
  return new Response(res.body, {
    status: res.status,
    statusText: res.statusText,
    headers: res.headers,
  });
}
