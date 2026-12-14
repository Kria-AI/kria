import { createHash } from "node:crypto";
import { getToken } from "next-auth/jwt";
import { NextRequest, NextResponse } from "next/server";
import { CANONICAL_WEB_ORIGIN } from "@/lib/brand";

const headers = {
  "Cache-Control": "private, no-store",
  "Referrer-Policy": "no-referrer",
};
const fail = (status: number) => new NextResponse(null, { status, headers });

export async function POST(req: NextRequest) {
  if (
    req.headers.get("origin") !== CANONICAL_WEB_ORIGIN ||
    !req.headers.get("content-type")?.startsWith("application/json")
  )
    return fail(403);
  const token = await getToken({ req });
  if (!token) return fail(401);
  if (token.verifiedGoogle !== true || !token.email) return fail(403);
  const reviewer = createHash("sha256")
    .update(token.email.trim().toLowerCase())
    .digest("hex");
  if (
    !process.env.OUTPUT_REVIEWERS_SHA256?.split(",")
      .map((x) => x.trim())
      .includes(reviewer)
  )
    return fail(403);
  const body = await req.json().catch(() => null);
  if (
    typeof body?.job !== "string" ||
    !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(body.job) ||
    typeof body?.code !== "string" ||
    !/^[A-F0-9]{6}$/.test(body.code)
  )
    return fail(400);
  const base = process.env.API_URL || process.env.NEXT_PUBLIC_API_URL;
  const key = process.env.ADMIN_TOKEN;
  if (!base?.startsWith("https://") || !key) return fail(503);
  try {
    const res = await fetch(
      base.replace(/\/$/, "") +
        "/admin/jobs/" +
        body.job +
        "/support-output/" +
        body.code,
      {
        method: "POST",
        headers: { "X-Admin-Token": key, "X-Support-Reviewer": reviewer },
        redirect: "error",
        cache: "no-store",
        signal: AbortSignal.timeout(15000),
      },
    );
    if (!res.ok) return fail(res.status === 404 ? 404 : 503);
    const { url } = await res.json();
    const parsed = new URL(url);
    if (
      parsed.protocol !== "https:" ||
      parsed.hostname !== "storage.googleapis.com"
    )
      return fail(503);
    return NextResponse.json({ url }, { headers });
  } catch {
    return fail(503);
  }
}
