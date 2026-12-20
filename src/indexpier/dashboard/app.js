"use strict";

const messages = {
  en: {
    title: "Search documents", search: "Search", placeholder: "Enter a word or phrase",
    clear: "Clear search", examples: "Try", results: "Results", limit: "Show up to",
    index: "Index status", refresh: "Reopen the index", files: "Files", passages: "Passages",
    disk: "Index size", memory: "Process peak RAM", time: "Response time", reset: "Reset",
    total: "Round trip", engine: "Search", median: "Median", samples: "Recent searches",
    timeHelp: "Round trip includes the browser request. Search covers ranking and preview lookup.",
    preview: "Each preview shows the first nonempty line. A match can occur later in the passage.",
    privacy: "Local only · No search history saved", shortcut: "Focus search",
    ready: "Connected", offline: "Disconnected", loading: "Connecting…", working: "Searching…",
    db: "Folder index", snapshot: "Read-only snapshot", demo: "Demo index", revision: "Revision",
    copy: "Copy path and lines", copied: "Copied", copyError: "Could not copy. Select the path to copy it manually.",
    score: "Score", lines: "Lines", start: "Find a passage", hint: "Search this index by content to see files and line numbers.",
    none: "No matches", retry: "Try a shorter word or check the selected index.",
    empty: "This index is empty", populate: "Index files first, then reopen the index.",
    session: "Open the private link printed in your terminal to connect to this session.",
    network: "Connection lost. Check that the dashboard is running, then reopen the terminal link.",
    input: "Enter a search term of up to 256 characters.", reopened: "Index reopened",
    error: "Cannot read this index. Check the index on disk, then reopen it with the refresh button.",
  },
  ko: {
    title: "문서 검색", search: "검색", placeholder: "단어나 문구를 입력하세요",
    clear: "검색어 지우기", examples: "예시", results: "검색 결과", limit: "최대 표시",
    index: "색인 상태", refresh: "색인 다시 열기", files: "파일", passages: "문단",
    disk: "색인 크기", memory: "프로세스 최고 메모리", time: "응답 시간", reset: "초기화",
    total: "전체 응답", engine: "검색 처리", median: "중앙값", samples: "최근 검색",
    timeHelp: "전체 응답에는 브라우저 왕복 시간이 포함돼요. 검색 처리는 순위 계산과 미리보기 조회에 걸린 시간이에요.",
    preview: "미리보기에는 비어 있지 않은 첫 줄이 나와요. 검색어는 문단의 다음 줄에 있을 수 있어요.",
    privacy: "로컬 실행 · 검색 기록 저장 안 함", shortcut: "검색창으로 이동",
    ready: "연결됨", offline: "연결 끊김", loading: "연결 중…", working: "검색 중…",
    db: "폴더 색인", snapshot: "읽기 전용 스냅샷", demo: "예제 색인", revision: "버전",
    copy: "경로와 줄 번호 복사", copied: "복사했어요", copyError: "복사하지 못했어요. 경로를 직접 선택해 복사하세요.",
    score: "점수", lines: "줄", start: "문단을 찾아보세요", hint: "본문에 있는 단어를 검색하면 파일과 줄 번호가 표시돼요.",
    none: "일치하는 문단이 없어요", retry: "검색어를 줄이거나 선택한 색인을 확인하세요.",
    empty: "색인이 비어 있어요", populate: "파일을 색인한 뒤 색인 다시 열기를 눌러 주세요.",
    session: "터미널에 표시된 비공개 링크를 열어 이 세션에 연결하세요.",
    network: "연결이 끊겼어요. 대시보드가 실행 중인지 확인하고 터미널의 링크를 다시 열어 주세요.",
    input: "검색어를 1~256자로 입력하세요.", reopened: "색인을 다시 열었어요",
    error: "색인을 읽을 수 없어요. 파일을 확인하고 색인 다시 열기를 눌러 주세요.",
  }
};

for (const language of ["en", "ko"]) Object.assign(messages[language], overviewMessages[language]);

const $ = id => document.getElementById(id);
const set = (id, text) => { $(id).textContent = text; };
const key = new URLSearchParams(location.hash.slice(1)).get("session");
const token = key || sessionStorage.getItem("session");
if (key) {
  sessionStorage.setItem("session", token);
  history.replaceState(null, "", location.pathname);
}
let language = sessionStorage.getItem("language") || (navigator.language.startsWith("ko") ? "ko" : "en");
let info = null;
let busy = false;
let last = null;
let problem = "";
let state = "loading";
const times = [];
const t = key => messages[language][key];
const format = n => n.toLocaleString(language);
const input = $("query");
const glyph = (button, name) => button.querySelector("use").setAttribute("href", "#s-" + name);

function bytes(value) {
  const units = ["B", "kB", "MB", "GB", "TB"];
  let i = 0;
  while (value >= 1000 && i < units.length - 1) {
    value /= 1000;
    i++;
  }
  return [Number(value.toFixed(value < 100 && i ? 1 : 0)), units[i]];
}

function measure(id, value, unit) {
  const small = document.createElement("small");
  small.textContent = unit;
  $(id).replaceChildren(String(value), small);
}

function rounded(ms) {
  if (ms === 0) return "0";
  if (ms < .01) return "<0.01";
  return ms.toFixed(ms >= 100 ? 0 : ms >= 10 ? 1 : 2);
}

function controls() {
  $("clear").hidden = !input.value;
  input.readOnly = $("clear").disabled = busy;
  $("submit").disabled = $("limit").disabled = busy || !info || !info.passages;
  $("refresh").disabled = busy || !token || problem === "session";
  $("reopen").disabled = $("refresh").disabled;
  $("context-button").disabled = busy;
  $("run-demo").disabled = busy || runningDemo || !info;
  $("reset").disabled = busy || !times.length;
  $("connection").dataset.state = state;
  set("connection", t(state));
  set("problem", t(problem) || "");
  $("problem").hidden = !problem;
  $("search").setAttribute("aria-busy", String(busy));
  $("examples").querySelectorAll("button").forEach(button => { button.disabled = busy; });
}

function describe() {
  $("examples").hidden = info?.mode !== "demo";
  if (!info) {
    for (const key of ["files", "passages", "disk", "memory", "folder"]) set(key, "—");
    for (const key of ["version", "mode", "revision"]) set(key, "");
    return;
  }
  set("folder", info.name);
  set("mode", info.format ? `${t(info.mode)} · ${info.format}` : t(info.mode));
  set("revision", t("revision") + " " + info.revision);
  set("files", format(info.files));
  set("passages", format(info.passages));
  document.querySelector(".totals").classList.toggle("large", info.passages >= 100000);
  measure("disk", ...bytes(info.bytes));
  set("memory", bytes(info.peak_bytes).join(" "));
  set("version", "IndexPier " + info.version);
}

function timing() {
  const chart = $("history").querySelector("svg");
  chart.replaceChildren();
  $("history").hidden = times.length < 2;
  if (!times.length) {
    set("total", "—");
    set("engine", "—");
    set("last-time", "");
    return;
  }
  const latest = times[times.length - 1];
  set("last-time", t("total") + " " + rounded(latest.total) + " ms");
  measure("total", rounded(latest.total), "ms");
  measure("engine", rounded(latest.engine), "ms");
  if (times.length < 2) return;
  const values = times.map(r => r.total);
  const peak = Math.max(...values, .001);
  const step = 300 / values.length;
  const width = Math.min(24, step * .66);
  for (const [i, value] of values.entries()) {
    const bar = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    const height = 62 * value / peak;
    bar.setAttribute("class", "bar");
    bar.setAttribute("x", (i + .5) * step - width / 2);
    bar.setAttribute("y", 65 - height);
    bar.setAttribute("width", width);
    bar.setAttribute("height", height);
    bar.setAttribute("rx", 2);
    const title = document.createElementNS(bar.namespaceURI, "title");
    title.textContent = rounded(value) + " ms";
    bar.append(title);
    chart.append(bar);
  }
  values.sort((a, b) => a - b);
  const mid = Math.floor(values.length / 2);
  const median = (values[mid] + values[values.length - mid - 1]) / 2;
  set("samples", t("samples") + " · " + values.length);
  set("median", t("median") + " " + rounded(median) + " ms");
}

function excerpt(container, text, query) {
  const words = [...new Set(query.split(/\s+/).filter(Boolean))].sort((a, b) => b.length - a.length);
  const escaped = words.map(s => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const match = new RegExp(escaped.join("|"), "giu");
  let offset = 0;
  for (const hit of text.matchAll(match)) {
    const mark = document.createElement("mark");
    mark.textContent = hit[0];
    container.append(text.slice(offset, hit.index), mark);
    offset = hit.index + hit[0].length;
  }
  container.append(text.slice(offset));
}

function renderHit(hit) {
  const row = $("hit-template").content.firstElementChild.cloneNode(true);
  const split = hit.path.lastIndexOf("/") + 1;
  row.querySelector(".path").textContent = hit.path.slice(0, split);
  row.querySelector("strong").textContent = hit.path.slice(split);
  const range = hit.line === hit.end_line ? String(hit.line) : hit.line + "–" + hit.end_line;
  row.querySelector(".lines").textContent = language === "ko" ? range + "줄" : t("lines") + " " + range;
  excerpt(row.querySelector(".excerpt"), hit.preview, last.query);
  row.querySelector(".score").textContent = t("score") + " " + Number(hit.score.toPrecision(4));
  const button = row.querySelector("button");
  button.title = t("copy");
  button.setAttribute("aria-label", t("copy") + " · " + hit.path);
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(hit.path + ":" + hit.line + "-" + hit.end_line);
      button.dataset.done = "true";
      glyph(button, "check");
      set("announcement", t("copied"));
      setTimeout(() => { delete button.dataset.done; glyph(button, "copy"); }, 1500);
    } catch {
      problem = "copyError";
      controls();
    }
  };
  return row;
}

function results() {
  evidence();
  const hits = last?.hits || [];
  set("count", last ? format(hits.length) : "");
  $("empty").hidden = Boolean(hits.length || !info);
  $("preview-note").hidden = !hits.length;
  $("empty").querySelector("strong").textContent = t(!info?.passages ? "empty" : last ? "none" : "start");
  $("empty").querySelector("p").textContent = t(!info?.passages ? "populate" : last ? "retry" : "hint");
  $("hits").replaceChildren(...hits.map(renderHit));
}

function localize() {
  document.documentElement.lang = language;
  section($("overview").hidden ? "search" : "overview", false);
  $("language").querySelector("span").textContent = language === "ko" ? "English" : "한국어";
  input.placeholder = t("placeholder");
  document.querySelectorAll("[data-text]").forEach(el => { el.textContent = t(el.dataset.text); });
  document.querySelectorAll("[data-label]").forEach(el => {
    el.title = t(el.dataset.label);
    el.setAttribute("aria-label", el.title);
  });
  const buttons = [];
  for (const word of [language === "ko" ? "백업" : "backup", "retry", "東京", "上海", "alertas"]) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = word;
    button.onclick = () => { input.value = word; search(); };
    buttons.push(button);
  }
  $("examples").replaceChildren($("examples").firstElementChild, ...buttons);
  describe();
  timing();
  results();
  controls();
  overview();
}

async function post(action, payload) {
  if (!token) throw new Error("session");
  const start = performance.now();
  const response = await fetch("/api/" + action, {
    method: "POST", headers: {"Content-Type": "application/json", "X-IndexPier": token},
    body: JSON.stringify(payload), cache: "no-store", credentials: "omit"
  });
  if (!response.ok) {
    throw new Error(response.status === 403 ? "session" : response.status === 400 ? "input" : "error");
  }
  const data = await response.json();
  return {data, total: performance.now() - start};
}

async function request(action, payload = {}, demo = false) {
  if (busy) return;
  ++sampleGeneration;
  busy = true;
  problem = "";
  controls();
  set("announcement", t(action === "search" ? "working" : "loading"));
  try {
    const {data, total} = await post(action, payload);
    if (info && (data.index.revision !== info.revision || data.index.name !== info.name)) {
      times.length = 0;
      last = null;
      inventory = null;
    }
    info = data.index;
    if (action === "refresh") $("filter").value = "";
    recordSample(data);
    state = "ready";
    if (action === "search") {
      last = {query: payload.query, hits: data.hits};
      times.push({total, engine: data.search_ms});
      recordSearch(payload.query, data.hits, total, data.search_ms, demo);
      if (times.length > 20) times.shift();
      set("announcement", t("results") + " " + last.hits.length + ", " + rounded(total) + " ms");
    } else if (action === "context") {
      if (last && last.query === payload.query) {
        last.evidence = data;
        last.showEvidence = true;
      }
      set("announcement", last ? t("context") : t("reopened"));
    } else {
      set("announcement", t(action === "refresh" ? "reopened" : "ready"));
    }
  } catch (e) {
    problem = ["input", "session", "error"].includes(e.message) ? e.message : "network";
    state = problem === "input" ? "ready" : "offline";
    if (state === "offline") {
      info = null;
      inventory = null;
      times.length = 0;
    }
    last = null;
    set("announcement", "");
  } finally {
    busy = false;
    describe();
    timing();
    results();
    controls();
    overview();
    if (info && !inventory) sample("folders", 0);
  }
}

function search() {
  const query = input.value.trim();
  if (busy || !info) return;
  if (!query) {
    problem = "input";
    controls();
    input.focus();
    return;
  }
  return request("search", {query, limit: Number($("limit").value)});
}

$("language").onclick = () => {
  language = language === "ko" ? "en" : "ko";
  sessionStorage.setItem("language", language);
  localize();
};
$("search").onsubmit = event => { event.preventDefault(); search(); };
$("limit").onchange = () => { if (input.value.trim()) search(); };
$("refresh").onclick = async () => {
  const rerun = last && last.query === input.value.trim();
  await request("refresh");
  if (rerun && info?.passages) await search();
};
$("reset").onclick = () => { times.length = 0; timing(); controls(); };
$("clear").onclick = () => {
  input.value = "";
  last = null;
  if (info) problem = "";
  results();
  controls();
  input.focus();
};
input.oninput = () => {
  if (last && last.query !== input.value.trim()) { last = null; results(); }
  if (problem === "input") problem = "";
  controls();
};
document.addEventListener("keydown", e => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    section("search");
  }
});
document.querySelectorAll("kbd").forEach(el => {
  el.textContent = /Mac|iPad|iPhone/.test(navigator.platform) ? "⌘ K" : "Ctrl K";
});
initOverview();
localize();
request("status").then(() => {
  if (info?.mode === "demo" && !input.value) runSamples();
});
