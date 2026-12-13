(function () {
  var form = document.getElementById("feedbackForm");
  if (!form) return;
  var status = document.getElementById("feedbackStatus");
  var button = form.querySelector("button");

  // data-i18n membuat pesan ikut berganti saat tombol bahasa ditekan
  function show(key) {
    status.setAttribute("data-i18n", key);
    status.textContent = window.MejaDataI18n.t(key);
  }

  form.addEventListener("submit", async function (e) {
    e.preventDefault();
    button.disabled = true;
    show("feedback.sending");
    try {
      var body = Object.fromEntries(new FormData(form));
      body.token = form.dataset.token;
      var res = await fetch("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        show([400, 403, 429].includes(res.status) ? "feedback.err." + res.status : "feedback.err");
        return;
      }
      form.reset();
      show("feedback.ok");
    } catch (err) {
      show("feedback.err");
    } finally {
      button.disabled = false;
    }
  });
})();
