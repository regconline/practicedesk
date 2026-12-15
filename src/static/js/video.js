/* PracticeDesk video visit (adapted for the waiting-room flow). */
/* PracticeDesk 1:1 video consult. Media is peer-to-peer and encrypted (DTLS-SRTP); the server only relays
   connection messages, which are deleted when the consult ends. Nothing is recorded. */
(function () {
  "use strict";
  const root = document.getElementById("video");
  if (!root) return;
  const role = root.dataset.role === "practitioner" ? "doctor" : "patient"; // the practitioner makes the offer
  const url = root.dataset.signal;
  const statusEl = document.getElementById("vstatus");
  const remote = document.getElementById("remote");
  const local = document.getElementById("local");
  const csrf = (document.querySelector("input[name=csrfmiddlewaretoken]") || {}).value || "";
  const audioOnly = root.dataset.audioOnly === "1";
  const ice = JSON.parse(document.getElementById("ice-servers").textContent || "[]");
  let pc = null, stream = null, lastId = 0, closed = false, pending = [], admitted = false;

  const say = (t) => { statusEl.textContent = t; statusEl.classList.toggle("hidden", !t); };
  const send = (kind, payload) => fetch(url, {
    method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
    body: JSON.stringify({ kind, payload: payload ? JSON.stringify(payload) : "" }),
  });

  function newPeer() {
    if (pc) pc.close();
    pc = new RTCPeerConnection({ iceServers: ice });
    stream.getTracks().forEach((t) => pc.addTrack(t, stream));
    pc.onicecandidate = (e) => { if (e.candidate) send("candidate", e.candidate.toJSON()); };
    pc.ontrack = (e) => { remote.srcObject = e.streams[0]; say(""); };
    pc.onconnectionstatechange = () => {
      const s = pc.connectionState;
      if (s === "connecting") say("Connecting…");
      if (s === "disconnected") say("Connection lost. Reconnecting…");
      if (s === "failed") { say("Couldn't connect. Retrying…"); if (role === "doctor") setTimeout(makeOffer, 1500); }
    };
  }

  async function makeOffer() {
    newPeer();
    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    send("offer", pc.localDescription.toJSON());
    say("Calling the patient…");
  }

  async function handle(msg) {
    const data = msg.payload ? JSON.parse(msg.payload) : null;
    if (msg.kind === "bye") { closed = true; say("The consult has ended."); if (pc) pc.close(); return; }
    if (msg.kind === "hello" && role === "doctor") return makeOffer();
    if (msg.kind === "offer" && role === "patient") {
      newPeer();
      await pc.setRemoteDescription(data);
      const answer = await pc.createAnswer();
      await pc.setLocalDescription(answer);
      send("answer", pc.localDescription.toJSON());
      pending.splice(0).forEach((c) => pc.addIceCandidate(c).catch(() => {}));
      return;
    }
    if (msg.kind === "answer" && role === "doctor" && pc) {
      await pc.setRemoteDescription(data);
      pending.splice(0).forEach((c) => pc.addIceCandidate(c).catch(() => {}));
      return;
    }
    if (msg.kind === "candidate") {
      if (pc && pc.remoteDescription) pc.addIceCandidate(data).catch(() => {});
      else pending.push(data);
    }
  }

  async function poll() {
    if (closed) return;
    try {
      const r = await fetch(url + "?after=" + lastId, { credentials: "same-origin" });
      if (r.status === 403) { say("This visit has ended. Thank you."); closed = true; if (stream) stream.getTracks().forEach((t) => t.stop()); return; }
      if (r.ok) {
        const d = await r.json();
        if (role === "patient" && d.status === "in_call" && !admitted) { admitted = true; say("Connecting…"); send("hello"); }
        let msgs = d.messages;
        if (role === "patient") {  // only the newest offer matters; older ones are stale retries
          let last = -1; msgs.forEach((m, i) => { if (m.kind === "offer") last = i; });
          if (last > 0) msgs = msgs.slice(last);
        }
        for (const m of msgs) { lastId = Math.max(lastId, m.id); await handle(m); }
      }
    } catch (_) { /* network blip: keep polling */ }
    setTimeout(poll, 1200);
  }

  async function start() {
    if (!navigator.mediaDevices || !window.RTCPeerConnection) { say("This browser can't do video calls. Please use Chrome, Safari or Edge."); return; }
    try {
      stream = await navigator.mediaDevices.getUserMedia(audioOnly ? { audio: true } : { video: { width: { ideal: 640 }, height: { ideal: 360 }, facingMode: "user" }, audio: true });
    } catch (e) {
      try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); say("Camera unavailable: continuing with audio only."); }
      catch (e2) { say("Please allow microphone access, then refresh."); return; }
    }
    local.srcObject = stream;
    say(role === "doctor" ? "Waiting for the patient. Admit them when ready." : "You're in the waiting room. The practitioner will let you in.");
    if (role === "patient") send("hello");
    else makeOffer();  // if the patient is already waiting, the offer reaches them
    poll();
    if (role === "patient") setInterval(() => { if (!closed && (!pc || pc.connectionState !== "connected")) send("hello"); }, 15000);
  }

  root.querySelector("[data-mute]").addEventListener("click", (e) => {
    const t = stream && stream.getAudioTracks()[0]; if (!t) return;
    t.enabled = !t.enabled; e.target.textContent = t.enabled ? "Mute" : "Unmute";
  });
  root.querySelector("[data-camera]").addEventListener("click", (e) => {
    const t = stream && stream.getVideoTracks()[0]; if (!t) return;
    t.enabled = !t.enabled; e.target.textContent = t.enabled ? "Camera off" : "Camera on";
  });
  let facing = "user";
  const sw = root.querySelector("[data-switch]");
  if (sw) sw.addEventListener("click", async () => {
    facing = facing === "user" ? "environment" : "user";
    try {
      const s2 = await navigator.mediaDevices.getUserMedia({ video: { facingMode: facing }, audio: false });
      const track = s2.getVideoTracks()[0];
      const sender = pc && pc.getSenders().find((x) => x.track && x.track.kind === "video");
      if (sender) await sender.replaceTrack(track);
      local.srcObject = s2;
    } catch (_) { say("Couldn't switch camera."); }
  });
  const share = root.querySelector("[data-share]");
  if (share) share.addEventListener("click", async () => {
    try {
      const d = await navigator.mediaDevices.getDisplayMedia({ video: true });
      const track = d.getVideoTracks()[0];
      const sender = pc && pc.getSenders().find((x) => x.track && x.track.kind === "video");
      if (sender) await sender.replaceTrack(track);
      track.onended = () => { const cam = stream.getVideoTracks()[0]; if (sender && cam) sender.replaceTrack(cam); };
    } catch (_) { say("Screen sharing was cancelled."); }
  });
  start();
})();
