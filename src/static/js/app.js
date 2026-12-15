// Progress bars set from data attributes (no inline styles under the Content Security Policy).
document.querySelectorAll("[data-pct]").forEach(function (el) {
  el.style.width = Math.max(0, Math.min(100, parseInt(el.getAttribute("data-pct") || "0", 10))) + "%";
});
// RegC PracticeDesk: idle screen lock. No inline scripts (strict Content Security Policy).
// The lock covers the page instead of leaving it, so unsaved work in open forms is kept.
(function () {
  "use strict";
  var body = document.body;
  var minutes = parseInt(body.getAttribute("data-idle-minutes") || "0", 10);
  var screen = document.getElementById("lock-screen");
  var form = document.getElementById("unlock-form");
  if (!minutes || !screen || !form) return;

  var limit = minutes * 60 * 1000;
  var last = Date.now();
  var locked = false;
  var csrf = form.querySelector("input[name=csrfmiddlewaretoken]").value;

  function activity() { if (!locked) last = Date.now(); }
  ["mousemove", "keydown", "pointerdown", "scroll", "touchstart"].forEach(function (e) {
    window.addEventListener(e, activity, { passive: true });
  });

  function lock() {
    locked = true;
    screen.classList.remove("hidden");
    var field = form.querySelector("input[name=password]");
    if (field) field.focus();
    fetch("/session/lock/", { method: "POST", headers: { "X-CSRFToken": csrf, "X-PD-Background": "1" }, credentials: "same-origin" });
  }

  setInterval(function () { if (!locked && Date.now() - last > limit) lock(); }, 15000);

  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var error = document.getElementById("unlock-error");
    error.textContent = "";
    fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { "Accept": "application/json", "X-CSRFToken": csrf },
      credentials: "same-origin"
    }).then(function (r) {
      return r.json().then(function (data) { return { status: r.status, data: data }; });
    }).then(function (res) {
      if (res.data.ok) {
        locked = false; last = Date.now();
        screen.classList.add("hidden");
        form.reset();
      } else if (res.data.signed_out) {
        window.location.href = "/accounts/login/";
      } else {
        error.textContent = res.data.error || "That didn't match. Try again.";
      }
    }).catch(function () { error.textContent = "Couldn't reach PracticeDesk. Check your connection and try again."; });
  });
})();

// Clinical note autosave every few seconds, with a visible status and a version check.
(function () {
  "use strict";
  var form = document.getElementById("note-form");
  if (!form) return;
  var status = document.getElementById("save-status");
  var dirty = false, saving = false;
  form.addEventListener("input", function () { dirty = true; status.textContent = "Unsaved changes"; });
  function save() {
    if (!dirty || saving) return;
    saving = true; dirty = false; status.textContent = "Saving…";
    fetch(form.action, { method: "POST", body: new FormData(form), headers: { "Accept": "application/json", "X-PD-Background": "1" }, credentials: "same-origin" })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        saving = false;
        if (res.ok && res.d.ok) { form.querySelector("input[name=version]").value = res.d.version; status.textContent = "Saved " + res.d.saved_at; }
        else { dirty = true; status.textContent = (res.d && res.d.error) || "Not saved"; }
      })
      .catch(function () { saving = false; dirty = true; status.textContent = "Offline: not saved yet"; });
  }
  setInterval(save, parseInt(form.getAttribute("data-autosave") || "5", 10) * 1000);
  window.addEventListener("beforeunload", function (e) { if (dirty) { e.preventDefault(); } });
})();

// ICD-10 suggestions.
(function () {
  "use strict";
  var input = document.querySelector("[data-icd-search]");
  if (!input) return;
  var list = document.getElementById("icd-options"), timer;
  input.addEventListener("input", function () {
    clearTimeout(timer);
    timer = setTimeout(function () {
      if (input.value.length < 2) return;
      fetch(input.getAttribute("data-icd-search") + "?q=" + encodeURIComponent(input.value), { credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          list.textContent = "";
          d.results.forEach(function (c) { var o = document.createElement("option"); o.value = c.code; o.label = c.code + " " + c.description; list.appendChild(o); });
        });
    }, 250);
  });
})();
