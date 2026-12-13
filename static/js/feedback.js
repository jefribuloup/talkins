(function () {
  var form = document.getElementById("feedbackForm");
  if (!form) return;
  var status = document.getElementById("feedbackStatus");
  var button = form.querySelector('button[type="submit"]');

  // data-i18n membuat pesan ikut berganti saat tombol bahasa ditekan
  function show(key) {
    status.setAttribute("data-i18n", key);
    status.textContent = window.MejaDataI18n.t(key);
  }

  var input = document.getElementById("feedbackImages");
  var previews = document.getElementById("feedbackPreviews");
  var images = [];

  // Kolom teks tumbuh mengikuti isi, dengan penghitung karakter
  var areas = form.querySelectorAll("textarea");
  function fit(area) {
    area.style.height = "auto";
    area.style.height = area.scrollHeight + 2 + "px";
    area.parentNode.querySelector(".char-count").textContent = area.value.length + " / " + area.maxLength;
  }
  areas.forEach(function (area) {
    area.addEventListener("input", function () { fit(area); });
    fit(area);
  });

  // Perkecil di browser (maks. 1600px, JPEG) supaya 3 gambar muat di batas request Vercel
  async function compress(file) {
    var bmp = await createImageBitmap(file);
    var scale = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
    var canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bmp.width * scale));
    canvas.height = Math.max(1, Math.round(bmp.height * scale));
    var ctx = canvas.getContext("2d");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(bmp, 0, 0, canvas.width, canvas.height);
    for (var q = 0.85; q > 0.3; q -= 0.15) {
      var blob = await new Promise(function (r) { canvas.toBlob(r, "image/jpeg", q); });
      if (blob && blob.size <= 1200000) return blob;
    }
    throw new Error("too-big");
  }

  function drawPreviews() {
    previews.textContent = "";
    images.forEach(function (blob, i) {
      var box = document.createElement("div");
      var img = document.createElement("img");
      var del = document.createElement("button");
      img.src = URL.createObjectURL(blob);
      img.onload = function () { URL.revokeObjectURL(img.src); };
      img.alt = "";
      del.type = "button";
      del.textContent = "×";
      del.setAttribute("aria-label", "Remove");
      del.onclick = function () { images.splice(i, 1); drawPreviews(); };
      box.append(img, del);
      previews.appendChild(box);
    });
  }

  async function addFiles(files) {
    if (button.disabled) return; // sedang memproses atau mengirim
    status.textContent = "";
    status.removeAttribute("data-i18n");
    button.disabled = true;
    for (var file of files) {
      if (images.length >= 3) { show("feedback.err.count"); break; }
      if (!/^image\/(png|jpeg|webp)$/.test(file.type) || file.size > 5 * 1024 * 1024) { show("feedback.err.image"); continue; }
      try { images.push(await compress(file)); } catch (_) { show("feedback.err.image"); }
    }
    button.disabled = false;
    drawPreviews();
  }

  input.addEventListener("change", function () {
    var files = Array.from(input.files);
    input.value = "";
    addFiles(files);
  });

  // Seret & lepas. Dipasang di seluruh form agar file yang meleset tidak dibuka browser.
  var drop = document.getElementById("feedbackDrop");
  function hasFiles(e) { return Array.from(e.dataTransfer.types).indexOf("Files") !== -1; }
  form.addEventListener("dragover", function (e) {
    if (!hasFiles(e)) return;
    e.preventDefault();
    drop.classList.toggle("is-over", drop.contains(e.target));
  });
  form.addEventListener("dragleave", function (e) {
    if (!drop.contains(e.relatedTarget)) drop.classList.remove("is-over");
  });
  form.addEventListener("drop", function (e) {
    if (!hasFiles(e)) return;
    e.preventDefault();
    drop.classList.remove("is-over");
    if (drop.contains(e.target)) addFiles(Array.from(e.dataTransfer.files));
  });

  form.addEventListener("submit", async function (e) {
    e.preventDefault();
    button.disabled = true;
    show("feedback.sending");
    try {
      var body = new FormData(form);
      body.append("token", form.dataset.token);
      images.forEach(function (blob, i) { body.append("images", blob, "gambar-" + (i + 1) + ".jpg"); });
      var res = await fetch("/api/feedback", { method: "POST", body: body });
      if (!res.ok) {
        show([400, 403, 429].includes(res.status) ? "feedback.err." + res.status : "feedback.err");
        return;
      }
      form.reset();
      images = [];
      drawPreviews();
      areas.forEach(fit);
      show("feedback.ok");
    } catch (err) {
      show("feedback.err");
    } finally {
      button.disabled = false;
    }
  });
})();
