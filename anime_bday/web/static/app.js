const state = {
  runs: [],
  activeRunId: null,
  activeManifest: null,
  pollingTimer: null,
};

const el = (id) => document.getElementById(id);

async function fetchJson(url, options = {}) {
  const res = await fetch(url, options);
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`HTTP ${res.status}: ${text}`);
  }
  return res.json();
}

function renderRunsList() {
  const container = el("runsList");
  if (!state.runs.length) {
    container.innerHTML = '<div class="empty-hint" style="color:#8b8ea8;font-size:13px;">暂无记录，点击上方按钮开始生成。</div>';
    return;
  }

  container.innerHTML = state.runs
    .map((r) => {
      const active = r.run_id === state.activeRunId ? "active" : "";
      const thumb = r.thumb_url ? `<img class="run-thumb" src="${r.thumb_url}" alt="" />` : '<div class="run-thumb"></div>';
      return `
        <div class="run-item ${active}" data-run-id="${r.run_id}">
          ${thumb}
          <div class="run-meta">
            <div class="name">${escapeHtml(r.display_name)}</div>
            <div class="sub">${escapeHtml(r.series_title || r.name_full)}</div>
            <div class="date">${escapeHtml(r.date_str)} · ${r.panel_ok}/${r.panel_total} 图</div>
          </div>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".run-item").forEach((node) => {
    node.addEventListener("click", () => selectRun(node.dataset.runId));
  });
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function selectRun(runId) {
  state.activeRunId = runId;
  renderRunsList();
  const data = await fetchJson(`/api/runs/${encodeURIComponent(runId)}`);
  state.activeManifest = data;
  renderRunDetail(data);
}

function renderRunDetail(m) {
  el("emptyState").classList.add("hidden");
  el("runDetail").classList.remove("hidden");

  const char = m.character || {};
  const urls = m.urls || {};

  el("detailBirthday").textContent = `${m.birthday_mmdd} 生日快乐`;
  el("detailDate").textContent = `生成日期 ${m.date_str}`;
  el("detailEngine").textContent = `引擎: ${m.engine}`;
  el("detailTitle").textContent = char.display_name || char.name_zh || char.name_full || m.run_id;
  const seriesLabel = char.series_zh || char.series_title || "";
  el("detailSubtitle").textContent = [char.name_full, char.name_native, seriesLabel ? `《${seriesLabel}》` : ""]
    .filter(Boolean)
    .join(" · ");
  el("detailTheme").textContent = m.theme_summary_zh || "";

  el("dlPosterBtn").href = urls.grid_poster ? `${urls.grid_poster}?download=1` : "#";
  el("dlCleanBtn").href = urls.grid_clean ? `${urls.grid_clean}?download=1` : "#";
  el("dlZipBtn").href = urls.bundle_zip ? `${urls.bundle_zip}?download=1` : "#";

  el("posterPreviewImg").src = urls.grid_poster || "";
  el("cleanPreviewImg").src = urls.grid_clean || "";

  // Render 9 panels
  const grid = el("panelsGrid");
  const panels = (m.panels || []).slice().sort((a, b) => a.index - b.index);
  grid.innerHTML = panels
    .map(
      (p) => `
      <article class="panel-card" data-idx="${p.index}">
        <div class="panel-img-box">
          <img src="${p.image_url || ""}" alt="${escapeHtml(p.title_zh)}" loading="lazy" />
          <span class="panel-badge">#${String(p.index).padStart(2, "0")} · ${escapeHtml(p.time_label)}</span>
        </div>
        <div class="panel-body">
          <div class="panel-title-row">
            <span class="panel-title">${escapeHtml(p.title_zh || p.title_en)}</span>
          </div>
          <p class="panel-caption">${escapeHtml(p.caption_zh || "")}</p>
        </div>
      </article>
    `
    )
    .join("");

  grid.querySelectorAll(".panel-card").forEach((card) => {
    card.addEventListener("click", () => {
      const idx = Number(card.dataset.idx);
      const panel = panels.find((x) => x.index === idx);
      if (panel) openLightbox(panel);
    });
  });

  // Render character profile
  const metaPairs = [
    ["中文名（大陆版）", char.name_zh || char.display_name],
    ["英文/罗马音", char.name_full],
    ["日文原名", char.name_native],
    ["出处作品", char.series_zh ? `${char.series_zh} (${char.series_title})` : char.series_title],
    ["生日", m.birthday_mmdd],
    ["人气收藏", char.favourites ? `${char.favourites}` : "-"],
    ["数据来源", char.source],
  ];
  el("profileMeta").innerHTML = metaPairs
    .map(([k, v]) => `<dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v || "-")}</dd>`)
    .join("");
  el("profileDesc").textContent = char.description_zh || char.description || "暂无简介";

  const links = [];
  if (char.site_url) links.push(`<a href="${char.site_url}" target="_blank" rel="noopener">AniList 主页 ↗</a>`);
  if (char.bangumi_url) links.push(`<a href="${char.bangumi_url}" target="_blank" rel="noopener">Bangumi 条目 ↗</a>`);
  el("profileLinks").innerHTML = links.join("");

  // Render reference images
  const refs = m.references || [];
  el("refsGrid").innerHTML = refs.length
    ? refs
        .map(
          (r) => `
          <div class="ref-item">
            <img src="${r.image_url || ""}" alt="${escapeHtml(r.title)}" />
            <div class="ref-cap"><strong>${escapeHtml(r.source)}</strong><br/>${escapeHtml(r.title || "")}</div>
          </div>
        `
        )
        .join("")
    : '<p style="color:#8b8ea8;font-size:13px;">本次未使用参考图。</p>';
}

function openLightbox(panel) {
  el("lightboxImg").src = panel.image_url || "";
  el("lightboxTime").textContent = `Panel #${String(panel.index).padStart(2, "0")} · ${panel.time_label}`;
  el("lightboxTitle").textContent = `${panel.title_zh || ""} ${panel.title_en ? `(${panel.title_en})` : ""}`;
  el("lightboxCaption").textContent = panel.caption_zh || "";
  el("lightboxPrompt").textContent = panel.prompt || "";
  el("lightboxDownload").href = panel.image_url ? `${panel.image_url}?download=1` : "#";
  el("lightbox").classList.remove("hidden");
}

function closeLightbox() {
  el("lightbox").classList.add("hidden");
}

async function loadRuns(autoSelectId = null) {
  const data = await fetchJson("/api/runs");
  state.runs = data.runs || [];
  renderRunsList();
  if (autoSelectId && state.runs.some((r) => r.run_id === autoSelectId)) {
    await selectRun(autoSelectId);
  } else if (!state.activeRunId && state.runs.length) {
    await selectRun(state.runs[0].run_id);
  } else if (!state.runs.length) {
    el("emptyState").classList.remove("hidden");
    el("runDetail").classList.add("hidden");
  }
}

function renderProgressCard(job) {
  const card = el("liveProgressCard");
  if (!job) {
    card.classList.add("hidden");
    return;
  }
  const prog = job.progress || {};
  const pct = Math.max(0, Math.min(100, Number(prog.percent || 0)));
  const stageMap = {
    queued: "排队中",
    fetching: "拉取寿星",
    references: "采集参考图",
    storyboard: "规划分镜",
    generating: "并行生图中",
    composing: "拼接九宫格",
    completed: "已完成",
    failed: "失败",
  };
  card.classList.remove("hidden");
  card.classList.toggle("failed", job.status === "failed");

  el("progressBadge").textContent = stageMap[prog.stage] || job.status;
  const charLabel = prog.character_name ? `「${prog.character_name}」` : "";
  const doneCnt = Number(prog.completed_panels || 0);
  const totalCnt = Number(prog.total_panels || 9);
  el("progressTitle").textContent =
    job.status === "completed"
      ? `${charLabel} 生贺九宫格生成完成！`
      : job.status === "failed"
      ? `${charLabel} 生成失败`
      : `正在生成 ${charLabel} 九宫格（${doneCnt}/${totalCnt} 张）`;

  el("progressPercent").textContent = `${pct}%`;
  el("progressFill").style.width = `${pct}%`;
  el("progressMsg").textContent = prog.message || job.error || "";

  const states = prog.panel_states || {};
  const dotsHtml = [];
  for (let i = 1; i <= 9; i++) {
    const st = states[String(i)] || "pending";
    const icon = st === "done" ? "✓" : st === "failed" ? "✕" : String(i);
    dotsHtml.push(`<span class="pdot ${st}" title="Panel #${i}: ${st}">${icon}</span>`);
  }
  el("progressPanels").innerHTML = dotsHtml.join("");
}

async function pollJobs() {
  try {
    const data = await fetchJson("/api/jobs");
    const jobs = data.jobs || [];
    const running = jobs.find((j) => j.status === "running");
    const banner = el("jobBanner");

    if (running) {
      const prog = running.progress || {};
      const pct = Number(prog.percent || 0);
      banner.classList.remove("hidden");
      banner.textContent = `⏳ 生成中 ${pct}%（${prog.completed_panels || 0}/${prog.total_panels || 9} 张）`;
      renderProgressCard(running);
      if (!state.pollingTimer) {
        state.pollingTimer = setInterval(pollJobs, 1200);
      }
    } else {
      if (state.pollingTimer) {
        clearInterval(state.pollingTimer);
        state.pollingTimer = null;
        const latest = jobs[0];
        if (latest && latest.status === "completed" && latest.run_id) {
          banner.classList.remove("hidden");
          banner.textContent = `✅ 生成完成：${latest.run_id}`;
          renderProgressCard(latest);
          await loadRuns(latest.run_id);
          setTimeout(() => {
            banner.classList.add("hidden");
            el("liveProgressCard").classList.add("hidden");
          }, 8000);
        } else if (latest && latest.status === "failed") {
          banner.classList.remove("hidden");
          banner.textContent = `❌ 任务失败`;
          renderProgressCard(latest);
        } else {
          banner.classList.add("hidden");
          el("liveProgressCard").classList.add("hidden");
        }
      }
    }
  } catch (err) {
    console.error(err);
  }
}

function setupEvents() {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      el(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });

  el("refreshRunsBtn").addEventListener("click", () => loadRuns(state.activeRunId));
  el("lightboxClose").addEventListener("click", closeLightbox);
  el("lightboxBackdrop").addEventListener("click", closeLightbox);

  const openTrigger = () => el("triggerModal").classList.remove("hidden");
  const closeTrigger = () => el("triggerModal").classList.add("hidden");
  el("openTriggerBtn").addEventListener("click", openTrigger);
  el("triggerClose").addEventListener("click", closeTrigger);
  el("triggerBackdrop").addEventListener("click", closeTrigger);
  el("cancelTriggerBtn").addEventListener("click", closeTrigger);

  el("triggerForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const payload = {
      date: fd.get("date") || "today",
      character: fd.get("character") || "",
      pick: Number(fd.get("pick") || 1),
      gender: fd.get("gender") || "female",
      engine: fd.get("engine") || "codex",
      concurrency: Number(fd.get("concurrency") || 3),
      mock: fd.get("mock") === "on",
    };
    closeTrigger();
    await fetchJson("/api/trigger", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    await pollJobs();
  });
}

async function loadCodexStatus() {
  const box = el("codexStatusBox");
  if (!box) return;
  try {
    const st = await fetchJson("/api/codex-status");
    if (st.logged_in) {
      box.className = "codex-status ok";
      box.textContent = `● Codex 已登录 (${st.image_mode === "subscription" ? "ChatGPT 订阅额度" : "API 模式"})`;
    } else {
      box.className = "codex-status warn";
      box.textContent = `▲ ${st.detail || "Codex 未登录"}（可使用 Mock 模式预览，或运行 codex login --device-auth）`;
    }
  } catch (err) {
    box.className = "codex-status warn";
    box.textContent = "▲ 无法读取 Codex 状态";
  }
}

setupEvents();
loadCodexStatus();
loadRuns();
pollJobs();
