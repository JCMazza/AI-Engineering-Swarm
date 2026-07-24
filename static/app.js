/* ==========================================================================
   AI Software Factory — front-end logic.
   Vanilla ES2020, zero dependencies. Talks to the FastAPI backend in
   server.py: /api/config, /api/jobs (+SSE stream), /api/projects,
   /api/knowledge. All server-provided strings pass through esc().
   ========================================================================== */
(function () {
  "use strict";

  /* ------------------------------------------------------------- helpers */
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;",
               '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function $(id) { return document.getElementById(id); }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  var API_KEY_STORE = "aisf_api_key";
  var JOB_STORE = "aisf_job_id";

  function apiKey() { return localStorage.getItem(API_KEY_STORE) || ""; }

  function apiFetch(path, opts) {
    opts = opts || {};
    opts.headers = Object.assign({}, opts.headers || {});
    var key = apiKey();
    if (key) opts.headers["X-API-Key"] = key;
    if (opts.body && !opts.headers["Content-Type"]) {
      opts.headers["Content-Type"] = "application/json";
    }
    return fetch(path, opts);
  }

  function toast(msg, isErr) {
    var t = el("div", "toast" + (isErr ? " err" : ""), msg);
    $("toasts").appendChild(t);
    setTimeout(function () { t.remove(); }, 6000);
  }

  /* ------------------------------------------------------ pipeline layout */
  var FLOW = [
    "repo_reader", "spec_cache", "spec_writer", "spec_auditor",
    "qa_engineer", "coder", "test_runner", "code_auditor",
    "security_agent", "devops_agent", "docs_agent", "github_publisher"
  ];

  var LABELS = {
    repo_reader: "repo reader",   spec_cache: "spec cache",
    spec_writer: "spec writer",   spec_auditor: "spec auditor",
    qa_engineer: "qa engineer",   coder: "coder",
    test_runner: "test runner",   code_auditor: "code auditor",
    security_agent: "security",   devops_agent: "devops",
    docs_agent: "docs",           github_publisher: "publisher"
  };

  var STATUS_WORD = {
    idle: "", working: "working", done: "done",
    rejected: "rejected", skipped: "zzz", error: "error"
  };

  /* ---------------------------------------------------------------- state */
  var config = null;
  var tick = 0;
  var agentState = {};   // name -> {state, since}
  var cells = {};        // name -> {cell, canvas, statusEl, badge}
  var beltSegs = [];     // seg i sits between FLOW[i] and FLOW[i+1]
  var coderTries = 0;
  var tokensIn = 0, tokensOut = 0, costUsd = 0;
  var currentJobId = null;
  var lastEventIndex = 0;
  var eventSource = null;
  var pollTimer = null;
  var jobFinished = false;
  var logPaused = false;

  /* -------------------------------------------------------- factory floor */
  function buildFloor() {
    var floor = $("floor");
    floor.textContent = "";
    beltSegs = [];
    FLOW.forEach(function (name, i) {
      if (i > 0) {
        var seg = el("div", "belt-seg");
        floor.appendChild(seg);
        beltSegs.push(seg);
      }
      var cell = el("div", "agent-cell");
      cell.dataset.agent = name;
      var canvas = document.createElement("canvas");
      canvas.width = AVATARS.canvasWidth;
      canvas.height = AVATARS.canvasHeight;
      var nameEl = el("div", "agent-name", LABELS[name] || name);
      var statusEl = el("div", "agent-status", "");
      var badge = el("div", "iter-badge hidden", "");
      cell.appendChild(badge);
      cell.appendChild(canvas);
      cell.appendChild(nameEl);
      cell.appendChild(statusEl);
      floor.appendChild(cell);
      cells[name] = { cell: cell, canvas: canvas, statusEl: statusEl, badge: badge };
      agentState[name] = { state: "idle", since: 0 };
    });
  }

  function setAgentState(name, state) {
    if (!cells[name]) return;
    agentState[name] = { state: state, since: tick };
    var st = cells[name].statusEl;
    st.textContent = STATUS_WORD[state] || state;
    st.className = "agent-status " + state;
    if (state === "rejected" || state === "error") {
      cells[name].cell.classList.add("shake");
      setTimeout(function () { cells[name].cell.classList.remove("shake"); }, 1300);
    }
    updateBelt();
  }

  function resetFloor() {
    FLOW.forEach(function (n) {
      setAgentState(n, "idle");
      cells[n].badge.classList.add("hidden");
    });
    coderTries = 0;
    tokensIn = 0; tokensOut = 0; costUsd = 0;
    renderTicker();
    updateBelt();
  }

  function updateBelt() {
    var workingIdx = -1, doneIdx = -1;
    FLOW.forEach(function (n, i) {
      var s = agentState[n].state;
      if (s === "working") workingIdx = i;
      if ((s === "done" || s === "skipped") && (workingIdx === -1 || i < workingIdx)) {
        doneIdx = Math.max(doneIdx, i);
      }
    });
    beltSegs.forEach(function (seg) { seg.classList.remove("active"); });
    if (workingIdx <= 0) return;
    var start = (doneIdx >= 0 && doneIdx < workingIdx)
      ? doneIdx : Math.max(0, workingIdx - 1);
    for (var i = start; i < workingIdx && i < beltSegs.length; i++) {
      beltSegs[i].classList.add("active");
    }
  }

  function showReturnArrow(which, fromName, toName) {
    var arrow = $(which === "spec" ? "arrow-spec" : "arrow-code");
    var from = cells[fromName], to = cells[toName];
    if (!arrow || !from || !to) return;
    var left = to.cell.offsetLeft + 30;
    var right = from.cell.offsetLeft + 70;
    if (right <= left) return;
    arrow.style.left = left + "px";
    arrow.style.width = (right - left) + "px";
    arrow.classList.remove("hidden");
    clearTimeout(arrow._t);
    arrow._t = setTimeout(function () { arrow.classList.add("hidden"); }, 2600);
  }

  function sparkleAt(name, symbol) {
    var c = cells[name];
    if (!c) return;
    var s = el("div", "sparkle", symbol);
    c.cell.appendChild(s);
    setTimeout(function () { s.remove(); }, 1500);
  }

  /* -------------------------------------------------------- animation loop */
  var lastFrame = 0;
  function loop(now) {
    if (now - lastFrame >= 125) {           // ~8 fps sprite clock
      lastFrame = now;
      tick++;
      FLOW.forEach(function (n) {
        var st = agentState[n];
        AVATARS.draw(cells[n].canvas, n, st.state, tick, st.since);
      });
    }
    requestAnimationFrame(loop);
  }

  /* -------------------------------------------------------------- terminal */
  function log(text, cls) {
    var box = $("log");
    var line = el("div", "line " + (cls || "info"));
    var ts = el("span", "ts", new Date().toTimeString().slice(0, 8));
    line.appendChild(ts);
    line.appendChild(document.createTextNode(text));
    box.appendChild(line);
    while (box.childNodes.length > 600) box.removeChild(box.firstChild);
    if (!logPaused) box.scrollTop = box.scrollHeight;
  }

  function logEvent(ev, text, cls) {
    var box = $("log");
    var line = el("div", "line " + (cls || "info"));
    var t = String(ev.ts || "");
    var short = t.indexOf("T") > 0 ? t.split("T")[1] : t;
    line.appendChild(el("span", "ts", short));
    line.appendChild(document.createTextNode(text));
    box.appendChild(line);
    while (box.childNodes.length > 600) box.removeChild(box.firstChild);
    if (!logPaused) box.scrollTop = box.scrollHeight;
  }

  /* ------------------------------------------------------------ cost ticker */
  function renderTicker() {
    var odo = $("cost-odometer");
    var txt = "$" + costUsd.toFixed(4);
    if (odo.textContent !== txt) {
      odo.textContent = txt;
      odo.classList.remove("tick");
      void odo.offsetWidth;               // restart the flash animation
      odo.classList.add("tick");
    }
    $("tok-in").textContent = tokensIn.toLocaleString();
    $("tok-out").textContent = tokensOut.toLocaleString();
  }

  /* ---------------------------------------------------------- event engine */
  function handleEvent(ev) {
    var node = ev.node || "";

    /* ---- non-agent nodes ---- */
    if (node === "pipeline") {
      if (ev.status === "completed") {
        if (typeof ev.cost_usd === "number") costUsd = ev.cost_usd;
        renderTicker();
        logEvent(ev, "pipeline completed  ($" + Number(ev.cost_usd || 0).toFixed(4) + ")", "done");
      } else {
        logEvent(ev, "pipeline " + (ev.status || "") + (ev.detail ? " — " + ev.detail : ""));
      }
      return;
    }

    if (node === "retry") {
      logEvent(ev, "retry: " + (ev.detail || "transient error, retrying..."), "retry");
      return;
    }

    /* ---- usage ticker events ---- */
    if (ev.status === "usage") {
      tokensIn += ev.input_tokens || 0;
      tokensOut += ev.output_tokens || 0;
      if (typeof ev.cost_usd === "number") costUsd = ev.cost_usd;
      renderTicker();
      logEvent(ev, node + " usage  in:" + (ev.input_tokens || 0) +
        " out:" + (ev.output_tokens || 0) +
        "  total:$" + costUsd.toFixed(4), "usage");
      if (ev.warning) toast("⚠ " + ev.warning, false);
      return;
    }

    /* ---- knowledge retrieval sparkle ---- */
    if (ev.status === "retrieval") {
      sparkleAt(node, "📚");
      logEvent(ev, node + " pulled " + (ev.chunks || 0) + " knowledge chunks", "info");
      return;
    }

    /* ---- spec cache ---- */
    if (node === "spec_cache") {
      if (ev.status === "hit") {
        setAgentState("spec_cache", "done");
        setAgentState("spec_writer", "skipped");
        setAgentState("spec_auditor", "skipped");
        sparkleAt("spec_cache", "⚡");
        logEvent(ev, "spec cache HIT — spec_writer & spec_auditor skipped", "done");
      } else {
        logEvent(ev, "spec_cache " + (ev.status || "") +
          (ev.detail ? " — " + ev.detail : ""), "info");
      }
      return;
    }

    /* ---- github publisher ---- */
    if (node === "github_publisher") {
      if (ev.pr_url) {
        setAgentState("github_publisher", "done");
        logEvent(ev, "PR opened: " + ev.pr_url, "done");
        showBanner("run", 'PR: <a href="' + esc(ev.pr_url) +
          '" target="_blank" rel="noopener">' + esc(ev.pr_url) + "</a>");
      } else if (ev.skipped === "security_block") {
        setAgentState("github_publisher", "skipped");
        logEvent(ev, "github publish skipped — SECURITY BLOCK", "rejected");
        toast("🔒 publish blocked by security agent", true);
      } else if (ev.error) {
        setAgentState("github_publisher", "error");
        logEvent(ev, "github publish failed: " + ev.error, "error");
      } else if (ev.status === "started") {
        setAgentState("github_publisher", "working");
        logEvent(ev, "github_publisher started", "started");
      } else {
        setAgentState("github_publisher", "done");
        logEvent(ev, "github_publisher " + (ev.status || "done"), "done");
      }
      return;
    }

    /* ---- repo reader ---- */
    if (node === "repo_reader") {
      if (ev.status === "started") {
        setAgentState("repo_reader", "working");
        logEvent(ev, "repo_reader scanning repository...", "started");
      } else {
        setAgentState("repo_reader", "done");
        logEvent(ev, "repo analysed" +
          (ev.files ? " (" + ev.files.length + " files)" : ""), "done");
      }
      return;
    }

    /* ---- generic agent events ---- */
    if (ev.status === "started") {
      setAgentState(node, "working");
      if (node === "coder") {
        coderTries++;
        if (coderTries > 1 && cells.coder) {
          cells.coder.badge.textContent = "try " + coderTries + "/5";
          cells.coder.badge.classList.remove("hidden");
        }
      }
      logEvent(ev, node + " started", "started");
      return;
    }

    if (ev.status === "done" || ev.files || ev.next) {
      var rejected = false;
      if (node === "spec_auditor" && ev.next === "spec_writer") rejected = true;
      if (node === "code_auditor" && ev.next === "coder") rejected = true;

      if (rejected) {
        setAgentState(node, "rejected");
        if (node === "spec_auditor") {
          showReturnArrow("spec", "spec_auditor", "spec_writer");
          logEvent(ev, "spec_auditor REJECTED the spec — back to spec_writer", "rejected");
        } else {
          showReturnArrow("code", "code_auditor", "coder");
          logEvent(ev, "code_auditor REJECTED the code — back to coder", "rejected");
        }
      } else {
        setAgentState(node, "done");
        var extra = "";
        if (ev.files && ev.files.length) extra = "  [" + ev.files.join(", ") + "]";
        if (ev.next) extra += "  → " + ev.next;
        logEvent(ev, node + " done" + extra, "done");
      }
      return;
    }

    if (ev.error) {
      setAgentState(node, "error");
      logEvent(ev, node + " error: " + ev.error, "error");
      return;
    }

    logEvent(ev, node + " " + (ev.status || "") +
      (ev.detail ? " — " + ev.detail : ""), "info");
  }

  /* ------------------------------------------------------------- job flow */
  function showBanner(cls, html) {
    var b = $("status-banner");
    b.className = cls;                 // ok | err | run
    b.innerHTML = html;                // callers escape their content
    b.classList.remove("hidden");
  }

  function setFormEnabled(enabled) {
    var form = $("build-form");
    Array.prototype.forEach.call(
      form.querySelectorAll("input, textarea, select, button"),
      function (i) { i.disabled = !enabled; }
    );
  }

  function applyJob(job) {
    if (!job) return;
    var events = job.events || [];
    for (var i = lastEventIndex; i < events.length; i++) handleEvent(events[i]);
    lastEventIndex = events.length;

    if (typeof job.cost_usd === "number") { costUsd = job.cost_usd; renderTicker(); }

    $("job-meta").innerHTML =
      "job <span style='color:#2ee6ff'>" + esc(job.id) + "</span> — " +
      esc(job.status || "");

    if (job.status === "queued") {
      showBanner("run", "JOB " + esc(job.id) + " QUEUED — waiting for a build slot...");
    } else if (job.status === "running") {
      showBanner("run", "JOB " + esc(job.id) + " RUNNING — " + esc(job.requirement || ""));
    } else if (job.status === "done" || job.status === "error") {
      finalize(job);
    }
  }

  function finalize(job) {
    if (jobFinished) return;
    jobFinished = true;
    stopStream();
    setFormEnabled(true);
    if (config && !config.auth_required) $("api-key-box").classList.add("hidden");

    if (job.status === "error") {
      FLOW.forEach(function (n) {
        if (agentState[n].state === "working") setAgentState(n, "error");
      });
      showBanner("err", "RUN FAILED: " + esc(job.error || "unknown error"));
      log("run failed: " + (job.error || "unknown error"), "error");
    } else {
      FLOW.forEach(function (n) {
        if (agentState[n].state === "working") setAgentState(n, "done");
      });
      var html = "RUN COMPLETE ✓";
      if (job.project_dir) html += " — " + esc(job.project_dir);
      if (job.pr_url) {
        html += ' — <a href="' + esc(job.pr_url) +
          '" target="_blank" rel="noopener">open PR</a>';
      }
      showBanner("ok", html);
      log("run complete: " + (job.project_dir || ""), "done");
      loadProjects($("project-search").value);
    }
    updateBelt();
  }

  function stopStream() {
    if (eventSource) { eventSource.close(); eventSource = null; }
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  }

  function attachStream(jobId) {
    stopStream();
    var url = "/api/jobs/" + encodeURIComponent(jobId) + "/stream";
    var key = apiKey();
    if (key) url += "?api_key=" + encodeURIComponent(key);

    try {
      eventSource = new EventSource(url);
    } catch (e) {
      startPolling(jobId);
      return;
    }

    /* Close the stream, refetch the job, and either finish (terminal),
       re-attach (job still live — e.g. the server's 1h stream lifetime
       expired while we were queued), or fall back to polling. */
    function resumeOrFinish() {
      stopStream();
      fetchJob(jobId).then(function (job) {
        if (job) applyJob(job);
        if (jobFinished) return;                 // applyJob finalized it
        if (!job) { startPolling(jobId); return; }  // fetch failed — poll
        if (job.status === "queued" || job.status === "running") {
          attachStream(jobId);                   // still live — keep streaming
        }
      });
    }

    eventSource.addEventListener("update", function (msg) {
      try { applyJob(JSON.parse(msg.data)); } catch (e) { /* ignore bad frame */ }
    });
    eventSource.addEventListener("end", function (msg) {
      /* Terminal end-of-stream: the frame data carries the final job
         snapshot (older servers send "{}"); apply it, then confirm via a
         final fetch. */
      var streamed = null;
      try { streamed = JSON.parse(msg.data); } catch (e) { streamed = null; }
      if (streamed && streamed.id) applyJob(streamed);
      resumeOrFinish();
    });
    eventSource.addEventListener("expired", function () {
      /* Stream lifetime cap hit while the job is still queued/running. */
      log("stream expired — refreshing and re-attaching", "retry");
      resumeOrFinish();
    });
    eventSource.onerror = function () {
      if (jobFinished) { stopStream(); return; }
      stopStream();
      log("stream lost — falling back to 2s polling", "retry");
      startPolling(jobId);
    };
  }

  function startPolling(jobId) {
    if (pollTimer) return;
    pollTimer = setInterval(function () {
      fetchJob(jobId).then(function (job) {
        if (!job) return;
        applyJob(job);
        if (job.status === "done" || job.status === "error") stopStream();
      });
    }, 2000);
  }

  function fetchJob(jobId) {
    return apiFetch("/api/jobs/" + encodeURIComponent(jobId))
      .then(function (r) { return r.ok ? r.json() : null; })
      .catch(function () { return null; });
  }

  function startJob(evSubmit) {
    evSubmit.preventDefault();
    var requirement = $("requirement").value.trim();
    if (!requirement) { toast("enter a requirement first", true); return; }

    var body = { requirement: requirement };
    var repo = $("repo-path").value.trim();
    if (repo) body.repo_path = repo;

    var agents = [];
    document.querySelectorAll("#specialists input:checked").forEach(function (c) {
      agents.push(c.value);
    });
    body.agents = agents;

    var overrides = {};
    var any = false;
    document.querySelectorAll("#model-overrides select").forEach(function (s) {
      if (s.value) { overrides[s.dataset.agent] = s.value; any = true; }
    });
    if (any) body.model_overrides = overrides;

    if (!$("spec-cache-box").classList.contains("hidden")) {
      body.use_spec_cache = $("use-spec-cache").checked;
    }

    setFormEnabled(false);
    apiFetch("/api/jobs", { method: "POST", body: JSON.stringify(body) })
      .then(function (r) {
        if (!r.ok) {
          return r.json().catch(function () { return {}; }).then(function (d) {
            throw new Error(d.detail || ("HTTP " + r.status));
          });
        }
        return r.json();
      })
      .then(function (d) {
        currentJobId = d.job_id;
        sessionStorage.setItem(JOB_STORE, currentJobId);
        jobFinished = false;
        lastEventIndex = 0;
        resetFloor();
        log("=== new run " + currentJobId + " ===", "info");
        showBanner("run", "JOB " + esc(currentJobId) + " QUEUED...");
        attachStream(currentJobId);
      })
      .catch(function (e) {
        setFormEnabled(true);
        toast("job failed to start: " + e.message, true);
      });
  }

  function reattach() {
    var jobId = sessionStorage.getItem(JOB_STORE);
    if (!jobId) return;
    fetchJob(jobId).then(function (job) {
      if (!job) { sessionStorage.removeItem(JOB_STORE); return; }
      currentJobId = jobId;
      jobFinished = false;
      lastEventIndex = 0;
      resetFloor();
      log("=== reattached to run " + jobId + " ===", "info");
      applyJob(job);
      if (job.status === "queued" || job.status === "running") {
        setFormEnabled(false);
        attachStream(jobId);
      }
    });
  }

  /* ------------------------------------------------------------- config UI */
  function buildControlPanel(cfg) {
    /* provider health dots */
    var provBox = $("providers");
    provBox.textContent = "";
    (cfg.providers || []).forEach(function (p) {
      var dot = el("span", "provider-dot " + (p.ok ? "ok" : "down"));
      dot.title = (p.detail || "") + "";
      dot.appendChild(el("span", "bulb"));
      dot.appendChild(document.createTextNode(p.provider || "?"));
      provBox.appendChild(dot);
    });

    /* specialists */
    var spBox = $("specialists");
    spBox.textContent = "";
    var avail = (cfg.specialists && cfg.specialists.available) || [];
    var defaults = (cfg.specialists && cfg.specialists.default) || [];
    avail.forEach(function (name) {
      var lab = el("label", "check-line");
      var cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = name;
      cb.checked = defaults.indexOf(name) !== -1;
      lab.appendChild(cb);
      lab.appendChild(el("span", null, name));
      spBox.appendChild(lab);
    });

    /* per-agent model overrides */
    var moBox = $("model-overrides");
    moBox.textContent = "";
    var suggestions = cfg.model_suggestions || [];
    Object.keys(cfg.agents || {}).forEach(function (agent) {
      var row = el("div", "override-row");
      var lab = el("label", null, agent);
      var sel = document.createElement("select");
      sel.dataset.agent = agent;
      var optDefault = document.createElement("option");
      optDefault.value = "";
      optDefault.textContent = "default (" + (cfg.agents[agent] || "?") + ")";
      sel.appendChild(optDefault);
      suggestions.forEach(function (m) {
        var o = document.createElement("option");
        o.value = m;
        o.textContent = m;
        sel.appendChild(o);
      });
      row.appendChild(lab);
      row.appendChild(sel);
      moBox.appendChild(row);
    });

    /* spec cache toggle */
    if (cfg.spec_cache_enabled) $("spec-cache-box").classList.remove("hidden");
    else $("spec-cache-box").classList.add("hidden");

    /* API key */
    if (cfg.auth_required) {
      $("api-key-box").classList.remove("hidden");
      $("api-key").value = apiKey();
    }
  }

  function loadConfig() {
    return apiFetch("/api/config")
      .then(function (r) {
        if (r.status === 401) {
          $("api-key-box").classList.remove("hidden");
          $("api-key").value = apiKey();
          toast("API key required — enter it in the control panel", true);
          return null;
        }
        return r.ok ? r.json() : null;
      })
      .then(function (cfg) {
        if (!cfg) return;
        config = cfg;
        buildControlPanel(cfg);
        buildKnowledgeTab(cfg);
      })
      .catch(function () {
        toast("could not load /api/config — is the server running?", true);
      });
  }

  /* --------------------------------------------------------------- projects */
  var projectsCache = [];

  function badgeHtml(p) {
    var b = [];
    if (p.test_status === "passed") b.push('<span class="badge pass">✅ tests</span>');
    else if (p.test_status === "failed") b.push('<span class="badge fail">❌ tests</span>');
    if (p.security_status === "blocked") b.push('<span class="badge block">🔒 blocked</span>');
    else if (p.security_status === "clean") b.push('<span class="badge clean">🛡 clean</span>');
    if (typeof p.cost_usd === "number") {
      b.push('<span class="badge cost">$' + esc(p.cost_usd.toFixed(4)) + "</span>");
    }
    if (p.pr_url) {
      b.push('<span class="badge"><a href="' + esc(p.pr_url) +
        '" target="_blank" rel="noopener">PR ↗</a></span>');
    }
    return b.join(" ");
  }

  function loadProjects(q) {
    var url = "/api/projects" + (q ? "?q=" + encodeURIComponent(q) : "");
    apiFetch(url)
      .then(function (r) { return r.ok ? r.json() : []; })
      .then(function (list) {
        projectsCache = list || [];
        renderProjects();
      })
      .catch(function () {
        $("projects-list").innerHTML = '<div class="dim">failed to load projects</div>';
      });
  }

  function renderProjects() {
    var box = $("projects-list");
    box.textContent = "";
    if (!projectsCache.length) {
      box.innerHTML = '<div class="dim">no projects found</div>';
      return;
    }
    projectsCache.forEach(function (p) {
      var item = el("div", "project-item");
      item.innerHTML =
        '<div class="project-id">' + esc(p.id) + "</div>" +
        '<div class="project-req">' + esc(p.requirement || "(no requirement)") + "</div>" +
        '<div class="badges">' + badgeHtml(p) + "</div>";
      item.addEventListener("click", function (e) {
        if (e.target.tagName === "A") return;   // PR links pass through
        toggleFiles(item, p);
      });
      box.appendChild(item);
    });
  }

  function toggleFiles(item, p) {
    var existing = item.querySelector(".file-list");
    if (existing) { existing.remove(); item.classList.remove("open"); return; }
    document.querySelectorAll(".project-item .file-list").forEach(function (fl) {
      fl.remove();
    });
    document.querySelectorAll(".project-item.open").forEach(function (it) {
      it.classList.remove("open");
    });
    item.classList.add("open");
    var list = el("div", "file-list");
    (p.files || []).forEach(function (f) {
      var norm = String(f).replace(/\\/g, "/");
      var link = el("div", "file-link", norm);
      link.addEventListener("click", function (e) {
        e.stopPropagation();
        document.querySelectorAll(".file-link.active").forEach(function (l) {
          l.classList.remove("active");
        });
        link.classList.add("active");
        viewFile(p.id, norm);
      });
      list.appendChild(link);
    });
    item.appendChild(list);
  }

  function viewFile(projectId, path) {
    var urlPath = path.split("/").map(encodeURIComponent).join("/");
    $("file-viewer-title").textContent = "FILE: " + path;
    $("file-viewer").innerHTML = '<span class="dim">loading...</span>';
    apiFetch("/api/projects/" + encodeURIComponent(projectId) + "/files/" + urlPath)
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (d) {
        var content = d.content || "";
        var isDiff = path.startsWith("audit/diffs/") || path.endsWith(".diff");
        var pre = $("file-viewer");
        if (!isDiff) { pre.textContent = content; return; }
        pre.innerHTML = content.split("\n").map(function (lineText) {
          var safe = esc(lineText);
          if (lineText.startsWith("@@")) return '<span class="diff-hunk">' + safe + "</span>";
          if (lineText.startsWith("+")) return '<span class="diff-add">' + safe + "</span>";
          if (lineText.startsWith("-")) return '<span class="diff-del">' + safe + "</span>";
          return safe;
        }).join("\n");
      })
      .catch(function (e) {
        $("file-viewer").innerHTML =
          '<span class="dim">could not load file (' + esc(e.message) + ")</span>";
      });
  }

  /* -------------------------------------------------------------- knowledge */
  function buildKnowledgeTab(cfg) {
    var body = $("knowledge-body");
    body.textContent = "";
    var rag = cfg.rag || { available: false };
    if (!rag.available) {
      body.innerHTML =
        '<div class="dim">knowledge base unavailable:<br>' +
        esc(rag.reason || "RAG extras not installed") + "</div>";
      $("knowledge-stats").innerHTML = '<div class="dim">-</div>';
      return;
    }
    body.innerHTML =
      '<label for="kb-url">URL</label>' +
      '<input id="kb-url" type="text" placeholder="https://docs.example.com/page">' +
      '<label for="kb-text">OR RAW TEXT</label>' +
      '<textarea id="kb-text" rows="5" placeholder="paste docs / notes here"></textarea>' +
      '<label for="kb-source">SOURCE LABEL <span class="dim">(for raw text)</span></label>' +
      '<input id="kb-source" type="text" placeholder="pasted-text">' +
      '<label for="kb-namespace">NAMESPACE</label>' +
      '<input id="kb-namespace" type="text" value="global">' +
      '<button id="kb-ingest" type="button">▲ INGEST</button>' +
      '<div id="knowledge-result"></div>';
    $("kb-ingest").addEventListener("click", ingestKnowledge);
    refreshKnowledgeStats();
  }

  function ingestKnowledge() {
    var url = $("kb-url").value.trim();
    var text = $("kb-text").value.trim();
    var res = $("knowledge-result");
    if (!url && !text) {
      res.className = "err";
      res.textContent = "provide a URL or raw text";
      return;
    }
    var body = { namespace: $("kb-namespace").value.trim() || "global" };
    if (url) body.url = url;
    else { body.text = text; body.source = $("kb-source").value.trim() || "pasted-text"; }

    var btn = $("kb-ingest");
    btn.disabled = true;
    res.className = "";
    res.textContent = "ingesting...";
    apiFetch("/api/knowledge", { method: "POST", body: JSON.stringify(body) })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          if (!r.ok) throw new Error(d.detail || ("HTTP " + r.status));
          return d;
        });
      })
      .then(function (d) {
        res.className = "ok";
        res.textContent = "ingested " + d.chunks + " chunks from " +
          d.source + " → [" + d.namespace + "]";
        $("kb-url").value = "";
        $("kb-text").value = "";
        refreshKnowledgeStats();
      })
      .catch(function (e) {
        res.className = "err";
        res.textContent = "ingest failed: " + e.message;
      })
      .finally(function () { btn.disabled = false; });
  }

  function refreshKnowledgeStats() {
    apiFetch("/api/knowledge/stats")
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        var box = $("knowledge-stats");
        if (!d || !d.available) {
          box.innerHTML = '<div class="dim">knowledge base offline</div>';
          return;
        }
        var names = Object.keys(d.namespaces || {});
        if (!names.length) {
          box.innerHTML = '<div class="dim">no namespaces yet</div>';
          return;
        }
        var rows = names.map(function (n) {
          return "<tr><td>" + esc(n) + "</td><td>" +
            esc(String(d.namespaces[n])) + "</td></tr>";
        }).join("");
        box.innerHTML =
          "<table><tr><th>NAMESPACE</th><th>CHUNKS</th></tr>" + rows + "</table>";
      })
      .catch(function () { /* stats are best-effort */ });
  }

  /* ------------------------------------------------------------------ tabs */
  function switchTab(name) {
    document.querySelectorAll(".tab-btn").forEach(function (b) {
      b.classList.toggle("active", b.dataset.tab === name);
    });
    document.querySelectorAll(".tab").forEach(function (t) {
      t.classList.toggle("active", t.id === "tab-" + name);
    });
    if (name === "projects") loadProjects($("project-search").value);
    if (name === "knowledge") refreshKnowledgeStats();
  }

  /* ------------------------------------------------------------------ init */
  function init() {
    AVATARS.drawLogo($("logo"));
    buildFloor();
    resetFloor();
    requestAnimationFrame(loop);

    $("build-form").addEventListener("submit", startJob);

    $("api-key").addEventListener("change", function () {
      localStorage.setItem(API_KEY_STORE, $("api-key").value.trim());
      loadConfig();
    });

    document.querySelectorAll(".tab-btn").forEach(function (b) {
      b.addEventListener("click", function () { switchTab(b.dataset.tab); });
    });

    var searchTimer = null;
    $("project-search").addEventListener("input", function () {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(function () {
        loadProjects($("project-search").value);
      }, 300);
    });

    var logBox = $("log");
    logBox.addEventListener("mouseenter", function () {
      logPaused = true;
      $("scroll-state").textContent = "(scroll paused)";
    });
    logBox.addEventListener("mouseleave", function () {
      logPaused = false;
      $("scroll-state").textContent = "";
      logBox.scrollTop = logBox.scrollHeight;
    });

    log("AI Software Factory online. Enter a requirement and press BUILD.", "info");

    loadConfig().then(reattach);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
