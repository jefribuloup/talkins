(function () {
  const dropzone = document.getElementById("dropzone");
  const fileInput = document.getElementById("fileInput");
  const status = document.getElementById("dropzoneStatus");
  const fileListBody = document.getElementById("fileListBody");

  function t(key) {
    return window.MejaDataI18n ? window.MejaDataI18n.t(key) : key;
  }

  function format(str, vars) {
    return str.replace(/\{(\w+)\}/g, (_, k) => (vars[k] !== undefined ? vars[k] : `{${k}}`));
  }

  function escapeHtml(str) {
    return String(str).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  function setStatus(msg, isError) {
    // Status tampil di bawah kotak dropzone (bukan di dalamnya); error berupa kartu tersendiri
    window.MejaHttp.renderStatus(status, msg, isError);
  }

  async function askConfirm(opts) {
    if (window.MejaConfirm) return window.MejaConfirm.ask(opts);
    return window.confirm([opts.title, opts.detail, opts.message].filter(Boolean).join("\n"));
  }

  // File yang sama sudah pernah diunggah -> tanya user mau membukanya atau tidak
  async function askOpenExisting(data) {
    const ok = await askConfirm({
      variant: "warn",
      title: t("workspace.upload.dupTitle"),
      detail: data.filename,
      message: format(t("workspace.upload.dupMessage"), { date: formatDate(data.uploaded_at) }),
      confirmLabel: t("workspace.upload.dupOpen"),
      cancelLabel: t("workspace.upload.dupCancel"),
    });
    if (!ok) return;
    if (window.MejaRouter) window.MejaRouter.go(`/workspace/${data.file_id}`);
    else window.location.href = `/workspace/${data.file_id}`;
  }

  let uploading = false;

  // ---------- Tab "File" / "Link spreadsheet" ----------
  const tabs = document.getElementById("uploadTabs");
  const paneFile = document.getElementById("uploadPaneFile");
  const paneLink = document.getElementById("uploadPaneLink");
  const urlInput = document.getElementById("urlInput");
  const urlSubmit = document.getElementById("urlSubmit");

  tabs.addEventListener("click", (e) => {
    const btn = e.target.closest(".upload-tab");
    if (!btn) return;
    tabs.querySelectorAll(".upload-tab").forEach((el) => {
      el.classList.toggle("active", el === btn);
      el.setAttribute("aria-selected", String(el === btn));
    });
    paneFile.hidden = btn.dataset.tab !== "file";
    paneLink.hidden = btn.dataset.tab !== "link";
    setStatus("", false); // pesan milik tab sebelumnya dibersihkan
    if (btn.dataset.tab === "link") urlInput.focus();
  });

  async function uploadFromUrl() {
    const url = urlInput.value.trim();
    if (!url || uploading) return;
    uploading = true;
    urlSubmit.disabled = true;
    setStatus(t("workspace.upload.linkProcessing"), false);
    try {
      const res = await fetch("/api/upload-url", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || t("workspace.err.link"));
      if (data.duplicate) {
        setStatus("", false);
        askOpenExisting(data);
        return;
      }
      setStatus(format(t("dashboard.status.success"), { count: data.sheets.length }), false);
      if (window.MejaRouter) window.MejaRouter.go(`/workspace/${data.file_id}`);
      else window.location.href = `/workspace/${data.file_id}`;
    } catch (err) {
      setStatus(err.message, true);
    } finally {
      uploading = false;
      urlSubmit.disabled = false;
    }
  }

  urlSubmit.addEventListener("click", uploadFromUrl);
  urlInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") uploadFromUrl();
  });

  async function uploadFile(file) {
    if (!file || uploading) return;
    // File di atas batas server Vercel (±4 MB) diunggah lewat Google Drive
    const large = !!(window.MejaDrive && window.MejaDrive.isLarge(file));
    if (!large) {
      const tooBig = window.MejaHttp && window.MejaHttp.checkUploadSize(file);
      if (tooBig) {
        setStatus(tooBig, true);
        return;
      }
    }
    uploading = true;
    setStatus(format(t("dashboard.status.processing"), { name: file.name }), false);

    try {
      let data;
      if (large) {
        data = await window.MejaDrive.uploadAndIngest(file, (msg) => setStatus(msg, false));
      } else {
        const form = new FormData();
        form.append("file", file);
        const res = await fetch("/api/upload", { method: "POST", body: form });
        data = await res.json();
        if (!res.ok) throw new Error(data.error || t("workspace.err.upload"));
      }
      if (data.duplicate) {
        setStatus("", false);
        askOpenExisting(data);
        return;
      }
      setStatus(format(t("dashboard.status.success"), { count: data.sheets.length }), false);
      if (window.MejaRouter) window.MejaRouter.go(`/workspace/${data.file_id}`);
      else window.location.href = `/workspace/${data.file_id}`;
    } catch (err) {
      setStatus(err.message, true);
    } finally {
      uploading = false;
    }
  }

  dropzone.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", (e) => {
    const file = e.target.files[0];
    e.target.value = ""; // supaya file yang sama bisa dipilih lagi
    uploadFile(file);
  });

  ["dragenter", "dragover"].forEach((evt) =>
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      dropzone.classList.add("dragover");
    })
  );
  ["dragleave", "drop"].forEach((evt) =>
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      dropzone.classList.remove("dragover");
    })
  );
  dropzone.addEventListener("drop", (e) => {
    const file = e.dataTransfer.files[0];
    uploadFile(file);
  });

  function formatDate(iso) {
    const lang = localStorage.getItem("meja-data-lang") || "id";
    const locale = lang === "en" ? "en-US" : "id-ID";
    const d = new Date(iso);
    return d.toLocaleDateString(locale, { day: "2-digit", month: "short", year: "numeric" });
  }

  async function confirmDeleteFile(f) {
    const ok = await askConfirm({
      variant: "danger",
      title: t("workspace.upload.delTitle"),
      detail: f.filename,
      message: t("workspace.upload.delMessage"),
      confirmLabel: t("workspace.upload.delConfirm"),
      cancelLabel: t("workspace.upload.delCancel"),
    });
    if (!ok) return;
    try {
      const res = await fetch(`/api/files/${f.id}`, { method: "DELETE" });
      if (!res.ok) throw new Error(t("workspace.err.delete"));
      loadFileList();
    } catch (err) {
      setStatus(err.message, true);
    }
  }

  // ---------- Daftar file: tampilan List / Grid ----------
  const VIEW_KEY = "talkins-file-view";
  const viewToggle = document.getElementById("viewToggle");
  let cachedFiles = null;
  let view = "list";
  try { view = localStorage.getItem(VIEW_KEY) === "grid" ? "grid" : "list"; } catch (e) { /* abaikan */ }

  function badgeFor(f) {
    if (f.source === "url") return t("dashboard.link.badge");
    const ext = (String(f.filename).split(".").pop() || "").toUpperCase();
    return ext.length >= 2 && ext.length <= 4 ? ext : "XLSX";
  }

  function bindDelete(el, f) {
    el.querySelector("button").addEventListener("click", (e) => {
      e.preventDefault();
      confirmDeleteFile(f);
    });
  }

  function renderFileList() {
    const files = cachedFiles;
    if (!files) return;
    if (viewToggle) {
      viewToggle.hidden = !files.length;
      viewToggle.setAttribute("aria-label", t("dashboard.view.label"));
      viewToggle.querySelectorAll(".view-btn").forEach((b) => {
        const on = b.dataset.view === view;
        b.classList.toggle("active", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
    }
    fileListBody.classList.toggle("is-grid", view === "grid");
    if (!files.length) {
      fileListBody.innerHTML = `<p class="filelist-empty">${t("dashboard.filelist.empty")}</p>`;
      return;
    }

    fileListBody.innerHTML = "";
    files.forEach((f) => {
      const meta = format(t("dashboard.filelist.meta"), { count: f.sheet_names.length, date: formatDate(f.uploaded_at) });
      const el = document.createElement("div");
      if (view === "grid") {
        el.className = "file-card";
        el.innerHTML = `
          <span class="file-badge${f.source === "url" ? " is-link" : ""}">${escapeHtml(badgeFor(f))}</span>
          <div class="file-name" title="${escapeHtml(f.filename)}">${escapeHtml(f.filename)}</div>
          <div class="file-meta">${meta}</div>
          <div class="file-meta file-status">${escapeHtml(f.status)}</div>
          <div class="file-actions">
            <a class="btn" href="/workspace/${f.id}">${t("dashboard.filelist.open")}</a>
            <button class="btn" data-id="${f.id}">${t("dashboard.filelist.delete")}</button>
          </div>
        `;
      } else {
        el.className = "file-row";
        el.innerHTML = `
          <div>
            <div class="file-name">${escapeHtml(f.filename)}</div>
            <div class="file-meta">${meta}</div>
          </div>
          <span class="file-meta">${escapeHtml(f.status)}</span>
          <a class="btn" href="/workspace/${f.id}">${t("dashboard.filelist.open")}</a>
          <button class="btn" data-id="${f.id}">${t("dashboard.filelist.delete")}</button>
        `;
      }
      bindDelete(el, f);
      fileListBody.appendChild(el);
    });
  }

  async function loadFileList() {
    try {
      const res = await fetch("/api/files");
      cachedFiles = await res.json();
      renderFileList();
    } catch (err) {
      // biarkan tampilan default "belum ada file"
    }
  }

  if (viewToggle) {
    viewToggle.addEventListener("click", (e) => {
      const btn = e.target.closest(".view-btn");
      if (!btn || btn.dataset.view === view) return;
      view = btn.dataset.view;
      try { localStorage.setItem(VIEW_KEY, view); } catch (err) { /* abaikan */ }
      renderFileList();
    });
  }
  // ganti bahasa: gambar ulang dari data yang sudah ada (tanpa fetch lagi)
  window.addEventListener("mejadata:langchange", renderFileList);

  loadFileList();
})();
