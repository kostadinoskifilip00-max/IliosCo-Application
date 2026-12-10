/* ILIOS стандарди — мал JavaScript без надворешни библиотеки. */
(function () {
  "use strict";

  // Мени на мобилен
  var toggle = document.querySelector("[data-nav-toggle]");
  if (toggle) {
    toggle.addEventListener("click", function () {
      var open = document.body.classList.toggle("nav-open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") document.body.classList.remove("nav-open");
    });
  }

  // Потврда пред деструктивни акции
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (!window.confirm(form.getAttribute("data-confirm"))) e.preventDefault();
    });
  });

  // Печатење (PDF преку прелистувачот)
  document.querySelectorAll("[data-print]").forEach(function (btn) {
    btn.addEventListener("click", function () { window.print(); });
  });

  // Копирање (на пр. e-mail на service account)
  document.querySelectorAll("[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var text = btn.getAttribute("data-copy");
      if (navigator.clipboard) {
        navigator.clipboard.writeText(text).then(function () {
          var old = btn.textContent;
          btn.textContent = "Копирано";
          setTimeout(function () { btn.textContent = old; }, 1600);
        });
      }
    });
  });

  // Напредок на Discovery: сонцето добива зрак за секој завршен чекор
  var box = document.querySelector("[data-poll-url]");
  if (box) {
    var url = box.getAttribute("data-poll-url");
    var phases = JSON.parse(box.getAttribute("data-phases") || "[]");
    var rays = box.querySelectorAll(".ray");
    var items = box.querySelectorAll(".steps-list li");
    var phaseEl = box.querySelector("[data-phase]");
    var countEl = box.querySelector("[data-counts]");
    var beatEl = box.querySelector("[data-heartbeat]");

    var render = function (data) {
      var p = data.progress || {};
      var idx = phases.indexOf(p.phase);
      if (idx < 0) idx = 0;
      for (var i = 0; i < rays.length; i++) {
        rays[i].classList.toggle("done", i < idx);
        rays[i].classList.toggle("active", i === idx);
      }
      for (var j = 0; j < items.length; j++) {
        items[j].classList.toggle("done", j < idx);
        items[j].classList.toggle("active", j === idx);
      }
      if (phaseEl && p.phase) phaseEl.textContent = p.phase;
      if (countEl) {
        var parts = [];
        if (p.folders !== undefined) parts.push(p.folders + " фолдери");
        if (p.files !== undefined) parts.push(p.files + " датотеки");
        if (p.total) parts.push("табели " + (p.done || 0) + " од " + p.total);
        countEl.textContent = parts.join(", ");
      }
      if (beatEl && data.heartbeat) beatEl.textContent = data.heartbeat;
    };

    var poll = function () {
      fetch(url, { credentials: "same-origin", headers: { "Accept": "application/json" } })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (data.finished) { window.location.reload(); return; }
          render(data);
          setTimeout(poll, 2500);
        })
        .catch(function () { setTimeout(poll, 5000); });
    };
    setTimeout(poll, 1200);
  }
})();
