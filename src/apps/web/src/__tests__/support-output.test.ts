/** @jest-environment node */
// A leaked Space link, unverified email, local login or removed allowlist entry
// must never reach the upstream. Only a fixed job resource can be fetched.
import { createHash } from "node:crypto";
import { NextRequest } from "next/server";
import { getToken } from "next-auth/jwt";
import { POST } from "@/app/api/output-review/route";
jest.mock("next-auth/jwt", () => ({ getToken: jest.fn() }));
test("a verified reviewer gets only the playback URL and loses access on revocation", async () => {
  const email = "reviewer@example.org";
  process.env.OUTPUT_REVIEWERS_SHA256 = createHash("sha256")
    .update(email)
    .digest("hex");
  process.env.ADMIN_TOKEN = "test-only";
  process.env.API_URL = "https://api.example.org";
  const job = "0e717c34-b418-4d6e-8e55-38b712eb98e2";
  const request = (id = job) =>
    POST(
      new NextRequest("https://www.usekria.com/api/output-review", {
        method: "POST",
        headers: {
          origin: "https://www.usekria.com",
          "content-type": "application/json",
        },
        body: JSON.stringify({ job: id, code: "AABBCC" }),
      }),
    );
  const fetcher = jest
    .fn()
    .mockResolvedValue(
      Response.json({
        url: "https://storage.googleapis.com/example/test",
        private: "hidden",
      }),
    );
  global.fetch = fetcher;
  const token = getToken as jest.Mock;
  token.mockResolvedValue(null);
  expect((await request()).status).toBe(401);
  token.mockResolvedValue({ email });
  expect((await request()).status).toBe(403);
  token.mockResolvedValue({ email: "other@example.org", verifiedGoogle: true });
  expect((await request()).status).toBe(403);
  token.mockResolvedValue({ email, verifiedGoogle: true });
  expect((await request("../debug")).status).toBe(400);
  expect(fetcher).not.toHaveBeenCalled();
  const res = await request();
  expect(await res.json()).toEqual({
    url: "https://storage.googleapis.com/example/test",
  });
  expect(fetcher.mock.calls[0][0]).toBe(
    "https://api.example.org/admin/jobs/" + job + "/support-output/AABBCC",
  );
  delete process.env.OUTPUT_REVIEWERS_SHA256;
  expect((await request()).status).toBe(403);
  expect(fetcher).toHaveBeenCalledTimes(1);
});
