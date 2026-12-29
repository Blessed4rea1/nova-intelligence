"use strict";
// Text from NOVA is only ever added as text (textContent), never as part of the page's code.
const $ = (id) => document.getElementById(id);
const KEY = "nova-token";  // this tab only, and gone when it closes
const EVERY = 60000;
const STATES = { ok: "Fine", look: "Look at this", problem: "Problem", nothing: "Nothing yet" };
let timer = null;

class NotNow extends Error {}

async function call(method, address, body, auto) {
  const headers = {};
  const token = sessionStorage.getItem(KEY);
  if (token) headers["X-Nova-Token"] = token;
  if (auto) headers["X-Nova-Auto"] = "1";
  if (body) headers["Content-Type"] = "application/json";
  let answer, found;
  try {
    answer = await fetch(address, { method, headers, body: body && JSON.stringify(body) });
    found = await answer.json();
  } catch (error) {
    throw new NotNow("NOVA isn't answering. Is it still running in its window?");
  }
  if (answer.status === 401) {
    showSignIn(token ? "You were signed out. Sign in again." : "");
    throw new NotNow("");
  }
  if (!answer.ok) throw new NotNow(found.error);
  return found;
}

function showSignIn(note) {
  clearInterval(timer);
  sessionStorage.removeItem(KEY);
  $("parts").replaceChildren();
  $("summary").textContent = $("space").textContent = "";
  $("inside").hidden = true;
  $("sign-in").hidden = false;
  $("sign-in-note").textContent = note;
  $("password").value = "";
  $("password").focus();
}

function showInside() {
  $("sign-in").hidden = true;
  $("inside").hidden = false;
  clearInterval(timer);
  timer = setInterval(() => { if (!document.hidden) look(true); }, EVERY);
  look(false);
}

function part(found) {
  const line = document.createElement("li");
  const name = document.createElement("h2");
  const about = document.createElement("div");
  const state = document.createElement("span");
  const text = document.createElement("p");
  name.textContent = found.name;
  state.textContent = STATES[found.state] || "Problem";
  state.className = "state " + (found.state in STATES ? found.state : "problem");
  text.textContent = found.text;
  about.append(state, text);
  line.append(name, about);
  return line;
}

async function look(auto) {
  $("again").disabled = true;
  if (!auto) $("summary").textContent = "Checking…";
  try {
    const found = await call("GET", "/api/health", null, auto);
    const bad = found.parts.filter((p) => p.state === "problem").length;
    const time = new Date(found.at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    $("space").textContent = found.space ? found.space + " space" : "";
    $("parts").replaceChildren(...found.parts.map(part));
    $("summary").textContent = (bad === 0 ? "No problems found" : bad === 1 ? "1 problem found"
      : bad + " problems found") + " at " + time + ".";
  } catch (error) {
    if (!(error instanceof NotNow)) throw error;
    $("parts").replaceChildren();  // old results could look like new ones
    $("summary").textContent = error.message;
  } finally {
    $("again").disabled = false;
  }
}

$("sign-in").querySelector("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const password = $("password").value;
  $("enter").disabled = true;
  $("sign-in-note").textContent = "";
  try {
    const found = await call("POST", "/api/sign-in", { password });
    sessionStorage.setItem(KEY, found.token);
    $("password").value = "";
    showInside();
  } catch (error) {
    if (!(error instanceof NotNow)) throw error;
    $("sign-in-note").textContent = error.message;
    $("password").select();
  } finally {
    $("enter").disabled = false;
  }
});

$("again").addEventListener("click", () => look(false));
$("leave").addEventListener("click", async () => {
  try {
    await call("POST", "/api/sign-out", {});
    showSignIn("");
  } catch (error) {
    if (!(error instanceof NotNow)) throw error;
    if (error.message) showSignIn("You may still be signed in: " + error.message);
  }
});

if (sessionStorage.getItem(KEY)) showInside();
else showSignIn("");
