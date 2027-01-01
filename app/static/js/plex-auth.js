/* Plex sign-in popup, shared by the settings and login pages. */
(function () {
  let attempt = 0;

  async function post(url) {
    const resp = await fetch(url, { method: "POST" });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || "Plex sign-in failed (HTTP " + resp.status + ").");
    return data;
  }

  /* Call directly from a click handler, otherwise the browser blocks the popup.
     Resolves with the final poll result, or null when a newer attempt took over. */
  window.plexSignIn = async function (base) {
    const mine = ++attempt;
    const popup = window.open("", "plex-auth", "width=600,height=720");
    if (!popup) throw new Error("The popup was blocked. Allow popups for this site and try again.");
    try {
      const flow = await post(base + "/start");
      popup.location.href = flow.url;
      const deadline = Date.now() + 15 * 60 * 1000;
      while (Date.now() < deadline) {
        await new Promise((r) => setTimeout(r, 1500));
        if (mine !== attempt) return null;
        const result = await post(base + "/" + flow.id + "/poll");
        if (result.status === "ok") return { id: flow.id, ...result };
      }
      throw new Error("Plex sign-in timed out. Try again.");
    } finally {
      if (mine === attempt) popup.close();
    }
  };
})();
