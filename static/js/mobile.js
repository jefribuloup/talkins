/*
 * Workspace di HP: menu "Aksi file" dan tab bawah Data | Chat.
 * (Menu burger navbar diurus templates/partials/navbar.html.)
 * Dimuat sekali dari navbar, disiapkan ulang tiap pindah halaman. Di layar lebar disembunyikan CSS.
 */
(function () {
  "use strict";
  if (window.__talkinsMobile) return;
  window.__talkinsMobile = true;

  function label(id, en) {
    return '<span class="m-id">' + id + '</span><span class="m-en">' + en + "</span>";
  }

  function make(tag, className, html) {
    var el = document.createElement(tag);
    el.className = className;
    if (tag === "button") el.type = "button";
    el.innerHTML = html || "";
    return el;
  }

  function showTab(name) {
    document.body.classList.toggle("m-chat", name === "chat");
    document.querySelectorAll(".m-tab").forEach(function (tab) {
      tab.setAttribute("aria-selected", String(tab.dataset.view === name));
    });
    // tabel & chat menghitung ulang ukurannya setelah tampil lagi
    window.dispatchEvent(new Event("resize"));
    var log = document.getElementById("chatLog");
    if (name === "chat" && log) log.scrollTop = log.scrollHeight;
  }

  function closeActions() {
    var actions = document.querySelector(".ws-actions");
    if (actions) actions.classList.remove("open");
  }

  function setup() {
    closeActions();
    var main = document.querySelector(".ws-main");
    document.body.classList.toggle("m-ws", !!main);
    document.body.classList.remove("m-chat");
    if (!main) return;

    var actions = document.querySelector(".ws-actions");
    if (actions && !actions.querySelector(".m-actions-toggle")) {
      actions.prepend(make("button", "btn m-actions-toggle", label("Aksi file ▾", "File actions ▾")));
    }
    if (!document.querySelector(".m-tabbar")) {
      var bar = make("nav", "m-tabbar");
      bar.setAttribute("role", "tablist");
      [["data", label("Data", "Data")], ["chat", label("Chat & Rumus", "Chat & Formulas")]].forEach(function (item) {
        var tab = make("button", "m-tab", item[1]);
        tab.dataset.view = item[0];
        tab.setAttribute("role", "tab");
        tab.setAttribute("aria-selected", String(item[0] === "data"));
        bar.appendChild(tab);
      });
      main.after(bar);
    }
  }

  document.addEventListener("click", function (e) {
    var target = e.target.closest ? e.target : null;
    if (!target) return;
    var tab = target.closest(".m-tab");
    if (tab) { closeActions(); showTab(tab.dataset.view); return; }
    if (target.closest(".m-actions-toggle")) {
      document.querySelector(".ws-actions").classList.toggle("open");
      return;
    }
    closeActions(); // pilih aksi / ketuk di luar menu
  });

  window.addEventListener("mejadata:pageenter", setup);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", setup);
  } else {
    setup();
  }
})();
