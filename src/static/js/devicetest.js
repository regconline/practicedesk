(function () {
  "use strict";
  var v = document.getElementById("preview"), s = document.getElementById("test-status");
  if (!v || !navigator.mediaDevices) { if (s) s.textContent = "This browser can't use the camera. Try Chrome, Safari or Samsung Internet."; return; }
  navigator.mediaDevices.getUserMedia({ video: true, audio: true }).then(function (stream) {
    v.srcObject = stream; s.textContent = "Camera and microphone are working.";
    window.addEventListener("pagehide", function () { stream.getTracks().forEach(function (t) { t.stop(); }); });
  }).catch(function () { s.textContent = "We couldn't use your camera or microphone. Check your browser's permissions. You can still join with audio only."; });
})();
