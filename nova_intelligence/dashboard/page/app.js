"use strict";
// Text from NOVA is only ever added as text (textContent), never as part of the page's code.
const $ = (id) => document.getElementById(id);
const KEY = "nova-token";  // this tab only, and gone when it closes
const COPY = document.querySelector(".copy").textContent;  // of NOVA: each has its own page
const NAME = COPY === "development" ? "NOVA" : "NOVA (" + COPY + ")";
const EVERY = { health: 60000, activity: 10000 };  // pages that look again by themselves
const STEP = 50;  // as many as NOVA sends at once
const STATES = { ok: "Fine", look: "Look at this", problem: "Problem", nothing: "Nothing yet" };
const PAGES = {
  ask: { title: "Ask NOVA", show: showAsk },
  health: { title: "Health", show: showHealth },
  activity: { title: "Activity", show: showActivity },
  records: { title: "Records", show: showRecords },
  cie: { title: "Improvement", show: showCie },
};
// For each kind of work: the label of its small box and of its large one, if it has them.
const FOLDER = "Which folder? Leave it empty for the first one below.";
const KINDS = {
  ask: { request: "Your question" },
  read: { about: "Which file?", files: true, request: "Your question" },
  web: { about: "Which web page?", note: "NOVA opens only this page and follows no links.", request: "Your question" },
  recall: { request: "Your question" },
  operate: { about: FOLDER, files: true, request: "Your question" },
  do: { request: "The job, in your own words. Leave it empty to type the steps yourself." },
  edit: { about: "Which file?", files: true, request: "What should change?" },
  undo: { about: "Which change? Leave it empty for the newest.", note: "NOVA shows this after --undo when it changes a file, such as 20260102-030405-a1b2c3." },
  test: { about: "Which Python file?", files: true, request: "What should be tested? You can leave it empty." },
  defend: { about: FOLDER, files: true },
  remember: { request: "What should NOVA remember, word for word?" },
  memories: {},
  forget: { about: "Which number?", note: "\u201cShow everything NOVA remembers\u201d lists the numbers. A forgotten memory can't be brought back." },
  connect: { about: "Which program? Leave it empty to list them.", note: "Only programs you listed yourself in nova_programs.json can be used." },
  use: { about: "Which program?", note: "You have to review a program before NOVA can use it.", request: "What should it do?" },
};
let timer = null, page = "ask", show = "all", skip = 0, asked = 0;
const NO_WORK = { id: null, seen: 0, begun: false, busy: false };
const TELL = {
  granted: "Windows notifies you when NOVA needs your answer and you are looking at something else.",
  denied: "This browser blocks NOVA's notifications. You can allow them in its settings for this page.",
};
let looking = false, drawn = "", told = null;
let folders = [], visit = 0, work = NO_WORK, shown = null, following = null, listed = "";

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
  $("password").value = $("second-code").value = "";
  $("password").focus();
}

function showInside() {
  $("sign-in").hidden = true;
  $("inside").hidden = false;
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
    folders = found.folders;
    $("talking").hidden = false;
    $("again").hidden = true;
    chooseKind();
    drawWork(found, sent);
    follow();
    showModels();
    drawTell();
    return "NOVA uses the model on this computer. It can be wrong. The conversation is not saved.";
  };
}

function chooseKind() {
  const kind = KINDS[$("kind").value];
  $("about-part").hidden = !kind.about;
  $("about-label").textContent = kind.about || "";
  $("about-note").textContent = kind.files ? "NOVA can look in: " + folders.join(", ")
    + ". To change that, start the dashboard with --folder." : kind.note || "";
  $("request-part").hidden = !kind.request;
  $("request-label").textContent = kind.request || "";
}

function drawModels(found) {
  const names = found.models.includes(found.model) ? found.models : [found.model, ...found.models];
  $("model").replaceChildren(...names.map((name) => {
    const option = make("option", name);
    option.value = name;
    option.selected = name === found.model;
    return option;
  }));
  $("model").disabled = found.models.length === 0;
  $("model-note").textContent = found.note
    || (found.models.includes(found.model) ? "" : "The one chosen now isn't on this computer.");
}

async function showModels() {
  const mine = visit;
  try {
    const found = await call("GET", "/api/models", null, true);
    if (mine === visit) drawModels(found);
  } catch (error) {
    if (!(error instanceof NotNow)) throw error;
    if (mine === visit) $("model-note").textContent = error.message;
  }
}

async function chooseModel() {
  const mine = visit;
  $("model").disabled = true;
  let note = "";
  try {
    const found = await call("POST", "/api/model", { name: $("model").value });
    note = "Everything you send from now on goes to " + found.model + ", until the dashboard stops.";
  } catch (error) {
    if (!(error instanceof NotNow)) throw error;
    note = error.message;
  }
  if (mine !== visit) return;
  await showModels();  // what is really in use now
  if (mine === visit) $("model-note").textContent = note;
}

function mayTell() {
  return "Notification" in window ? Notification.permission : "denied";
}

function drawTell() {
  $("tell").hidden = mayTell() !== "default";
  $("tell-note").textContent = TELL[mayTell()] || "";
}

function tell(question) {  // Windows may show this to anyone, so it says nothing of the work
  if (told) told.close();
  told = null;
  if (!question || document.hasFocus() || mayTell() !== "granted") return;
  told = new Notification(NAME + " needs your answer", {
    body: "Open the dashboard to see what it asks.", tag: "nova" });
  told.onclick = () => {
    window.focus();
    turnTo("ask");
  };
}

function clearTalk() {
  work = NO_WORK;
  $("talk").replaceChildren();
  $("ask-note").textContent = $("request").value = $("about").value = "";
  drawState({ waiting: [] });
}

function drawWork(found, sent) {
  if (sent !== work.id) return;  // something newer has begun since
  if (found.id === null) {
    work = { ...NO_WORK, busy: found.busy };
  } else {
    if (found.id !== work.id || !work.begun) {  // it has just begun, or the page was loaded again
      work = { id: found.id, seen: 0, begun: true, busy: true };
      $("talk").append(make("p", found.request, "mine"));
    }
    const fresh = found.lines.slice(Math.max(0, work.seen - (found.count - found.lines.length)));
    $("talk").append(...fresh.map((line) => make("p", line.text.trim(), line.kind)));
    if (fresh.length) $("working").scrollIntoView({ block: "nearest" });
    work.seen = Math.max(work.seen, found.count);
    work.busy = found.busy || found.waiting.length > 0;
    if (!found.busy && found.next) work = { ...NO_WORK, id: found.next, busy: true };
  }
  drawState(found);
}

function drawLists(found) {
  const now = JSON.stringify([found.busy && found.steps, found.step, found.waiting]);
  if (now === listed) return;  // or a button would change under the pointer
  listed = now;
  const steps = (found.busy && found.steps) || [];
  $("steps").hidden = steps.length === 0;
  $("steps").replaceChildren(...steps.map((text, number) => {
    const at = number + 1 < found.step ? "Done" : number + 1 === found.step ? "Now" : "Next";
    return make("li", at + ": " + text, at === "Now" ? "now" : "soft");
  }));
  $("line").hidden = found.waiting.length === 0;
  $("waiting").replaceChildren(...found.waiting.map((one) => {
    const line = make("li"), remove = make("button", "Remove", "quiet");
    remove.setAttribute("aria-label", "Remove: " + one.request);
    remove.addEventListener("click", () => stop(one.id, remove));
    line.append(make("span", one.request), remove);
    return line;
  }));
}

function drawState(found) {
  const question = found.question || null;
  drawLists(found);
  $("fresh").disabled = work.busy;
  $("stop").hidden = !(work.begun && found.busy);
  if ($("stop").hidden) $("stop").disabled = false;
  $("working").textContent = work.busy && !question ? "NOVA is working…" : "";
  $("needs").hidden = !question || page === "ask";
  document.title = question ? "Your answer is needed - " + NAME : NAME;
  if ((question && question.id) === shown) return;  // or it would wipe what is being typed
  shown = question && question.id;
  tell(question);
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
      const button = make("button",
        (option.name.length > 1 ? option.name + ": " : "") + option.about, "quiet");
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

async function stop(id, button) {
  button.disabled = true;
  if (!await attempt(() => call("POST", "/api/stop", { id }))) button.disabled = false;
  follow();
}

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
      if (work.id !== sent) pause = 0;  // the next one has begun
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

async function showActivity(auto) {
  const found = await call("POST", "/api/activity", { show, skip }, auto);
  return () => {
    const now = JSON.stringify(found);
    if (auto && now === drawn) return $("summary").textContent;  // or a selection would be lost
    drawn = now;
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
  drawn = "";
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
  clearInterval(timer);
  if (EVERY[page]) {
    timer = setInterval(() => {  // older entries stay put while you read them
      if (!document.hidden && !looking && skip === 0) look(true);
    }, EVERY[page]);
  }
  if (page === "ask") $("needs").hidden = true;
  else $("needs").hidden = shown === null;
  look(false);
}

async function look(auto) {
  const mine = asked += 1;  // only the newest question may change the page
  looking = true;
  if (!auto) {
    $("again").disabled = true;
    $("summary").textContent = "Checking…";
  }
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
    if (mine === asked) looking = $("again").disabled = false;
  }
}

$("sign-in").querySelector("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const body = { password: $("password").value };
  if (!$("second").hidden) body.code = $("second-code").value;
  $("enter").disabled = true;
  $("sign-in-note").textContent = "";
  try {
    const found = await call("POST", "/api/sign-in", body);
    sessionStorage.setItem(KEY, found.token);
    $("password").value = $("second-code").value = "";
    showInside();
  } catch (error) {
    if (!(error instanceof NotNow)) throw error;
    $("sign-in-note").textContent = error.message;
    $("second-code").value = "";
    $("password").select();
  } finally {
    $("enter").disabled = false;
  }
});

$("pages").addEventListener("click", (event) => {
  if (event.target.dataset.page) turnTo(event.target.dataset.page);
});
$("needs").addEventListener("click", () => turnTo("ask"));
$("kind").addEventListener("change", () => {
  $("about").value = "";  // a file's name is no use as a program's
  chooseKind();
});
$("model").addEventListener("change", chooseModel);
$("tell").addEventListener("click", async () => {
  await Notification.requestPermission();
  drawTell();
});
$("ask").addEventListener("submit", async (event) => {
  event.preventDefault();
  const kind = $("kind").value, request = KINDS[kind].request ? $("request").value : "";
  $("send").disabled = true;
  const found = await attempt(() => call("POST", "/api/ask", {
    kind, request, about: KINDS[kind].about ? $("about").value : "" }));
  $("send").disabled = false;
  if (!found) return;
  $("request").value = "";
  work = { ...work, busy: true };  // follow() finds it, after what is already there
  follow();
});
$("stop").addEventListener("click", () => stop(work.id, $("stop")));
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
