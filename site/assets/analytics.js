// Only the public production site participates; previews and local files stay untracked.
const HOST = "duologue-meeting.vercel.app";
const PUBLIC_PATHS = ["/", "/zh/"];

export function analyticsAllowed(location, navigator) {
  return (
    location.hostname === HOST &&
    location.protocol === "https:" &&
    navigator.doNotTrack !== "1" &&
    navigator.globalPrivacyControl !== true
  );
}

export function sanitizeEvent(event) {
  try {
    const url = new URL(event.url);
    if (
      event.type !== "pageview" ||
      url.origin !== "https://" + HOST ||
      !PUBLIC_PATHS.includes(url.pathname)
    )
      return null;
    url.search = "";
    url.hash = "";
    return { ...event, url: url.href };
  } catch {
    return null;
  }
}

if (typeof window !== "undefined" && analyticsAllowed(location, navigator)) {
  // Keep analytics failures isolated from the page.
  import("./vercel-analytics.mjs")
    .then(({ inject }) =>
      inject({ mode: "production", beforeSend: sanitizeEvent }),
    )
    .catch(() => {});
}
