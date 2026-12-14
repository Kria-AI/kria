"use client";

import { signIn } from "next-auth/react";
import { useState } from "react";

export default function OutputReview() {
  const [url, setUrl] = useState("");
  const [state, setState] = useState("idle");
  async function open() {
    setUrl("");
    setState("loading");
    const params = new URLSearchParams(window.location.search);
    try {
      const res = await fetch("/api/output-review", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          job: params.get("job"),
          code: params.get("code"),
        }),
        cache: "no-store",
      });
      if (res.status === 401 || res.status === 403) {
        setState("login");
        return;
      }
      if (!res.ok) {
        setState(
          res.status === 404 || res.status === 400 ? "missing" : "error",
        );
        return;
      }
      setUrl((await res.json()).url);
      setState("ready");
    } catch {
      setState("error");
    }
  }
  return (
    <main className="mx-auto max-w-lg px-6 py-16">
      <p className="text-sm font-semibold text-stone-600">
        Kria · Creator support
      </p>
      <h1 className="my-4 text-3xl font-bold">Review video</h1>
      {url && (
        <video
          key={url}
          controls
          playsInline
          autoPlay
          controlsList="nodownload"
          className="w-full max-h-[65vh] bg-black rounded-xl"
          src={url}
          onError={() => {
            setUrl("");
            setState("error");
          }}
        />
      )}
      <p role="status" className="my-4">
        {
          (
            {
              idle: "Open the saved output with your approved Google account. Each viewing request is logged.",
              login:
                "Sign in again with an approved Google account. If access is still denied, contact the Space owner.",
              loading: "Checking access and video availability…",
              ready:
                "For private investigation only. Reopen the video if playback expires.",
              missing:
                "No playable output is available for this case. Check the case history for a failed, deleted or device-only export.",
              error:
                "Playback is unavailable right now. Try opening the video again.",
            } as Record<string, string>
          )[state]
        }
      </p>
      {state !== "missing" && (
        <button
          type="button"
          className="rounded-full bg-stone-900 text-white px-6 py-3 disabled:opacity-50"
          disabled={state === "loading"}
          onClick={() =>
            state === "login"
              ? signIn("google", { callbackUrl: window.location.href })
              : open()
          }
        >
          {state === "login"
            ? "Sign in with Google"
            : state === "ready"
              ? "Refresh playback"
              : "Open video"}
        </button>
      )}
    </main>
  );
}
