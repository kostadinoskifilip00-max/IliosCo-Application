/* Демо верзија на „ILIOS стандарди“: нема сервер ни база.
   Формите не праќаат ништо, најавата води до контролната табла,
   филтрите работат само за екраните што се вклучени во демото. */
(function () {
  "use strict";
  var ROUTES = window.DEMO_ROUTES || {};
  var HOME = "kontrolna-tabla.html";
  var timer = null;

  function toast(msg) {
    var el = document.querySelector(".demo-toast");
    if (!el) {
      el = document.createElement("div");
      el.className = "demo-toast";
      el.setAttribute("role", "status");
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(timer);
    timer = setTimeout(function () { el.classList.remove("show"); }, 2800);
  }

  function key(path, pairs) {
    pairs = pairs.slice().sort(function (a, b) {
      return a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : (a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0);
    });
    var q = new URLSearchParams();
    pairs.forEach(function (p) { q.append(p[0], p[1]); });
    var s = q.toString();
    return path + (s ? "?" + s : "");
  }

  function findRoute(action, form) {
    var path = action.split("#")[0];
    var base = path.split("?")[0] || "/";
    var pairs = [];
    new URLSearchParams(path.split("?")[1] || "").forEach(function (v, k) { pairs.push([k, v]); });
    new FormData(form).forEach(function (v, k) {
      if (k !== "csrf_token" && typeof v === "string") pairs.push([k, v]);
    });
    var full = key(base, pairs);
    var filled = key(base, pairs.filter(function (p) { return p[1] !== ""; }));
    return ROUTES[full] || ROUTES[filled] || null;
  }

  // Сите форми: ништо не се праќа.
  document.addEventListener("submit", function (e) {
    var form = e.target;
    var action = form.getAttribute("data-demo-action") || "";
    var method = (form.getAttribute("method") || "get").toLowerCase();
    e.preventDefault();
    e.stopImmediatePropagation();
    if (action.indexOf("/login") === 0) { window.location.href = HOME; return; }
    if (action.indexOf("/logout") === 0) { window.location.href = "index.html"; return; }
    if (method === "get") {
      var meta = document.querySelector('meta[name="demo-path"]');
      var target = findRoute(action || (meta ? meta.getAttribute("content") : "/"), form);
      if (target) { window.location.href = target; return; }
      toast("Во демо верзијата филтрите работат само за дел од екраните.");
      return;
    }
    toast("Демо верзија: промените не се зачувуваат.");
  }, true);

  // Врски: записи што не се во демото и оригиналите во Google Drive.
  document.addEventListener("click", function (e) {
    var a = e.target.closest ? e.target.closest("a") : null;
    if (!a) return;
    if (a.hasAttribute("data-demo-missing")) {
      e.preventDefault();
      toast("Во демо верзијата е прикажан само дел од записите.");
      return;
    }
    var href = a.getAttribute("href") || "";
    if (/^https?:\/\/(drive|docs)\.google\.com\//.test(href)) {
      e.preventDefault();
      toast("Во демото нема поврзан Google Drive. Во апликацијата овде се отвора оригиналот.");
    }
  }, true);

  // Најава: пополнети полиња, доволно е „Најави се“.
  var email = document.querySelector('form[data-demo-action^="/login"] input[name="email"]');
  if (email) {
    email.value = "marija.nikolovska@ilios.mk";
    var pw = document.querySelector('form[data-demo-action^="/login"] input[name="password"]');
    if (pw) pw.value = "demo-lozinka";
  }
})();
