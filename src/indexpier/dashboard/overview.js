"use strict";

const overviewMessages = {
  en: {
    navigation: "Sections", skip: "Skip to content", overview: "Overview", overviewTitle: "Index overview",
    reopen: "Reload index", find: "Search files", vitals: "Resource use and response time",
    readings: "Measurements", when: "Local time", latency: "Response time", rss: "Process memory",
    sampling: "Memory and disk every 5s", paused: "Sampling paused", pause: "Pause", resume: "Resume",
    folders: "Indexed folders", folderCol: "Folder", share: "Share", filter: "Filter folders",
    folderHelp: "Files and passages in each direct parent folder. Share is the percentage of all passages.",
    noFolders: "No indexed folders match.", rootFiles: "Root files", previous: "Previous folders",
    next: "Next folders", recent: "Recent searches", forget: "Clear", more: "Show all", less: "Show fewer",
    noRecent: "Search a file to see response times here.", examplesRun: "Run samples",
    tab: "This tab only", sample: "Sample", recorded: "searches", peak: "Peak",
    waiting: "Awaiting first search", context: "AI context",
    copyContext: "Copy JSON", sources: "Sources", skipped: "Skipped changed or unavailable passages",
    noContext: "No verified text fits this budget.", budget: "JSON size", rerun: "Run search again",
    privacy: "Local session · Recent searches stay in this tab",
  },
  ko: {
    navigation: "화면 선택", skip: "본문으로 이동", overview: "개요", overviewTitle: "색인 현황",
    reopen: "색인 다시 열기", find: "파일 검색", vitals: "리소스 사용량과 응답 시간",
    readings: "측정 기록", when: "측정 시각", latency: "응답 시간", rss: "프로세스 메모리",
    sampling: "메모리·디스크 5초 간격", paused: "측정 중지됨", pause: "일시 정지", resume: "계속 측정",
    folders: "색인된 폴더", folderCol: "폴더", share: "문단 비중", filter: "폴더 찾기",
    folderHelp: "각 파일이 속한 폴더별 파일 수, 문단 수, 전체 문단에서 차지하는 비중입니다.",
    noFolders: "해당하는 폴더가 없습니다.", rootFiles: "최상위 파일", previous: "이전 폴더",
    next: "다음 폴더", recent: "최근 검색", forget: "지우기", more: "모두 보기", less: "접기",
    noRecent: "검색하면 이곳에 응답 시간이 표시됩니다.", examplesRun: "예제 실행",
    tab: "현재 탭에서만 표시", sample: "예제", recorded: "회 검색", peak: "최고",
    waiting: "첫 검색 대기 중", context: "AI에 보낼 문단",
    copyContext: "JSON 복사", sources: "출처", skipped: "변경되거나 읽을 수 없어 제외한 문단",
    noContext: "이 한도에 맞는 검증된 본문이 없습니다.", budget: "JSON 크기", rerun: "다시 검색",
    privacy: "로컬 실행 · 최근 검색어는 이 탭에만 표시돼요",
  }
};

let inventory = null;
let sampleGeneration = 0;
let runningDemo = false;
let expanded = false;
let paused = false;
const resources = [];
const recent = [];

function node(tag, text, css) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (css) el.className = css;
  return el;
}

function shape(tag, attrs) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
  return el;
}

function symbol(name) {
  const icon = shape("svg", {"aria-hidden": "true"});
  icon.append(shape("use", {href: "#s-" + name}));
  return icon;
}

function section(name, focus = true) {
  const home = name === "overview";
  $("overview").hidden = !home;
  $("explorer").hidden = home;
  $("show-" + name).setAttribute("aria-current", "page");
  $(home ? "show-search" : "show-overview").removeAttribute("aria-current");
  document.title = "IndexPier · " + t(home ? "overviewTitle" : "title");
  if (focus) {
    (home ? $("overview-title") : input).focus({preventScroll: true});
    if (!home) input.select();
    window.scrollTo(0, 0);
  }
}

function clockLabel(when) {
  return new Date(when).toLocaleTimeString(language, {hour12: false, hour: "2-digit",
    minute: "2-digit", second: "2-digit"});
}

function recordSample(data) {
  if (data.folders) inventory = data.folders;
  if ("rss_bytes" in data) {
    resources.push({when: Date.now(), memory: data.rss_bytes, disk: data.index.bytes});
    if (resources.length > 60) resources.shift();
  }
}

function recordSearch(query, hits, total, engine, sample) {
  const row = {query, count: hits.length, total, engine, sample, when: Date.now()};
  recent.unshift(row);
  if (recent.length > 20) recent.pop();
}

// Folder pages and live readings are independent of typing and never log a query.
async function sample(action = "sample", offset = inventory?.offset || 0) {
  if (!token || !info || (action === "sample" && (document.hidden || paused || busy))) return;
  const term = $("filter").value.trim();
  const gen = ++sampleGeneration;
  try {
    const {data} = await post(action, {term, offset});
    if (gen !== sampleGeneration || term !== $("filter").value.trim() || !info) return;
    if (data.index.revision < info.revision) return;
    if (data.index.revision !== info.revision) {
      last = null;
      times.length = 0;
      timing();
      results();
    }
    info = data.index;
    if (state === "offline") { state = "ready"; problem = ""; }
    recordSample(data);
    describe();
    controls();
    // Keep keyboard focus on the current history button during sampling.
    overview(false);
  } catch (error) {
    if (gen !== sampleGeneration) return;
    problem = error.message === "session" ? "session" : "network";
    state = "offline";
    controls();
  }
}

function folderTable() {
  const rows = inventory?.items || [];
  $("filter").placeholder = t("filter");
  set("folder-count", info ? format(info.folder_count) : "");
  $("no-folders").hidden = !info || Boolean(rows.length);
  $("directories").replaceChildren(...rows.map(item => {
    const row = node("tr");
    const name = node("th");
    name.scope = "row";
    const folder = node("div");
    const path = node("bdi", item.path === "." ? t("rootFiles") : item.path);
    path.title = item.path;
    folder.append(symbol("folder"), path);
    name.append(folder);
    const share = node("td");
    const meter = node("meter");
    meter.min = 0;
    meter.max = info.passages;
    meter.value = item.passages;
    meter.setAttribute("aria-hidden", "true");
    const rate = 100 * item.passages / info.passages;
    share.append(meter, node("span", (rate < 1 ? "<1" : Math.round(rate)) + "%"));
    row.append(name, node("td", format(item.files)), node("td", format(item.passages)), share);
    return row;
  }));
  const offset = inventory?.offset || 0;
  const end = offset + rows.length;
  const count = inventory?.total || 0;
  set("range", count ? `${format(offset + 1)}–${format(end)} / ${format(count)}` : "0");
  set("totals", info ? `${t("files")} ${format(info.files)} · ${t("passages")} ${format(info.passages)}` : "");
  $("previous").disabled = !offset;
  $("next").disabled = end >= count;
}

function recentList() {
  $("forget").disabled = !recent.length;
  $("no-recent").hidden = Boolean(recent.length);
  $("show-more").hidden = recent.length <= 6;
  set("show-more", t(expanded ? "less" : "more"));
  $("run-demo").hidden = info?.mode !== "demo";
  set("recent-summary", t("tab"));
  $("recent-list").replaceChildren(...recent.slice(0, expanded ? 20 : 6).map(row => {
    const li = node("li");
    const repeat = node("button");
    repeat.title = `${t("rerun")} · ${row.query} · ${clockLabel(row.when)} · ${t("results")} ${row.count}`;
    repeat.append(symbol("time"), node("bdi", row.query), node("small",
      row.sample ? t("sample") : clockLabel(row.when)), node("span", rounded(row.total) + " ms"), symbol("next"));
    repeat.onclick = () => {
      if (busy || runningDemo) return;
      input.value = row.query;
      section("search");
      search();
    };
    repeat.disabled = !info || busy || runningDemo;
    li.append(repeat);
    return li;
  }));
}

function lineChart(values, id) {
  const svg = shape("svg", {viewBox: "0 0 320 68", preserveAspectRatio: "none", "aria-hidden": "true"});
  for (const y of [10, 35, 60]) svg.append(shape("path", {d: `M0 ${y}H320`, class: "grid-rule"}));
  if (!values.length) return svg;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const range = Math.max(max - min, max * .02, .001);
  const mid = (min + max) / 2;
  const points = values.map((v, i) => [values.length === 1 ? 315 : 4 + i * 311 / (values.length - 1),
    35 - 51 * (v - mid) / range]);
  const path = "M" + points.map(([x, y]) => x + "," + y).join(" L");
  if (points.length > 1) {
    const gradient = shape("linearGradient", {id: "fade-" + id, x1: "0%", y1: "0%", x2: "0%", y2: "100%"});
    for (const [offset, opacity] of [[0, .22], [1, 0]]) {
      gradient.append(shape("stop", {offset, "stop-color": "currentColor", "stop-opacity": opacity}));
    }
    svg.append(gradient, shape("path", {d: path + " V68 H4 Z", fill: "url(#fade-" + id + ")", stroke: "none"}),
      shape("path", {d: path, class: "series"}));
  }
  const [cx, cy] = points[points.length - 1];
  svg.append(shape("circle", {cx, cy, r: 4, fill: "currentColor", stroke: "none"}));
  return svg;
}

function plot(name, icon, values, secondary) {
  const el = node("figure", undefined, name);
  const label = node("figcaption");
  label.append(symbol(icon), t(name));
  const value = node("strong");
  const ms = name === "latency";
  if (values.length) {
    const latest = values[values.length - 1];
    const [number, unit] = ms ? [rounded(latest), "ms"] : bytes(latest);
    value.append(String(number), node("small", unit));
  } else {
    value.textContent = "—";
  }
  el.setAttribute("aria-describedby", "measurements");
  el.append(label, value, lineChart(values, name), node("span", secondary));
  return el;
}

function plots() {
  const times = recent.map(item => item.total).reverse();
  const sorted = [...times].sort((a, b) => a-b);
  const n = sorted.length;
  const median = n ? (sorted[Math.floor(n/2)] + sorted[Math.floor((n-1)/2)])/2 : 0;
  const ram = resources.map(item => item.memory).filter(v => v !== null);
  const disk = resources.map(item => item.disk);
  const noun = language === "ko" ? t("recorded") : n === 1 ? " search" : " searches";
  const timings = n ? `${t("median")} ${rounded(median)} ms · ${n}${noun}` : t("waiting");
  $("plots").replaceChildren(
    plot("latency", "wave", times, timings),
    plot("rss", "memory", ram, info ? t("peak") + " " + bytes(info.peak_bytes).join(" ") : "—"),
    plot("disk", "disk", disk, info ? `${t("files")} ${format(info.files)} · ${t("passages")} ${format(info.passages)}` : "—")
  );
  set("sampling", t(paused ? "paused" : "sampling"));
  set("pause", t(paused ? "resume" : "pause"));
  if (!$("samples-panel").hidden) {
    const samples = [...resources, ...recent].sort((a, b) => b.when-a.when);
    $("measurements-body").replaceChildren(...samples.map(x => {
      const row = node("tr");
      row.append(node("th", clockLabel(x.when)), node("td", x.total === undefined ? "—" : rounded(x.total) + " ms"),
        node("td", x.memory ? bytes(x.memory).join(" ") : "—"), node("td", x.disk ? bytes(x.disk).join(" ") : "—"));
      row.firstChild.scope = "row";
      return row;
    }));
  }
}

function overview(updateHistory = true) {
  set("source-name", info?.name || "—");
  set("source-mode", info ? $("mode").textContent : "");
  set("source-rev", info ? $("revision").textContent : "");
  $("reopen").disabled = $("refresh").disabled;
  $("run-demo").disabled = busy || runningDemo || !info;
  $("find").disabled = !info;
  folderTable();
  if (updateHistory) recentList();
  plots();
}

function evidence() {
  const value = last?.evidence;
  $("context-tools").hidden = !last?.hits.length || !info?.context;
  $("context-panel").hidden = !value || !last.showEvidence;
  $("context-button").setAttribute("aria-expanded", String(!$("context-panel").hidden));
  set("context-summary", "");
  $("context-sources").replaceChildren();
  if (!value) return;
  const parsed = JSON.parse(value.packet);
  const units = value.unit === "bytes" ? "B" : "tokens · o200k_base";
  set("context-summary", `${t("sources")} ${parsed.sources.length} · ${rounded(value.search_ms)} ms`);
  set("context-cost", `${t("budget")} ${value.used} / ${value.budget} ${units}`);
  for (const item of parsed.sources) {
    const block = node("article");
    const range = item.line === item.end_line ? item.line : item.line + "–" + item.end_line;
    const label = node("bdi", item.path + ":" + range + (item.partial ? " …" : ""));
    block.append(label, node("p", item.text));
    $("context-sources").append(block);
  }
  if (!parsed.sources.length) $("context-sources").append(node("p", t("noContext")));
  $("context-skipped").hidden = !parsed.skipped;
  set("context-skipped", t("skipped") + " " + parsed.skipped);
}

function initOverview() {
  $("show-overview").onclick = () => section("overview");
  $("find").onclick = $("show-search").onclick = () => section("search");
  $("reopen").onclick = () => request("refresh");
  $("previous").onclick = () => sample("folders", Math.max(0, inventory.offset - inventory.size));
  $("next").onclick = () => sample("folders", inventory.offset + inventory.size);
  let filterTimer;
  $("filter").oninput = () => {
    clearTimeout(filterTimer);
    filterTimer = setTimeout(() => sample("folders", 0), 150);
  };
  $("forget").onclick = () => {
    recent.length = times.length = 0;
    expanded = false;
    input.value = "";
    last = null;
    timing();
    controls();
    results();
    overview();
  };
  $("show-more").onclick = () => { expanded = !expanded; recentList(); };
  $("run-demo").onclick = runSamples;
  $("pause").onclick = () => {
    paused = !paused;
    plots();
    if (!paused) sample();
  };
  $("measurements").onclick = () => {
    const panel = $("samples-panel");
    panel.hidden = !panel.hidden;
    $("measurements").setAttribute("aria-expanded", String(!panel.hidden));
    plots();
  };
  $("context-button").onclick = () => {
    if (!last) return;
    if (last.showEvidence) {
      last.evidence = null;
      last.showEvidence = false;
      evidence();
    } else request("context", {query: last.query});
  };
  $("copy-context").onclick = async () => {
    if (!last?.evidence) return;
    try {
      await navigator.clipboard.writeText(last.evidence.packet);
      set("announcement", t("copied"));
      glyph($("copy-context"), "check");
      setTimeout(() => glyph($("copy-context"), "copy"), 1700);
    } catch {
      problem = "copyError";
      controls();
    }
  };
  setInterval(() => sample(), 5000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) sample(); });
}

async function runSamples() {
  if (busy || runningDemo || info?.mode !== "demo") return;
  runningDemo = true;
  const previous = input.value;
  for (const query of ["retry", "東京", "서울", "上海", "alertas", language === "ko" ? "백업" : "backup"]) {
    if (!info) break;
    await request("search", {query, limit: Number($("limit").value)}, true);
  }
  runningDemo = false;
  input.value = previous || last?.query || "";
  if (last && input.value !== last.query) last = null;
  results();
  controls();
  overview();
}
