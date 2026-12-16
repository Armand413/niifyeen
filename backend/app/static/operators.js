/*
 * Comptes des opérateurs et journal d'audit. Tout le texte reçu du serveur est inséré avec textContent.
 */
(function () {
  "use strict";
  Shell.mount({ active: "operators" });

  function el(tag, text, cls) {
    var n = document.createElement(tag);
    if (text !== undefined && text !== null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  function call(method, url, body) {
    var opts = { method: method };
    if (body !== undefined) { opts.headers = { "Content-Type": "application/json" }; opts.body = JSON.stringify(body); }
    return fetch(url, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "Erreur " + r.status);
        return d;
      });
    });
  }
  function when(iso) { return iso ? new Date(iso).toLocaleString() : "—"; }
  var ROLE = { admin: "Administrateur", operateur: "Opérateur" };
  var meName = null;

  // ---- mot de passe ----------------------------------------------------------------------------
  document.getElementById("pwForm").addEventListener("submit", function (e) {
    e.preventDefault();
    var msg = document.getElementById("pwMsg");
    call("POST", "/api/auth/password", { old: document.getElementById("pwOld").value, "new": document.getElementById("pwNew").value })
      .then(function () { msg.textContent = "Mot de passe changé."; e.target.reset(); })
      .catch(function (err) { msg.textContent = err.message; });
  });

  // ---- comptes ---------------------------------------------------------------------------------
  function loadOperators() {
    call("GET", "/api/operators").then(function (d) {
      var body = document.getElementById("opRows");
      body.replaceChildren();
      d.operators.forEach(function (o) {
        var tr = document.createElement("tr");
        tr.append(el("td", o.username), el("td", ROLE[o.role] || o.role),
                  el("td", o.active ? "Actif" : "Désactivé"), el("td", when(o.last_login)));
        var actions = el("td", null, "row-actions");
        var toggle = el("button", o.active ? "Désactiver" : "Réactiver", "btn small" + (o.active ? " danger" : ""));
        toggle.type = "button";
        toggle.addEventListener("click", function () {
          call("PUT", "/api/operators/" + o.id, { active: !o.active }).then(loadAll)
            .catch(function (err) { Shell.toast(err.message, "warning"); });
        });
        var role = el("button", o.role === "admin" ? "Rendre opérateur" : "Rendre administrateur", "btn small");
        role.type = "button";
        role.addEventListener("click", function () {
          call("PUT", "/api/operators/" + o.id, { role: o.role === "admin" ? "operateur" : "admin" }).then(loadAll)
            .catch(function (err) { Shell.toast(err.message, "warning"); });
        });
        if (o.username === meName) actions.appendChild(el("span", "Votre compte", "muted"));
        else actions.append(toggle, role);
        tr.appendChild(actions);
        body.appendChild(tr);
      });
    }).catch(function (err) { Shell.toast(err.message, "warning"); });
  }

  document.getElementById("opForm").addEventListener("submit", function (e) {
    e.preventDefault();
    var msg = document.getElementById("opMsg");
    call("POST", "/api/operators", {
      username: document.getElementById("opUser").value.trim().toLowerCase(),
      password: document.getElementById("opPass").value,
      role: document.getElementById("opRole").value
    }).then(function (o) { msg.textContent = "Compte « " + o.username + " » créé."; e.target.reset(); loadAll(); })
      .catch(function (err) { msg.textContent = err.message; });
  });

  // ---- journal ---------------------------------------------------------------------------------
  var oldest = null;
  function detailsText(d) {
    return Object.keys(d || {}).map(function (k) {
      var v = d[k];
      return k.replace(/_/g, " ") + " : " + (Array.isArray(v) ? v.join(", ") : String(v));
    }).join(" · ");
  }
  function loadAudit(append) {
    var params = new URLSearchParams({ limit: "100" });
    var action = document.getElementById("fAction").value, op = document.getElementById("fOperator").value.trim();
    if (action) params.set("action", action);
    if (op) params.set("operator", op.toLowerCase());
    if (append && oldest) params.set("before_id", String(oldest));
    call("GET", "/api/audit?" + params).then(function (d) {
      var body = document.getElementById("auditRows");
      if (!append) body.replaceChildren();
      d.entries.forEach(function (e) {
        var tr = document.createElement("tr");
        var who = e.target_label || (e.participant_id ? "Fiche n° " + e.participant_id : "");
        tr.append(el("td", when(e.created_at)), el("td", e.operator || "—"), el("td", e.action_label),
                  el("td", who), el("td", e.motif || ""), el("td", detailsText(e.details), "muted"));
        body.appendChild(tr);
        oldest = e.id;
      });
      document.getElementById("auditEmpty").hidden = body.children.length > 0;
      document.getElementById("btnMore").hidden = d.entries.length < 100;
    }).catch(function (err) { Shell.toast(err.message, "warning"); });
  }
  document.getElementById("btnFilter").addEventListener("click", function () { oldest = null; loadAudit(false); });
  document.getElementById("btnMore").addEventListener("click", function () { loadAudit(true); });

  function loadAll() { loadOperators(); oldest = null; loadAudit(false); }

  call("GET", "/api/auth/status").then(function (s) {
    var me = s.operator || {};
    meName = me.username || null;
    document.getElementById("me").textContent = (me.username || "?") + " · " + (ROLE[me.role] || "");
    var admin = me.role === "admin";
    document.getElementById("adminOnly").hidden = !admin;
    document.getElementById("journal").hidden = !admin;
    if (!s.auth_enabled) document.getElementById("pwForm").closest("section").hidden = true;
    if (admin) loadAll();
  });
})();
