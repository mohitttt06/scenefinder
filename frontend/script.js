(() => {
  const form = document.getElementById("search-form");
  const input = document.getElementById("search-input");
  const button = document.getElementById("search-button");
  const searchMeta = document.getElementById("search-meta");

  const ytBadge = document.getElementById("youtube-badge");
  const ytState = document.getElementById("youtube-state");
  const ytResults = document.getElementById("youtube-results");

  const igBadge = document.getElementById("instagram-badge");
  const igState = document.getElementById("instagram-state");
  const igResults = document.getElementById("instagram-results");
  const igManualAid = document.getElementById("instagram-manual-aid");

  let activeController = null;

  function toSafeExternalUrl(rawUrl, allowedHosts) {
    if (typeof rawUrl !== "string" || !rawUrl.trim()) return null;
    try {
      const parsed = new URL(rawUrl);
      if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
        return null;
      }
      if (allowedHosts && allowedHosts.length > 0) {
        const host = parsed.hostname.toLowerCase();
        const ok = allowedHosts.some(
          (allowed) => host === allowed || host.endsWith(`.${allowed}`)
        );
        if (!ok) return null;
      }
      return parsed.href;
    } catch {
      return null;
    }
  }

  function setBadge(el, label, kind) {
    el.textContent = label;
    el.className = `status-badge status-${kind}`;
  }

  function setStateBox(el, text, boxClass) {
    el.textContent = text;
    el.className = boxClass ? `platform-state ${boxClass}` : "platform-state";
    el.style.display = text ? "block" : "none";
  }

  function clearChildren(el) {
    while (el.firstChild) {
      el.removeChild(el.firstChild);
    }
  }

  function createPill(text, extraClass) {
    const span = document.createElement("span");
    span.className = extraClass ? `meta-pill ${extraClass}` : "meta-pill";
    span.textContent = text;
    return span;
  }

  function renderYouTubeSection(yt) {
    clearChildren(ytResults);
    const items = Array.isArray(yt.results) ? yt.results : [];

    if (yt.status === "success" || yt.status === "partial_results") {
      const label =
        yt.status === "partial_results"
          ? `${items.length} results (partial)`
          : `${items.length} results`;
      setBadge(ytBadge, label, yt.status === "partial_results" ? "warning" : "success");
      setStateBox(
        ytState,
        yt.warnings && yt.warnings.length > 0 ? yt.warnings.join(" ") : "",
        yt.warnings && yt.warnings.length > 0 ? "warning-box" : ""
      );
    } else if (yt.status === "no_results") {
      setBadge(ytBadge, "0 results", "warning");
      setStateBox(
        ytState,
        yt.message || "No relevant YouTube scenepacks found for this query.",
        "warning-box"
      );
    } else if (yt.status === "missing_credentials") {
      setBadge(ytBadge, "Not configured", "warning");
      setStateBox(
        ytState,
        yt.message || "YouTube API key is not configured.",
        "warning-box"
      );
    } else {
      setBadge(ytBadge, yt.status.replace(/_/g, " "), "error");
      setStateBox(
        ytState,
        yt.message || "YouTube search failed.",
        "error-box"
      );
    }

    for (const item of items) {
      const safeHref = toSafeExternalUrl(item.url, ["youtube.com", "youtu.be"]);
      if (!safeHref) continue;

      const card = document.createElement("article");
      card.className = "result-card";

      const safeThumb = toSafeExternalUrl(item.thumbnail_url, ["ytimg.com", "ggpht.com"]);
      if (safeThumb) {
        const img = document.createElement("img");
        img.className = "yt-thumb";
        img.src = safeThumb;
        img.alt = `${item.title || "Video"} thumbnail`;
        img.loading = "lazy";
        card.appendChild(img);
      }

      const body = document.createElement("div");
      body.className = "card-body";

      const title = document.createElement("h3");
      title.className = "card-title";
      title.textContent = item.title || "Untitled video";
      body.appendChild(title);

      const meta = document.createElement("div");
      meta.className = "card-meta";
      if (item.channel_name) {
        meta.appendChild(createPill(item.channel_name));
      }
      if (item.duration_formatted) {
        meta.appendChild(createPill(item.duration_formatted));
      }
      if (item.definition) {
        const defLabel =
          item.definition === "hd"
            ? "YouTube HD flag"
            : "YouTube SD flag";
        meta.appendChild(createPill(defLabel, item.definition === "hd" ? "quality-hd" : ""));
      }
      if (Array.isArray(item.claimed_quality)) {
        for (const claim of item.claimed_quality.slice(0, 3)) {
          meta.appendChild(createPill(claim));
        }
      }
      body.appendChild(meta);

      const link = document.createElement("a");
      link.className = "card-link";
      link.href = safeHref;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "Open on YouTube ->";
      body.appendChild(link);

      card.appendChild(body);
      ytResults.appendChild(card);
    }
  }

  function renderInstagramSection(ig) {
    clearChildren(igResults);
    clearChildren(igManualAid);
    igManualAid.classList.add("hidden");

    const items = Array.isArray(ig.results) ? ig.results : [];

    if (ig.status === "success" || ig.status === "partial_results") {
      const label =
        ig.status === "partial_results"
          ? `${items.length} results (partial)`
          : `${items.length} results`;
      setBadge(igBadge, label, ig.status === "partial_results" ? "warning" : "success");
      setStateBox(
        igState,
        ig.warnings && ig.warnings.length > 0 ? ig.warnings.join(" ") : "",
        ""
      );
    } else if (ig.status === "no_results") {
      setBadge(igBadge, "0 results", "warning");
      setStateBox(
        igState,
        ig.message || "No relevant Instagram posts or reels matched this query.",
        "warning-box"
      );
    } else if (ig.status === "missing_credentials") {
      setBadge(igBadge, "Unavailable", "warning");
      setStateBox(
        igState,
        ig.message || "Instagram provider credentials are not configured.",
        "warning-box"
      );
    } else {
      setBadge(igBadge, ig.status.replace(/_/g, " "), "error");
      setStateBox(
        igState,
        ig.message || "Instagram discovery failed.",
        "error-box"
      );
    }

    for (const item of items) {
      const safeHref = toSafeExternalUrl(item.url, ["instagram.com"]);
      if (!safeHref) continue;

      const card = document.createElement("article");
      card.className = "result-card";

      const body = document.createElement("div");
      body.className = "card-body";

      const meta = document.createElement("div");
      meta.className = "card-meta";
      const typeLabel = item.content_type === "reel" ? "Reel" : "Post";
      meta.appendChild(createPill(typeLabel, `type-${item.content_type}`));
      if (item.matched_hashtag) {
        meta.appendChild(createPill(item.matched_hashtag));
      }
      if (item.provider) {
        meta.appendChild(createPill(`via ${item.provider}`));
      }
      if (item.verification_status === "verified_api") {
        meta.appendChild(createPill("Verified IG API", "quality-hd"));
      } else {
        meta.appendChild(createPill("Index caption (unverified)"));
      }
      body.appendChild(meta);

      const caption = document.createElement("p");
      caption.className = "card-caption";
      const rawCaption = (item.caption || "").trim();
      caption.textContent = rawCaption
        ? rawCaption.slice(0, 240) + (rawCaption.length > 240 ? "..." : "")
        : "Caption unavailable from search snippet. Open the post to view creator instructions.";
      body.appendChild(caption);

      const link = document.createElement("a");
      link.className = "card-link";
      link.href = safeHref;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "Open on Instagram ->";
      body.appendChild(link);

      card.appendChild(body);
      igResults.appendChild(card);
    }

    // Separately labeled manual search aid when automated results are unavailable or empty
    const aids = Array.isArray(ig.manual_search_aids) ? ig.manual_search_aids : [];
    if (aids.length > 0 && items.length === 0) {
      const heading = document.createElement("p");
      heading.className = "manual-aid-title";
      heading.textContent = "Manual Instagram Hashtag Aid (not automated results):";
      igManualAid.appendChild(heading);

      const note = document.createElement("p");
      note.textContent =
        "Open these hashtag pages directly in Instagram while logged in to browse creator posts manually.";
      igManualAid.appendChild(note);

      const linksRow = document.createElement("div");
      linksRow.className = "manual-aid-links";
      for (const aid of aids) {
        const safeAidUrl = toSafeExternalUrl(aid.url, ["instagram.com"]);
        if (!safeAidUrl) continue;
        const a = document.createElement("a");
        a.href = safeAidUrl;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = aid.hashtag;
        linksRow.appendChild(a);
      }
      igManualAid.appendChild(linksRow);
      igManualAid.classList.remove("hidden");
    }
  }

  async function performSearch(rawQuery) {
    const query = rawQuery.trim();
    if (!query) {
      searchMeta.textContent = "Please enter a movie, series, or character name.";
      return;
    }

    if (activeController) {
      activeController.abort();
    }
    activeController = new AbortController();

    button.disabled = true;
    button.textContent = "Searching...";
    searchMeta.textContent = `Searching YouTube and Instagram for "${query}"...`;

    setBadge(ytBadge, "Loading...", "loading");
    setStateBox(ytState, "Querying YouTube Data API v3...", "");
    clearChildren(ytResults);

    setBadge(igBadge, "Loading...", "loading");
    setStateBox(igState, "Querying Instagram discovery provider...", "");
    clearChildren(igResults);
    igManualAid.classList.add("hidden");

    try {
      const resp = await fetch(`/api/search?q=${encodeURIComponent(query)}`, {
        signal: activeController.signal,
      });

      if (!resp.ok) {
        let errDetail = `Search request failed (HTTP ${resp.status}).`;
        try {
          const errJson = await resp.json();
          if (errJson && typeof errJson.detail === "string") {
            errDetail = errJson.detail;
          }
        } catch {
          // Ignore malformed error body
        }
        searchMeta.textContent = errDetail;
        setBadge(ytBadge, "Error", "error");
        setStateBox(ytState, errDetail, "error-box");
        setBadge(igBadge, "Error", "error");
        setStateBox(igState, errDetail, "error-box");
        return;
      }

      const data = await resp.json();
      const cacheNote = data.cached ? " • served from cache" : "";
      searchMeta.textContent = `Query: "${data.normalized_query}" • ${Math.round(data.execution_time_ms)} ms${cacheNote}`;

      renderYouTubeSection(data.youtube);
      renderInstagramSection(data.instagram);
    } catch (err) {
      if (err && err.name === "AbortError") {
        return;
      }
      const msg = "Network error while contacting SceneFinder backend.";
      searchMeta.textContent = msg;
      setBadge(ytBadge, "Network error", "error");
      setStateBox(ytState, msg, "error-box");
      setBadge(igBadge, "Network error", "error");
      setStateBox(igState, msg, "error-box");
    } finally {
      button.disabled = false;
      button.textContent = "Search";
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    performSearch(input.value);
  });
})();
