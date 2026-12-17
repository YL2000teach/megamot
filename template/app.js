(function () {
  "use strict";
  var data = JSON.parse(document.getElementById("data").textContent);
  var main = document.getElementById("main");
  var nav = document.getElementById("nav");
  var menuBtn = document.getElementById("menuBtn");
  var scrim = document.getElementById("scrim");
  var siteTitle = document.title;

  // ---------- index of routable pages ----------
  var routes = {};      // id -> {page, trend, trendsPage}
  var order = [];       // reading order of ids (pages and trends)
  var tocPage = null;
  data.pages.forEach(function (p) {
    if (p.type === "toc") { tocPage = p; return; }
    routes[p.id] = { page: p };
    order.push(p.id);
    (p.trends || []).forEach(function (t) {
      routes[t.id] = { trend: t, trendsPage: p };
      order.push(t.id);
    });
  });
  if (tocPage) { routes[tocPage.id] = { home: true }; }

  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; });
  }
  function link(id) { return "#/" + encodeURIComponent(id); }

  // ---------- navigation menu ----------
  function buildNav() {
    var h = '<button type="button" class="nav-close" id="navClose">סגירה ✕</button>';
    h += '<ul><li><a class="home-link" href="#/" data-id="">דף הבית</a></li>';
    data.pages.forEach(function (p) {
      if (p.type === "toc") return;
      h += '<li><a href="' + link(p.id) + '" data-id="' + esc(p.id) + '">' + esc(p.title) + "</a>";
      if (p.trends && p.trends.length) {
        h += '<ul class="sub">';
        p.trends.forEach(function (t) {
          h += '<li><a href="' + link(t.id) + '" data-id="' + esc(t.id) + '">' + esc(t.title) + "</a></li>";
        });
        h += "</ul>";
      }
      h += "</li>";
    });
    nav.innerHTML = h + "</ul>";
    document.getElementById("navClose").addEventListener("click", function () { setNavOpen(false); menuBtn.focus(); });
  }

  function setNavOpen(open) {
    document.body.classList.toggle("nav-open", open);
    menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
    scrim.hidden = !open;
  }
  menuBtn.addEventListener("click", function () { setNavOpen(!document.body.classList.contains("nav-open")); });
  scrim.addEventListener("click", function () { setNavOpen(false); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") setNavOpen(false); });

  // ---------- views ----------
  function pager(id, extra) {
    var i = order.indexOf(id);
    var prev = i > 0 ? order[i - 1] : null;
    var next = i >= 0 && i < order.length - 1 ? order[i + 1] : null;
    var single = (prev ? 1 : 0) + (next ? 1 : 0) === 1 ? " single" : "";
    var h = '<div class="pager' + single + '">' + (extra || "");
    h += '<span class="spacer"></span>';
    if (prev) h += '<a class="btn btn-ghost btn-nav" href="' + link(prev) + '">› ' + esc(titleOf(prev)) + "</a>";
    if (next) h += '<a class="btn btn-ghost btn-nav" href="' + link(next) + '">' + esc(titleOf(next)) + " ‹</a>";
    return h + "</div>";
  }
  function titleOf(id) {
    var r = routes[id];
    return r.page ? r.page.title : r.trend.title;
  }

  function homeView() {
    var h = '<div class="cover doc">';
    if (data.logo) h += '<img class="cover-logo" src="' + esc(data.logo) + '" alt="לוגו בית הספר">';
    h += data.cover + "</div>";
    if (tocPage) {
      h += '<section class="toc doc"><h1 class="page-title">' + esc(tocPage.title) + "</h1>" + tocPage.html;
      h += '<ul class="toc-list">';
      tocPage.links.forEach(function (l) {
        var href = l.id ? link(l.id) : "#/";
        h += '<li><a href="' + href + '">' + esc(l.text) + "</a></li>";
      });
      h += "</ul></section>";
    }
    var first = order[0];
    if (first) h += '<div class="pager"><span class="spacer"></span><a class="btn btn-ghost" href="' + link(first) + '">' + esc(titleOf(first)) + " ‹</a></div>";
    return { html: h, title: siteTitle, id: "" };
  }

  function pageView(p) {
    var h = '<article class="doc"><h1 class="page-title' + (p.type === "trends" ? " big" : "") + '">' + esc(p.title) + "</h1>" + p.html;
    if (p.type === "trends") {
      h += '<ul class="trend-grid">';
      p.trends.forEach(function (t) {
        var img = t.banner ? t.banner.replace('class="banner"', "").replace(/ style="[^"]*"/, "") : "";
        h += '<li><a href="' + link(t.id) + '" aria-label="' + esc(t.title) + '">' + (img || esc(t.title)) + "</a></li>";
      });
      h += "</ul>";
    }
    var tocHref = tocPage ? link(tocPage.id) : "#/";
    h += "</article>" + pager(p.id, '<a class="btn btn-toc" href="' + tocHref + '">לתוכן העניינים</a>');
    return { html: h, title: p.title + " | " + siteTitle, id: p.id };
  }

  function trendView(t, parent) {
    var h = '<article class="doc">';
    h += t.banner ? t.banner.replace("<img ", '<img role="img" aria-label="' + esc(t.title) + '" ') : "";
    h += '<h1 class="page-title" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)">' + esc(t.title) + "</h1>";
    if (!t.banner) h = '<article class="doc"><h1 class="page-title">' + esc(t.title) + "</h1>";
    h += t.html + "</article>";
    h += pager(t.id, '<a class="btn btn-back" href="' + link(parent.id) + '">לחזרה לעמוד המגמות</a>');
    return { html: h, title: t.title + " | " + siteTitle, id: t.id };
  }

  function render() {
    var id = decodeURIComponent((location.hash || "").replace(/^#\/?/, ""));
    var r = routes[id];
    var view;
    if (!r || r.home) view = homeView();
    else if (r.page) view = pageView(r.page);
    else view = trendView(r.trend, r.trendsPage);
    main.innerHTML = view.html;
    document.title = view.title;
    Array.prototype.forEach.call(nav.querySelectorAll("a"), function (a) {
      if (a.getAttribute("data-id") === view.id) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    });
    setNavOpen(false);
    var tocEl = r && r.home ? main.querySelector(".toc") : null;
    if (tocEl) {
      tocEl.scrollIntoView();
      // pictures above the contents may still be loading: keep the contents in view once they arrive
      var y = window.scrollY;
      Array.prototype.forEach.call(main.querySelectorAll("img"), function (im) {
        if (!im.complete) im.addEventListener("load", function () {
          if (Math.abs(window.scrollY - y) < 4) { tocEl.scrollIntoView(); y = window.scrollY; }
        }, { once: true });
      });
    } else window.scrollTo(0, 0);
    if (id) main.focus({ preventScroll: true });
  }

  function preloadBanners() {
    data.pages.forEach(function (p) {
      (p.trends || []).forEach(function (t) {
        var m = /src="([^"]+)"/.exec(t.banner || "");
        if (m) { var im = new Image(); im.src = m[1]; }
      });
    });
  }

  buildNav();
  window.addEventListener("hashchange", render);
  render();
  if (window.requestIdleCallback) requestIdleCallback(preloadBanners); else setTimeout(preloadBanners, 800);
})();
