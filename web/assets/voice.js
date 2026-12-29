/* Riley voice page: animated avatar, hands-free voice with acoustic barge-in,
   sentence-pipelined TTS, CF-APC adaptive prosody, live research telemetry HUD. */
(() => {
  const R = window.Riley;
  const $ = id => document.getElementById(id);
  const stage = $("stage"), subtitle = $("subtitle"), stateLabel = $("stateLabel"), micBtn = $("micBtn"), micHint = $("micHint");
  const msgs = $("msgs"), typing = $("typing"), input = $("chatInput"), composer = $("composer");
  const soundBtn = $("soundBtn"), stopBtn = $("stopBtn"), newBtn = $("newBtn"), avatar = $("avatar");
  const mouthEl = $("mouth"), smileEl = $("smile"), eyesEl = $("eyes"), eqBars = [...document.querySelectorAll("#eq span")];
  const hudBtn = $("hudBtn"), telemetryHud = $("telemetryHud");
  const hudLatency = $("hudLatency"), hudCfi = $("hudCfi"), hudCfiPill = $("hudCfiPill");
  const hudProsody = $("hudProsody"), hudLang = $("hudLang");
  const hudFastPill = $("hudFastPill"), hudFastTrack = $("hudFastTrack");
  const hudTtfaPill = $("hudTtfaPill"), hudTtfa = $("hudTtfa");

  let sid = null, starting = null, busy = false, voiceMode = false, speakOn = true;
  let state = "idle", greeting = "", userTurns = 0, idleRetries = 0;
  let ttsServerOk = true, preferRecorder = false;
  let speaking = false, speakToken = 0, currentAudio = null, speechAbort = null, endPlayback = null;
  let audioCtx = null, analyser = null, useAnalyser = false, level = 0, mouthRAF = 0;
  let recog = null, listening = false, stopRecorder = null, discardListen = false;
  let currentVoiceProfile = { mode: "conversational", speech_rate: 1.0, pitch: 1.02, pause_ms: 150, cfi: 0.0 };
  let totalFastTrackSaved = 0;

  // Hands-free acoustic barge-in monitor state
  let bargeStream = null, bargeTimer = null, bargeSource = null, bargeActive = false;

  /* ---------------- UI & Research Telemetry HUD helpers ---------------- */
  const LABELS = { idle: "Ready", listening: "Listening…", thinking: "Thinking…", speaking: "Speaking" };
  function setState(s) {
    state = s;
    stage.dataset.state = s;
    stateLabel.textContent = LABELS[s] || s;
    stopBtn.style.display = s === "speaking" ? "grid" : "none";
    updateMic();
  }
  function setSubtitle(t) { subtitle.textContent = t; }
  function updateMic() {
    micBtn.classList.toggle("live", voiceMode);
    micBtn.setAttribute("aria-label", voiceMode ? "Stop hands-free voice" : "Start hands-free voice");
    if (voiceMode) micHint.textContent = state === "speaking" ? "Speak anytime or tap to interrupt Riley" : "Voice is on – tap to stop";
    else micHint.textContent = "Tap to talk";
  }

  function updateHud(telemetry, voiceProfile) {
    if (voiceProfile) currentVoiceProfile = voiceProfile;
    const vp = currentVoiceProfile || {};
    const t = telemetry || {};
    if (hudLatency && t.turn_latency_ms != null) {
      const retStr = t.retrieval_latency_ms != null ? ` (geo ${Math.round(t.retrieval_latency_ms)} ms)` : "";
      hudLatency.textContent = `${Math.round(t.turn_latency_ms)} ms${retStr}`;
    }
    const cfiVal = typeof t.cfi === "number" ? t.cfi : (typeof vp.cfi === "number" ? vp.cfi : 0);
    if (hudCfi) hudCfi.textContent = cfiVal.toFixed(2);
    if (hudCfiPill) {
      hudCfiPill.classList.remove("good", "warn", "bad");
      hudCfiPill.classList.add(cfiVal >= 0.45 ? "bad" : cfiVal >= 0.2 ? "warn" : "good");
    }
    if (hudProsody) {
      const rate = Number(vp.speech_rate || 1.0).toFixed(2);
      const mode = String(vp.mode || "conversational").replace(/_/g, " ");
      hudProsody.textContent = `${mode} · ${rate}×`;
    }
    if (hudLang && t.language_mode) {
      hudLang.textContent = String(t.language_mode).replace(/_/g, " ");
    }
    if (t.fast_track_turns_saved > 0) {
      totalFastTrackSaved += Number(t.fast_track_turns_saved);
    }
    if (hudFastPill && hudFastTrack && totalFastTrackSaved > 0) {
      hudFastPill.style.display = "inline-flex";
      hudFastTrack.textContent = `${totalFastTrackSaved} turn${totalFastTrackSaved === 1 ? "" : "s"} saved`;
    }
  }

  function postClientTelemetry(payload) {
    if (!sid) return;
    fetch("/api/telemetry/client", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sid, ...payload }),
    })
      .then(r => r.ok ? r.json() : null)
      .then(j => {
        if (j && typeof j.cfi === "number") updateHud({ cfi: j.cfi }, null);
      })
      .catch(() => {});
  }

  function addMsg(role, text) {
    const row = document.createElement("div");
    row.className = "msg " + role;
    const b = document.createElement("div");
    b.className = "bubble";
    b.textContent = text;
    row.appendChild(b);
    msgs.appendChild(row);
    msgs.scrollTop = msgs.scrollHeight;
  }

  const STRAT_LABELS = {
    cache_hit: "Geo-Cache Hit",
    disk_cache_hit: "Persistent Geo-Cache",
    overpass_primary: "Overpass Primary",
    hedged_nominatim_race: "Hedged Nominatim Race",
    circuit_breaker_nominatim: "Circuit-Breaker Fast Path",
    fallback_nominatim: "Nominatim Fallback",
    csv_memory_index: "In-Memory CSV Index",
    csv_local_index: "In-Memory CSV Index",
    in_memory_csv_index: "In-Memory CSV Index",
    supabase_csv_table: "Supabase CSV",
  };

  /* ---- result cards: real listings, flight links, saved booking (all text via textContent, links validated) ---- */
  function el(tag, cls, text) { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
  function link(label, url, cls) { const u = R.safeUrl(url); if (!u) return null; const a = el("a", "mini " + (cls || ""), label); a.href = u; a.target = "_blank"; a.rel = "noopener"; return a; }
  function addCards(cards) {
    (cards || []).forEach(c => {
      const row = el("div", "msg riley cards"), box = el("div", "cardbox");
      const headRow = el("div", "card-head-row");
      headRow.appendChild(el("h4", "", c.title || "Results"));
      if (c.retrieval_strategy) {
        const stratText = (STRAT_LABELS[c.retrieval_strategy] || c.retrieval_strategy.replace(/_/g, " ")) +
          (c.retrieval_latency_ms != null ? ` · ${Math.round(c.retrieval_latency_ms)} ms` : "");
        headRow.appendChild(el("span", "strat-pill", stratText));
      }
      box.appendChild(headRow);
      if (c.note) box.appendChild(el("p", "note", c.note));
      if (c.type === "providers") {
        (c.items || []).forEach(p => {
          const pc = el("div", "pcard");
          const pHead = el("div", "pcard-head");
          pHead.appendChild(el("b", "", p.name));
          if (p.ranking_score != null) {
            pHead.appendChild(el("span", "score-pill", "MCPR " + Number(p.ranking_score).toFixed(2)));
          }
          pc.appendChild(pHead);
          const meta = [p.distance_km != null ? p.distance_km + " km away" : "", p.address || p.location || "", p.rating != null ? "Rating: " + p.rating + "/5" : "", p.price != null ? "Sample estimate: ₹" + Number(p.price).toLocaleString("en-IN") + " / night" : "", p.suggested_room || "", p.opening_hours ? "Hours: " + p.opening_hours : ""].filter(Boolean).join(" · ");
          if (meta) pc.appendChild(el("div", "meta", meta));
          const acts = el("div", "acts");
          if (p.phone) { const t = el("a", "mini", "📞 " + p.phone); t.href = "tel:" + String(p.phone).replace(/[^+\d]/g, ""); acts.appendChild(t); }
          [link("Map", p.google_maps_url || p.maps_url), link("Directions", p.directions_url), link("Website", p.website)].forEach(a => a && acts.appendChild(a));
          const pick = el("button", "mini primary", "Choose this one"); pick.type = "button";
          pick.onclick = () => sendMessage("I choose " + p.name); acts.appendChild(pick);
          pc.appendChild(acts); box.appendChild(pc);
        });
      } else if (c.type === "flights") {
        const acts = el("div", "acts"); (c.links || []).forEach(l => { const a = link(l.label + " ↗", l.url, "primary"); if (a) acts.appendChild(a); }); box.appendChild(acts);
      } else if (c.type === "booking") {
        R.notifyBookingsChanged(c.booking_id);
        box.appendChild(el("div", "meta", R.fmtDate(c.start_at) + (c.end_at ? " → " + R.fmtDate(c.end_at) : "")));
        const acts = el("div", "acts");
        const g = R.gcalUrl({ title: "[Riley] " + c.title, start: c.start_at, end: c.end_at, details: c.summary || "" });
        if (g) { const a = link("+ Google Calendar", g, "primary"); if (a) acts.appendChild(a); }
        const ics = el("a", "mini", "Download .ics"); ics.href = R.safeUrl(c.ics_url) || "#"; acts.appendChild(ics);
        const all = el("a", "mini", "Open in calendar"); all.href = "/bookings" + (c.booking_id ? "?id=" + encodeURIComponent(c.booking_id) : ""); acts.appendChild(all);
        if (c.booking_id) {
          const recBtn = el("button", "mini", "Transcript + summary"); recBtn.type = "button";
          recBtn.onclick = () => openBookingRecordDrawer(c.booking_id, c.title);
          acts.appendChild(recBtn);
        }
        box.appendChild(acts);
        if (c.calendar_saved) box.insertBefore(el("p", "note", "✓ Saved to Riley's calendar" + (c.summary_saved ? " with call summary and transcript." : ".")), acts);
        if (c.summary) box.appendChild(el("p", "note", "Summary: " + c.summary));
      }
      row.appendChild(box); msgs.appendChild(row);
    });
    msgs.scrollTop = msgs.scrollHeight;
  }

  async function openBookingRecordDrawer(bookingId, fallbackTitle) {
    const body = R.openDrawer(fallbackTitle || "Booking record", '<div class="loading">Loading booking record…</div>');
    try {
      const rec = await R.api("/bookings/" + encodeURIComponent(bookingId) + "/record");
      const b = rec.booking || {};
      const det = (b.details && typeof b.details === "object") ? b.details : {};
      const summaryText = rec.booking_summary || rec.call_summary || "";
      const turns = (rec.transcript || []).filter(m => m.content && m.role !== "tool").map(m => {
        const role = m.role === "assistant" ? "assistant" : "user";
        return `<div class="bubble-row ${role}"><div class="bubble">${R.esc(m.content)}</div></div>`;
      }).join("") || '<p class="muted">No transcript turns saved.</p>';
      body.innerHTML =
        `<div class="detail-grid">
          <div class="detail-box"><small>Status</small><b>${R.esc(b.status === "cancelled" ? "Cancelled" : "Demo Confirmed (Simulated)")}</b></div>
          <div class="detail-box"><small>Booking ID</small><b>${R.esc(String(b.id || "").slice(0, 12))}</b></div>
          <div class="detail-box"><small>Customer</small><b>${R.esc(b.customer_name || "—")}${b.customer_phone ? " · " + R.esc(b.customer_phone) : ""}</b></div>
          <div class="detail-box"><small>When</small><b>${R.esc(R.fmtDate(b.start_at))}${b.end_at ? " → " + R.esc(R.fmtDate(b.end_at)) : ""}</b></div>
        </div>` +
        (det.address ? `<div class="kv" style="margin-bottom:12px"><span>Location</span><b>${R.esc(det.address)}</b></div>` : "") +
        (summaryText ? `<h4 style="margin:0 0 8px">Call &amp; Booking Summary</h4><div class="summary-box">${R.esc(R.prettySummary(summaryText))}</div>` : "") +
        `<div class="item-actions" style="margin-bottom:18px;flex-wrap:wrap">
          <a class="btn btn-primary btn-sm" href="/bookings?id=${encodeURIComponent(bookingId)}">Manage in Calendar</a>
          <a class="btn btn-soft btn-sm" href="/api/bookings/${encodeURIComponent(bookingId)}/ics" download>Download .ics</a>
        </div>
        <h4 style="margin:0 0 8px">Transcript</h4>${turns}`;
    } catch (e) {
      body.innerHTML = `<div class="empty err"><strong>Could not load record</strong>${R.esc(e.message)}</div>`;
    }
  }
  function showTyping(on) { typing.classList.toggle("show", on); if (on) msgs.scrollTop = msgs.scrollHeight; }

  /* ---------------- avatar animation ---------------- */
  function setMouth(l) {
    const open = l > 0.07;
    mouthEl.setAttribute("opacity", open ? "1" : "0");
    smileEl.setAttribute("opacity", open ? "0" : "1");
    mouthEl.setAttribute("ry", (3 + 21 * l).toFixed(1));
    mouthEl.setAttribute("rx", (13 + 9 * l).toFixed(1));
  }
  function mouthLoop(t) {
    let target;
    if (useAnalyser && analyser) {
      const buf = new Uint8Array(analyser.fftSize);
      analyser.getByteTimeDomainData(buf);
      let sum = 0;
      for (let i = 0; i < buf.length; i++) { const v = (buf[i] - 128) / 128; sum += v * v; }
      target = Math.min(1, Math.sqrt(sum / buf.length) * 5.5);
    } else {
      target = 0.25 + 0.6 * Math.abs(Math.sin(t / 95)) * (0.55 + 0.45 * Math.random());
    }
    level += (target - level) * 0.45;
    setMouth(level);
    mouthRAF = requestAnimationFrame(mouthLoop);
  }
  function startMouth() { cancelAnimationFrame(mouthRAF); mouthRAF = requestAnimationFrame(mouthLoop); }
  function stopMouth() { cancelAnimationFrame(mouthRAF); level = 0; setMouth(0); }

  // equalizer bars under the mic (speaking = follows voice, listening = gentle motion)
  setInterval(() => {
    eqBars.forEach((bar, i) => {
      let h = 6;
      if (state === "speaking") h = 6 + level * 22 * (0.5 + Math.random() * 0.8);
      else if (state === "listening") h = 6 + 10 * (0.3 + Math.random() * 0.7) * (i % 2 ? 1 : 0.7);
      bar.style.height = h.toFixed(0) + "px";
    });
  }, 110);

  // eyes follow the cursor a little
  document.addEventListener("mousemove", e => {
    const r = avatar.getBoundingClientRect();
    const dx = (e.clientX - (r.left + r.width / 2)) / window.innerWidth;
    const dy = (e.clientY - (r.top + r.height / 2)) / window.innerHeight;
    eyesEl.style.transform = `translate(${(dx * 22).toFixed(1)}px, ${(dy * 14).toFixed(1)}px)`;
  });

  /* ---------------- session + chat ---------------- */
  async function ensureSession() {
    if (sid) return sid;
    if (starting) return starting;
    starting = R.api("/session", { method: "POST", body: "{}" })
      .then(j => {
        sid = j.session_id;
        greeting = j.reply || "Hello, I'm Riley. How can I help you today?";
        if (j.voice_profile) updateHud(null, j.voice_profile);
        if (!msgs.children.length) { addMsg("riley", greeting); setSubtitle(greeting); }
        return sid;
      })
      .catch(e => { addMsg("system", "Could not start Riley: " + e.message + " — check the terminal running uvicorn (database / .env settings)."); return null; })
      .finally(() => { starting = null; });
    return starting;
  }

  async function sendMessage(text) {
    text = (text || "").trim();
    if (!text || busy) return;
    interrupt();
    abortListening();
    busy = true;
    userTurns++; idleRetries = 0;
    addMsg("user", text);
    setSubtitle("You: " + text);
    setState("thinking");
    showTyping(true);
    let reply = null, spoken = null, ended = false, cards = [], voiceProfile = null, telemetry = null;
    try {
      for (let attempt = 0; attempt < 2 && reply === null; attempt++) {
        if (!(await ensureSession())) break;
        try {
          const j = await R.api("/chat", { method: "POST", body: JSON.stringify({ session_id: sid, message: text }) });
          reply = j.reply || "";
          spoken = j.spoken_text || reply;
          ended = !!j.ended;
          cards = j.cards || [];
          voiceProfile = j.voice_profile || null;
          telemetry = j.telemetry || null;
        } catch (e) {
          if (/session not found/i.test(e.message) && attempt === 0) { sid = null; continue; }
          throw e;
        }
      }
    } catch (e) {
      addMsg("system", e.message + (/Agent request failed/.test(e.message) ? " — is Ollama running? (ollama serve)" : ""));
    }
    showTyping(false);
    busy = false;
    if (reply) {
      updateHud(telemetry, voiceProfile);
      addMsg("riley", reply);
      addCards(cards);
      if (ended) { sid = null; voiceMode = false; }
      if (speakOn) await speak(spoken || reply, voiceProfile || currentVoiceProfile);
      else setSubtitle(spoken || reply);
    } else if (!reply && state === "thinking") {
      setSubtitle("Something went wrong — please try again.");
    }
    if (state !== "listening") setState("idle");
    if (voiceMode && !busy && !speaking) startListening();
  }

  /* ---------------- Hands-Free Acoustic Barge-In Monitor ---------------- */
  async function startBargeInMonitor(token) {
    if (!voiceMode || bargeActive || !(navigator.mediaDevices && navigator.mediaDevices.getUserMedia)) return;
    bargeActive = true;
    try {
      bargeStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      if (!speaking || token !== speakToken) { stopBargeInMonitor(); return; }
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
      if (audioCtx.state === "suspended") audioCtx.resume();
      bargeSource = audioCtx.createMediaStreamSource(bargeStream);
      const an = audioCtx.createAnalyser();
      an.fftSize = 512;
      bargeSource.connect(an);
      const buf = new Uint8Array(an.fftSize);
      const startedAt = performance.now();
      let voiceOnsetAt = 0;

      bargeTimer = setInterval(() => {
        if (!speaking || token !== speakToken || !voiceMode) { stopBargeInMonitor(); return; }
        // Ignore the first 350ms to avoid speaker/mic click false positives
        if (performance.now() - startedAt < 350) return;
        an.getByteTimeDomainData(buf);
        let s = 0;
        for (let i = 0; i < buf.length; i++) { const v = (buf[i] - 128) / 128; s += v * v; }
        const rms = Math.sqrt(s / buf.length);
        const now = performance.now();
        if (rms > 0.085) {
          if (!voiceOnsetAt) voiceOnsetAt = now;
          if (now - voiceOnsetAt >= 220) {
            const cutStart = performance.now();
            stopBargeInMonitor();
            interrupt();
            const cutMs = Math.round((performance.now() - cutStart) * 100) / 100;
            setSubtitle("Heard you — listening…");
            postClientTelemetry({
              event_type: "barge_in",
              barge_in_cut_ms: cutMs,
              speech_rate: currentVoiceProfile?.speech_rate,
              prosody_mode: currentVoiceProfile?.mode,
            });
            if (voiceMode && !busy) startListening();
          }
        } else {
          voiceOnsetAt = 0;
        }
      }, 60);
    } catch (_) {
      stopBargeInMonitor();
    }
  }

  function stopBargeInMonitor() {
    bargeActive = false;
    if (bargeTimer) { clearInterval(bargeTimer); bargeTimer = null; }
    if (bargeSource) { try { bargeSource.disconnect(); } catch (_) {} bargeSource = null; }
    if (bargeStream) { try { bargeStream.getTracks().forEach(t => t.stop()); } catch (_) {} bargeStream = null; }
  }

  /* ---------------- speaking (Sentence-Pipelined Piper via /api/speech → CF-APC browser voice) ---------------- */
  function hookAnalyser(audio) {
    try {
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
      if (audioCtx.state === "suspended") audioCtx.resume();
      const src = audioCtx.createMediaElementSource(audio);
      analyser = audioCtx.createAnalyser(); analyser.fftSize = 512;
      src.connect(analyser); analyser.connect(audioCtx.destination);
      useAnalyser = true;
    } catch (_) { useAnalyser = false; }
  }

  function sentenceChunks(text, firstMax = 115, nextMax = 175) {
    const parts = text.replace(/\s+/g, " ").match(/[^.!?]+[.!?]*\s*/g) || [text];
    const out = []; let cur = "";
    for (const p of parts) {
      const limit = out.length === 0 ? firstMax : nextMax;
      if ((cur + p).length > limit && cur) { out.push(cur.trim()); cur = p; }
      else cur += p;
    }
    if (cur.trim()) out.push(cur.trim());
    return out.length ? out : [text];
  }

  function reportTtfa(tSpeakStart, profile) {
    const ttfa = Math.round((performance.now() - tSpeakStart) * 10) / 10;
    if (hudTtfaPill && hudTtfa) {
      hudTtfaPill.style.display = "inline-flex";
      hudTtfa.textContent = `${Math.round(ttfa)} ms`;
    }
    postClientTelemetry({
      event_type: "ttfa",
      ttfa_ms: ttfa,
      speech_rate: profile?.speech_rate,
      prosody_mode: profile?.mode,
    });
  }

  async function playServerTTS(text, token, profile, tSpeakStart) {
    const chunks = sentenceChunks(text, 115, 175);
    const rate = Math.max(0.75, Math.min(1.35, Number(profile?.speech_rate || 1.0)));
    const pauseMs = Math.max(0, Math.min(500, Number(profile?.pause_ms || 120)));
    const ctl = new AbortController();
    speechAbort = ctl;

    const fetchChunk = chunkText =>
      fetch("/api/speech", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: chunkText }),
        signal: ctl.signal,
      }).then(res => {
        if (!res.ok) throw new Error("tts_http_" + res.status);
        return res.blob();
      });

    try {
      let nextPromise = fetchChunk(chunks[0]);
      let firstReported = false;
      for (let i = 0; i < chunks.length; i++) {
        if (token !== speakToken) return true;
        const blob = await nextPromise;
        // Prefetch sentence i+1 in parallel while sentence i plays
        if (i + 1 < chunks.length && token === speakToken) {
          nextPromise = fetchChunk(chunks[i + 1]);
        }
        if (token !== speakToken) return true;
        const url = URL.createObjectURL(blob);
        const audio = new Audio(url);
        audio.playbackRate = rate;
        currentAudio = audio;
        hookAnalyser(audio);
        await new Promise((resolve, reject) => {
          endPlayback = resolve;
          audio.onplaying = () => {
            if (!firstReported) { firstReported = true; reportTtfa(tSpeakStart, profile); }
          };
          audio.onended = resolve;
          audio.onerror = () => reject(new Error("decode"));
          audio.play().catch(reject);
        });
        URL.revokeObjectURL(url);
        if (i + 1 < chunks.length && pauseMs > 0 && token === speakToken) {
          await new Promise(r => setTimeout(r, pauseMs));
        }
      }
      return true;
    } catch (e) {
      if (e.name === "AbortError" || token !== speakToken) return true;
      ttsServerOk = false;
      return false;
    } finally {
      currentAudio = null; endPlayback = null;
      if (speechAbort === ctl) speechAbort = null;
    }
  }

  let voiceCache = null;
  function pickVoice() {
    if (!("speechSynthesis" in window)) return null;
    const vs = speechSynthesis.getVoices();
    if (!vs.length) return null;
    voiceCache = voiceCache && vs.includes(voiceCache) ? voiceCache :
      vs.find(v => /en[-_]IN/i.test(v.lang)) ||
      vs.find(v => /^en/i.test(v.lang) && /google|natural|samantha|aria|zira|female/i.test(v.name)) ||
      vs.find(v => /^en/i.test(v.lang)) || vs[0];
    return voiceCache;
  }
  if ("speechSynthesis" in window) speechSynthesis.onvoiceschanged = pickVoice;

  async function browserTTS(text, token, profile, tSpeakStart) {
    if (!("speechSynthesis" in window)) { addMsg("system", "This browser has no voice output. Use Chrome or Edge."); return; }
    useAnalyser = false;
    speechSynthesis.cancel();
    const rate = Math.max(0.75, Math.min(1.35, Number(profile?.speech_rate || 1.0)));
    const pitch = Math.max(0.85, Math.min(1.2, Number(profile?.pitch || 1.03)));
    const pauseMs = Math.max(0, Math.min(450, Number(profile?.pause_ms || 120)));
    const chunks = sentenceChunks(text, 125, 175);
    let firstReported = false;
    for (let i = 0; i < chunks.length; i++) {
      if (token !== speakToken) return;
      const chunk = chunks[i];
      const ok = await new Promise(resolve => {
        const u = new SpeechSynthesisUtterance(chunk);
        const v = pickVoice(); if (v) { u.voice = v; u.lang = v.lang; } else u.lang = "en-IN";
        u.rate = rate; u.pitch = pitch;
        let started = false;
        const guard = setTimeout(() => { if (!started) { speechSynthesis.cancel(); resolve(false); } }, 4000);
        u.onstart = () => {
          started = true; clearTimeout(guard);
          if (!firstReported) { firstReported = true; reportTtfa(tSpeakStart, profile); }
        };
        u.onend = () => { clearTimeout(guard); resolve(true); };
        u.onerror = () => { clearTimeout(guard); resolve(true); };
        endPlayback = () => { clearTimeout(guard); resolve(true); };
        speechSynthesis.speak(u);
      });
      if (!ok) { addMsg("system", "Your browser could not play voice output. Check that your computer volume is on and that the browser has a speech voice installed."); return; }
      if (i + 1 < chunks.length && pauseMs > 0 && token === speakToken) {
        await new Promise(r => setTimeout(r, pauseMs));
      }
    }
  }

  async function speak(text, profile) {
    const token = ++speakToken;
    const tSpeakStart = performance.now();
    const activeProfile = profile || currentVoiceProfile;
    speaking = true;
    setState("speaking");
    setSubtitle(text);
    useAnalyser = false;
    startMouth();
    if (voiceMode) startBargeInMonitor(token);
    try {
      let played = false;
      if (ttsServerOk) played = await playServerTTS(text, token, activeProfile, tSpeakStart);
      if (!played && token === speakToken) await browserTTS(text, token, activeProfile, tSpeakStart);
    } finally {
      stopBargeInMonitor();
      if (token === speakToken) { speaking = false; stopMouth(); if (state === "speaking") setState("idle"); }
    }
  }

  function interrupt() {
    speakToken++;
    stopBargeInMonitor();
    if (speechAbort) { try { speechAbort.abort(); } catch (_) {} }
    if (currentAudio) { try { currentAudio.pause(); } catch (_) {} }
    if ("speechSynthesis" in window) speechSynthesis.cancel();
    if (endPlayback) { try { endPlayback(); } catch (_) {} }
    speaking = false; stopMouth();
    if (state === "speaking") setState("idle");
  }

  /* ---------------- listening ---------------- */
  function noSpeechHandling() {
    listening = false;
    if (voiceMode && !busy && !speaking) {
      idleRetries++;
      if (idleRetries < 3) { startListening(); return; }
      voiceMode = false; R.toast("Voice paused – tap the mic to continue");
    }
    if (!busy && !speaking) setState("idle");
    updateMic();
  }

  function listenSR(SR) {
    const rec = new SR(); recog = rec;
    rec.lang = "en-IN"; rec.interimResults = true; rec.continuous = false; rec.maxAlternatives = 1;
    let finalText = "", lastErr = "";
    rec.onstart = () => { listening = true; setState("listening"); setSubtitle("Listening… speak now"); };
    rec.onresult = e => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i];
        if (r.isFinal) finalText += r[0].transcript; else interim += r[0].transcript;
      }
      if (interim) setSubtitle("“" + interim + "”");
    };
    rec.onerror = e => {
      lastErr = e.error;
      if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        voiceMode = false; addMsg("system", "Microphone is blocked. Click the lock icon in the address bar, allow the microphone, then tap the mic again.");
      } else if (e.error === "network" || e.error === "language-not-supported") {
        preferRecorder = true;
        R.toast("Switching to Riley's local speech recognition…");
      }
    };
    rec.onend = () => {
      listening = false; recog = null;
      if (discardListen) { discardListen = false; return; }
      if (preferRecorder && lastErr === "network") { startListening(); return; }
      if (finalText.trim()) sendMessage(finalText);
      else noSpeechHandling();
    };
    try { rec.start(); } catch (e) { recog = null; listening = false; addMsg("system", "Could not start the microphone: " + e.message); voiceMode = false; setState("idle"); }
  }

  async function listenRecorder() {
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }); }
    catch (e) { voiceMode = false; setState("idle"); addMsg("system", "Microphone is blocked or missing (" + e.message + "). Allow microphone access and try again."); return; }
    audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === "suspended") audioCtx.resume();
    const mime = window.MediaRecorder && MediaRecorder.isTypeSupported("audio/webm;codecs=opus") ? "audio/webm;codecs=opus" : "";
    const rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    const chunks = [];
    const src = audioCtx.createMediaStreamSource(stream), an = audioCtx.createAnalyser(); an.fftSize = 1024; src.connect(an);
    const buf = new Uint8Array(an.fftSize);
    let heard = false, lastVoice = 0; const t0 = Date.now();
    listening = true; setState("listening"); setSubtitle("Listening… speak now");
    rec.ondataavailable = e => { if (e.data && e.data.size) chunks.push(e.data); };
    const timer = setInterval(() => {
      an.getByteTimeDomainData(buf);
      let s = 0; for (let i = 0; i < buf.length; i++) { const v = (buf[i] - 128) / 128; s += v * v; }
      const rms = Math.sqrt(s / buf.length), now = Date.now();
      if (rms > 0.03) { heard = true; lastVoice = now; }
      if ((heard && now - lastVoice > 1300) || (!heard && now - t0 > 8000) || now - t0 > 25000) finish();
    }, 100);
    let finished = false;
    function finish() { if (finished) return; finished = true; clearInterval(timer); stopRecorder = null; try { rec.stop(); } catch (_) {} }
    stopRecorder = finish;
    rec.onstop = async () => {
      stream.getTracks().forEach(t => t.stop());
      try { src.disconnect(); } catch (_) {}
      listening = false;
      if (discardListen) { discardListen = false; return; }
      if (!heard) { noSpeechHandling(); return; }
      setState("thinking"); setSubtitle("Transcribing…");
      try {
        const fd = new FormData();
        fd.append("audio", new Blob(chunks, { type: rec.mimeType || "audio/webm" }), "riley.webm");
        const res = await fetch("/api/transcribe", { method: "POST", body: fd });
        const j = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(j.detail || "Transcription failed");
        if (j.text && j.text.trim()) sendMessage(j.text); else noSpeechHandling();
      } catch (e) { voiceMode = false; setState("idle"); addMsg("system", "Speech recognition failed: " + e.message); }
    };
    rec.start();
  }

  function startListening() {
    if (listening || busy || speaking) return;
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (SR && !preferRecorder) return listenSR(SR);
    if (navigator.mediaDevices && window.MediaRecorder) return listenRecorder();
    voiceMode = false; updateMic();
    addMsg("system", "This browser cannot record audio. Please open Riley in Chrome or Edge.");
  }
  function abortListening() {
    if (recog) { discardListen = true; try { recog.abort(); } catch (_) {} recog = null; }
    if (stopRecorder) { discardListen = true; stopRecorder(); }
    listening = false;
  }

  /* ---------------- controls ---------------- */
  async function toggleVoice() {
    if (state === "speaking") {
      const cutStart = performance.now();
      interrupt();
      const cutMs = Math.round((performance.now() - cutStart) * 100) / 100;
      postClientTelemetry({ event_type: "barge_in", barge_in_cut_ms: cutMs, speech_rate: currentVoiceProfile?.speech_rate, prosody_mode: currentVoiceProfile?.mode });
      voiceMode = true; updateMic(); startListening(); return;
    }
    if (voiceMode) {
      voiceMode = false; abortListening(); if (!busy) setState("idle"); updateMic(); return;
    }
    voiceMode = true; updateMic();
    await ensureSession();
    if (userTurns === 0 && greeting && speakOn) { await speak(greeting, currentVoiceProfile); }
    if (voiceMode && !busy && !speaking) startListening();
  }
  micBtn.addEventListener("click", toggleVoice);
  avatar.addEventListener("click", toggleVoice);
  avatar.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggleVoice(); } });
  stopBtn.addEventListener("click", () => {
    const cutStart = performance.now();
    interrupt();
    const cutMs = Math.round((performance.now() - cutStart) * 100) / 100;
    postClientTelemetry({ event_type: "barge_in", barge_in_cut_ms: cutMs, speech_rate: currentVoiceProfile?.speech_rate, prosody_mode: currentVoiceProfile?.mode });
    setSubtitle("Interrupted – go ahead.");
  });
  document.addEventListener("keydown", e => { if (e.key === "Escape" && state === "speaking") { interrupt(); setSubtitle("Interrupted – go ahead."); } });

  if (hudBtn && telemetryHud) {
    hudBtn.addEventListener("click", () => {
      const hidden = telemetryHud.classList.toggle("hidden");
      hudBtn.classList.toggle("active", !hidden);
      hudBtn.setAttribute("aria-pressed", String(!hidden));
    });
  }

  soundBtn.addEventListener("click", () => {
    speakOn = !speakOn;
    soundBtn.classList.toggle("off", !speakOn);
    soundBtn.title = "Voice replies: " + (speakOn ? "on" : "off");
    if (!speakOn) interrupt();
    R.toast(speakOn ? "Riley will speak her replies" : "Voice replies muted (text only)");
  });

  newBtn.addEventListener("click", async () => {
    interrupt(); abortListening(); voiceMode = false;
    sid = null; userTurns = 0; busy = false; totalFastTrackSaved = 0; showTyping(false);
    if (hudFastPill) hudFastPill.style.display = "none";
    if (hudTtfaPill) hudTtfaPill.style.display = "none";
    if (hudLatency) hudLatency.textContent = "—";
    msgs.innerHTML = ""; setState("idle"); updateMic();
    await ensureSession();
    R.toast("New conversation started");
  });

  composer.addEventListener("submit", e => { e.preventDefault(); const t = input.value; input.value = ""; sendMessage(t); });
  input.addEventListener("input", () => { if (state === "speaking") interrupt(); });
  document.querySelectorAll("#chips button").forEach(b => b.addEventListener("click", () => sendMessage(b.textContent)));

  /* ---------------- startup ---------------- */
  if (!(window.SpeechRecognition || window.webkitSpeechRecognition) && !(navigator.mediaDevices && window.MediaRecorder)) {
    micBtn.disabled = true; micHint.textContent = "Microphone not supported in this browser";
  }
  setMouth(0); updateMic();
  ensureSession();
  R.api("/system").then(s => {
    if (s.speech && s.speech.tts_engine === "piper" && s.speech.piper_model_exists === false) {
      ttsServerOk = false;
      micHint.textContent = "Tap to talk · using browser voice";
    }
  }).catch(() => {});
})();
