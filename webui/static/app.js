/* ==========================================================================
   Kokoro Studio client
   ========================================================================== */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  const STORAGE_KEY = "kokoroStudioDraft.v1";

  const SAMPLE_TEXT =
    "In 2008, a single hidden bet nearly collapsed the global banking system.\n" +
    "Most investors never saw it coming until it was already too late.";

  const DEFAULTS = {
    text: SAMPLE_TEXT,
    voice_mode: "blend",
    voice: "af_heart",
    blend: [
      { voice: "am_adam", weight: 0.6 },
      { voice: "bm_george", weight: 0.4 },
    ],
    speed: 1.0,
    scenario: "custom",
    delivery_preset: "natural",
    variation: 0.35,
    pitch_semitones: 0,
    humanize: true,
    humanize_amount: 0.5,
    custom_voice_path: "",
    lang_code: "a",
    device: "auto",
    repo_id: "hexgrad/Kokoro-82M",
    trf: false,
    split_pattern: "\\n+",
    pause_ms: 100,
    cue_unit: "chunk",
    timestamp_formats: ["srt", "json"],
    audio_format: "wav",
    subtype: "PCM_16",
    gain_db: 0,
    normalize: false,
    target_db: -1,
    filename_prefix: "voiceover",
  };

  const DEFAULT_LAYOUT = {
    "node-script": { left: 30, top: 30 },
    "node-voice": { left: 30, top: 440 },
    "node-synth": { left: 480, top: 130 },
    "node-timing": { left: 920, top: 30 },
    "node-export": { left: 920, top: 520 },
  };

  const SUBTYPE_LABELS = {
    PCM_16: "16-bit PCM",
    PCM_24: "24-bit PCM",
    PCM_32: "32-bit PCM",
    FLOAT: "32-bit float",
    DOUBLE: "64-bit float",
    VORBIS: "Vorbis",
    MPEG_LAYER_III: "MP3 (LAME)",
  };

  const CONNECTIONS = [
    { from: "sock-script-text", to: "sock-synth-text", color: "#6fa8ff" },
    { from: "sock-voice-voice", to: "sock-synth-voice", color: "#a78bfa" },
    { from: "sock-synth-audio", to: "sock-export-audio", color: "#34d399" },
    { from: "sock-synth-timeline", to: "sock-timing-timeline", color: "#fbbf24" },
    { from: "sock-timing-captions", to: "sock-export-captions", color: "#fbbf24" },
  ];

  const state = {
    system: null,
    voiceData: null,
    history: [],
    jobs: [],
    selectedId: null,
    currentJobId: null,
    generating: false,
    logJobId: null,
    logJobCount: 0,
    voiceMode: "blend",
    appliedScenario: "custom",
  };

  let genNodeHtml = "";
  let genPanelHtml = "";
  let saveTimer = null;
  let toastTimer = null;
  let zTop = 2;

  /* ======================================================================
     Boot
     ====================================================================== */
  window.addEventListener("DOMContentLoaded", init);

  async function init() {
    bindEvents();
    genNodeHtml = $("#btnGenerateNode").innerHTML;
    genPanelHtml = $("#btnGenerate").innerHTML;

    addLog("Connecting to Kokoro Studio server…");

    try {
      const [system, voices] = await Promise.all([api("/api/system"), api("/api/voices")]);
      state.system = system;
      state.voiceData = voices;
    } catch (err) {
      const msg = "Could not reach the local server: " + err.message;
      setRunError(msg);
      addLog(msg, "error");
      toast(msg, "error");
      return;
    }

    setupSystemUI();
    restoreDraft();
    bindNodeDrag();

    updateScriptStats();
    updatePathPreview();
    updateVoiceHint();
    updateLangHint();
    updateBlendSummary();
    buildSubtypeOptions($("#audioFormat").value, $("#subtype").value);

    await refreshHistory();
    await loadJobs();

    if (!state.currentJobId && state.history.length) {
      showResult(state.history[0]);
    }

    requestAnimationFrame(() => {
      fitView();
      updateWires();
    });

    const dev = state.system.default_device.toUpperCase();
    addLog(`Ready · Kokoro ${state.system.kokoro_version || ""} · ${dev} · ${state.system.sample_rate} Hz`, "ok");
  }

  /* ======================================================================
     Event wiring
     ====================================================================== */
  function bindEvents() {
    const script = $("#scriptText");
    script.addEventListener("input", () => {
      updateScriptStats();
      scheduleSave();
    });

    $("#btnSample").addEventListener("click", () => {
      script.value = SAMPLE_TEXT;
      updateScriptStats();
      scheduleSave();
      toast("Sample script loaded.", "ok");
    });

    $("#btnClear").addEventListener("click", () => {
      script.value = "";
      updateScriptStats();
      scheduleSave();
      script.focus();
    });

    $("#btnImport").addEventListener("click", () => $("#fileImport").click());
    $("#fileImport").addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      try {
        const text = await file.text();
        script.value = text;
        updateScriptStats();
        scheduleSave();
        addLog(`Imported script: ${file.name} (${text.length.toLocaleString()} chars)`, "ok");
        toast("Script imported.", "ok");
      } catch (err) {
        toast("Could not read that file: " + err.message, "error");
      } finally {
        e.target.value = "";
      }
    });

    // Insert script markers at the cursor
    $$(".insert-marker").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ta = $("#scriptText");
        const marker = btn.dataset.marker || "";
        const cursorOffset = parseInt(btn.dataset.cursor || String(marker.length), 10);
        const start = ta.selectionStart == null ? ta.value.length : ta.selectionStart;
        const end = ta.selectionEnd == null ? start : ta.selectionEnd;
        ta.value = ta.value.slice(0, start) + marker + ta.value.slice(end);
        const caret = start + (Number.isFinite(cursorOffset) ? cursorOffset : marker.length);
        ta.focus();
        ta.setSelectionRange(caret, caret);
        updateScriptStats();
        scheduleSave();
      });
    });

    // Voice mode
    $$("#voiceModeSeg button").forEach((btn) => {
      btn.addEventListener("click", () => setVoiceMode(btn.dataset.mode));
    });

    $("#voiceSelect").addEventListener("change", () => {
      updateVoiceHint();
      markScenarioCustom();
      scheduleSave();
    });

    // Scenario + delivery presets
    $("#scenarioPreset").addEventListener("change", () => {
      updateScenarioHint();
    });
    $("#btnApplyScenario").addEventListener("click", () => {
      applyScenario($("#scenarioPreset").value);
    });
    $("#deliveryPreset").addEventListener("change", () => {
      applyDeliveryPreset($("#deliveryPreset").value, { keepScenario: false });
    });

    $("#variationRange").addEventListener("input", (e) => {
      markScenarioCustom();
      setVariation(parseFloat(e.target.value), false);
    });
    $("#variationNum").addEventListener("input", (e) => {
      const v = parseFloat(e.target.value);
      if (Number.isFinite(v)) {
        markScenarioCustom();
        setVariation(v, false);
      }
    });
    $("#variationNum").addEventListener("change", (e) => {
      const v = parseFloat(e.target.value);
      markScenarioCustom();
      setVariation(Number.isFinite(v) ? v : 0.35, true);
    });
    $("#pitchRange").addEventListener("input", (e) => {
      markScenarioCustom();
      setPitch(parseFloat(e.target.value), false);
    });
    $("#pitchNum").addEventListener("input", (e) => {
      const v = parseFloat(e.target.value);
      if (Number.isFinite(v)) {
        markScenarioCustom();
        setPitch(v, false);
      }
    });
    $("#pitchNum").addEventListener("change", (e) => {
      const v = parseFloat(e.target.value);
      markScenarioCustom();
      setPitch(Number.isFinite(v) ? v : 0, true);
    });
    $("#humanizeToggle").addEventListener("change", () => {
      syncHumanizeDisabled();
      markScenarioCustom();
      scheduleSave();
    });
    $("#humanizeRange").addEventListener("input", (e) => {
      markScenarioCustom();
      setHumanizeAmount(parseFloat(e.target.value), false);
    });
    $("#humanizeNum").addEventListener("input", (e) => {
      const v = parseFloat(e.target.value);
      if (Number.isFinite(v)) {
        markScenarioCustom();
        setHumanizeAmount(v, false);
      }
    });
    $("#humanizeNum").addEventListener("change", (e) => {
      const v = parseFloat(e.target.value);
      markScenarioCustom();
      setHumanizeAmount(Number.isFinite(v) ? v : 0.5, true);
    });

    // Blend row delegation
    const blendRows = $("#blendRows");
    blendRows.addEventListener("input", (e) => {
      const row = e.target.closest(".blend-row");
      if (!row) return;
      if (e.target.classList.contains("blend-weight-range")) {
        row.querySelector(".blend-weight-num").value = Number(e.target.value).toFixed(2);
        updateBlendSummary();
      } else if (e.target.classList.contains("blend-weight-num")) {
        const v = parseFloat(e.target.value);
        if (Number.isFinite(v)) row.querySelector(".blend-weight-range").value = clamp(v, 0, 1);
        updateBlendSummary();
      }
      markScenarioCustom();
      scheduleSave();
    });
    blendRows.addEventListener("change", (e) => {
      if (e.target.classList.contains("blend-voice")) {
        updateBlendSummary();
        markScenarioCustom();
        scheduleSave();
      }
    });
    blendRows.addEventListener("click", (e) => {
      const del = e.target.closest(".blend-del");
      if (!del) return;
      const row = del.closest(".blend-row");
      if (blendRows.children.length <= 1) {
        toast("Keep at least one voice in the blend.", "error");
        return;
      }
      row.remove();
      updateBlendSummary();
      markScenarioCustom();
      scheduleSave();
      requestAnimationFrame(updateWires);
    });

    $("#btnAddVoice").addEventListener("click", () => {
      if (blendRows.children.length >= 12) {
        toast("That is probably enough voices for one blend.", "error");
        return;
      }
      const used = new Set($$(".blend-voice", blendRows).map((s) => s.value));
      const candidate = (state.voiceData?.voices || []).find((v) => !used.has(v.id));
      addBlendRow(candidate ? candidate.id : "af_heart", 0.5);
      updateBlendSummary();
      markScenarioCustom();
      scheduleSave();
      requestAnimationFrame(updateWires);
    });

    $("#btnEqualize").addEventListener("click", () => {
      const rows = $$(".blend-row", blendRows);
      if (!rows.length) return;
      const weight = 1 / rows.length;
      rows.forEach((row) => {
        row.querySelector(".blend-weight-range").value = weight;
        row.querySelector(".blend-weight-num").value = weight.toFixed(2);
      });
      updateBlendSummary();
      markScenarioCustom();
      scheduleSave();
    });

    // Speed
    $("#speedRange").addEventListener("input", (e) => setSpeed(parseFloat(e.target.value), false));
    $("#speedNum").addEventListener("input", (e) => {
      const v = parseFloat(e.target.value);
      if (Number.isFinite(v)) setSpeed(v, false);
    });
    $("#speedNum").addEventListener("change", (e) => {
      const v = parseFloat(e.target.value);
      setSpeed(Number.isFinite(v) ? v : 1, true);
    });

    // Language affects voice mismatch hint
    $("#langCode").addEventListener("change", () => {
      updateVoiceHint();
      updateLangHint();
      scheduleSave();
    });
    $("#device").addEventListener("change", scheduleSave);
    $("#repoId").addEventListener("input", scheduleSave);
    $("#trf").addEventListener("change", scheduleSave);

    // Split presets
    $$(".chip-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("#splitPattern").value = btn.dataset.pattern;
        scheduleSave();
      });
    });
    $("#splitPattern").addEventListener("input", scheduleSave);

    // Pause
    $("#pauseRange").addEventListener("input", (e) => setPause(parseFloat(e.target.value), false));
    $("#pauseNum").addEventListener("input", (e) => {
      const v = parseFloat(e.target.value);
      if (Number.isFinite(v)) setPause(v, false);
    });
    $("#pauseNum").addEventListener("change", (e) => {
      const v = parseFloat(e.target.value);
      setPause(Number.isFinite(v) ? v : 100, true);
    });

    $("#cueUnit").addEventListener("change", scheduleSave);
    ["#tsSrt", "#tsVtt", "#tsJson", "#tsTxt"].forEach((sel) => {
      $(sel).addEventListener("change", () => {
        updatePathPreview();
        scheduleSave();
      });
    });

    // Export settings
    $("#audioFormat").addEventListener("change", () => {
      buildSubtypeOptions($("#audioFormat").value, null);
      updatePathPreview();
      scheduleSave();
    });
    $("#subtype").addEventListener("change", scheduleSave);
    $("#gainRange").addEventListener("input", (e) => setGain(parseFloat(e.target.value), false));
    $("#gainNum").addEventListener("input", (e) => {
      const v = parseFloat(e.target.value);
      if (Number.isFinite(v)) setGain(v, false);
    });
    $("#gainNum").addEventListener("change", (e) => {
      const v = parseFloat(e.target.value);
      setGain(Number.isFinite(v) ? v : 0, true);
    });
    $("#normalize").addEventListener("change", () => {
      $("#targetNum").disabled = !$("#normalize").checked;
      scheduleSave();
    });
    $("#targetNum").addEventListener("change", (e) => {
      const v = clamp(parseFloat(e.target.value) || -1, -30, 0);
      e.target.value = v;
      scheduleSave();
    });
    $("#filenamePrefix").addEventListener("input", () => {
      updatePathPreview();
      scheduleSave();
    });

    $("#btnOpenVoiceFolder").addEventListener("click", () => openFolder("voice"));
    $("#btnOpenTsFolder").addEventListener("click", () => openFolder("timestamps"));

    // Run
    $("#btnGenerateNode").addEventListener("click", generate);
    $("#btnGenerate").addEventListener("click", generate);
    $("#btnCancel").addEventListener("click", cancelJob);
    $("#btnClearLog").addEventListener("click", clearLog);
    $("#btnRefreshHistory").addEventListener("click", async () => {
      await refreshHistory();
      toast("History refreshed.", "ok");
    });

    // Topbar
    $("#btnFit").addEventListener("click", fitView);
    $("#btnToggleLeft").addEventListener("click", () => {
      $("#leftPanel").classList.toggle("hidden");
      requestAnimationFrame(updateWires);
    });
    $("#btnToggleRight").addEventListener("click", () => {
      $("#rightPanel").classList.toggle("hidden");
      requestAnimationFrame(updateWires);
    });
    $("#btnReset").addEventListener("click", () => {
      if (!window.confirm("Reset all settings and node positions to defaults?")) return;
      try { localStorage.removeItem(STORAGE_KEY); } catch (_) { /* ignore */ }
      applyConfig(DEFAULTS);
      addLog("Settings reset to defaults", "warn");
      requestAnimationFrame(fitView);
      toast("Settings reset.", "ok");
    });

    // Zoom controls
    $("#zoomIn").addEventListener("click", () => zoomAtCenter(1.16));
    $("#zoomOut").addEventListener("click", () => zoomAtCenter(1 / 1.16));

    // Canvas pan + zoom
    bindCanvas();

    // History / result interactions
    $("#historyList").addEventListener("click", onHistoryClick);

    // Save on any change
    document.addEventListener("input", scheduleSave);
    document.addEventListener("change", scheduleSave);

    // Shortcut
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        generate();
      }
    });

    window.addEventListener("resize", () => {
      updateWires();
    });
  }

  /* ======================================================================
     System metadata / selects
     ====================================================================== */
  function setupSystemUI() {
    const sys = state.system;

    // Device select
    const deviceSel = $("#device");
    deviceSel.innerHTML = "";
    const auto = document.createElement("option");
    auto.value = "auto";
    auto.textContent = `Auto (${sys.default_device.toUpperCase()})`;
    deviceSel.appendChild(auto);
    ["cpu", "cuda", "mps"].forEach((d) => {
      const opt = document.createElement("option");
      opt.value = d;
      opt.textContent = d.toUpperCase() + (sys.devices[d] ? "" : " — unavailable");
      opt.disabled = !sys.devices[d];
      deviceSel.appendChild(opt);
    });
    deviceSel.value = "auto";

    // Languages
    const langSel = $("#langCode");
    langSel.innerHTML = sys.languages
      .map((l) => {
        const blocked = l.available === false;
        const label = `${l.label} (${l.code})${blocked ? " — setup required" : ""}`;
        const title = blocked
          ? `${l.note}. Install ${l.install} to enable. (${l.reason})`
          : `${l.note}`;
        return `<option value="${escapeHtml(l.code)}"${blocked ? " disabled" : ""} title="${escapeHtml(title)}">${escapeHtml(label)}</option>`;
      })
      .join("");
    langSel.value = "a";
    langSel.title = sys.languages
      .map((l) => {
        const suffix = l.available === false ? ` — requires ${l.install}` : "";
        return `${l.code}: ${l.label} — ${l.note}${suffix}`;
      })
      .join("\n");

    const unavailable = sys.languages.filter((l) => l.available === false);
    if (unavailable.length) {
      addLog(
        "Optional G2P missing for " +
          unavailable.map((l) => l.label).join(", ") +
          " — those languages are disabled. Install: " +
          unavailable.map((l) => l.install).join(", "),
        "warn"
      );
    }

    // Repos
    $("#repoList").innerHTML = sys.repos.map((r) => `<option value="${escapeHtml(r)}"></option>`).join("");

    // Pill
    const pill = $("#pillDevice");
    const active = sys.devices.cuda ? "CUDA" : sys.devices.mps ? "MPS" : "CPU";
    $("#pillDeviceText").textContent = `Device: ${active}`;
    pill.title = `CPU: ${sys.devices.cpu ? "available" : "unavailable"} · CUDA: ${sys.devices.cuda ? "available" : "unavailable"} · MPS: ${sys.devices.mps ? "available" : "unavailable"}\nPyTorch ${sys.torch_version || ""}`;

    // Keep voice selects populated
    buildVoiceSelects(DEFAULTS.voice);
    buildPresetOptions();
  }

  function buildVoiceSelects(selected) {
    const select = $("#voiceSelect");
    select.innerHTML = voiceOptionsHtml(selected);
  }

  function voiceOptionsHtml(selected) {
    if (!state.voiceData) return `<option value="${escapeHtml(selected || "af_heart")}">${escapeHtml(selected || "af_heart")}</option>`;
    let html = "";
    state.voiceData.groups.forEach((group) => {
      ["F", "M"].forEach((gender) => {
        const list = group.voices.filter((v) => v.gender === gender);
        if (!list.length) return;
        html += `<optgroup label="${escapeHtml(group.label)} — ${gender === "F" ? "Female" : "Male"}">`;
        list.forEach((v) => {
          const cache = v.cached ? "  · cached" : "";
          html += `<option value="${v.id}"${v.id === selected ? " selected" : ""}>${v.id}${cache}</option>`;
        });
        html += "</optgroup>";
      });
    });
    return html;
  }

  function voiceItem(id) {
    return (state.voiceData?.voices || []).find((v) => v.id === id) || null;
  }

  function voiceExists(id) {
    return (state.voiceData?.voices || []).some((v) => v.id === id);
  }

  function buildSubtypeOptions(format, preferred) {
    if (!state.system?.formats?.[format]) return;
    const info = state.system.formats[format];
    const order = ["PCM_16", "PCM_24", "PCM_32", "FLOAT", "DOUBLE", "VORBIS", "MPEG_LAYER_III"];
    const subtypes = [...info.subtypes].sort((a, b) => order.indexOf(a) - order.indexOf(b));
    const sel = $("#subtype");
    sel.innerHTML = subtypes
      .map((s) => `<option value="${s}">${escapeHtml(SUBTYPE_LABELS[s] || s)}</option>`)
      .join("");
    const def = state.system.default_subtype[format];
    if (preferred && subtypes.includes(preferred)) sel.value = preferred;
    else if (subtypes.includes(def)) sel.value = def;
    else sel.value = subtypes[0];
  }

  /* ======================================================================
     Scenario + delivery presets
     ====================================================================== */
  function presetsData() {
    return state.system?.presets || { delivery: [], scenarios: [], note: "" };
  }

  function buildPresetOptions() {
    const data = presetsData();
    const scenarios = data.scenarios || [];
    const delivery = data.delivery || [];
    $("#scenarioPreset").innerHTML =
      `<option value="custom">Custom / manual blend</option>` +
      scenarios
        .map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.label)}</option>`)
        .join("");
    $("#deliveryPreset").innerHTML = delivery
      .map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.label)}</option>`)
      .join("");
  }

  function findDelivery(id) {
    return (presetsData().delivery || []).find((p) => p.id === id) || null;
  }

  function findScenario(id) {
    return (presetsData().scenarios || []).find((p) => p.id === id) || null;
  }

  function updateScenarioHint() {
    const el = $("#scenarioHint");
    if (!el) return;
    const sc = findScenario($("#scenarioPreset").value);
    if (!sc) {
      el.textContent = "Pick a scenario and press Apply. Manual changes switch back to Custom.";
      return;
    }
    const d = findDelivery(sc.delivery);
    el.textContent = `${sc.blurb} Delivery: ${d ? d.label : sc.delivery}.`;
  }

  function updateDeliveryHint() {
    const el = $("#deliveryHint");
    if (!el) return;
    const p = findDelivery($("#deliveryPreset").value);
    el.textContent = p ? p.blurb : "";
  }

  function markScenarioCustom(save = true) {
    state.appliedScenario = "custom";
    const sel = $("#scenarioPreset");
    if (sel && sel.value !== "custom") {
      sel.value = "custom";
      updateScenarioHint();
    }
    if (save) scheduleSave();
  }

  function applyDeliveryPreset(id, opts = {}) {
    const p = findDelivery(id) || findDelivery("natural");
    if (!p) return;
    $("#deliveryPreset").value = p.id;
    setSpeed(clamp(numOr(p.speed, 1), 0.5, 2), true);
    setPause(clamp(numOr(p.pause_ms, 100), 0, 1500), true);
    setVariation(clamp(numOr(p.variation, 0.35), 0, 1), true);
    setPitch(clamp(numOr(p.pitch, 0), -2, 2), true);
    $("#humanizeToggle").checked = p.humanize !== false;
    setHumanizeAmount(clamp(numOr(p.humanize_amount, 0.5), 0, 1), true);
    syncHumanizeDisabled();
    if (!opts.keepScenario) markScenarioCustom(false);
    updateDeliveryHint();
    scheduleSave();
  }

  function applyScenario(id) {
    const sc = findScenario(id);
    if (!sc) {
      toast("Choose a scenario preset first.", "error");
      return;
    }
    const rows = (sc.blend || [])
      .map((b) => ({ voice: b.voice, weight: clamp(numOr(b.weight, 0.5), 0, 1) }))
      .filter((b) => voiceExists(b.voice));
    if (!rows.length) {
      toast("The voices in that scenario are not available.", "error");
      return;
    }
    setVoiceMode("blend");
    buildBlendRows(rows);
    applyDeliveryPreset(sc.delivery || "natural", { keepScenario: true });
    $("#scenarioPreset").value = sc.id;
    state.appliedScenario = sc.id;
    updateScenarioHint();
    updateBlendSummary();
    updateVoiceHint();
    scheduleSave();
    requestAnimationFrame(updateWires);
    toast(`Applied "${sc.label}" scenario.`, "ok");
  }

  /* ======================================================================
     Config read/write
     ====================================================================== */
  function collectConfig() {
    const t = (sel) => $(sel).value.trim();
    const n = (sel, fallback) => {
      const v = parseFloat($(sel).value);
      return Number.isFinite(v) ? v : fallback;
    };
    return {
      text: $("#scriptText").value,
      voice_mode: state.voiceMode,
      voice: $("#voiceSelect").value,
      blend: $$("#blendRows .blend-row").map((row) => ({
        voice: row.querySelector(".blend-voice").value,
        weight: parseFloat(row.querySelector(".blend-weight-num").value) || 0,
      })),
      speed: n("#speedNum", 1),
      scenario: state.appliedScenario || "custom",
      delivery_preset: $("#deliveryPreset").value || "natural",
      variation: n("#variationNum", 0.35),
      pitch_semitones: n("#pitchNum", 0),
      humanize: $("#humanizeToggle").checked,
      humanize_amount: n("#humanizeNum", 0.5),
      custom_voice_path: t("#customVoicePath"),
      lang_code: $("#langCode").value,
      device: $("#device").value,
      repo_id: t("#repoId") || "hexgrad/Kokoro-82M",
      trf: $("#trf").checked,
      split_pattern: $("#splitPattern").value,
      pause_ms: n("#pauseNum", 100),
      cue_unit: $("#cueUnit").value,
      timestamp_formats: [
        $("#tsSrt").checked ? "srt" : null,
        $("#tsVtt").checked ? "vtt" : null,
        $("#tsJson").checked ? "json" : null,
        $("#tsTxt").checked ? "txt" : null,
      ].filter(Boolean),
      audio_format: $("#audioFormat").value,
      subtype: $("#subtype").value,
      gain_db: n("#gainNum", 0),
      normalize: $("#normalize").checked,
      target_db: n("#targetNum", -1),
      filename_prefix: t("#filenamePrefix") || "voiceover",
    };
  }

  function collectDraft() {
    const draft = collectConfig();
    draft.layout = {};
    $$(".node").forEach((node) => {
      draft.layout[node.id] = {
        left: parseFloat(node.style.left) || 0,
        top: parseFloat(node.style.top) || 0,
      };
    });
    return draft;
  }

  function scheduleSave() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveDraft, 250);
  }

  function saveDraft() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(collectDraft()));
    } catch (_) {
      /* storage may be unavailable; ignore */
    }
  }

  function restoreDraft() {
    let draft = null;
    try {
      draft = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
    } catch (_) {
      draft = null;
    }
    applyConfig(draft && typeof draft === "object" ? draft : DEFAULTS);
  }

  function applyConfig(cfg) {
    const d = cfg || {};
    const text = typeof d.text === "string" ? d.text : DEFAULTS.text;
    $("#scriptText").value = text;

    const mode = d.voice_mode === "single" || d.voice_mode === "blend" ? d.voice_mode : DEFAULTS.voice_mode;
    setVoiceMode(mode);

    setSelectValue($("#voiceSelect"), d.voice, DEFAULTS.voice);

    let rows = Array.isArray(d.blend) ? d.blend : DEFAULTS.blend;
    rows = rows
      .map((r) => ({
        voice: String(r && r.voice ? r.voice : ""),
        weight: clamp(Number(r && r.weight) || 0, 0, 1),
      }))
      .filter((r) => r.voice && voiceExists(r.voice));
    if (!rows.length) rows = DEFAULTS.blend.filter((r) => voiceExists(r.voice));
    if (!rows.length) rows = [{ voice: "af_heart", weight: 1 }];
    buildBlendRows(rows);

    setSpeed(clamp(numOr(d.speed, 1), 0.5, 2), true);

    setSelectValue($("#scenarioPreset"), d.scenario || "custom", "custom");
    state.appliedScenario = $("#scenarioPreset").value || "custom";
    setSelectValue($("#deliveryPreset"), d.delivery_preset || "natural", "natural");
    setVariation(clamp(numOr(d.variation, DEFAULTS.variation), 0, 1), true);
    setPitch(clamp(numOr(d.pitch_semitones, DEFAULTS.pitch_semitones), -2, 2), true);
    $("#humanizeToggle").checked = d.humanize === undefined ? DEFAULTS.humanize : Boolean(d.humanize);
    setHumanizeAmount(clamp(numOr(d.humanize_amount, DEFAULTS.humanize_amount), 0, 1), true);
    syncHumanizeDisabled();

    $("#customVoicePath").value = typeof d.custom_voice_path === "string" ? d.custom_voice_path : "";

    setSelectValue($("#langCode"), d.lang_code, "a");
    setSelectValue($("#device"), d.device, "auto");

    $("#repoId").value = typeof d.repo_id === "string" && d.repo_id.trim() ? d.repo_id : DEFAULTS.repo_id;
    $("#trf").checked = Boolean(d.trf);

    if (typeof d.split_pattern === "string") {
      $("#splitPattern").value = d.split_pattern;
    } else if (d.split_pattern === null) {
      $("#splitPattern").value = "";
    } else {
      $("#splitPattern").value = DEFAULTS.split_pattern;
    }

    setPause(clamp(Number(d.pause_ms) || 0, 0, 1500), true);

    const cueUnits = ["chunk", "sentence", "word"];
    setSelectValue($("#cueUnit"), d.cue_unit, "chunk");
    if (!cueUnits.includes($("#cueUnit").value)) $("#cueUnit").value = "chunk";

    const formats = Array.isArray(d.timestamp_formats) ? d.timestamp_formats : DEFAULTS.timestamp_formats;
    $("#tsSrt").checked = formats.includes("srt");
    $("#tsVtt").checked = formats.includes("vtt");
    $("#tsJson").checked = formats.includes("json");
    $("#tsTxt").checked = formats.includes("txt");

    const formatsAvailable = state.system ? Object.keys(state.system.formats) : ["wav"];
    const fmt = formatsAvailable.includes(d.audio_format) ? d.audio_format : DEFAULTS.audio_format;
    $("#audioFormat").value = fmt;
    buildSubtypeOptions(fmt, d.subtype || DEFAULTS.subtype);

    setGain(clamp(Number(d.gain_db) || 0, -12, 12), true);

    $("#normalize").checked = Boolean(d.normalize);
    $("#targetNum").disabled = !$("#normalize").checked;
    const target = Number(d.target_db);
    $("#targetNum").value = Number.isFinite(target) ? clamp(target, -30, 0) : DEFAULTS.target_db;

    $("#filenamePrefix").value =
      typeof d.filename_prefix === "string" && d.filename_prefix.trim()
        ? d.filename_prefix
        : DEFAULTS.filename_prefix;

    const layout = d.layout && typeof d.layout === "object" ? d.layout : DEFAULT_LAYOUT;
    Object.entries(DEFAULT_LAYOUT).forEach(([id, fallback]) => {
      const node = document.getElementById(id);
      if (!node) return;
      const pos = layout[id] || fallback;
      node.style.left = (Number(pos.left) || fallback.left) + "px";
      node.style.top = (Number(pos.top) || fallback.top) + "px";
    });

    updateScriptStats();
    updatePathPreview();
    updateVoiceHint();
    updateLangHint();
    updateBlendSummary();
    updateSpeedLabel();
    updatePauseLabel();
    updateGainLabel();
    updateVariationLabel();
    updatePitchLabel();
    updateHumanizeLabel();
    updateScenarioHint();
    updateDeliveryHint();
    requestAnimationFrame(updateWires);
  }

  function numOr(value, fallback) {
    const n = Number(value);
    return Number.isFinite(n) ? n : fallback;
  }

  function setSelectValue(sel, value, fallback) {
    if (!sel) return;
    const v = value == null ? "" : String(value);
    const has = Array.from(sel.options).some((o) => o.value === v && !o.disabled);
    if (has) sel.value = v;
    else {
      const hasFallback = Array.from(sel.options).some((o) => o.value === fallback && !o.disabled);
      sel.value = hasFallback ? fallback : sel.options[0]?.value || "";
    }
  }

  /* ======================================================================
     Voice lab / blend
     ====================================================================== */
  function setVoiceMode(mode) {
    state.voiceMode = mode === "single" ? "single" : "blend";
    $$("#voiceModeSeg button").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === state.voiceMode);
    });
    $("#singlePane").classList.toggle("hidden", state.voiceMode !== "single");
    $("#blendPane").classList.toggle("hidden", state.voiceMode !== "blend");
    updateVoiceHint();
    scheduleSave();
    requestAnimationFrame(updateWires);
  }

  function buildBlendRows(rows) {
    const container = $("#blendRows");
    container.innerHTML = "";
    rows.forEach((r) => addBlendRow(r.voice, r.weight));
    updateBlendSummary();
  }

  function addBlendRow(voice, weight) {
    const container = $("#blendRows");
    const row = document.createElement("div");
    row.className = "blend-row";
    row.innerHTML = `
      <select class="blend-voice" title="Blend voice">${voiceOptionsHtml(voice)}</select>
      <button type="button" class="icon-btn blend-del" title="Remove this voice">×</button>
      <input type="range" class="blend-weight-range" min="0" max="1" step="0.05" value="${clamp(Number(weight), 0, 1)}">
      <input type="number" class="blend-weight-num" min="0" max="1" step="0.05" value="${clamp(Number(weight), 0, 1).toFixed(2)}" title="Voice weight">
    `;
    container.appendChild(row);
  }

  function updateBlendSummary() {
    const rows = $$("#blendRows .blend-row");
    const items = rows
      .map((row) => ({
        voice: row.querySelector(".blend-voice").value,
        weight: parseFloat(row.querySelector(".blend-weight-num").value) || 0,
      }))
      .filter((i) => i.weight > 0);
    const sum = items.reduce((a, b) => a + b.weight, 0);
    const el = $("#blendSummary");
    if (!items.length) {
      el.innerHTML = "<b>All weights are zero.</b> Give at least one voice some weight.";
    } else {
      el.innerHTML =
        "<b>Auto-normalized:</b> " +
        items.map((i) => `${escapeHtml(i.voice)} ${Math.round((i.weight / sum) * 100)}%`).join(" · ");
    }
  }

  function updateVoiceHint() {
    const el = $("#voiceHint");
    if (!el) return;
    if (state.voiceMode !== "single") {
      el.textContent = "";
      el.classList.remove("warn");
      return;
    }
    const item = voiceItem($("#voiceSelect").value);
    if (!item) {
      el.textContent = "";
      el.classList.remove("warn");
      return;
    }
    const parts = [];
    if (!item.cached) parts.push("Not in the local cache — downloads from Hugging Face on first use.");
    const lang = $("#langCode").value;
    if (item.lang !== lang) {
      const langLabel = state.system?.languages?.find((l) => l.code === lang)?.label || lang;
      parts.push(`This voice belongs to ${item.lang.toUpperCase()} while the pipeline is ${langLabel}.`);
    }
    el.textContent = parts.join(" ");
    el.classList.toggle("warn", parts.length > 0);
  }

  function updateLangHint() {
    const el = $("#langHint");
    if (!el) return;
    const langs = state.system?.languages || [];
    const item = langs.find((l) => l.code === $("#langCode").value);
    if (item && item.available === false) {
      el.textContent = `${item.label} requires ${item.install}.`;
      el.title = item.reason || "";
      el.classList.add("warn");
      return;
    }
    const blocked = langs.filter((l) => l.available === false);
    if (blocked.length) {
      el.textContent = `Optional setup: ${blocked.map((l) => l.label).join(", ")}.`;
      el.title = blocked.map((l) => `${l.label}: install ${l.install}\n${l.reason || ""}`).join("\n\n");
      el.classList.remove("warn");
    } else {
      el.textContent = "";
      el.title = "";
      el.classList.remove("warn");
    }
  }

  /* ======================================================================
     Sliders / labels
     ====================================================================== */
  function setSpeed(value, final) {
    const v = clamp(Number.isFinite(value) ? value : 1, 0.5, 2);
    $("#speedRange").value = v;
    if (final) $("#speedNum").value = v.toFixed(2);
    else if (document.activeElement !== $("#speedNum")) $("#speedNum").value = v.toFixed(2);
    updateSpeedLabel();
    updateScriptStats();
    scheduleSave();
  }

  function updateSpeedLabel() {
    const v = parseFloat($("#speedNum").value);
    $("#speedValue").textContent = (Number.isFinite(v) ? v : 1).toFixed(2) + "×";
  }

  function setPause(value, final) {
    const v = clamp(Number.isFinite(value) ? value : 100, 0, 1500);
    $("#pauseRange").value = v;
    if (final) $("#pauseNum").value = Math.round(v);
    else if (document.activeElement !== $("#pauseNum")) $("#pauseNum").value = Math.round(v);
    updatePauseLabel();
    scheduleSave();
  }

  function updatePauseLabel() {
    const v = parseFloat($("#pauseNum").value);
    $("#pauseValue").textContent = Math.round(Number.isFinite(v) ? v : 0) + " ms";
  }

  function setGain(value, final) {
    const v = clamp(Number.isFinite(value) ? value : 0, -12, 12);
    $("#gainRange").value = v;
    if (final) $("#gainNum").value = v.toFixed(1);
    else if (document.activeElement !== $("#gainNum")) $("#gainNum").value = v.toFixed(1);
    updateGainLabel();
    scheduleSave();
  }

  function updateGainLabel() {
    const v = parseFloat($("#gainNum").value);
    const n = Number.isFinite(v) ? v : 0;
    $("#gainValue").textContent = (n > 0 ? "+" : "") + n.toFixed(1) + " dB";
  }

  function setVariation(value, final) {
    const v = clamp(Number.isFinite(value) ? value : 0.35, 0, 1);
    $("#variationRange").value = v;
    if (final) $("#variationNum").value = v.toFixed(2);
    else if (document.activeElement !== $("#variationNum")) $("#variationNum").value = v.toFixed(2);
    updateVariationLabel();
    scheduleSave();
  }

  function updateVariationLabel() {
    const v = parseFloat($("#variationNum").value);
    $("#variationValue").textContent = Math.round((Number.isFinite(v) ? v : 0) * 100) + "%";
  }

  function setPitch(value, final) {
    const v = clamp(Number.isFinite(value) ? value : 0, -2, 2);
    $("#pitchRange").value = v;
    if (final) $("#pitchNum").value = v.toFixed(2);
    else if (document.activeElement !== $("#pitchNum")) $("#pitchNum").value = v.toFixed(2);
    updatePitchLabel();
    scheduleSave();
  }

  function updatePitchLabel() {
    const v = parseFloat($("#pitchNum").value);
    const n = Number.isFinite(v) ? v : 0;
    $("#pitchValue").textContent = (n >= 0 ? "+" : "") + n.toFixed(2) + " st";
  }

  function setHumanizeAmount(value, final) {
    const v = clamp(Number.isFinite(value) ? value : 0.5, 0, 1);
    $("#humanizeRange").value = v;
    if (final) $("#humanizeNum").value = v.toFixed(2);
    else if (document.activeElement !== $("#humanizeNum")) $("#humanizeNum").value = v.toFixed(2);
    updateHumanizeLabel();
    scheduleSave();
  }

  function updateHumanizeLabel() {
    const v = parseFloat($("#humanizeNum").value);
    const pct = Math.round((Number.isFinite(v) ? v : 0) * 100) + "%";
    $("#humanizeValue").textContent = $("#humanizeToggle").checked ? pct : "off";
  }

  function syncHumanizeDisabled() {
    const off = !$("#humanizeToggle").checked;
    $("#humanizeRange").disabled = off;
    $("#humanizeNum").disabled = off;
    updateHumanizeLabel();
  }

  /* ======================================================================
     Script stats / path preview
     ====================================================================== */
  function updateScriptStats() {
    const text = $("#scriptText").value;
    const chars = text.length;
    const words = (text.trim().match(/\S+/g) || []).length;
    const speed = parseFloat($("#speedNum").value) || 1;
    const seconds = words / (2.5 * speed);
    $("#charCount").textContent = chars.toLocaleString();
    $("#wordCount").textContent = words.toLocaleString();
    $("#estDuration").textContent = words ? formatEstimate(seconds) : "~0s";
  }

  function formatEstimate(seconds) {
    if (!Number.isFinite(seconds) || seconds <= 0) return "~0s";
    if (seconds < 1) return "<1s";
    if (seconds < 60) return "~" + Math.round(seconds) + "s";
    const m = Math.floor(seconds / 60);
    const s = Math.round(seconds % 60);
    return `~${m}m ${s}s`;
  }

  function updatePathPreview() {
    const raw = $("#filenamePrefix").value;
    const prefix = raw.replace(/[^A-Za-z0-9_-]+/g, "_").replace(/^_+|_+$/g, "") || "voiceover";
    const ext = $("#audioFormat").value;
    const formats = [
      $("#tsSrt").checked ? "srt" : null,
      $("#tsVtt").checked ? "vtt" : null,
      $("#tsJson").checked ? "json" : null,
      $("#tsTxt").checked ? "txt" : null,
    ].filter(Boolean);
    const tsPart = formats.length ? `{${formats.join(",")}}` : "no timestamps selected";
    $("#pathPreview").textContent = `outputs/voice/${prefix}_<timestamp>.${ext}  ·  outputs/timestamps/${prefix}_<timestamp>.${tsPart}`;
  }

  /* ======================================================================
     Generation
     ====================================================================== */
  async function generate() {
    if (state.generating || state.currentJobId) return;

    const cfg = collectConfig();
    if (!cfg.text.trim()) {
      toast("The script is empty. Write something first.", "error");
      $("#scriptText").focus();
      return;
    }
    if (!cfg.timestamp_formats.length) {
      toast("Select at least one timestamp format in the Timestamps node.", "error");
      return;
    }
    if (!cfg.custom_voice_path && cfg.voice_mode === "blend" && !cfg.blend.some((b) => b.weight > 0)) {
      toast("Blend mode needs at least one voice with weight above zero.", "error");
      return;
    }

    state.generating = true;
    setGenerating(true);
    resetRunUI();

    addLog(
      `Queueing render · ${cfg.voice_mode === "blend" ? "blend" : cfg.voice} · ${cfg.speed.toFixed(2)}× · ${cfg.audio_format.toUpperCase()}`,
      "info"
    );

    try {
      const res = await api("/api/generate", cfg);
      state.currentJobId = res.job_id;
      state.logJobId = res.job_id;
      state.logJobCount = 0;
      $("#runStage").textContent = "Queued";
      $("#runMsg").textContent = "Job accepted. Loading the engine…";
      $("#nodeStatus").textContent = "Queued…";
      $("#nodeStatus").className = "node-status";
      addLog(`Job ${res.job_id} accepted`, "ok");
      pollJob(res.job_id);
    } catch (err) {
      state.generating = false;
      state.currentJobId = null;
      setGenerating(false);
      setRunError(err.message);
      addLog("Could not start job: " + err.message, "error");
      toast(err.message, "error");
    }
  }

  async function pollJob(id) {
    let failures = 0;
    while (state.currentJobId === id) {
      let job;
      try {
        const data = await api("/api/jobs/" + id);
        job = data.job;
        failures = 0;
      } catch (err) {
        failures += 1;
        if (failures >= 8) {
          state.currentJobId = null;
          state.generating = false;
          setGenerating(false);
          const msg = "Lost contact with the local server while rendering. It may have been stopped or restarted.";
          setRunError(msg);
          addLog(msg + " (" + err.message + ")", "error");
          toast(msg, "error");
          return;
        }
        addLog("Lost contact with the server, retrying… (" + err.message + ")", "warn");
        await sleep(1200);
        continue;
      }

      syncJobLogs(job);
      updateRunUI(job);
      upsertJob(job);

      if (job.status === "done") {
        state.currentJobId = null;
        state.generating = false;
        state.jobs = state.jobs.filter((j) => j.id !== id);
        setGenerating(false);
        await refreshHistory();
        if (job.result) {
          showResult(job.result);
          addLog(
            `Saved ${job.result.audio.filename} + ${job.result.timestamps.length} timestamp file(s) in ${formatElapsed(job.result.elapsed)}`,
            "ok"
          );
          toast("Voiceover generated and saved.", "ok");
        }
        renderHistory();
        return;
      }

      if (job.status === "error" || job.status === "cancelled") {
        state.currentJobId = null;
        state.generating = false;
        setGenerating(false);
        if (job.status === "error") {
          addLog("Generation failed: " + (job.error || job.message), "error");
          toast("Generation failed. Check the event log.", "error");
        } else {
          addLog("Generation cancelled", "warn");
          toast("Generation cancelled.");
        }
        renderHistory();
        return;
      }

      await sleep(450);
    }
  }

  function syncJobLogs(job) {
    if (state.logJobId !== job.id) {
      state.logJobId = job.id;
      state.logJobCount = 0;
    }
    const logs = job.logs || [];
    if (logs.length < state.logJobCount) state.logJobCount = 0;
    for (let i = state.logJobCount; i < logs.length; i++) {
      const entry = logs[i];
      const msg = String(entry.msg || "");
      let type = "job";
      if (/^ERROR/i.test(msg)) type = "error";
      else if (/^Warning/i.test(msg)) type = "warn";
      addLog(msg, type, entry.t);
    }
    state.logJobCount = logs.length;
  }

  function setGenerating(active) {
    state.generating = active;
    const nodeBtn = $("#btnGenerateNode");
    const panelBtn = $("#btnGenerate");
    nodeBtn.disabled = active;
    panelBtn.disabled = active;
    if (active) {
      nodeBtn.innerHTML = `<span class="spinner"></span><span>Generating…</span>`;
      panelBtn.innerHTML = `<span class="spinner"></span><span>Generating…</span>`;
      $("#btnCancel").disabled = false;
    } else {
      nodeBtn.innerHTML = genNodeHtml;
      panelBtn.innerHTML = genPanelHtml;
      $("#btnCancel").disabled = true;
    }
  }

  function resetRunUI() {
    $("#runStage").textContent = "Starting";
    $("#runPct").textContent = "0%";
    $("#runBar").style.width = "0%";
    $("#runBar").className = "progress-bar";
    $("#runMsg").textContent = "Submitting job…";
    $("#runMsg").className = "run-msg";
    $("#runElapsed").textContent = "";
    $("#nodeStatus").textContent = "Starting…";
    $("#nodeStatus").className = "node-status";
    $("#nodeProgressFill").style.width = "0%";
    state.logJobId = null;
    state.logJobCount = 0;
  }

  function updateRunUI(job) {
    const pct = clamp(Number(job.progress) || 0, 0, 100);
    const bar = $("#runBar");
    const nodeBar = $("#nodeProgressFill");
    $("#runStage").textContent = job.stage || job.status || "Working";
    $("#runPct").textContent = Math.round(pct) + "%";
    bar.style.width = pct + "%";
    nodeBar.style.width = pct + "%";
    $("#runMsg").textContent = job.message || job.error || "";
    $("#runMsg").className = "run-msg" + (job.status === "error" ? " error" : "");

    bar.className = "progress-bar";
    const nodeStatus = $("#nodeStatus");
    nodeStatus.className = "node-status";
    nodeStatus.title = job.error || job.message || "";

    if (job.status === "done") {
      bar.classList.add("ok");
      nodeStatus.textContent = `Saved · ${formatDuration(job.result?.duration || 0)}`;
      nodeStatus.classList.add("ok");
    } else if (job.status === "error") {
      bar.classList.add("error");
      nodeStatus.textContent = "Error: " + truncate(job.error || job.message, 90);
      nodeStatus.classList.add("error");
    } else if (job.status === "cancelled") {
      nodeStatus.textContent = "Cancelled";
    } else if (job.status === "queued") {
      nodeStatus.textContent = "Waiting in queue…";
    } else {
      nodeStatus.textContent = `${job.stage || "Working"} · ${Math.round(pct)}%`;
    }

    $("#btnCancel").disabled = !(job.status === "queued" || job.status === "running");

    const start = job.started_at || job.created_at;
    if (job.status === "done" || job.status === "error" || job.status === "cancelled") {
      const end = job.finished_at;
      $("#runElapsed").textContent = start && end ? `finished in ${formatElapsed(end - start)}` : "";
    } else if (start) {
      $("#runElapsed").textContent = `elapsed ${formatElapsed(Date.now() / 1000 - start)}`;
    } else {
      $("#runElapsed").textContent = "waiting in queue";
    }
  }

  function setRunError(message) {
    $("#runStage").textContent = "Error";
    $("#runPct").textContent = "—";
    const bar = $("#runBar");
    bar.style.width = "100%";
    bar.className = "progress-bar error";
    $("#runMsg").textContent = message;
    $("#runMsg").className = "run-msg error";
    $("#runElapsed").textContent = "";
    const ns = $("#nodeStatus");
    ns.textContent = "Error: " + truncate(message, 90);
    ns.className = "node-status error";
    ns.title = message;
    $("#btnCancel").disabled = true;
  }

  async function cancelJob() {
    if (!state.currentJobId) return;
    try {
      await api(`/api/jobs/${state.currentJobId}/cancel`, {});
      addLog("Cancellation requested", "warn");
      toast("Cancelling…");
    } catch (err) {
      toast("Could not cancel: " + err.message, "error");
    }
  }

  function upsertJob(job) {
    if (job.status === "done") {
      state.jobs = state.jobs.filter((j) => j.id !== job.id);
    } else {
      const idx = state.jobs.findIndex((j) => j.id === job.id);
      if (idx >= 0) state.jobs[idx] = job;
      else state.jobs.unshift(job);
    }
    renderHistory();
  }

  async function loadJobs() {
    try {
      const data = await api("/api/jobs");
      const jobs = data.jobs || [];
      state.jobs = jobs.filter((j) => ["queued", "running", "error", "cancelled"].includes(j.status));
      const active = jobs.find((j) => j.status === "queued" || j.status === "running");
      if (active) {
        state.currentJobId = active.id;
        setGenerating(true);
        updateRunUI(active);
        addLog(`Reattached to running job ${active.id}`, "warn");
        pollJob(active.id);
      }
      renderHistory();
    } catch (err) {
      addLog("Could not load job queue: " + err.message, "warn");
    }
  }

  /* ======================================================================
     History
     ====================================================================== */
  async function refreshHistory() {
    try {
      const data = await api("/api/history");
      state.history = Array.isArray(data.entries) ? data.entries : [];
    } catch (err) {
      addLog("Could not load history: " + err.message, "warn");
    }
    renderHistory();
  }

  function renderHistory() {
    const list = $("#historyList");
    const active = state.jobs.filter((j) => ["queued", "running"].includes(j.status));
    const failed = state.jobs.filter((j) => ["error", "cancelled"].includes(j.status));

    let html = "";
    active.forEach((job) => { html += renderJobItem(job, false); });
    failed.forEach((job) => { html += renderJobItem(job, true); });
    state.history.forEach((entry) => { html += renderHistoryItem(entry); });

    list.innerHTML = html || `
      <div class="hist-empty">
        <b>No renders yet</b>
        Generated voiceovers and timestamp sets appear here. Files are kept in separate output folders.
      </div>`;

    const count = state.history.length;
    const activeCount = active.length;
    $("#historyCount").textContent =
      `${count} render${count === 1 ? "" : "s"}` + (activeCount ? ` · ${activeCount} active` : "");
  }

  function renderHistoryItem(entry) {
    const audio = entry.audio || {};
    const ts = entry.timestamps || [];
    const tags = [audio.format, ...ts.map((t) => t.format)]
      .filter(Boolean)
      .map((f) => `<span class="tag ${f}">${f}</span>`)
      .join("");
    const when = formatDate(entry.created_at);
    const active = entry.id === state.selectedId ? " active" : "";
    return `
      <div class="hist-item${active}" data-id="${escapeHtml(entry.id)}" title="${escapeHtml(entry.text_preview || "")}">
        <div class="hist-top">
          <span class="hist-name">${escapeHtml(entry.base || audio.filename || "render")}</span>
          <span class="hist-dur">${formatDuration(entry.duration)}</span>
        </div>
        <div class="hist-sub">${when} · ${escapeHtml(entry.voice_label || "")}</div>
        <div class="hist-preview">${escapeHtml(entry.text_preview || "")}</div>
        <div class="hist-tags">${tags}</div>
        <button type="button" class="hist-del" data-delete="${escapeHtml(entry.id)}" title="Delete this render and its files">×</button>
      </div>`;
  }

  function renderJobItem(job, failed) {
    const pct = clamp(Number(job.progress) || 0, 0, 100);
    const cfg = job.config || {};
    const title = job.status === "error" ? "Failed job" : job.status === "cancelled" ? "Cancelled job" : `Job ${job.id}`;
    const barClass = failed ? (job.status === "error" ? " progress-bar error" : "") : "";
    const action = failed
      ? `<button type="button" class="hist-del hist-dismiss" data-dismiss="${escapeHtml(job.id)}" title="Dismiss">×</button>`
      : `<button type="button" class="hist-del hist-cancel" data-cancel="${escapeHtml(job.id)}" title="Cancel job">■</button>`;
    return `
      <div class="hist-item ${failed ? "failed" : "running"}" data-job="${escapeHtml(job.id)}" title="${escapeHtml(job.error || job.message || "")}">
        <div class="hist-top">
          <span class="hist-name">${escapeHtml(title)}</span>
          <span class="hist-dur">${failed ? (job.status === "error" ? "error" : "stopped") : Math.round(pct) + "%"}</span>
        </div>
        <div class="hist-sub">${escapeHtml(job.stage || "")} · ${escapeHtml(truncate(job.message || job.error || "", 70))}</div>
        <div class="hist-progress"><div class="progress slim"><div class="progress-bar${barClass}" style="width:${pct}%"></div></div></div>
        ${job.error ? `<div class="hist-preview">${escapeHtml(job.error)}</div>` : ""}
        ${action}
      </div>`;
  }

  async function onHistoryClick(e) {
    const deleteBtn = e.target.closest("[data-delete]");
    if (deleteBtn) {
      e.stopPropagation();
      await deleteRender(deleteBtn.dataset.delete);
      return;
    }
    const cancelBtn = e.target.closest("[data-cancel]");
    if (cancelBtn) {
      e.stopPropagation();
      try {
        await api(`/api/jobs/${cancelBtn.dataset.cancel}/cancel`, {});
        addLog("Cancellation requested", "warn");
      } catch (err) {
        toast("Could not cancel: " + err.message, "error");
      }
      return;
    }
    const dismissBtn = e.target.closest("[data-dismiss]");
    if (dismissBtn) {
      e.stopPropagation();
      state.jobs = state.jobs.filter((j) => j.id !== dismissBtn.dataset.dismiss);
      renderHistory();
      return;
    }

    const historyItem = e.target.closest(".hist-item[data-id]");
    if (historyItem) {
      const entry = state.history.find((h) => h.id === historyItem.dataset.id);
      if (entry) showResult(entry);
      return;
    }

    const jobItem = e.target.closest(".hist-item[data-job]");
    if (jobItem) {
      const job = state.jobs.find((j) => j.id === jobItem.dataset.job);
      if (job && (job.status === "error" || job.status === "cancelled")) {
        setRunError(job.error || job.message || "Job stopped");
      }
      $("#rightPanel").classList.remove("hidden");
      requestAnimationFrame(updateWires);
    }
  }

  async function deleteRender(id) {
    const entry = state.history.find((h) => h.id === id);
    if (!entry) return;
    if (!window.confirm(`Delete "${entry.base || entry.audio?.filename}" and its saved audio/timestamp files?`)) return;
    try {
      await api(`/api/history/${id}/delete`, {});
      addLog(`Deleted render ${entry.base || id}`, "warn");
      if (state.selectedId === id) {
        state.selectedId = null;
        showResult(null);
      }
      await refreshHistory();
      toast("Render deleted.", "ok");
    } catch (err) {
      toast("Could not delete: " + err.message, "error");
    }
  }

  /* ======================================================================
     Result rendering
     ====================================================================== */
  function showResult(result) {
    const box = $("#resultBox");
    if (!result) {
      box.innerHTML = `
        <div class="result-empty">
          <div class="empty-icon">
            <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>
          </div>
          No result yet. Generate a voiceover to see the player, files and download buttons here.
        </div>`;
      state.selectedId = null;
      renderHistory();
      return;
    }

    state.selectedId = result.id;
    const audio = result.audio || {};
    const ts = result.timestamps || [];
    const warnings = result.warnings || [];
    const preferred =
      ts.find((t) => t.format === "srt") ||
      ts.find((t) => t.format === "vtt") ||
      ts.find((t) => t.format === "txt") ||
      ts[0];

    const tsButtons = ts
      .map(
        (t) =>
          `<a class="btn small" href="${escapeHtml(t.url)}?download=1" download title="Download ${t.format.toUpperCase()}">${t.format.toUpperCase()} · ${formatBytes(t.bytes)}</a>`
      )
      .join("");

    const warningsHtml = warnings.length
      ? `<div class="warnings"><b>Notes</b><br>${warnings.map(escapeHtml).join("<br>")}</div>`
      : "";

    const delivery = result.delivery || {};
    const deliveryChips = [];
    if (delivery.scenario && delivery.scenario !== "custom" && delivery.scenario_label) {
      deliveryChips.push(`<span class="meta-chip">🎬 ${escapeHtml(delivery.scenario_label)}</span>`);
    }
    if (delivery.label) {
      deliveryChips.push(`<span class="meta-chip">🎭 ${escapeHtml(delivery.label)}</span>`);
    }
    if (delivery.humanize && Number(delivery.humanize_amount) > 0) {
      deliveryChips.push(`<span class="meta-chip">✨ Clean polish ${Math.round(Number(delivery.humanize_amount) * 100)}%</span>`);
    }
    if (Number(delivery.pitch_semitones)) {
      const p = Number(delivery.pitch_semitones);
      deliveryChips.push(`<span class="meta-chip">Pitch ${p > 0 ? "+" : ""}${p.toFixed(2)} st</span>`);
    }

    box.innerHTML = `
      <div class="result-card">
        <div class="result-title">
          <span>${escapeHtml(audio.filename || result.base || "render")}</span>
          <span class="badge">saved</span>
        </div>
        <audio controls preload="metadata" src="${escapeHtml(audio.url || "")}"></audio>
        <div class="result-meta">
          <span class="meta-chip">⏱ ${formatDuration(result.duration)}</span>
          <span class="meta-chip">🗣 ${escapeHtml(result.voice_label || "")}</span>
          ${deliveryChips.join("")}
          <span class="meta-chip">${escapeHtml(result.language?.label || "")}</span>
          <span class="meta-chip">${result.chunks || 0} chunk${(result.chunks || 0) === 1 ? "" : "s"}</span>
          <span class="meta-chip">${result.cues || 0} cue${(result.cues || 0) === 1 ? "" : "s"}</span>
          <span class="meta-chip">${result.words || 0} word${(result.words || 0) === 1 ? "" : "s"}</span>
          <span class="meta-chip">${result.speed?.toFixed(2) || "1.00"}×</span>
        </div>
        ${warningsHtml}
        <div class="dl-group">
          <div class="dl-label">Voice · outputs/voice</div>
          <div class="dl-row">
            <a class="btn small" href="${escapeHtml(audio.url || "")}?download=1" download title="Download audio">⬇ ${escapeHtml((audio.format || "").toUpperCase())} · ${formatBytes(audio.bytes)}</a>
          </div>
        </div>
        <div class="dl-group">
          <div class="dl-label">Timestamps · outputs/timestamps</div>
          <div class="dl-row">
            ${tsButtons}
            ${preferred ? `<button type="button" class="btn small ghost" id="btnCopyTs" title="Copy the first timestamp file">Copy ${preferred.format.toUpperCase()}</button>` : ""}
          </div>
        </div>
        <div class="result-path">saved: outputs/voice/${escapeHtml(audio.filename || "")}<br>timestamps: outputs/timestamps/${escapeHtml(result.base || "")}.{${escapeHtml(ts.map((t) => t.format).join(",") || "none")}}</div>
      </div>`;

    const copyBtn = $("#btnCopyTs");
    if (copyBtn && preferred) {
      copyBtn.addEventListener("click", () => copyTimestamp(preferred, copyBtn));
    }

    renderHistory();
  }

  async function copyTimestamp(ts, button) {
    const old = button.textContent;
    button.disabled = true;
    button.textContent = "Copying…";
    try {
      const res = await fetch(ts.url + "?t=" + Date.now());
      if (!res.ok) throw new Error("HTTP " + res.status);
      const text = await res.text();
      await copyText(text);
      button.textContent = "Copied ✓";
      toast(`${ts.format.toUpperCase()} copied to clipboard.`, "ok");
      setTimeout(() => { button.textContent = old; button.disabled = false; }, 1400);
    } catch (err) {
      button.textContent = old;
      button.disabled = false;
      toast("Could not copy: " + err.message, "error");
    }
  }

  async function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }

  async function openFolder(kind) {
    try {
      await api("/api/open-folder", { kind });
      addLog(`Opened ${kind === "voice" ? "voice" : "timestamps"} output folder`, "info");
      toast("Opened output folder in your file manager.", "ok");
    } catch (err) {
      toast("Could not open folder: " + err.message, "error");
    }
  }

  /* ======================================================================
     Event log / toast
     ====================================================================== */
  function addLog(message, type = "info", jobTime = null) {
    const log = $("#eventLog");
    const empty = log.querySelector(".log-empty");
    if (empty) empty.remove();

    const line = document.createElement("div");
    line.className = "log-line";
    const time =
      jobTime != null
        ? `+${Number(jobTime).toFixed(1)}s`
        : new Date().toLocaleTimeString([], { hour12: false });
    line.innerHTML = `<span class="log-time">${escapeHtml(time)}</span><span class="log-msg ${type}">${escapeHtml(message)}</span>`;
    log.appendChild(line);
    while (log.children.length > 200) log.removeChild(log.firstChild);
    log.scrollTop = log.scrollHeight;
  }

  function clearLog() {
    $("#eventLog").innerHTML = `<div class="log-empty">Events will appear here…</div>`;
  }

  function toast(message, type = "") {
    const el = $("#toast");
    el.textContent = message;
    el.className = "toast show " + type;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      el.className = "toast " + type;
    }, 4000);
  }

  /* ======================================================================
     Canvas pan / zoom / wires
     ====================================================================== */
  const view = { x: 0, y: 0, scale: 1 };
  const wirePaths = [];

  function applyView() {
    $("#world").style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.scale})`;
    $("#zoomLabel").textContent = Math.round(view.scale * 100) + "%";
    updateWires();
  }

  function zoomAt(px, py, nextScale) {
    const scale = clamp(nextScale, 0.3, 1.8);
    const wx = (px - view.x) / view.scale;
    const wy = (py - view.y) / view.scale;
    view.scale = scale;
    view.x = px - wx * scale;
    view.y = py - wy * scale;
    applyView();
  }

  function zoomAtCenter(factor) {
    const wrap = $("#canvasWrap");
    zoomAt(wrap.clientWidth / 2, wrap.clientHeight / 2, view.scale * factor);
  }

  function fitView() {
    const wrap = $("#canvasWrap");
    const nodes = $$(".node");
    if (!nodes.length) return;
    const minX = Math.min(...nodes.map((n) => n.offsetLeft));
    const minY = Math.min(...nodes.map((n) => n.offsetTop));
    const maxX = Math.max(...nodes.map((n) => n.offsetLeft + n.offsetWidth));
    const maxY = Math.max(...nodes.map((n) => n.offsetTop + n.offsetHeight));
    const bw = maxX - minX;
    const bh = maxY - minY;
    const pad = 34;
    const cw = wrap.clientWidth;
    const ch = wrap.clientHeight;
    let scale = Math.min((cw - pad * 2) / bw, (ch - pad * 2) / bh, 1.15);
    scale = clamp(scale, 0.3, 1.3);
    view.scale = scale;
    view.x = (cw - bw * scale) / 2 - minX * scale;
    view.y = (ch - bh * scale) / 2 - minY * scale;
    applyView();
  }

  function bindCanvas() {
    const wrap = $("#canvasWrap");
    let pan = null;

    wrap.addEventListener("pointerdown", (e) => {
      if (e.target.closest(".node")) return;
      if (e.target.closest("button, a, input, select, textarea")) return;
      if (e.button !== 0 && e.button !== 1) return;
      pan = { id: e.pointerId, sx: e.clientX, sy: e.clientY, vx: view.x, vy: view.y };
      wrap.classList.add("panning");
      try { wrap.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
    });

    wrap.addEventListener("pointermove", (e) => {
      if (!pan || e.pointerId !== pan.id) return;
      view.x = pan.vx + (e.clientX - pan.sx);
      view.y = pan.vy + (e.clientY - pan.sy);
      applyView();
    });

    const stopPan = (e) => {
      if (!pan || e.pointerId !== pan.id) return;
      pan = null;
      wrap.classList.remove("panning");
      try { wrap.releasePointerCapture(e.pointerId); } catch (_) { /* ignore */ }
    };
    wrap.addEventListener("pointerup", stopPan);
    wrap.addEventListener("pointercancel", stopPan);

    wrap.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        const rect = wrap.getBoundingClientRect();
        const px = e.clientX - rect.left;
        const py = e.clientY - rect.top;
        const factor = Math.exp(-e.deltaY * 0.0012);
        zoomAt(px, py, view.scale * factor);
      },
      { passive: false }
    );
  }

  function bindNodeDrag() {
    $$(".node-head").forEach((head) => {
      head.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        if (e.target.closest("button, a, input, select, textarea")) return;
        e.stopPropagation();
        const node = head.closest(".node");
        const sx = e.clientX;
        const sy = e.clientY;
        const ox = parseFloat(node.style.left) || 0;
        const oy = parseFloat(node.style.top) || 0;
        node.classList.add("dragging");
        node.style.zIndex = String(++zTop);
        try { head.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }

        const onMove = (ev) => {
          if (ev.pointerId !== e.pointerId) return;
          node.style.left = ox + (ev.clientX - sx) / view.scale + "px";
          node.style.top = oy + (ev.clientY - sy) / view.scale + "px";
          updateWires();
        };
        const onUp = (ev) => {
          if (ev.pointerId !== e.pointerId) return;
          head.removeEventListener("pointermove", onMove);
          head.removeEventListener("pointerup", onUp);
          head.removeEventListener("pointercancel", onUp);
          node.classList.remove("dragging");
          scheduleSave();
        };
        head.addEventListener("pointermove", onMove);
        head.addEventListener("pointerup", onUp);
        head.addEventListener("pointercancel", onUp);
      });
    });
  }

  function socketPos(el) {
    const worldRect = $("#world").getBoundingClientRect();
    const r = el.getBoundingClientRect();
    return [
      (r.left + r.width / 2 - worldRect.left) / view.scale,
      (r.top + r.height / 2 - worldRect.top) / view.scale,
    ];
  }

  function updateWires() {
    const svg = $("#wires");
    CONNECTIONS.forEach((conn, index) => {
      const a = document.getElementById(conn.from);
      const b = document.getElementById(conn.to);
      if (!a || !b) return;
      const [x1, y1] = socketPos(a);
      const [x2, y2] = socketPos(b);
      const dx = Math.max(55, Math.abs(x2 - x1) * 0.45);
      const d = `M ${x1.toFixed(2)} ${y1.toFixed(2)} C ${(x1 + dx).toFixed(2)} ${y1.toFixed(2)}, ${(x2 - dx).toFixed(2)} ${y2.toFixed(2)}, ${x2.toFixed(2)} ${y2.toFixed(2)}`;
      let path = wirePaths[index];
      if (!path) {
        path = document.createElementNS("http://www.w3.org/2000/svg", "path");
        path.setAttribute("class", "wire");
        path.setAttribute("stroke", conn.color);
        svg.appendChild(path);
        wirePaths[index] = path;
      }
      path.setAttribute("d", d);
    });
  }

  /* ======================================================================
     Helpers
     ====================================================================== */
  async function api(path, body) {
    const init =
      body === undefined
        ? { headers: { Accept: "application/json" } }
        : {
            method: "POST",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify(body),
          };
    const res = await fetch(path, init);
    let data = null;
    try {
      data = await res.json();
    } catch (_) {
      data = null;
    }
    if (!res.ok || (data && data.ok === false)) {
      throw new Error((data && data.error) || `Request failed (HTTP ${res.status})`);
    }
    return data || {};
  }

  function formatDuration(seconds) {
    const s = Number(seconds);
    if (!Number.isFinite(s) || s < 0) return "—";
    if (s < 60) return s.toFixed(2) + "s";
    const m = Math.floor(s / 60);
    const rest = s % 60;
    return `${m}m ${rest.toFixed(1).padStart(4, "0")}s`;
  }

  function formatElapsed(seconds) {
    const s = Number(seconds);
    if (!Number.isFinite(s) || s < 0) return "—";
    if (s < 60) return s.toFixed(1) + "s";
    const m = Math.floor(s / 60);
    return `${m}m ${Math.floor(s % 60).toString().padStart(2, "0")}s`;
  }

  function formatBytes(bytes) {
    const b = Number(bytes);
    if (!Number.isFinite(b) || b <= 0) return "0 B";
    if (b < 1024) return b + " B";
    if (b < 1024 * 1024) return (b / 1024).toFixed(1) + " KB";
    return (b / (1024 * 1024)).toFixed(1) + " MB";
  }

  function formatDate(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  function truncate(text, max) {
    const s = String(text || "");
    return s.length <= max ? s : s.slice(0, max - 1).trimEnd() + "…";
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (c) => {
      switch (c) {
        case "&": return "&amp;";
        case "<": return "&lt;";
        case ">": return "&gt;";
        case '"': return "&quot;";
        case "'": return "&#39;";
        default: return c;
      }
    });
  }
})();
