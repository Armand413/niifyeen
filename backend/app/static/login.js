/*
 * Page de connexion. Au tout premier démarrage (aucun compte), elle sert à créer le compte administrateur.
 */
(function () {
  "use strict";
  var form = document.getElementById("form");
  var error = document.getElementById("error");
  var submit = document.getElementById("submit");
  var setup = false;

  /** Seule une adresse interne (commençant par un seul « / ») est acceptée comme destination après connexion. */
  function nextUrl() {
    var next = new URLSearchParams(location.search).get("next") || "/supervision";
    return /^\/(?!\/)[^\s\\]*$/.test(next) && next.indexOf("/login") !== 0 ? next : "/supervision";
  }

  function showSetup() {
    setup = true;
    document.getElementById("intro").textContent =
      "Premier démarrage : créez le compte administrateur. Il pourra ensuite créer les comptes des autres opérateurs.";
    document.getElementById("confirmField").hidden = false;
    document.getElementById("pass").setAttribute("autocomplete", "new-password");
    submit.textContent = "Créer le compte administrateur";
  }

  fetch("/api/auth/status").then(function (r) { return r.json(); }).then(function (s) {
    if (!s.auth_enabled || s.operator) { location.replace(nextUrl()); return; }
    if (s.needs_setup) showSetup();
  }).catch(function () { /* le formulaire reste utilisable */ });

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    error.textContent = "";
    var user = document.getElementById("user").value.trim().toLowerCase();
    var pass = document.getElementById("pass").value;
    if (!user || !pass) { error.textContent = "Renseignez l'identifiant et le mot de passe."; return; }
    if (setup && pass !== document.getElementById("pass2").value) {
      error.textContent = "Les deux mots de passe ne correspondent pas."; return;
    }
    submit.disabled = true;
    fetch(setup ? "/api/auth/setup" : "/api/auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: user, password: pass })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (r.ok) { location.replace(nextUrl()); return; }
        error.textContent = typeof d.detail === "string" ? d.detail : "Connexion impossible (" + r.status + ").";
        document.getElementById("pass").value = "";
      });
    }).catch(function () {
      error.textContent = "Serveur injoignable.";
    }).then(function () { submit.disabled = false; });
  });
})();
