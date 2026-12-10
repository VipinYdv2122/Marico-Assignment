import {LiveCall} from "./live.js";

const el = id => document.getElementById(id);
const app = {
  setup: null, call: null, stock: null, pending: false, player: null, muted: false,
  speaking: false, activeAudio: null, listen: null, stream: null, audioContext: null,
  live: null, liveRows: {},
  selectedCases: [], queueTicket: 0,
};
const surpriseIds = ["CS05", "CS03", "CS06", "CS04", "CS07", "BRIEF-01"];
const rupees = new Intl.NumberFormat("en-IN", {style: "currency", currency: "INR", maximumFractionDigits: 0});
const statusLabels = {
  active: "In progress", confirmed: "Confirmed", callback: "Callback scheduled",
  complaint: "Complaint recorded", escalation: "Representative requested", do_not_call: "Do-not-call recorded",
  market_insight: "Market insight recorded", wrong_retailer: "Wrong retailer", declined: "Declined",
  disconnected: "Disconnected",
};

function node(tag, value, className) {
  const element = document.createElement(tag);
  if (value !== undefined) element.textContent = value;
  if (className) element.className = className;
  return element;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#i-" + name.replace(/^i-/, ""));
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}

function requestId() {
  return window.crypto?.randomUUID?.() ?? String(Date.now()) + "-" + Math.random();
}

async function api(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Please check the request.");
  return data;
}

function post(path, body) {
  return api(path, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body ?? {}),
  });
}

function displayError(error) {
  el("notice").textContent = error ? (error.message || String(error)) : "";
  el("notice").hidden = !error;
}

const active = () => app.call && app.call.phase !== "ended";
const liveMode = () => !!app.setup?.live_available && el("call-mode").value !== "retail";
const shopMode = () => liveMode() && el("call-mode").value === "shop";
const retailer = () => app.setup?.retailers.find(row => row.id === el("retailer").value);
const callDescription = () => shopMode() ? "Call a shop to ask about products and place an order."
  : "Simulate an outbound Marico call to take a retailer’s order.";

function renderProfile() {
  const row = retailer();
  if (!row) return;
  el("profile-body").hidden = false;
  el("shop-initials").textContent = row.name.split(" ").slice(0, 2).map(part => part[0]).join("");
  el("shop-name").textContent = row.name;
  el("shop-city").textContent = row.city + ", " + row.state;
  el("shop-id").textContent = row.id;
  el("shop-dist").textContent = row.distributor;
  el("shop-language").textContent = app.setup.languages[row.language];
  el("shop-window").textContent = row.window.replace("-", "–") + " IST";
  el("shop-basket").textContent = rupees.format(row.typical_order);
  if (liveMode()) el("conversation-note").textContent = (shopMode() ? row.name : "Marico outreach") + " · Gemini Live";
  updateQueue();
}

async function updateQueue() {
  const row = retailer();
  if (!row || !el("call-time").value) return;
  const ticket = ++app.queueTicket;
  const label = el("eligibility");
  try {
    const profiles = await api("/api/queue?time=" + encodeURIComponent(el("call-time").value));
    if (ticket !== app.queueTicket) return;
    const result = profiles.find(item => item.retailer_id === row.id);
    const labels = {
      blocked: "Do-not-call preference recorded",
      outside_window: "Outside this retailer’s calling window",
      callback_due: "Callback due now",
      already_attempted: "Already attempted · replay available in this demo",
      in_window: "Eligible · no overdue items",
      due: "Eligible · " + result.due_skus + " replenishment candidates",
    };
    row.do_not_call = result.status === "blocked";
    label.textContent = labels[result.status];
    label.className = "eligibility " + (row.do_not_call ? "blocked" : result.status === "outside_window" ? "warning" : "");
  } catch (error) {
    if (ticket !== app.queueTicket) return;
    label.textContent = "Could not load call eligibility.";
  }
  updateControls();
}

function fillRetailers() {
  const select = el("retailer");
  const options = app.setup.retailers.map(row => {
    const result = node("option", retailerOption(row));
    result.value = row.id;
    return result;
  });
  select.replaceChildren(...options);
  select.value = "R003";
  renderProfile();
}

function retailerOption(row) {
  return row.id + " · " + row.name + (!shopMode() && row.do_not_call ? " (do not call)" : "");
}

function updateControls() {
  if (liveMode()) {
    updateLiveControls();
    return;
  }
  const running = active();
  const busy = app.pending;
  el("call-mode").disabled = !!running || busy;
  el("retailer").disabled = !app.setup || !!running || busy;
  el("call-time").disabled = !!running || busy;
  el("call-button").disabled = !app.setup || busy || (!running && (!retailer() || retailer().do_not_call || !el("call-time").value));
  el("call-button").classList.toggle("hangup", !!running);
  el("call-button").querySelector("span").textContent = running ? "End call" : app.call ? "New call" : "Start call";
  el("mic-button").disabled = !running || busy || app.speaking;
  el("mic-button").classList.toggle("recording", !!app.listen);
  const micLabel = app.listen ? "Send recording" : "Record a reply";
  el("mic-button").setAttribute("aria-label", micLabel);
  el("mic-button").title = micLabel;
  el("mic-button").replaceChildren(icon(app.listen ? "i-stop" : "i-mic"));
  el("reply").disabled = !running || busy;
  el("send").disabled = !running || busy;
  el("handsfree").disabled = busy;
  el("sound-button").setAttribute("aria-pressed", String(app.muted));
  el("sound-button").setAttribute("aria-label", app.muted ? "Unmute agent audio" : "Mute agent audio");

  if (app.listen) el("voice-hint").textContent = "Listening. Speak naturally, or press Stop to send.";
  else if (app.speaking) el("voice-hint").textContent = "The agent is speaking.";
  else if (busy) el("voice-hint").textContent = "Processing the call…";
  else if (running) el("voice-hint").textContent = "Use the microphone to speak, or type a reply.";
  else if (app.call) el("voice-hint").textContent = "Call ended. Start a new call to run another scenario.";
  else el("voice-hint").textContent = "Allow microphone access when you reply.";
}

function setCallStatus(text, type = "neutral") {
  const label = el("call-status");
  label.replaceChildren(node("span"), document.createTextNode(text));
  label.className = "pill " + type;
}

function updateLiveControls() {
  const live = app.live;
  const running = live && !live.closed;
  const connected = running && live.ready;
  const micOn = running && live.wantsMic;
  const speaking = connected && live.sources.size > 0;
  const shop = shopMode();
  const outlet = retailer();
  el("call-mode").disabled = !!running || app.pending;
  el("retailer").disabled = !!running || app.pending;
  el("call-time").disabled = !!running || app.pending;
  el("call-button").disabled = app.pending || (!running && (!outlet || (!shop && (outlet.do_not_call || !el("call-time").value))));
  el("call-button").classList.toggle("hangup", !!running);
  el("call-button").querySelector("span").textContent = running ? "End call" : shop ? "Start shop call" : "Call retailer";
  el("mic-button").disabled = !connected;
  el("mic-button").classList.toggle("recording", !!live?.stream);
  el("mic-button").setAttribute("aria-pressed", String(!!micOn));
  const micLabel = micOn ? "Mute microphone" : "Unmute microphone";
  el("mic-button").setAttribute("aria-label", micLabel);
  el("mic-button").title = micLabel;
  el("mic-button").replaceChildren(icon(micOn ? "i-stop" : "i-mic"));
  el("reply").disabled = !connected;
  el("send").disabled = !connected;
  el("sound-button").setAttribute("aria-pressed", String(app.muted));
  el("sound-button").setAttribute("aria-label", app.muted ? "Unmute agent audio" : "Mute agent audio");
  const phase = app.call?.phase;
  const status = phase === "ended" ? statusLabels[app.call.outcome]
    : phase === "review" ? "Confirming" : connected ? (phase === "identity" ? "Verifying outlet" : "Live")
      : running || app.pending ? "Connecting" : "Ready";
  setCallStatus(status, phase === "review" ? "review" : connected ? "live" : "neutral");
  let hint = shop ? "Choose a shop, then call to ask about products or place an order."
    : "Choose a retailer and call time. Answer as the retailer in this simulation.";
  if ((running || app.pending) && !connected) hint = shop ? "Connecting to the shop…" : "Calling the retailer…";
  else if (speaking && live.stream) hint = "The agent is speaking. You can interrupt at any time.";
  else if (connected && live.stream) hint = "Listening. Speak naturally or type a message.";
  else if (connected && micOn) hint = "Waiting for microphone access. You can also type a message.";
  else if (connected) hint = "Microphone off. Turn it on or type a message.";
  else if (live) hint = "Call ended. Start a new call to talk again.";
  el("voice-hint").textContent = hint;
}

function setMode() {
  const live = liveMode();
  const shop = shopMode();
  app.live?.close();
  finishPlayback();
  releaseMic();
  el("console").classList.toggle("live-mode", live);
  el("console").classList.toggle("store-mode", shop);
  el("scenario-open").hidden = shop;
  el("retailer-heading").textContent = shop ? "Choose a shop" : "Retailer queue";
  el("retailer-label").textContent = shop ? "Shop" : "Retailer";
  el("page-subtitle").textContent = callDescription();
  el("reply").placeholder = shop ? "Or type a message…" : "Or type a retailer reply…";
  el("reply").labels[0].textContent = shop ? "Type a message" : "Type a retailer reply";
  el("mic-button").removeAttribute("aria-pressed");
  app.live = null;
  for (const option of el("retailer").options) {
    const row = app.setup.retailers.find(item => item.id === option.value);
    if (row) option.textContent = retailerOption(row);
  }
  if (app.call && (app.call.live_audio !== live || app.call.store_call !== shop || app.call.retailer_id !== retailer()?.id)) {
    app.call = null;
  }
  if (!live && app.call) {
    renderCall(app.call);
    return;
  }
  el("conversation-note").textContent = live ? (shop ? retailer().name : "Marico outreach") + " · Gemini Live"
    : app.setup.interpreter + " · " + app.setup.speech_input;
  setCallStatus("Ready");
  const state = node("div", undefined, "empty-state");
  const heading = node("h3", shop ? "Ready to call the shop" : "Ready to call the retailer");
  const instruction = node("p", shop ? "Ask what’s available or tell the shop assistant what you’d like to order."
    : "Marico will introduce itself and verify the selected outlet. Speak as the retailer to place an order.");
  state.append(heading, instruction);
  el("transcript").replaceChildren(state);
  renderOrder(app.call || {lines: [], reasons: [], total_inr: 0, store_call: shop});
  updateControls();
}

function addLiveTranscript({speaker, text, finished}) {
  const transcript = el("transcript");
  let bubble = app.liveRows[speaker];
  if (text && !bubble) {
    const isAgent = speaker === "assistant";
    const shop = shopMode();
    const row = node("article", undefined, "message " + (isAgent ? "agent" : "retailer"));
    const avatar = node("span", isAgent ? (shop ? "S" : "M") : (shop ? "Y" : "R"), "avatar");
    avatar.setAttribute("aria-hidden", "true");
    const content = node("div");
    bubble = node("p", "", "bubble");
    const speakerName = isAgent ? (shop ? retailer().name : "Marico assistant") : (shop ? "You" : "Retailer");
    content.append(node("div", speakerName, "message-header"), bubble);
    row.append(avatar, content);
    transcript.append(row);
    app.liveRows[speaker] = bubble;
  }
  if (text) bubble.append(document.createTextNode(text));
  if (finished) delete app.liveRows[speaker];
  transcript.scrollTop = transcript.scrollHeight;
}

async function toggleLiveCall() {
  if (app.live && !app.live.closed) {
    app.live.close();
    return;
  }
  if (app.pending || !retailer()) return;
  app.pending = true;
  displayError(null);
  el("transcript").replaceChildren();
  app.liveRows = {};
  updateControls();
  try {
    const shop = shopMode();
    const call = await post("/api/calls", {
      retailer_id: retailer().id, store_call: shop, live_audio: true, time: shop ? null : el("call-time").value,
    });
    app.call = call;
    renderOrder(call);
    const live = new LiveCall({
      changed: updateControls,
      error: displayError,
      transcript: addLiveTranscript,
      state: state => {
        app.call = state;
        renderOrder(state);
        updateControls();
      },
      closed: () => {
        void post("/api/calls/" + call.id + "/hangup").then(state => {
          if (app.live !== live) return;
          app.call = state;
          renderOrder(state);
          updateControls();
        }).catch(displayError);
      },
      interrupted: () => { delete app.liveRows.assistant; },
      turnComplete: () => { app.liveRows = {}; },
      playbackComplete: () => {
        if (!shop && app.call?.id === call.id && app.call.phase === "ended") live.close();
      },
    }, app.muted);
    app.live = live;
    const opening = !shop && call.transcript[0];
    if (opening) addLiveTranscript({speaker: "assistant", text: opening.text, finished: true});
    live.start(call.id, opening ? "/api/calls/" + call.id + "/audio/0" : null);
  } catch (error) {
    if (app.live && !app.live.closed) app.live.close(error);
    else displayError(error);
  } finally {
    app.pending = false;
    updateControls();
  }
}

function renderCall(call) {
  app.call = call;
  const label = el("call-status");
  const language = app.setup.languages[call.language] || call.language;
  const state = call.phase === "ended" ? statusLabels[call.outcome] : call.phase === "review" ? "Confirming" : "On call";
  label.replaceChildren(node("span"), document.createTextNode(state));
  label.className = "pill " + (call.phase === "review" ? "review" : active() || call.order ? "live" : "neutral");
  el("conversation-note").textContent = [language, app.setup.interpreter, app.setup.speech_input].join(" · ");
  const transcript = el("transcript");
  const rows = call.transcript.map((entry, index) => {
    const isAgent = entry.speaker === "agent";
    const row = node("article", undefined, "message " + entry.speaker);
    const avatar = node("span", isAgent ? "M" : "R", "avatar");
    avatar.setAttribute("aria-hidden", "true");
    const content = node("div");
    const header = node("div", isAgent ? "Marico assistant" : "Retailer", "message-header");
    if (isAgent) {
      const replay = node("button", undefined, "audio-replay");
      replay.type = "button";
      replay.title = "Play this reply";
      replay.setAttribute("aria-label", "Play this reply");
      replay.append(icon("i-volume"));
      replay.addEventListener("click", () => { void speak(index, true); });
      header.append(replay);
    }
    const bubble = node("p", entry.text, "bubble");
    bubble.lang = entry.language;
    content.append(header, bubble);
    if (entry.unclear) content.append(node("div", "Unclear audio", "message-header"));
    row.append(avatar, content);
    return row;
  });
  transcript.replaceChildren(...rows);
  transcript.scrollTop = transcript.scrollHeight;
  renderOrder(call);
  updateControls();
  if (!active()) releaseMic();
}

function renderOrder(call) {
  const body = el("order-body");
  const rows = call.lines.map(line => {
    const row = node("div", undefined, "cart-item");
    row.append(node("strong", line.product_name + " · " + line.pack_size),
      node("span", line.quantity_units + " × " + rupees.format(line.unit_billing_price_inr)),
      node("b", rupees.format(line.line_value_inr)));
    return row;
  });
  body.replaceChildren(...(rows.length ? rows : [node("p", call.store_call ? "Items appear here as you order them."
    : "Items appear here as the retailer adds them.", "empty-copy")]));
  el("order-total").textContent = rupees.format(call.total_inr);
  el("export-order").hidden = !call.order;
  let state = call.store_call ? "Confirm the order after the read-back." : "The retailer confirms the order by voice.";
  if (call.phase === "review") state = call.store_call ? "Review the draft and approve it when the assistant asks."
    : "Full summary read back. Waiting for the retailer’s confirmation.";
  if (call.order) state = call.order.order_id + " · " + call.order.distributor_acknowledgement;
  else if (call.task) {
    state = statusLabels[call.outcome] + " · " + call.task.id;
    if (call.task.scheduled_at) state += " · " + formatDate(call.task.scheduled_at);
  } else if (call.phase === "ended") state = "No order was submitted.";
  el("order-status").textContent = state;
  renderPackQuote(call.pack_quote);
  const purchase = call.purchase_record;
  el("purchase-record").hidden = !purchase;
  if (purchase) {
    el("purchase-record-date").textContent = purchase.date + " · " + (purchase.order_id || "Workbook history");
    el("purchase-record-items").replaceChildren(...purchase.lines.map(line => {
      const row = node("div", undefined, "pack-option");
      row.append(node("span", line.product_name + " · " + line.pack_size), node("strong", "× " + line.quantity_units));
      return row;
    }));
  }
  el("reasons").hidden = !call.reasons.length;
  el("reason-list").replaceChildren(...call.reasons.map(reason => {
    const product = reason.product_label || reason.sku_id;
    const label = reason.type === "replenishment"
      ? product + " · " + reason.last_quantity + " last ordered · " + reason.days_since_last_order + " days ago · " +
        reason.buying_cadence_days + "-day buying cycle · " + reason.distributor_available + " in stock · " +
        reason.suggested_quantity + " suggested"
      : product + " · " + (reason.previously_purchased ? "Purchased before" : "New pack to consider") +
        " · " + reason.distributor_available + " in stock";
    return node("p", label);
  }));
}

function renderPackQuote(quote) {
  el("pack-quote").hidden = !quote;
  if (!quote) return;
  const volume = quote.volume_ml < 1000 ? quote.volume_ml + " ml" : (quote.volume_ml / 1000) + " L";
  el("pack-quote-target").textContent = quote.product + " · " + volume +
    (quote.budget_inr === null ? "" : " · Budget " + rupees.format(quote.budget_inr));
  const rows = quote.options.map(option => {
    const row = node("div", undefined, "pack-option");
    const packs = option.lines.map(line => line.quantity_units + " × " + line.pack_size).join(" + ");
    row.append(node("span", packs), node("strong", rupees.format(option.total_inr)));
    if (quote.budget_inr !== null) {
      const difference = quote.budget_inr - option.total_inr;
      row.classList.toggle("fits", difference >= 0);
      const label = difference === 0 ? "On budget" : rupees.format(Math.abs(difference)) +
        (difference > 0 ? " under budget" : " over budget");
      row.append(node("small", label));
    }
    return row;
  });
  el("pack-quote-options").replaceChildren(...(rows.length ? rows : [node("p", "No in-stock packs match this exact volume.", "empty-copy")]));
}

function finishPlayback() {
  if (app.activeAudio?.finish) app.activeAudio.finish();
  app.player?.pause();
  if (window.speechSynthesis) window.speechSynthesis.cancel();
}

function latestAgent() {
  for (let i = app.call.transcript.length - 1; i >= 0; i--) {
    if (app.call.transcript[i].speaker === "agent") return i;
  }
  return -1;
}

async function speak(index, manual = false) {
  if ((!manual && app.muted) || index < 0 || !app.call) return;
  if (app.listen) stopRecording(false);
  finishPlayback();
  const call = app.call;
  const reply = call.transcript[index];
  const player = new Audio("/api/calls/" + call.id + "/audio/" + index);
  const playback = {};
  app.activeAudio = playback;
  app.player = player;
  app.speaking = true;
  updateControls();
  try {
    await new Promise((resolve, reject) => {
      playback.finish = resolve;
      player.onended = resolve;
      player.onerror = reject;
      player.play().catch(reject);
    });
  } catch {
    if (window.speechSynthesis && app.activeAudio === playback) {
      await new Promise(resolve => {
        const utterance = new SpeechSynthesisUtterance(reply.text);
        utterance.lang = reply.language + "-IN";
        const timer = setTimeout(resolve, 18000);
        playback.finish = () => { clearTimeout(timer); resolve(); };
        utterance.onend = playback.finish;
        utterance.onerror = playback.finish;
        window.speechSynthesis.speak(utterance);
      });
    }
  } finally {
    if (app.activeAudio === playback) {
      app.activeAudio = null;
      app.player = null;
      app.speaking = false;
      updateControls();
    }
  }
}

async function perform(action) {
  if (app.pending) return;
  app.pending = true;
  displayError(null);
  updateControls();
  try {
    const call = await action();
    renderCall(call);
    await speak(latestAgent());
  } catch (error) {
    displayError(error);
  } finally {
    app.pending = false;
    updateControls();
    if (el("handsfree").checked && active() && !app.listen && !app.speaking) void startRecording(true);
  }
}

async function toggleCall() {
  if (liveMode()) {
    await toggleLiveCall();
    return;
  }
  if (active()) {
    stopRecording(false);
    finishPlayback();
    await perform(() => post("/api/calls/" + app.call.id + "/hangup"));
    void updateQueue();
    return;
  }
  await perform(() => post("/api/calls", {retailer_id: retailer().id, time: el("call-time").value}));
  void updateQueue();
}

async function getMicrophone() {
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    throw new Error("Voice input needs a browser with microphone support on localhost or HTTPS.");
  }
  if (!app.stream) app.stream = await navigator.mediaDevices.getUserMedia({
    audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true},
  });
  return app.stream;
}

function releaseMic() {
  stopRecording(false);
  app.stream?.getTracks().forEach(track => track.stop());
  app.stream = null;
  if (app.audioContext) {
    void app.audioContext.close().catch(() => {});
    app.audioContext = null;
  }
}

async function startRecording(automatic = false) {
  if (app.listen || app.pending || app.speaking || !active()) return;
  const callId = app.call.id;
  try {
    displayError(null);
    const stream = await getMicrophone();
    if (app.listen || app.pending || app.speaking || !active() || app.call.id !== callId) return;
    const supported = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4"]
      .find(mime => MediaRecorder.isTypeSupported(mime));
    const recorder = new MediaRecorder(stream, supported ? {mimeType: supported} : undefined);
    const current = {recorder, frames: [], submit: true, tick: 0, limit: 0};
    app.listen = current;
    recorder.ondataavailable = event => {
      if (event.data.size) current.frames.push(event.data);
    };
    recorder.onstop = () => {
      if (app.listen === current) app.listen = null;
      clearTimeout(current.limit);
      cancelAnimationFrame(current.tick);
      current.source?.disconnect();
      updateControls();
      if (!current.submit || !current.frames.length || !active() || app.call.id !== callId) return;
      const mime = recorder.mimeType;
      const audio = new Blob(current.frames, {type: mime});
      const data = new FormData();
      const suffix = mime.includes("mp4") ? "mp4" : mime.includes("ogg") ? "ogg" : "webm";
      data.append("audio", audio, "retailer." + suffix);
      data.append("request_id", requestId());
      void perform(() => api("/api/calls/" + callId + "/voice", {method: "POST", body: data}));
    };
    recorder.start();
    current.limit = setTimeout(() => stopRecording(true), 24000);
    if (automatic) {
      app.audioContext ??= new AudioContext();
      await app.audioContext.resume();
      if (app.listen !== current) return;
      const analyser = app.audioContext.createAnalyser();
      analyser.fftSize = 512;
      current.source = app.audioContext.createMediaStreamSource(stream);
      current.source.connect(analyser);
      const samples = new Float32Array(analyser.fftSize);
      const began = performance.now();
      let lastSpeech = 0;
      let voicedFrames = 0;
      function check(now) {
        if (app.listen !== current) return;
        analyser.getFloatTimeDomainData(samples);
        const rms = Math.sqrt(samples.reduce((sum, sample) => sum + sample * sample, 0) / samples.length);
        if (rms > 0.017) {
          voicedFrames++;
          lastSpeech = now;
        }
        if (voicedFrames > 4 && now - lastSpeech > 850) stopRecording(true);
        else if (now - began > 12000 && voicedFrames <= 4) {
          stopRecording(false);
          el("voice-hint").textContent = "No speech heard. Press the microphone to reply.";
        } else current.tick = requestAnimationFrame(check);
      }
      current.tick = requestAnimationFrame(check);
    }
  } catch (error) {
    stopRecording(false);
    el("handsfree").checked = false;
    displayError(error.name === "NotAllowedError" ? "Microphone access was declined. Allow it in your browser or type a reply." : error);
  }
  updateControls();
}

function stopRecording(send) {
  const current = app.listen;
  if (!current) return;
  current.submit = send;
  clearTimeout(current.limit);
  cancelAnimationFrame(current.tick);
  if (current.recorder.state !== "inactive") current.recorder.stop();
}

function formatDate(value) {
  return new Intl.DateTimeFormat("en-IN", {timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short"})
    .format(new Date(value)) + " IST";
}

function download(order) {
  const href = URL.createObjectURL(new Blob([JSON.stringify(order, null, 2)], {type: "application/json"}));
  const link = node("a");
  link.href = href;
  link.download = order.order_id + ".json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(href), 1000);
}

async function showActivity() {
  const content = el("activity-content");
  content.replaceChildren(node("p", "Loading activity…", "empty-copy"));
  try {
    const data = await api("/api/results");
    const group = (title, rows, empty) => {
      const section = node("section", undefined, "activity-section");
      section.append(node("h3", title), ...(rows.length ? rows : [node("p", empty, "empty-copy")]));
      return section;
    };
    const renderRow = (title, description, button) => {
      const row = node("div", undefined, "activity-row");
      const copy = node("div");
      copy.append(node("strong", title), node("p", description));
      row.append(copy);
      if (button) row.append(button);
      return row;
    };
    const orders = data.orders.map(order => {
      const button = node("button", "Download JSON", "secondary");
      button.addEventListener("click", () => download(order));
      return renderRow(order.order_id + " · " + rupees.format(order.order_value_inr),
        order.retailer_id + " · " + order.distributor_id + " · " + order.lines.length + " lines", button);
    });
    const tasks = data.tasks.map(task => renderRow(
      (statusLabels[task.kind] ?? task.kind) + " · " + task.retailer,
      task.status + (task.scheduled_at ? " · " + formatDate(task.scheduled_at) : "") + " · " + task.detail,
    ));
    const calls = data.calls.map(call => renderRow(
      call.retailer + " · " + (statusLabels[call.outcome] ?? call.outcome), formatDate(call.started_at),
    ));
    content.replaceChildren(group("Confirmed orders", orders, "No confirmed orders yet."),
      group("Follow-ups and exceptions", tasks, "No follow-up tasks yet."),
      group("Call attempts", calls, "No calls yet."));
  } catch (error) {
    content.replaceChildren(node("p", error.message, "empty-copy"));
  }
}

function tab(activity) {
  el("console").hidden = activity;
  el("activity").hidden = !activity;
  el("tab-console").classList.toggle("active", !activity);
  el("tab-log").classList.toggle("active", activity);
  el("tab-console").toggleAttribute("aria-current", !activity);
  el("tab-log").toggleAttribute("aria-current", activity);
  if (activity) {
    el("tab-log").setAttribute("aria-current", "page");
    el("page-title").textContent = "Activity";
    el("page-subtitle").textContent = "Review outcomes and export confirmed orders.";
    void showActivity();
  } else {
    el("tab-console").setAttribute("aria-current", "page");
    el("page-title").textContent = "GT Voice Desk";
    el("page-subtitle").textContent = callDescription();
  }
}

function renderScenarios(list) {
  el("scenario-list").replaceChildren(...list.map(scenario => {
    const group = node("details");
    group.append(node("summary", scenario.Scenario_ID + " · " + scenario.Scenario_Name));
    for (const [key, label] of [["Retailer_Statement_or_Setup", "Retailer"],
      ["Expected_Agent_Behaviour", "Agent"], ["Pass_Criteria", "Pass"]]) {
      const p = node("p");
      p.append(node("strong", label + " "), document.createTextNode(scenario[key] ?? ""));
      group.append(p);
    }
    return group;
  }));
}

async function showCatalogue() {
  const row = retailer();
  if (!row) return;
  try {
    const catalogue = await api("/api/retailers/" + row.id + "/catalogue");
    el("catalogue-note").textContent = catalogue.distributor_id + " · Sellable units from the demo inventory";
    el("catalogue-list").replaceChildren(...catalogue.rows.map(product => {
      const tr = node("tr");
      tr.append(node("td", product.sku_id), node("td", product.product_name), node("td", product.pack_size),
        node("td", product.available_units, product.available_units === 0 ? "out" : undefined),
        node("td", rupees.format(product.price_inr)), node("td", rupees.format(product.mrp_inr)));
      return tr;
    }));
    el("catalogue-dialog").showModal();
  } catch (error) { displayError(error); }
}

el("call-button").addEventListener("click", () => { void toggleCall(); });
el("call-mode").addEventListener("change", () => { displayError(null); setMode(); });
el("call-time").addEventListener("change", () => { void updateQueue(); });
el("retailer").addEventListener("change", () => {
  const [start] = retailer().window.split("-");
  const [hours, mins] = start.split(":").map(Number);
  el("call-time").value = String(hours + 1).padStart(2, "0") + ":" + String(mins).padStart(2, "0");
  renderProfile();
  displayError(null);
  if (liveMode()) setMode();
});
el("reply-form").addEventListener("submit", event => {
  event.preventDefault();
  const input = el("reply");
  const text = input.value.trim();
  if (liveMode()) {
    if (text && app.live?.sendText(text)) {
      delete app.liveRows.user;
      addLiveTranscript({speaker: "user", text, finished: true});
      input.value = "";
    }
    return;
  }
  if (!text || !active() || app.pending) return;
  input.value = "";
  stopRecording(false);
  void perform(() => post("/api/calls/" + app.call.id + "/turn", {text, request_id: requestId()}));
});
el("mic-button").addEventListener("click", () => {
  if (liveMode()) {
    displayError(null);
    void app.live.setMicrophone(!app.live.wantsMic);
  } else if (app.listen) stopRecording(true);
  else void startRecording(false);
});
el("sound-button").addEventListener("click", () => {
  app.muted = !app.muted;
  if (liveMode()) app.live?.setMuted(app.muted);
  else if (app.muted) finishPlayback();
  updateControls();
});
el("handsfree").addEventListener("change", () => {
  if (el("handsfree").checked) {
    if (active()) void startRecording(true);
  } else stopRecording(false);
});
el("tab-console").addEventListener("click", () => tab(false));
el("tab-log").addEventListener("click", () => tab(true));
el("refresh").addEventListener("click", () => { void showActivity(); });
el("export-order").addEventListener("click", () => { if (app.call?.order) download(app.call.order); });
el("catalogue-open").addEventListener("click", () => { void showCatalogue(); });
el("scenario-open").addEventListener("click", () => {
  if (!app.setup) return;
  renderScenarios(app.setup.scenarios);
  el("scenario-dialog").showModal();
});
el("draw").addEventListener("click", () => {
  const all = app.setup.scenarios.filter(row => surpriseIds.includes(row.Scenario_ID));
  const selected = [];
  for (let i = 0; i < 3; i++) selected.push(all.splice(Math.floor(Math.random() * all.length), 1)[0]);
  renderScenarios(selected);
});
el("all-cases").addEventListener("click", () => renderScenarios(app.setup.scenarios));
for (const close of document.querySelectorAll("dialog .close")) {
  close.addEventListener("click", () => close.closest("dialog").close());
}
window.addEventListener("pagehide", () => { app.live?.close(); releaseMic(); });

api("/api/setup").then(data => {
  app.setup = data;
  el("call-mode").hidden = !data.live_available;
  if (data.live_available) el("call-mode").value = "live";
  fillRetailers();
  setMode();
}).catch(displayError);
