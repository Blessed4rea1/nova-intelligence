"use strict";
// Text from NOVA is only ever added as text (textContent), never as part of the page's code.
const $ = (id) => document.getElementById(id);
const KEY = "nova-token";  // this tab only, and gone when it closes
const EVERY = 60000;
const STEP = 50;  // as many as NOVA sends at once
const STATES = { ok: "Fine", look: "Look at this", problem: "Problem", nothing: "Nothing yet" };
const PAGES = {
  ask: { title: "Ask NOVA", show: showAsk },
  health: { title: "Health", show: showHealth },
  activity: { title: "Activity", show: showActivity },
  records: { title: "Records", show: showRecords },
  cie: { title: "Improvement", show: showCie },
};
const ABOUT = {
  read: { label: "Which file?", note: "" },
  web: { label: "Which web page?", note: "NOVA opens only this page and follows no links." },
};
let timer = null, page = "ask", show = "all", skip = 0, asked = 0;
let visit = 0, work = { id: null, seen: 0, busy: false }, shown = null, following = null;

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
  visit += 1;
  clearTalk();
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
  turnTo("ask");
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

async function showAsk() {
  const sent = work.id;
  const found = await call("POST", "/api/work", { id: sent, after: work.seen }, true);
  return () => {
    $("space").textContent = found.space ? found.space + " space" : "";
    ABOUT.read.note = "NOVA can open files in: " + found.folders.join(", ")
      + ". To change that, start the dashboard with --folder.";
    $("talking").hidden = false;
    $("again").hidden = true;
    chooseKind();
    drawWork(found, sent);
    follow();
    return "NOVA uses the model on this computer. It can be wrong. The conversation is not saved.";
  };
}

function chooseKind() {
  const about = ABOUT[$("kind").value];
  $("about-part").hidden = !about;
  $("about-label").textContent = about ? about.label : "";
  $("about-note").textContent = about ? about.note : "";
}

function clearTalk() {
  work = { id: null, seen: 0, busy: false };
  $("talk").replaceChildren();
  $("ask-note").textContent = $("request").value = $("about").value = "";
  drawState(null);
}

function drawWork(found, sent) {
  if (sent !== work.id) return;  // something newer has begun since
  if (found.id === null) {
    work = { id: null, seen: 0, busy: false };
  } else {
    if (found.id !== work.id) {  // the page was loaded again, or this one has just begun
      work = { id: found.id, seen: 0, busy: true };
      $("talk").append(make("p", found.request, "mine"));
    }
    const fresh = found.lines.slice(Math.max(0, work.seen - (found.count - found.lines.length)));
    $("talk").append(...fresh.map((line) => make("p", line.text.trim(), line.kind)));
    if (fresh.length) $("working").scrollIntoView({ block: "nearest" });
    work.seen = Math.max(work.seen, found.count);
    work.busy = found.busy;
  }
  drawState(found.question || null);
}

function drawState(question) {
  $("send").disabled = $("fresh").disabled = work.busy;
  $("working").textContent = work.busy && !question ? "NOVA is working…" : "";
  $("needs").hidden = !question || page === "ask";
  document.title = question ? "Your answer is needed - NOVA" : "NOVA";
  if ((question && question.id) === shown) return;  // or it would wipe what is being typed
  shown = question && question.id;
  $("question").replaceChildren(...(question ? [QUESTIONS[question.kind](question)] : []));
  if (question) $("question").scrollIntoView({ block: "nearest" });
}

const QUESTIONS = {
  approve(question) {
    const box = make("section");
    const form = make("form"), label = make("label", "To allow this once, type "), code = make("input");
    const buttons = make("div", undefined, "buttons"), no = make("button", "Refuse", "quiet");
    label.append(make("span", question.code, "code"));
    label.htmlFor = code.id = "code";
    code.autocomplete = "off";
    code.inputMode = "numeric";
    code.maxLength = 4;
    code.required = true;
    no.type = "button";
    no.addEventListener("click", () => reply(question, ""));
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      reply(question, code.value.trim());
    });
    buttons.append(make("button", "Allow once"), no);
    form.append(label, code, buttons, make("p", "A wrong code refuses it, and so does no answer within 5 minutes.", "soft"));
    box.append(make("h2", "NOVA asks for your approval"), make("p", question.text, "exact"), form);
    return box;
  },
  pick(question) {
    const box = make("section"), choices = make("div", undefined, "choices");
    choices.append(...question.options.map((option) => {
      const button = make("button", option.name + ": " + option.about, "quiet");
      button.addEventListener("click", () => reply(question, option.name));
      return button;
    }));
    const no = make("button", "Cancel", "quiet");
    no.addEventListener("click", () => reply(question, "q"));
    box.append(make("h2", question.text), choices, no);
    return box;
  },
  ask(question) {
    const box = make("section"), form = make("form"), label = make("label", question.text), text = make("input");
    label.htmlFor = text.id = "reply";
    text.autocomplete = "off";
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      reply(question, text.value);
    });
    form.append(label, text, make("button", "Answer"));
    box.append(form);
    return box;
  },
};

async function reply(question, text) {
  const buttons = $("question").querySelectorAll("button");
  for (const button of buttons) button.disabled = true;
  const taken = await attempt(() => call("POST", "/api/answer", { question: question.id, reply: text }));
  if (!taken) for (const button of buttons) button.disabled = false;
  follow();
}

async function attempt(ask) {
  const mine = visit;
  $("ask-note").textContent = "";
  try {
    return await ask();
  } catch (error) {
    if (!(error instanceof NotNow)) throw error;
    if (mine === visit) $("ask-note").textContent = error.message;
    return null;
  }
}

async function follow() {  // until the work ends, on whichever page
  if (following === visit) return;
  const mine = following = visit;
  while (work.busy) {
    let pause = 1000;
    const sent = work.id;
    try {
      const found = await call("POST", "/api/work", { id: sent, after: work.seen }, true);
      if (mine !== visit) return;
      drawWork(found, sent);
    } catch (error) {
      if (!(error instanceof NotNow)) throw error;
      if (mine !== visit) return;
      $("working").textContent = error.message;
      pause = 5000;
    }
    await new Promise((done) => setTimeout(done, pause));
    if (mine !== visit) return;
  }
  following = null;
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
  $("shows").hidden = $("turn").hidden = $("talking").hidden = true;
  $("again").hidden = false;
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
  if (page === "ask") $("needs").hidden = true;
  else $("needs").hidden = shown === null;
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
$("needs").addEventListener("click", () => turnTo("ask"));
$("kind").addEventListener("change", chooseKind);
$("ask").addEventListener("submit", async (event) => {
  event.preventDefault();
  const kind = $("kind").value, request = $("request").value;
  $("send").disabled = true;
  const found = await attempt(() => call("POST", "/api/ask", {
    kind, request, about: ABOUT[kind] ? $("about").value : null }));
  $("send").disabled = work.busy;
  if (!found) return;
  work = { id: found.id, seen: 0, busy: true };
  $("talk").append(make("p", request, "mine"));
  $("request").value = "";
  drawState(null);
  follow();
});
$("fresh").addEventListener("click", async () => {
  if (await attempt(() => call("POST", "/api/forget", {}))) clearTalk();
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
