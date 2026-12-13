(function () {
  var form = document.getElementById("feedbackForm");
  if (!form) return;
  var status = document.getElementById("feedbackStatus");
  var button = form.querySelector("button");

  form.addEventListener("submit", async function (e) {
    e.preventDefault();
    button.disabled = true;
    status.textContent = "Mengirim...";
    try {
      var body = Object.fromEntries(new FormData(form));
      body.token = form.dataset.token;
      var res = await fetch("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      var data = await res.json();
      if (!res.ok) throw new Error(data.error);
      form.reset();
      status.textContent = "Terima kasih, masukan Anda sudah terkirim.";
    } catch (err) {
      status.textContent = err.message || "Gagal mengirim. Coba lagi.";
    } finally {
      button.disabled = false;
    }
  });
})();
