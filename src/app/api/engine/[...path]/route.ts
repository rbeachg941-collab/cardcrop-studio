import { isResponse, requireUser } from "@/lib/auth/require";
import { engineConfig, engineHeaders, enginePath, engineUrl } from "@/lib/engine";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 60;

type Context = { params: Promise<{ path: string[] }> };

const FORWARD_REQUEST = ["content-type", "accept", "if-none-match"];
const FORWARD_RESPONSE = ["content-type", "etag", "cache-control", "x-asset-kind", "location"];

async function forward(request: Request, context: Context): Promise<Response> {
  const user = await requireUser();
  if (isResponse(user)) return user;

  let config;
  try {
    config = engineConfig();
  } catch (error) {
    return Response.json({ error: error instanceof Error ? error.message : "ENGINE_URL is invalid" }, { status: 500 });
  }
  if (!config) {
    return Response.json(
      { error: "The seller engine is not configured. Set ENGINE_URL (and ENGINE_API_KEY) to the FastAPI engine." },
      { status: 503 },
    );
  }

  const { path: segments } = await context.params;
  const path = enginePath(segments);
  if (!path) return Response.json({ error: "Unknown engine route" }, { status: 404 });

  const extra: Record<string, string> = {};
  for (const name of FORWARD_REQUEST) {
    const value = request.headers.get(name);
    if (value) extra[name] = value;
  }
  const hasBody = request.method !== "GET" && request.method !== "HEAD";

  let upstream: Response;
  try {
    upstream = await fetch(engineUrl(config, path, new URL(request.url).search), {
      method: request.method,
      headers: engineHeaders(config, extra),
      body: hasBody ? request.body : undefined,
      // Streams multipart uploads straight through instead of buffering them here.
      ...(hasBody ? { duplex: "half" } : {}),
      cache: "no-store",
      redirect: "manual",
      signal: AbortSignal.timeout(55_000),
    } as RequestInit);
  } catch (error) {
    const message = error instanceof Error ? error.message : "unreachable";
    return Response.json({ error: `Seller engine is unreachable: ${message}` }, { status: 502 });
  }

  const headers = new Headers();
  for (const name of FORWARD_RESPONSE) {
    const value = upstream.headers.get(name);
    if (value) headers.set(name, value);
  }
  if (!headers.has("cache-control")) headers.set("cache-control", "no-store");
  return new Response(upstream.status === 304 ? null : upstream.body, { status: upstream.status, headers });
}

export const GET = forward;
export const POST = forward;
export const PATCH = forward;
export const DELETE = forward;
