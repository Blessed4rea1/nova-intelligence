"use strict";
// Text from NOVA is only ever added as text (textContent), never as part of the page's code.
const $ = (id) => document.getElementById(id);
const KEY = "nova-token";  // this tab only, and gone when it closes
const EVERY = 60000;
const STEP = 50;  // as many as NOVA sends at once
const STATES = { ok: "Fine", look: "Look at this", problem: "Problem", nothing: "Nothing yet" };
const PAGES = {
  health: { title: "Health", show: showHealth },
  activity: { title: "Activity", show: showActivity },
  records: { title: "Records", show: showRecords },
  cie: { title: "Improvement", show: showCie },
};
let timer = null, page = "health", show = "all", skip = 0, asked = 0;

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
  asked += 1;  // an answer still on its way is too late
  empty();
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
  timer = setInterval(() => { if (!document.hidden && page === "health") look(true); }, EVERY);
  turnTo("health");
}

function make(tag, text, name) {
  const made = document.createElement(tag);
  if (text !== undefined) made.textContent = text;
  if (name) made.className = name;
  return made;
}

function list(lines) {
  const made = make("ul", undefined, "list");
  made.append(...lines.map((parts) => {
    const line = make("li");
    line.append(...parts);
    return line;
  }));
  return made;
}

function when(at) {
  const time = make("time", new Date(at * 1000).toLocaleString([], {
    day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }));
  time.dateTime = new Date(at * 1000).toISOString();
  return time;
}

function state(found) {
  return make("span", STATES[found] || "Problem", "state " + (found in STATES ? found : "problem"));
}

function parts(found) {
  return list(found.map((one) => {
    const about = make("div");
    about.append(state(one.state), make("p", one.text));
    return [make("h2", one.name), about];
  }));
}

function problems(found) {
  const bad = found.filter((one) => one.state === "problem").length;
  return bad === 0 ? "No problems found" : bad === 1 ? "1 problem found" : bad + " problems found";
}

function clock(at) {
  return new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

async function showHealth(auto) {
  const found = await call("GET", "/api/health", null, auto);
  return () => {
    $("space").textContent = found.space ? found.space + " space" : "";
    $("content").replaceChildren(parts(found.parts));
    return problems(found.parts) + " at " + clock(found.at * 1000) + ".";
  };
}

async function showRecords() {
  const found = await call("GET", "/api/records");
  return () => {
    $("content").replaceChildren(parts(found.parts));
    return problems(found.parts) + " at " + clock(Date.now()) + ".";
  };
}

async function showActivity() {
  const found = await call("POST", "/api/activity", { show, skip });
  return () => {
    const lines = found.runs.map((run) => {
      const about = make("div");
      const notes = [run.approved ? "You approved it" : "", run.cloud ? "Cloud model: " + run.cloud : ""];
      about.append(make("strong", run.what),
        make("p", run.result, run.result === "done" ? "ok" : "problem"),
        ...notes.filter(Boolean).map((note) => make("p", note, "soft")));
      return [when(run.at), about];
    });
    $("content").replaceChildren(...found.problems.map((text) => make("p", text, "problem")),
      ...(lines.length ? [list(lines)] : []));
    for (const button of $("shows").children) {
      button.setAttribute("aria-pressed", String(button.dataset.show === show));
    }
    $("shows").hidden = false;
    const last = skip + found.runs.length;
    $("newer").disabled = skip === 0;
    $("older").disabled = last >= found.count;
    $("turn").hidden = skip === 0 && last >= found.count;
    return lines.length ? (skip + 1) + " to " + last + " of " + found.count + ", newest first."
      : "Nothing to show.";
  };
}

function percent(part) {
  return (part * 100).toFixed(1) + "%";
}

function points(part) {
  return (part * 100).toFixed(1);
}

function verdict(report) {
  const [low, high] = report.range;
  if (report.baseline.version === report.current.version) {
    return "The first version is still in use. Nothing CIE tried has replaced it.";
  }
  const margin = " Allowing for chance, the difference is between " + points(low) + " and "
    + points(high) + " points.";
  if (report.proven) return points(report.gain) + " points better than the first version." + margin;
  if (high < 0) return points(-report.gain) + " points WORSE than the first version." + margin;
  return "No proven difference from the first version." + margin;
}

function comparison(report) {
  const table = make("table");
  const row = (cells, tag) => {
    const line = make("tr");
    line.append(...cells.map((text, number) => make(number ? tag : "th", text)));
    return line;
  };
  table.append(row(["", "First version", "In use now"], "th"),
    row(["Version", report.baseline.version, report.current.version], "td"),
    row(["Right", percent(report.baseline.right), percent(report.current.right)], "td"),
    row(["Too unsure to answer", percent(report.baseline.unsure), percent(report.current.unsure)], "td"));
  return table;
}

async function showCie() {
  const found = await call("GET", "/api/cie");
  return () => {
    $("content").replaceChildren(...found.parts.map((one) => {
      const made = make("section", undefined, "report");
      made.append(make("h2", one.name), make("p", "It " + one.about + ".", "soft"));
      const report = one.report;
      if (!report) {
        made.append(state(one.state), make("p", one.text));
        return made;
      }
      const tried = Object.entries(report.tried).map(([what, count]) => count + " " + what);
      made.append(make("p", verdict(report)), comparison(report),
        make("p", "Tested on " + report.questions + " " + one.made_of
          + " that CIE never uses to choose. Real use can differ.", "soft"),
        ...(report.trial ? [make("p", "The version in use is still on trial. CIE goes back if it does worse.")] : []),
        make("h3", "Tried and not used"), make("p", tried.length ? tried.join("\n") : "None yet"),
        make("h3", "Versions used, newest first"),
        list(report.history.map((past) => {
          const about = make("div");
          about.append(make("strong", past.version), make("p", past.why, "soft"));
          return [when(past.at), about];
        })), make("p", one.text + ".", "soft"));
      return made;
    }));
    return problems(found.parts) + " at " + clock(Date.now()) + ". This page only shows. It can't change a version.";
  };
}

function empty() {
  $("content").replaceChildren();
  $("shows").hidden = $("turn").hidden = true;
}

function turnTo(name) {
  page = name;
  skip = 0;
  show = "all";
  $("title").textContent = PAGES[page].title;
  for (const button of $("pages").children) {
    if (button.dataset.page === page) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  empty();
  look(false);
}

async function look(auto) {
  const mine = asked += 1;  // only the newest question may change the page
  $("again").disabled = true;
  if (!auto) $("summary").textContent = "Checking…";
  try {
    const draw = await PAGES[page].show(auto);
    if (mine === asked) $("summary").textContent = draw();
  } catch (error) {
    if (!(error instanceof NotNow)) throw error;
    if (mine === asked) {
      empty();  // old results could look like new ones
      $("summary").textContent = error.message;
    }
  } finally {
    if (mine === asked) $("again").disabled = false;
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

$("pages").addEventListener("click", (event) => {
  if (event.target.dataset.page) turnTo(event.target.dataset.page);
});
$("shows").addEventListener("click", (event) => {
  if (!event.target.dataset.show) return;
  show = event.target.dataset.show;
  skip = 0;
  look(false);
});
$("newer").addEventListener("click", () => { skip = Math.max(0, skip - STEP); look(false); });
$("older").addEventListener("click", () => { skip += STEP; look(false); });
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
