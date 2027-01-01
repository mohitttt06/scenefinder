(() => {
  const form = document.getElementById("search-form");
  const input = document.getElementById("search-input");
  const button = document.getElementById("search-button");
  const searchMeta = document.getElementById("search-meta");
  const mediaContext = document.getElementById("media-context");

  const generalBtn = document.getElementById("general-search-btn");
  const generalBadge = document.getElementById("general-badge");
  const ytBadge = document.getElementById("youtube-badge");
  const ytState = document.getElementById("youtube-state");
  const ytResults = document.getElementById("youtube-results");

  const igBadge = document.getElementById("instagram-badge");
  const igState = document.getElementById("instagram-state");
  const igResults = document.getElementById("instagram-results");
  const igManualAid = document.getElementById("instagram-manual-aid");

  const charsBtn = document.getElementById("characters-search-btn");
  const charsBadge = document.getElementById("characters-badge");
  const charsState = document.getElementById("characters-state");
  const charsGroups = document.getElementById("characters-groups");

  const duosBtn = document.getElementById("duos-search-btn");
  const duosBadge = document.getElementById("duos-badge");
  const duosState = document.getElementById("duos-state");
  const duosGroups = document.getElementById("duos-groups");

  let activeController = null;
  let searchGeneration = 0;
  let currentPlanContext = null;

  const layout = document.getElementById("results-layout");
  const feedback = document.getElementById("feedback");
  const modes = document.querySelectorAll(".mode");
  const sections = {
    general: { btn: generalBtn, badge: generalBadge },
    characters: { btn: charsBtn, badge: charsBadge, state: charsState, list: charsGroups },
    duos: { btn: duosBtn, badge: duosBadge, state: duosState, list: duosGroups },
  };
  let selectedScope = "general";
  let history = [];

  function node(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text) el.textContent = text;
    return el;
  }

  function icon(id) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    const use = document.createElementNS(ns, "use");
    use.setAttribute("href", "#" + id);
    svg.append(use);
    svg.classList.add("icon");
    svg.setAttribute("aria-hidden", "true");
    return svg;
  }

  function chooseScope(scope) {
    selectedScope = scope;
    for (const mode of modes) {
      const selected = mode.dataset.scope === scope;
      mode.setAttribute("aria-pressed", String(selected));
      document.getElementById(mode.dataset.scope).hidden = !selected;
    }
  }

  // Navigating the UI only changes local state. Only form submission,
  // title disambiguation and explicit retrieval controls issue requests.
  for (const mode of modes) {
    mode.addEventListener("click", () => {
      chooseScope(mode.dataset.scope);
      if (layout.classList.contains("hidden")) {
        input.placeholder = mode.dataset.scope === "general"
          ? "Search movie, series, or character..."
          : "Movie or series for " + (selectedScope === "duos" ? "duos..." : "characters...");
        input.focus();
        form.scrollIntoView({ block: "nearest" });
      } else if (mediaContext.getBoundingClientRect().top < 0) {
        mediaContext.scrollIntoView({ block: "start" });
      }
    });
  }

  function fillSearch(query) {
    input.value = query;
    input.focus();
    input.select();
    feedback.textContent = "";
  }

  document.querySelectorAll(".examples button").forEach((el) => {
    el.addEventListener("click", () => fillSearch(el.textContent));
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey &&
        event.target !== input && !document.querySelector("dialog[open]")) {
      event.preventDefault();
      fillSearch(input.value);
    }
  });
  input.addEventListener("input", () => { feedback.textContent = ""; });

  const recentDialog = document.getElementById("recent-dialog");
  const historyList = document.getElementById("history-list");
  const clearHistory = document.getElementById("clear-history");
  function renderHistory() {
    historyList.replaceChildren();
    clearHistory.hidden = !history.length;
    if (!history.length) historyList.append(node("p", "", "No recent searches yet."));
    for (const query of history) {
      const item = node("button", "", query);
      item.addEventListener("click", () => {
        recentDialog.close();
        fillSearch(query);
      });
      historyList.append(item);
    }
  }
  clearHistory.addEventListener("click", () => {
    history = [];
    renderHistory();
    recentDialog.querySelector(".dismiss").focus();
  });
  document.getElementById("recent").addEventListener("click", () => {
    renderHistory();
    recentDialog.showModal();
  });
  document.getElementById("guide").addEventListener("click", () => {
    document.getElementById("help-dialog").showModal();
  });
  for (const dialog of document.querySelectorAll("dialog")) {
    dialog.querySelector(".dismiss").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", (event) => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right ||
          event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
    });
  }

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

  function resultCount(count) {
    return count + (count === 1 ? " result" : " results");
  }

  function setBadge(el, label, kind) {
    el.textContent = label;
    el.className = `status-badge status-${kind}`;
  }

  function setStateBox(el, text, boxClass) {
    el.textContent = text;
    el.className = boxClass ? `platform-state ${boxClass}` : "platform-state";
    el.hidden = !text;
  }

  function addImage(parent, url, className) {
    if (!url) return;
    const img = node("img", className);
    img.alt = "";
    img.loading = "lazy";
    img.addEventListener("error", () => img.remove(), { once: true });
    img.src = url;
    parent.append(img);
  }

  function createPill(text, extraClass = "") {
    return node("span", "meta-pill " + extraClass, text);
  }

  function platformLink(platform, href) {
    const link = node("a", "card-link", "Open on " + platform);
    link.prepend(icon(platform.toLowerCase()));
    link.append(icon("external"));
    link.href = href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  }

  function createYouTubeCard(item) {
    const href = toSafeExternalUrl(item.url, ["youtube.com", "youtu.be"]);
    if (!href) return null;

    const card = node("article", "result-card video");
    const frame = node("div", "thumbnail");
    frame.append(icon("film"));
    addImage(frame, toSafeExternalUrl(item.thumbnail_url, ["ytimg.com", "ggpht.com"]), "yt-thumb");
    if (item.duration_formatted) frame.append(node("span", "duration", item.duration_formatted));

    const body = node("div", "card-body");
    body.append(node("h4", "card-title", item.title || "Untitled video"));
    if (item.channel_name) body.append(node("p", "channel", item.channel_name));
    const meta = node("div", "card-meta");
    if (item.definition) {
      const hd = item.definition === "hd";
      meta.append(createPill(hd ? "YouTube HD flag" : "YouTube SD flag", hd ? "quality-hd" : ""));
    }
    if (Array.isArray(item.claimed_quality) && item.claimed_quality.length) {
      const claims = item.claimed_quality.slice(0, 3).map(claim => claim.replace(/ \(creator-claimed\)$/i, ""));
      meta.append(createPill("Creator-claimed · " + claims.join(" · ")));
    }
    const link = platformLink("YouTube", href);
    link.setAttribute("aria-label", "Open on YouTube · " + (item.title || "Untitled video"));
    body.append(meta, link);
    card.append(frame, body);
    return card;
  }

  function createInstagramCard(item) {
    const href = toSafeExternalUrl(item.url, ["instagram.com"]);
    if (!href) return null;

    const card = node("article", "result-card");
    const body = node("div", "card-body");
    const meta = node("div", "card-meta");
    meta.append(createPill(item.content_type === "reel" ? "Reel" : "Post"));
    if (item.matched_hashtag) meta.append(createPill(item.matched_hashtag));
    if (item.provider) meta.append(createPill("via " + item.provider));
    const verified = item.verification_status === "verified_api";
    meta.append(verified ? createPill("Verified IG API", "quality-hd") : createPill("Index caption (unverified)"));

    const caption = (item.caption || "").trim();
    const snippet = caption
      ? caption.slice(0, 240) + (caption.length > 240 ? "…" : "")
      : "Caption unavailable from search snippet. Open the post to view creator instructions.";
    const link = platformLink("Instagram", href);
    link.setAttribute("aria-label", "Open on Instagram · " + snippet.slice(0, 72));
    body.append(meta, node("p", "card-caption", snippet), link);
    card.append(body);
    return card;
  }

  function renderYouTubeInto(yt, badgeEl, stateEl, listEl) {
    listEl.replaceChildren();
    const items = Array.isArray(yt.results) ? yt.results : [];

    if (yt.status === "success" || yt.status === "partial_results") {
      const label =
        yt.status === "partial_results" ? resultCount(items.length) + " (partial)" : resultCount(items.length);
      setBadge(badgeEl, label, yt.status === "partial_results" ? "warning" : "success");
      setStateBox(
        stateEl,
        yt.warnings && yt.warnings.length > 0 ? yt.warnings.join(" ") : "",
        yt.warnings && yt.warnings.length > 0 ? "warning-box" : ""
      );
    } else if (yt.status === "no_results") {
      setBadge(badgeEl, "0 results", "warning");
      setStateBox(stateEl, yt.message || "No relevant YouTube scenepacks found.", "warning-box");
    } else if (yt.status === "missing_credentials") {
      setBadge(badgeEl, "Not configured", "warning");
      setStateBox(stateEl, yt.message || "YouTube API key is not configured.", "warning-box");
    } else if (yt.status === "budget_exhausted") {
      setBadge(badgeEl, "Search budget", "warning");
      setStateBox(stateEl, yt.message || "Per-search YouTube budget reached.", "warning-box");
    } else if (yt.status === "rate_limited") {
      setBadge(badgeEl, "Quota exhausted", "warning");
      setStateBox(stateEl, yt.message || "YouTube API quota limit reached.", "warning-box");
    } else {
      setBadge(badgeEl, yt.status.replace(/_/g, " "), "error");
      setStateBox(stateEl, yt.message || "YouTube search failed.", "error-box");
    }

    for (const item of items) {
      const card = createYouTubeCard(item);
      if (card) listEl.appendChild(card);
    }
  }

  function renderInstagramInto(ig, badgeEl, stateEl, listEl, aidEl) {
    listEl.replaceChildren();
    if (aidEl) {
      aidEl.replaceChildren();
      aidEl.classList.add("hidden");
    }

    const items = Array.isArray(ig.results) ? ig.results : [];

    if (ig.status === "success" || ig.status === "partial_results") {
      const label =
        ig.status === "partial_results" ? resultCount(items.length) + " (partial)" : resultCount(items.length);
      setBadge(badgeEl, label, ig.status === "partial_results" ? "warning" : "success");
      setStateBox(stateEl, ig.warnings && ig.warnings.length > 0 ? ig.warnings.join(" ") : "", "warning-box");
    } else if (ig.status === "no_results") {
      setBadge(badgeEl, "0 results", "warning");
      setStateBox(
        stateEl,
        ig.message ||
          "No matching publicly indexed Instagram posts found (scenepacks may still exist on YouTube or unindexed hashtags).",
        "warning-box"
      );
    } else if (ig.status === "missing_credentials") {
      setBadge(badgeEl, "Unavailable", "warning");
      setStateBox(stateEl, ig.message || "Instagram provider credentials are not configured.", "warning-box");
    } else if (ig.status === "budget_exhausted") {
      setBadge(badgeEl, "Search budget", "warning");
      setStateBox(stateEl, ig.message || "Per-search Instagram budget reached.", "warning-box");
    } else if (ig.status === "rate_limited") {
      setBadge(badgeEl, "Quota exhausted", "warning");
      setStateBox(stateEl, ig.message || "Instagram provider quota exhausted.", "warning-box");
    } else {
      setBadge(badgeEl, ig.status.replace(/_/g, " "), "error");
      setStateBox(stateEl, ig.message || "Instagram discovery failed.", "error-box");
    }

    for (const item of items) {
      const card = createInstagramCard(item);
      if (card) listEl.appendChild(card);
    }

    if (aidEl) {
      const aids = Array.isArray(ig.manual_search_aids) ? ig.manual_search_aids : [];
      if (aids.length > 0 && items.length === 0) {
        const heading = document.createElement("p");
        heading.className = "manual-aid-title";
        heading.textContent = "Manual Instagram hashtag links · Not search results";
        aidEl.appendChild(heading);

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
        aidEl.appendChild(linksRow);
        aidEl.classList.remove("hidden");
      }
    }
  }

  function renderMediaContext(resolution, plan, query, gen) {
    const media = resolution?.resolved_media;
    mediaContext.replaceChildren(node("h2", "", media?.title || query));
    if (media) {
      if (media.release_year) mediaContext.append(createPill(String(media.release_year)));
      mediaContext.append(createPill(media.media_type === "tv" ? "TV Series" : "Movie"));
      if (media.original_title && media.original_title !== media.title) {
        mediaContext.append(node("span", "", "Original: " + media.original_title));
      }
    } else if (resolution?.message) {
      mediaContext.append(node("span", "", resolution.message));
    }

    if (resolution?.status === "ambiguous" && Array.isArray(resolution.candidates) && resolution.candidates.length > 1) {
      const switcher = document.createElement("div");
      switcher.className = "candidate-switcher";
      const prefix = document.createElement("span");
      prefix.textContent = "Switch title:";
      switcher.appendChild(prefix);

      for (const cand of resolution.candidates.slice(0, 4)) {
        if (media && cand.tmdb_id === media.tmdb_id && cand.media_type === media.media_type) {
          continue;
        }
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "candidate-btn";
        const yr = cand.release_year ? ` (${cand.release_year})` : "";
        btn.textContent = `${cand.title}${yr} [${cand.media_type.toUpperCase()}]`;
        btn.addEventListener("click", () => {
          if (gen !== searchGeneration) return;
          performSearch(cand.title, { tmdbId: cand.tmdb_id, mediaType: cand.media_type });
        });
        switcher.appendChild(btn);
      }
      mediaContext.appendChild(switcher);
    }

    if (plan && Array.isArray(plan.series_abbreviations) && plan.series_abbreviations.length > 0) {
      mediaContext.appendChild(createPill(`Abbr: ${plan.series_abbreviations.join(", ")}`));
    }
    if (plan && plan.analysis_source === "tmdb_fallback") {
      mediaContext.appendChild(createPill("TMDB cast fallback"));
    }

    mediaContext.classList.remove("hidden");
  }

  function updateSectionButtonLabel(btn, container, idleLabel, moreLabel, doneLabel) {
    if (!btn) return;
    const cards = Array.from(container.querySelectorAll("details.group-card"));
    if (cards.length === 0) {
      btn.classList.add("hidden");
      btn.disabled = true;
      return;
    }
    const pendingCount = cards.filter(
      (el) => el.dataset.groupStatus === "pending" || el.dataset.groupStatus === "budget_exhausted"
    ).length;
    const searchedCount = cards.filter(
      (el) => el.dataset.groupStatus !== "pending" && el.dataset.groupStatus !== "loading"
    ).length;
    btn.classList.remove("hidden");
    btn.disabled = false;
    if (searchedCount === 0) {
      btn.textContent = idleLabel;
    } else if (pendingCount > 0) {
      btn.textContent = moreLabel;
    } else {
      btn.textContent = doneLabel;
    }
  }

  function groupStatusBadge(groupStatus, totalCount) {
    if (groupStatus === "results_found") return [resultCount(totalCount), "success"];
    if (groupStatus === "partial_results") return [resultCount(totalCount) + " (partial)", "warning"];
    if (groupStatus === "no_relevant_results") return ["No relevant results", "warning"];
    if (groupStatus === "pending") return ["Not yet searched", "idle"];
    if (groupStatus === "loading") return ["Loading...", "loading"];
    if (groupStatus === "budget_exhausted") return ["Search budget", "warning"];
    if (groupStatus === "quota_exhausted") return ["Quota exhausted", "warning"];
    return ["Provider unavailable", "error"];
  }

  // Stacked columns can place Instagram several screens below the first video.
  function addPlatformShortcut(grid) {
    const header = grid.querySelector(".section-header");
    const destination = grid.lastElementChild.querySelector("h3");
    const jump = node("button", "jump", "Instagram ↓");
    jump.type = "button";
    jump.addEventListener("click", () => {
      destination.tabIndex = -1;
      destination.focus({ preventScroll: true });
      destination.scrollIntoView({ block: "start" });
    });
    header.append(jump);
  }

  function platformPanel(platform, data) {
    const panel = node("section", "platform-section");
    const header = node("div", "section-header");
    const heading = node("h3", "", platform);
    heading.prepend(icon(platform.toLowerCase()));
    const badge = node("span");
    header.append(heading, badge);
    const state = node("div");
    const list = node("div", "results-list");
    panel.append(header, state, list);
    if (platform === "YouTube") {
      renderYouTubeInto(data, badge, state, list);
    } else {
      const aid = node("div", "manual-aid hidden");
      panel.append(aid);
      renderInstagramInto(data, badge, state, list, aid);
    }
    return panel;
  }

  function avatar(person) {
    const portrait = node("span", "portrait");
    portrait.append(icon("person"));
    addImage(portrait, toSafeExternalUrl(person?.profile_url, ["image.tmdb.org"]), "group-avatar");
    return portrait;
  }

  function updateGroupSection(scope) {
    if (scope === "characters") {
      updateSectionButtonLabel(charsBtn, charsGroups, "Search Characters", "Search More Characters", "Re-check Characters");
    } else {
      updateSectionButtonLabel(duosBtn, duosGroups, "Search Duos", "Search More Duos", "Re-check Duos");
    }
  }

  function buildGroupCard(group, context) {
    const { character, pair, message, youtube, instagram, group_status: status } = group;
    const title = character ? character.name : pair.display_name;
    const scope = character ? "characters" : "duos";
    const total = (youtube?.results.length || 0) + (instagram?.results.length || 0);
    const details = node("details", "group-card");
    details.dataset.groupStatus = status;
    details.open = total > 0 && ["results_found", "partial_results"].includes(status);
    const summary = node("summary", "group-summary");
    const portraits = node("div", "portraits");
    const text = node("div", "group-title");
    text.append(node("div", "group-name", title));
    if (character) {
      portraits.append(avatar(character));
      const aliases = character.aliases?.length ? "Also: " + character.aliases.join(", ") : "";
      const sub = [character.actor_name, aliases].filter(Boolean).join(" · ");
      if (sub) text.append(node("div", "group-sub", sub));
    } else {
      portraits.append(avatar(context.cast.get(pair.character_a_id)), avatar(context.cast.get(pair.character_b_id)));
      if (pair.pair_aliases?.length) text.append(node("div", "group-sub", "Search alias: " + pair.pair_aliases[0]));
    }
    const controls = node("div", "group-controls");
    const badge = node("span");
    badge.setAttribute("role", "status");
    setBadge(badge, ...groupStatusBadge(status, total));
    controls.append(badge);

    const body = node("div", "group-body");
    if (message) body.append(node("p", "group-message", message));
    if (youtube && instagram) {
      const grid = node("div", "results-grid");
      grid.append(platformPanel("YouTube", youtube), platformPanel("Instagram", instagram));
      addPlatformShortcut(grid);
      body.append(grid);
    }

    if (status === "pending" || status === "budget_exhausted") {
      const kind = character ? "character" : "duo";
      const expandBtn = node("button", "expand-btn", "Search " + kind);
      expandBtn.type = "button";
      expandBtn.setAttribute("aria-label", "Search " + kind + " · " + title);
      expandBtn.addEventListener("click", async (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        if (context !== currentPlanContext) return;
        expandBtn.disabled = true;
        expandBtn.textContent = "Searching…";
        sections[scope].btn.disabled = true;
        setBadge(badge, "Loading…", "loading");
        details.open = true;
        const loading = node("div", "platform-state skeleton", "Searching for " + title + "…");
        body.replaceChildren(loading);

        try {
          const payload = await retrieve("expand", context, {
            kind,
            target_id: character ? character.character_id : pair.pair_id,
          });
          if (context !== currentPlanContext) return;
          if (!payload.group) throw new Error("Group data is missing. Try this search again.");
          const replacement = buildGroupCard(payload.group, context);
          replacement.open = details.open;
          const focused = details.contains(document.activeElement);
          details.replaceWith(replacement);
          if (focused) replacement.querySelector("summary").focus({ preventScroll: true });
          const { list, badge: count } = sections[scope];
          const cards = Array.from(list.children);
          const searched = cards.filter(el => !["pending", "loading"].includes(el.dataset.groupStatus)).length;
          setBadge(count, searched + "/" + cards.length + " searched", searched ? "success" : "idle");
          updateGroupSection(scope);
        } catch (err) {
          if (context !== currentPlanContext || err.name === "AbortError") return;
          setBadge(badge, "Error", "error");
          setStateBox(loading, err.message, "error-box");
          expandBtn.disabled = false;
          expandBtn.textContent = "Retry";
          expandBtn.setAttribute("aria-label", "Retry " + title);
        } finally {
          const { btn, list } = sections[scope];
          if (context === currentPlanContext) btn.disabled = !!list.querySelector(".expand-btn:disabled");
        }
      });
      controls.append(expandBtn);
    }
    summary.append(portraits, text, controls);
    details.append(summary, body);
    return details;
  }

  function renderGroups(scope, data, context) {
    const { list, state, btn, badge } = sections[scope];
    const isCast = scope === "characters";
    list.replaceChildren();
    if (!data.groups.length) {
      setBadge(badge, isCast ? "None" : "Unavailable", isCast ? "idle" : "warning");
      const empty = isCast ? "No characters identified for this query." : "No character pairings available for this query.";
      setStateBox(state, data.warnings?.join(" ") || empty);
      btn.classList.add("hidden");
      return;
    }
    setStateBox(state, data.warnings?.join(" ") || "", "warning-box");
    setBadge(badge, data.searched_count + "/" + data.total_discovered + " searched", data.searched_count ? "success" : "idle");
    for (const group of data.groups) list.append(buildGroupCard(group, context));
    updateGroupSection(scope);
  }

  function renderPlanPendingGroups(plan, context) {
    setBadge(generalBadge, "Not yet searched", "idle");
    setBadge(ytBadge, "Ready", "idle");
    setStateBox(ytState, "Search General to find videos for “" + context.query + "”.");
    setBadge(igBadge, "Ready", "idle");
    setStateBox(igState, "Search General to find posts and reels for “" + context.query + "”.");
    generalBtn.classList.remove("hidden");
    generalBtn.disabled = false;
    generalBtn.textContent = "Search General";

    for (const scope of ["characters", "duos"]) {
      const cast = scope === "characters";
      const entries = (cast ? plan.characters : plan.pairs) || [];
      const groups = entries.map(entry => ({
        [cast ? "character" : "pair"]: entry,
        group_status: "pending",
        message: cast
          ? "Use Search character to look for this character, or Search Characters to search the section."
          : "Use Search duo to look for this pair, or Search Duos to search the section.",
      }));
      renderGroups(scope, {
        groups, searched_count: 0, total_discovered: groups.length,
        warnings: !cast && !groups.length ? plan.warnings : [],
      }, context);
    }
  }

  function renderGeneralSectionData(general) {
    renderYouTubeInto(general.youtube, ytBadge, ytState, ytResults);
    renderInstagramInto(general.instagram, igBadge, igState, igResults, igManualAid);
    const genYtCount = general.youtube.results.length;
    const genIgCount = general.instagram.results.length;
    const hasPartial =
      general.youtube.status === "partial_results" ||
      general.youtube.status === "budget_exhausted" ||
      general.youtube.status === "rate_limited" ||
      general.instagram.status === "partial_results";
    if (genYtCount + genIgCount > 0) {
      setBadge(generalBadge, resultCount(genYtCount + genIgCount), hasPartial ? "warning" : "success");
    } else if (general.youtube.status === "budget_exhausted" && general.instagram.status === "budget_exhausted") {
      setBadge(generalBadge, "Search budget", "warning");
    } else if (general.youtube.status === "rate_limited" && general.instagram.status === "rate_limited") {
      setBadge(generalBadge, "Quota exhausted", "warning");
    } else {
      setBadge(generalBadge, "0 results", "warning");
    }
    if (generalBtn) {
      generalBtn.classList.remove("hidden");
      generalBtn.disabled = false;
      generalBtn.textContent = "Search General";
    }
  }

  // Always use the submitted query and resolved media, even while the input is edited.
  async function retrieve(endpoint, context, params = {}) {
    const query = new URLSearchParams({ q: context.query, ...params });
    if (context.media) {
      query.set("tmdb_id", String(context.media.tmdb_id));
      query.set("media_type", context.media.media_type);
    }
    const url = "/api/v2/" + endpoint + "?" + query.toString();
    const response = await fetch(url, { signal: activeController.signal }).catch(err => {
      if (err.name === "AbortError") throw err;
      throw new Error("Unable to reach SceneFinder. Check your connection and try again.");
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      const detail = data?.detail;
      throw new Error(typeof detail === "string" ? detail : "Search failed (HTTP " + response.status + "). Please try again.");
    }
    if (!data) throw new Error("SceneFinder returned an empty response. Please try again.");
    return data;
  }

  function resetPlatforms(loading) {
    ytResults.replaceChildren();
    igResults.replaceChildren();
    igManualAid.classList.add("hidden");
    for (const [badge, state, name] of [[ytBadge, ytState, "YouTube"], [igBadge, igState, "Instagram"]]) {
      setBadge(badge, loading ? "Loading…" : "Waiting", loading ? "loading" : "idle");
      setStateBox(state, loading ? "Searching " + name + "…" : "Waiting for title identification…", "skeleton");
    }
  }

  async function searchSection(scope) {
    const context = currentPlanContext;
    const { btn, badge, list, state } = sections[scope];
    if (!context || btn.disabled) return;
    btn.disabled = true;
    btn.textContent = "Searching…";
    setBadge(badge, "Loading…", "loading");
    if (list) {
      list.hidden = true;
      setStateBox(state, scope === "characters" ? "Searching characters…" : "Searching character pairs…", "skeleton");
    } else {
      resetPlatforms(true);
    }

    try {
      const data = await retrieve("section", context, { scope });
      if (context !== currentPlanContext) return;
      if (!data[scope]) throw new Error("No section data received. Please try again.");
      if (scope === "general") {
        renderGeneralSectionData(data.general);
      } else {
        renderGroups(scope, data[scope], context);
      }

      const b = data.budget;
      if (b) {
        searchMeta.textContent = `Query: “${data.normalized_query}” · ${scope} (${Math.round(data.execution_time_ms)} ms) · Section calls: YouTube ${b.youtube_search_requests}/${b.youtube_budget_limit}, Serper ${b.serper_requests}/${b.serper_budget_limit}`;
      }
    } catch (err) {
      if (context !== currentPlanContext || err.name === "AbortError") return;
      setBadge(badge, "Error", "error");
      btn.textContent = "Retry";
      if (state) {
        setStateBox(state, err.message, "error-box");
      } else {
        setBadge(ytBadge, "Error", "error");
        setBadge(igBadge, "Error", "error");
        setStateBox(ytState, err.message, "error-box");
        setStateBox(igState, err.message, "error-box");
      }
    } finally {
      if (context === currentPlanContext) {
        btn.disabled = false;
        if (list) list.hidden = false;
      }
    }
  }

  function showWorkspace(visible) {
    document.body.classList.toggle("active", visible);
    layout.classList.toggle("hidden", !visible);
    const chooser = document.querySelector(".modes");
    chooser.setAttribute("aria-label", visible ? "Scenepack section" : "Choose which section to show after search");
    mediaContext.classList.add("hidden");
    mediaContext.replaceChildren();
  }

  async function performSearch(rawQuery, options = {}) {
    const query = rawQuery.trim();
    if (!query) {
      feedback.textContent = "Please enter a movie, series, or character name.";
      input.focus();
      return;
    }

    const gen = ++searchGeneration;
    activeController?.abort();
    activeController = new AbortController();
    currentPlanContext = null;
    input.value = query;
    input.placeholder = "Search movie, series, or character...";
    input.blur();
    feedback.textContent = "";
    button.disabled = true;
    button.querySelector("span").textContent = "Analyzing…";
    showWorkspace(true);
    chooseScope(selectedScope);
    window.scrollTo(0, 0);
    searchMeta.textContent = "Identifying title, characters, and duos for “" + query + "”…";
    for (const { btn, badge, state, list } of Object.values(sections)) {
      btn.classList.add("hidden");
      setBadge(badge, "Analyzing…", "loading");
      if (list) {
        list.replaceChildren();
        list.hidden = false;
        setStateBox(state, "Identifying characters and pairs…", "skeleton");
      }
    }
    resetPlatforms(false);

    try {
      const params = options.tmdbId && options.mediaType
        ? { tmdb_id: options.tmdbId, media_type: options.mediaType } : {};
      const data = await retrieve("plan", { query }, params);
      if (gen !== searchGeneration) return;
      const plan = data.intelligence;
      if (!plan) throw new Error("Title analysis is unavailable. Please try again.");
      const media = data.title_resolution?.resolved_media;
      const cast = new Map([...(media?.characters || []), ...(plan.characters || [])].map(c => [c.character_id, c]));
      currentPlanContext = { query, media, cast };
      renderMediaContext(data.title_resolution, plan, query, gen);
      renderPlanPendingGroups(plan, currentPlanContext);
      history = [query, ...history.filter(item => item !== query)].slice(0, 8);

      const b = data.budget;
      const calls = b ? ` · Calls: TMDB ${b.tmdb_requests}, Gemini ${b.gemini_requests}, YouTube ${b.youtube_search_requests}, Serper ${b.serper_requests}` : "";
      searchMeta.textContent = "Ready for on-demand search · “" + query + "”" + calls;
    } catch (err) {
      if (gen !== searchGeneration || err.name === "AbortError") return;
      currentPlanContext = null;
      showWorkspace(false);
      searchMeta.textContent = "";
      feedback.textContent = err.message;
    } finally {
      if (gen === searchGeneration) {
        button.disabled = false;
        button.querySelector("span").textContent = "Search";
      }
    }
  }

  for (const [scope, { btn, badge }] of Object.entries(sections)) {
    badge.setAttribute("role", "status");
    btn.addEventListener("click", () => searchSection(scope));
  }
  addPlatformShortcut(document.querySelector("#general .results-grid"));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    performSearch(input.value);
  });
})();
