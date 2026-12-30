/* 红利股票跟踪 - 前端逻辑（原生JS + ECharts） */
"use strict";
/* 版本标识：控制台输入 window.APP_VERSION 可确认浏览器加载的是否最新版（排查缓存用） */
const APP_VERSION = "2026-12-30-integrated-v1";
try { console.log("[红利股] app.js 版本:", APP_VERSION); } catch (e) { /* 忽略 */ }

window.APP_VERSION = APP_VERSION;
const $ = (s) => document.querySelector(s);
const jsonCache = new Map();
const moduleLoads = new Map();
const JSON_CACHE_LIMIT = 24;
const JSON_CACHE_TTL = 5 * 60 * 1000;

// Share in-flight requests and retain a bounded cache during this page session.
function readJSON(path) {
  const cached = jsonCache.get(path);
  if (cached && Date.now() - cached.time < JSON_CACHE_TTL) {
    jsonCache.delete(path);
    jsonCache.set(path, cached);
    return cached.promise;
  }
  const entry = { time: Date.now(), promise: null };
  entry.promise = fetch(path).then((response) => {
    if (!response.ok) {
      const error = new Error("HTTP " + response.status + "：" + path);
      error.status = response.status;
      throw error;
    }
    return response.json();
  }).catch((error) => {
    if (jsonCache.get(path) === entry) jsonCache.delete(path);
    throw error;
  });
  jsonCache.set(path, entry);
  while (jsonCache.size > JSON_CACHE_LIMIT) jsonCache.delete(jsonCache.keys().next().value);
  return entry.promise;
}

function loadOnce(flag, label, task) {
  if (state[flag]) return Promise.resolve(true);
  if (moduleLoads.has(flag)) return moduleLoads.get(flag);
  const pending = Promise.resolve().then(task).then(() => {
    state[flag] = true;
    return true;
  }).catch((error) => {
    state[flag] = false;
    console.error(label + "数据加载失败:", error);
    return false;
  }).finally(() => moduleLoads.delete(flag));
  moduleLoads.set(flag, pending);
  return pending;
}

function resetChart(key, selector, message) {
  if (state[key]) { state[key].dispose(); state[key] = null; }
  const el = $(selector);
  if (el) el.innerHTML = '<div class="muted" style="padding:20px">' + esc(message) + '</div>';
}
const state = {
  stocks: [], boards: [], snapshot: null,
  detailRequest: 0, hkDetailRequest: 0, fundDetailRequest: 0,
  sort: { k: "dy", asc: false },
  search: "", industry: "",
  chart: null, trendCharts: [], current: null, k: null, h: null,
  divs: null, kPeriod: "day", kMode: "raw", raw: null, pyMap: null,
  insiderPage: 1,
  company: null, finChart: null, finGran: "annual", finKey: null,
  currentItem: null, tagFilter: null,
  funds: [], fundSort: { k: "scale_now", asc: false },
  fundSearch: "", view: "list", fundCurrent: null, fundChart: null,
  cbonds: { listed: [], pending: [] },
  dmaLow30: null,
  ma60YearLow: null,
  etfShares: null, etfShareChart: null, etfShareDetailRequest: 0,
  priceDeviation1000: null,
  priceDeviationFundamentals: null,
  rebalance: null,
  hkStocks: [], hkSnap: null, hkPy: null, hkLoaded: false,
  hkSort: { k: "dy", asc: false }, hkSearch: "",
  hkChart: null, hkK: null, hkRaw: null, hkDivs: null,
  hkPeriod: "day", hkMode: "raw",
  hkFinGran: "annual", hkFinChart: null, hkFinKey: null,
  hkCurrent: null, hkCompany: null,
  social: { items: [] }, socialLoaded: false, socialSearch: "",
  socialSort: { inc: { k: "change_num", asc: false },
                dec: { k: "change_num", asc: true } },
  soe: { items: [] }, soeLoaded: false, soeCat: "all", soeSearch: "",
  quality: { items: [] }, qualityLoaded: false, qualitySearch: "",
  watch: [],                       // 自选库（localStorage 持久化）
  watchCode: null,                 // 当前详情页正在编辑的股票
  watchSearch: "",                 // 自选库搜索词
  boardsSearch: "",                // 板块搜索词
  cbondsSearch: "",                // 可转债搜索词
  backtest: null, backtestEquity: null, backtestLoaded: false, backtestChart: null,
  indicesSearch: "",
};

const fmt = (v, d = 2) =>
  v === null || v === undefined || v === "" || !Number.isFinite(Number(v)) ? "—" : Number(v).toFixed(d);

// 与 config.json 保持一致；前端兜底过滤，避免旧快照或独立排名数据漏出目标代码。
const EXCLUDED_CODE_PREFIXES = ["300", "688"];
function isExcludedCode(code) {
  const value = code === null || code === undefined ? "" : String(code).trim();
  return EXCLUDED_CODE_PREFIXES.some((prefix) => value.startsWith(prefix));
}

// 股票/基金名称的拼音首字母（如 “长江电力” -> “cjdl”），供搜索用
function initials(name) {
  try {
    if (window.pinyinPro) {
      const arr = window.pinyinPro.pinyin(name, {
        pattern: "first", toneType: "none", type: "array",
      });
      return (arr || []).join("").toLowerCase();
    }
  } catch (e) { /* 拼音库不可用时忽略 */ }
  return "";
}

function chinaYear() {
  return Number(new Intl.DateTimeFormat("en", { timeZone: "Asia/Shanghai", year: "numeric" }).format(Date.now()));
}

function belowYieldFloor(stock, floor) {
  const y = stock.dy_ttm_raw ?? stock.dy;
  return Number.isFinite(y) && y < floor && Math.abs(y - floor) > Math.abs(floor) * 1e-12;
}

async function load() {
  try {
    const year = chinaYear();
    const [snap, b, fnd, cbd, ins, dma, ma60, reb, deviation, fundamentals, etfShares, config] = await Promise.all([
      readJSON("data/snapshot.json"),
      readJSON("data/meta/boards.json").catch(() => null),
      readJSON("data/funds.json").catch(() => null),
      readJSON("data/cbonds.json").catch(() => null),
      readJSON("data/meta/insider_buys.json").catch(() => null),
      readJSON("data/meta/dma_low30.json").catch(() => null),
      readJSON("data/meta/ma60_year_low.json").catch(() => null),
      readJSON("data/meta/rebalance.json").catch(() => null),
      readJSON("data/meta/price_deviation_1000.json").catch(() => null),
      readJSON("data/meta/price_deviation_fundamentals.json").catch(() => null),
      readJSON("data/meta/etf_shares_" + year + ".json").catch(() => null),
      readJSON("config.json").catch(() => null),
    ]);
    if (!snap || !Array.isArray(snap.items)) throw new Error("股票快照格式不正确");
    state.etfShares = etfShares && etfShares.year === year ? etfShares : null;
    if (!state.etfShares?.calendar?.length) {
      // 跨年尚无新记录时保留最近一年的曲线，页面标明实际年份。
      const savedYear = Math.min(year - 1, Number(snap.date?.slice(0, 4)));
      if (Number.isInteger(savedYear) && savedYear >= 2026) {
        const prior = await readJSON("data/meta/etf_shares_" + savedYear + ".json").catch(() => null);
        if (prior?.year === savedYear && prior.calendar?.length) state.etfShares = prior;
      }
    }
    // 兼容重建股票池之前的快照。历史快照只存两位小数，新快照用未舍入值。
    const floor = config?.min_ttm_yield_pct ?? 1;
    const lowYield = new Set(snap.items.filter(s => s && belowYieldFloor(s, floor)).map(s => s.code));
    const inPool = s => s && !isExcludedCode(s.code) && !lowYield.has(s.code);
    const snapshotItems = snap.items.filter(inPool);
    state.snapshot = Object.assign({}, snap, {
      total: snapshotItems.length, items: snapshotItems,
    });
    state.stocks = snapshotItems;
    state.boards = b && Array.isArray(b.boards) ? b.boards : [];
    state.funds = fnd && Array.isArray(fnd.items) ? fnd.items : [];
    state.cbonds = Object.assign({}, cbd, { listed: cbd && Array.isArray(cbd.listed) ? cbd.listed : [],
      pending: cbd && Array.isArray(cbd.pending) ? cbd.pending : [] });
    state.insiders = ins && Array.isArray(ins.items)
      ? ins.items.filter(inPool) : [];
    state.dmaLow30 = dma && Array.isArray(dma.items) ? Object.assign({}, dma, {
      items: dma.items.filter(inPool),
    }) : null;
    state.ma60YearLow = ma60 && Array.isArray(ma60.items) ? Object.assign({}, ma60, {
      items: ma60.items.filter(inPool),
    }) : null;
    state.rebalance = reb && Array.isArray(reb.events) ? reb : null;
    state.priceDeviation1000 = deviation && Array.isArray(deviation.items) ? deviation : null;
    state.priceDeviationFundamentals = fundamentals && fundamentals.date === snap.date
      ? fundamentals.items : null;
    state.pyMap = new Map();
    state.stocks.forEach((s) => state.pyMap.set(s.code, initials(s.name || "")));
    state.watch = loadWatch();
    const cbTotal = state.cbonds.listed.length + state.cbonds.pending.length;
    $("#meta").textContent =
      "数据日期 " + snap.date + " · 更新于(北京) " + toBJ(snap.updated_at) +
      " · 股票 " + state.stocks.length + " 只" +
      (floor > 0 ? "（剔除 TTM 股息率低于 " + floor + "% 的股票）" : "") +
      (state.funds.length ? " · 基金 " + state.funds.length + " 只" : "") +
      (cbTotal ? " · 转债 " + cbTotal + " 只" : "");
    route();
  } catch (e) {
    $("#list-info").textContent = "数据加载失败：" + e.message;
  }
}

// CI 生成的 updated_at 为 UTC（GitHub Actions 默认时区），转为北京时间显示
function toBJ(s) {
  const value = (s || "").replace(" ", "T");
  const t = Date.parse(/Z$|[+-]\d{2}:?\d{2}$/i.test(value) ? value : value + "Z");
  if (isNaN(t)) return (s || "").replace("T", " ").slice(0, 16);
  const d = new Date(t + 8 * 3600 * 1000);
  const p = (n) => String(n).padStart(2, "0");
  return d.getUTCFullYear() + "-" + p(d.getUTCMonth() + 1) + "-" + p(d.getUTCDate()) +
    " " + p(d.getUTCHours()) + ":" + p(d.getUTCMinutes());
}

// 过滤规则：删除 PE>150 或 PE<0 的股票；删除股息率连续2年及以上<1%的股票（null/缺失保留）
const stockOK = (s) =>
  (s.pe == null || (s.pe <= 150 && s.pe >= 0)) && !s.dy_bad2;

function filtered() {
  let list = state.stocks;
  list = list.filter(stockOK);
  if (state.industry) list = list.filter((s) => s.industry === state.industry);
  const q = state.search.trim().toLowerCase();
  if (q) {
    list = list.filter(
      (s) =>
        s.code.includes(q) ||
        (s.name || "").replace(/\s+/g, "").toLowerCase()
          .includes(q.replace(/\s+/g, "")) ||
        ((state.pyMap && state.pyMap.get(s.code)) || "").includes(q) ||
        (s.industry || "").toLowerCase().includes(q) ||
        (s.tags || []).some((t) => t.toLowerCase().includes(q))
    );
  }
  const { k, asc } = state.sort;
  list = list.slice().sort((a, b) => {
    const va = a[k], vb = b[k];
    const na = va === null || va === undefined || va === "";
    const nb = vb === null || vb === undefined || vb === "";
    if (na && nb) return 0;
    if (na) return 1;
    if (nb) return -1;
    if (typeof va === "string" || typeof vb === "string")
      return asc ? String(va).localeCompare(String(vb)) : String(vb).localeCompare(String(va));
    return asc ? va - vb : vb - va;
  });
  return list;
}

function stockRowHTML(s) {
  const badges = [];
  if (s.dy != null && s.dy >= 5) {
    badges.push('<span class="bdg bdg-super" title="股息率≥5%（超高股息）">超</span>');
  } else if (s.dy != null && s.dy >= 3) {
    badges.push('<span class="bdg bdg-high" title="股息率≥3%（高股息）">高</span>');
  }
  if (s.ins_up) badges.push('<span class="bdg bdg-up" title="近1年高管增持">增</span>');
  if (s.ins_down) badges.push('<span class="bdg bdg-down" title="近1年高管减持">减</span>');
  const pct = s.pct == null ? null : Number(s.pct);
  const pctCls = pct > 0 ? "red" : pct < 0 ? "green" : "";
  const pctTxt = pct == null ? "—" : (pct > 0 ? "+" : "") + fmt(pct);
  const m = (v) => v == null ? "—" : (v > 0 ? "+" : "") + fmt(v);
  const mc = (v) => v == null ? "" : v > 0 ? "red" : v < 0 ? "green" : "";
  const tags = (s.tags || []).filter((t) => t !== "基金持仓")
    .map((t) => `<span class="tag" data-tag="${esc(t)}">${esc(t)}</span>`).join("");
  return `<tr data-code="${s.code}">
    <td class="stock-id">${esc(s.name || "—")}(${s.code})${badges.join("")}</td>
    <td class="num">${fmt(s.close)}</td>
    <td class="num ${pctCls}">${pctTxt}</td>
    <td class="num ${mc(s.pct_1m)}">${m(s.pct_1m)}</td>
    <td class="num ${mc(s.pct_3m)}">${m(s.pct_3m)}</td>
    <td class="num">${fmt(s.dy)}</td>
    <td class="num">${fmt(s.pe)}</td>
    <td class="num">${fmt(s.pb)}</td>
    <td class="num">${fmt(s.pb5)}</td>
    <td class="num">${fmt(s.mv, 1)}</td>
    <td class="num">${fmt(s.roe)}</td>
    <td class="num ${mc(s.exp_ret)}">${m(s.exp_ret)}</td>
    <td class="num ${mc(s.exp_ret_pb5)}">${m(s.exp_ret_pb5)}</td>
    <td>${esc(s.industry || "—")}</td><td>${tags}</td></tr>`;
}

function renderList() {
  const tbody = $("#stock-table tbody");
  const list = filtered();
  tbody.innerHTML = list.map(stockRowHTML).join("");
  const info = [];
  if (state.industry) info.push(`行业筛选：${state.industry}`);
  info.push(`显示 ${list.length} / ${state.stocks.length} 只`);
  // 拼音搜索降级提示：输入纯字母但拼音库未加载（CDN 失败）时，说明原因
  const q = (state.search || "").trim().toLowerCase();
  if (list.length === 0 && q && /^[a-z]+$/.test(q)) {
    const hasPy = Array.from((state.pyMap || new Map()).values()).some((v) => v);
    if (!hasPy) info.push("拼音库未加载，请改用代码或中文名称搜索");
  }
  $("#list-info").textContent = info.join(" · ");
  tbody.querySelectorAll("tr").forEach((tr) =>
    tr.addEventListener("click", (e) => {
      if (e.target.closest(".tag")) return;
      location.hash = "#/stock/" + tr.dataset.code;
    })
  );
}

function renderBoards() {
  const tbody = $("#board-table tbody");
  const q = (state.boardsSearch || "").trim().toLowerCase();
  const list = q ? state.boards.filter((b) => (b.name || "").toLowerCase().includes(q)) : state.boards;
  tbody.innerHTML = list.map((b) => {
    const pct = b.pct === null || b.pct === undefined ? null : Number(b.pct);
    const cls = pct > 0 ? "red" : pct < 0 ? "green" : "";
    const txt = pct === null ? "—" : (pct > 0 ? "+" : "") + fmt(pct);
    return `<tr data-ind="${esc(b.name)}">
      <td>${esc(b.name)}</td><td class="num">${fmt(b.mv_b, 1)}</td>
      <td class="num">${b.count}</td><td class="num">${fmt(b.avg_dy)}</td>
      <td class="num">${fmt(b.avg_pe)}</td><td class="num">${fmt(b.avg_roe)}</td>
      <td class="num ${cls}">${txt}</td></tr>`;
  }).join("");
  tbody.querySelectorAll("tr").forEach((tr) =>
    tr.addEventListener("click", () => {
      state.industry = tr.dataset.ind;
      showView("list");
      renderList();
    })
  );
}

function centerActiveTab() {
  const activeTab = document.querySelector(".tabs button.active");
  if (activeTab && activeTab.parentElement.scrollWidth > activeTab.parentElement.clientWidth) {
    const strip = activeTab.parentElement;
    strip.scrollLeft += activeTab.getBoundingClientRect().left - strip.getBoundingClientRect().left
      - (strip.clientWidth - activeTab.offsetWidth) / 2;
  }
}

function showView(name) {
  if (state.view === "indices" && name !== "indices" && window.IndexDashboard) {
    window.IndexDashboard.leave();
  }
  if (state.view !== name) {
    ++state.detailRequest; ++state.hkDetailRequest; ++state.fundDetailRequest;
    ++state.etfShareDetailRequest;
    if (state.etfShareChart) { state.etfShareChart.dispose(); state.etfShareChart = null; }
  }
  ["list", "boards", "detail", "tag", "funds", "fund-detail", "cbonds",
   "hk", "hk-detail", "social", "soe", "quality", "watchlist", "backtest", "indices", "etf-share-detail"].forEach((v) => {
    const el = $("#view-" + v);
    if (el) el.hidden = v !== name;
  });
  $("#tab-list").classList.toggle("active", name === "list");
  $("#tab-boards").classList.toggle("active", name === "boards");
  $("#tab-funds").classList.toggle("active", name === "funds" || name === "fund-detail");
  $("#tab-cbonds").classList.toggle("active", name === "cbonds");
  $("#tab-hk").classList.toggle("active", name === "hk" || name === "hk-detail");
  $("#tab-social").classList.toggle("active", name === "social");
  $("#tab-soe").classList.toggle("active", name === "soe");
  const tabQuality = $("#tab-quality");
  if (tabQuality) tabQuality.classList.toggle("active", name === "quality");
  $("#tab-watch").classList.toggle("active", name === "watchlist");
  const tabBt = $("#tab-backtest");
  if (tabBt) tabBt.classList.toggle("active", name === "backtest");
  const tabIndices = $("#tab-indices");
  if (tabIndices) tabIndices.classList.toggle("active", name === "indices");
  state.view = name;
  centerActiveTab();
  const searchKey = { list: "search", detail: "search", tag: "search", boards: "boardsSearch",
    funds: "fundSearch", "fund-detail": "fundSearch", hk: "hkSearch", "hk-detail": "hkSearch",
    cbonds: "cbondsSearch", social: "socialSearch", soe: "soeSearch",
    quality: "qualitySearch", watchlist: "watchSearch", indices: "indicesSearch" }[name];
  if (searchKey && $("#search")) $("#search").value = state[searchKey] || "";
  if ($("#search")) $("#search").placeholder = name === "indices"
    ? "输入指数代码 / 名称，回车切换" : "搜索代码 / 名称 / 行业 / 标签";
  window.scrollTo(0, 0);
}

async function openDetail(code) {
  showView("detail");
  const requestId = ++state.detailRequest;
  state.current = code;
  state.k = state.raw = state.h = null;
  resetChart("chart", "#chart", "K线数据加载中…");
  const oldNote = $("#merged-kline-date");
  if (oldNote) oldNote.textContent = "";
  state.finGran = "annual";
  state.finKey = null;
  const it = state.stocks.find((x) => x.code === code) || {};
  state.currentItem = it;
  document.querySelectorAll("#fin-gran button").forEach((b) =>
    b.classList.toggle("active", b.dataset.g === "annual"));
  $("#d-title").textContent = `${it.name || code} (${code})`;
  $("#d-sub").textContent =
    "行业：" + (it.industry || "—") +
    " · 标签：" + ((it.tags || []).join(" / ") || "—");
  renderWatchBar(code, it.name || code);
  renderCards(it);
  state.trendCharts.forEach((c) => c && c.dispose());
  state.trendCharts = [];
  $("#trends").innerHTML = "";
  const companyPromise = loadCompany(code, 0, requestId);
  const [k, h, dv, rw] = await Promise.all([
    readJSON("data/kline/" + code + ".json").catch(() => null),
    readJSON("data/history/" + code + ".json").catch(() => null),
    readJSON("data/dividends/" + code + ".json").catch(() => null),
    readJSON("data/kline_raw/" + code + ".json").catch(() => null),
  ]);
  if (state.current !== code || state.detailRequest !== requestId || state.view !== "detail") return;
  state.k = k;
  state.h = h;
  state.raw = rw;
  const lastBarDate = (payload) => payload && Array.isArray(payload.bars) && payload.bars.length
    ? payload.bars[payload.bars.length - 1].d : "—";
  let cacheNote = document.querySelector("#merged-kline-date");
  if (!cacheNote) {
    cacheNote = document.createElement("div");
    cacheNote.id = "merged-kline-date";
    cacheNote.className = "muted";
    document.querySelector("#chart").before(cacheNote);
  }
  cacheNote.textContent = "K线数据截至：前复权 " + lastBarDate(k) + " · 未复权 " + lastBarDate(rw);
  if ((k && k.history_complete === false) || (rw && rw.history_complete === false)) {
    cacheNote.textContent += " · 当前显示已获取区间，早期历史待补齐";
  }
  state.divs = Array.isArray(dv)
    ? dv.reduce((m, x) => { m[x.ex_date] = x; return m; }, {})
    : null;
  // 图表渲染异常不能阻断公司信息加载
  try { renderChart(); } catch (e) { console.error("renderChart:", e); }
  try { renderTrends(h); } catch (e) { console.error("renderTrends:", e); }
  await companyPromise;
}

async function loadCompany(code, attempt = 0, requestId = state.detailRequest) {
  const active = () => state.detailRequest === requestId && state.current === code && state.view === "detail";
  if (!active()) return;
  const loading = $("#ci-loading");
  const body = $("#ci-body");
  if (!loading || !body) return;
  loading.hidden = false;
  loading.textContent = "加载公司基本面数据中…";
  body.hidden = true;
  state.company = null;
  try {
    const d = await readJSON("data/company/" + code + ".json");
    if (!active()) return;
    if (!d || typeof d !== "object") throw new Error("空数据");
    state.company = d;
    renderCompany(d);
    loading.hidden = true;
    body.hidden = false;
  } catch (e) {
    if (!active()) return;
    if (attempt === 0 && (e.status == null || e.status >= 500)) {
      // Retry transient failures; a missing static file cannot recover by waiting.
      await new Promise((r) => setTimeout(r, 400));
      await loadCompany(code, 1, requestId);
      return;
    }
    loading.textContent = "公司基本面数据暂不可用（" + code + "：" + e.message + "）。";
  }
}

function renderCards(it) {
  const pct = it.pct === null || it.pct === undefined ? null : Number(it.pct);
  const cls = pct > 0 ? "red" : pct < 0 ? "green" : "";
  const pctTxt = pct === null ? "—" : (pct > 0 ? "+" : "") + fmt(pct);
  const cards = [
    ["现价", fmt(it.close), ""],
    ["涨跌幅%", pctTxt, cls],
    ["股息率TTM%", fmt(it.dy), ""],
    ["市盈率TTM", fmt(it.pe), ""],
    ["市净率", fmt(it.pb), ""],
    ["总市值(亿)", fmt(it.mv, 1), ""],
    ["ROE%", fmt(it.roe), ""],
    ["ROE报告期", it.roe_date || "—", ""],
  ];
  $("#d-cards").innerHTML = cards
    .map(([k, v, c]) => `<div class="card"><div class="k">${k}</div><div class="v ${c}">${v}</div></div>`)
    .join("");
}

function ma(bars, n) {
  let sum = 0;
  return bars.map((bar, i) => {
    sum += bar.c;
    if (i >= n) sum -= bars[i - n].c;
    return i < n - 1 ? null : +(sum / n).toFixed(2);
  });
}

function boll(bars, n = 20, k = 2) {
  let mean = 0, m2 = 0, count = 0;
  return bars.map((bar, i) => {
    if (count === n) {
      const old = bars[i - n].c;
      const nextMean = (count * mean - old) / (count - 1);
      m2 -= (old - mean) * (old - nextMean);
      mean = nextMean;
      --count;
    }
    ++count;
    const delta = bar.c - mean;
    mean += delta / count;
    m2 += delta * (bar.c - mean);
    if (count < n) return null;
    const sd = Math.sqrt(Math.max(0, m2 / n));
    return [+(mean + k * sd).toFixed(2), +mean.toFixed(2), +(mean - k * sd).toFixed(2)];
  });
}

// Wilder DMI: directional movement uses yesterday's high/low, not its close.
// DI starts at n; the first ADX averages n valid DX observations at 2*n-1.
function dmi(bars, n = 14) {
  const pdi = Array(bars.length).fill(null);
  const ndi = Array(bars.length).fill(null);
  const adx = Array(bars.length).fill(null);
  let trSum = 0, plusSum = 0, minusSum = 0, dxSum = 0, ad = 0;
  for (let i = 1; i < bars.length; ++i) {
    const bar = bars[i], previous = bars[i - 1];
    const tr = Math.max(bar.h - bar.l, Math.abs(bar.h - previous.c), Math.abs(bar.l - previous.c));
    const up = bar.h - previous.h, down = previous.l - bar.l;
    const plus = up > down && up > 0 ? up : 0;
    const minus = down > up && down > 0 ? down : 0;
    if (i < n) {
      trSum += tr; plusSum += plus; minusSum += minus;
      continue;
    }
    trSum += tr - trSum / n;
    plusSum += plus - plusSum / n;
    minusSum += minus - minusSum / n;
    const pd = trSum ? 100 * plusSum / trSum : 0;
    const nd = trSum ? 100 * minusSum / trSum : 0;
    pdi[i] = +pd.toFixed(2); ndi[i] = +nd.toFixed(2);
    const dx = pd + nd ? 100 * Math.abs(pd - nd) / (pd + nd) : 0;
    if (i < 2 * n) {
      dxSum += dx;
      if (i === 2 * n - 1) ad = dxSum / n;
    } else ad = (ad * (n - 1) + dx) / n;
    if (i >= 2 * n - 1) adx[i] = +ad.toFixed(2);
  }
  return { pdi, ndi, adx };
}

function line(name, data, color, width = 1) {
  return {
    name, type: "line", data, showSymbol: false, smooth: true,
    lineStyle: { width, color: color || undefined }, symbol: "none",
  };
}

function isoWeek(dateStr) {
  const dt = new Date(dateStr + "T00:00:00");
  dt.setDate(dt.getDate() - ((dt.getDay() + 6) % 7)); // 回到本周一
  const m = String(dt.getMonth() + 1).padStart(2, "0");
  const dd = String(dt.getDate()).padStart(2, "0");
  return dt.getFullYear() + "-" + m + "-" + dd;
}

// 由日K聚合出周K/月K（open=首日开盘，close=末日收盘，high/low=区间极值，vol=合计）
function aggregateBars(bars, period) {
  const out = [];
  let cur = null;
  for (const b of bars) {
    const k = period === "month" ? b.d.slice(0, 7) : isoWeek(b.d);
    if (!cur || cur.k !== k) {
      if (cur) out.push(cur.bar);
      cur = { k, bar: { d: k, o: b.o, c: b.c, h: b.h, l: b.l, v: b.v } };
    } else {
      const x = cur.bar;
      x.c = b.c;
      x.h = Math.max(x.h, b.h);
      x.l = Math.min(x.l, b.l);
      x.v += b.v;
    }
  }
  if (cur) out.push(cur.bar);
  return out;
}

function selectKlineData(adjusted, raw, mode) {
  const valid = (p) => p && Array.isArray(p.bars) && p.bars.length > 0;
  const preferred = mode === "raw" ? raw : adjusted;
  const alternate = mode === "raw" ? adjusted : raw;
  if (valid(preferred)) return { bars: preferred.bars, note: "" };
  if (valid(alternate)) return {
    bars: alternate.bars,
    note: mode === "raw" ? "未复权数据暂缺，显示前复权" : "前复权数据暂缺，显示未复权",
  };
  return { bars: [], note: "K线数据尚未获取，等待补齐" };
}

const klineDerived = new WeakMap();
function prepareKlineData(source, period) {
  let periods = klineDerived.get(source);
  if (!periods) { periods = new Map(); klineDerived.set(source, periods); }
  if (periods.has(period)) return periods.get(period);
  const bars = period === "day" ? source : aggregateBars(source, period);
  const indicators = new Map();
  const cached = (key, calculate) => {
    if (!indicators.has(key)) indicators.set(key, calculate());
    return indicators.get(key);
  };
  const data = { bars, dates: bars.map((b) => b.d),
    ohlc: bars.map((b) => [b.o, b.c, b.l, b.h]), vol: bars.map((b) => b.v),
    ma: (n) => cached("ma" + n, () => ma(bars, n)),
    boll: () => cached("boll", () => boll(bars)),
    dmi: () => cached("dmi", () => dmi(bars)) };
  periods.set(period, data);
  return data;
}

function renderChart() {
  const el = $("#chart");
  const selected = selectKlineData(state.k, state.raw, state.kMode);
  const fqNote = $("#k-fq-note");
  if (fqNote) fqNote.textContent = selected.note;
  if (!selected.bars.length) {
    if (state.chart) { state.chart.dispose(); state.chart = null; }
    el.innerHTML = '<div class="muted" style="padding:20px">K线数据尚未获取，等待补齐</div>';
    return;
  }
  if (!state.chart) {
    el.innerHTML = "";
    state.chart = echarts.init(el);
  }
  const derived = prepareKlineData(selected.bars, state.kPeriod);
  const { bars, dates, ohlc, vol } = derived;
  const zoomStart = Math.max(0, 100 - 120 / bars.length * 100); // 默认显示近约半年
  const showMA = $("#ck-ma").checked;
  const showB = $("#ck-boll").checked;
  const showD = $("#ck-dmi").checked;
  // 除权除息日：日K在对应K线上标 S（悬停显示分红方案）
  const markData = (state.divs && state.kPeriod === "day")
    ? bars.map((b) => (state.divs[b.d] ? { coord: [b.d, b.l], value: "S" } : null))
      .filter(Boolean)
    : [];
  const series = [{
    name: "K线", type: "candlestick", data: ohlc,
    itemStyle: {
      color: "#d32f2f", color0: "#2e7d32",
      borderColor: "#d32f2f", borderColor0: "#2e7d32",
    },
    markPoint: markData.length ? {
      symbol: "circle", symbolSize: 15,
      itemStyle: { color: "#b08500" },
      label: { formatter: "S", color: "#fff", fontSize: 10, position: "inside" },
      data: markData,
    } : undefined,
  }];
  const legend = ["K线"];
  if (showMA) {
    [["MA5", derived.ma(5), "#f6a800"], ["MA10", derived.ma(10), "#e0439e"],
     ["MA20", derived.ma(20), "#1e5eff"], ["MA60", derived.ma(60), "#7b1fa2"]]
      .forEach(([n, d, c]) => { series.push(line(n, d, c)); legend.push(n); });
  }
  if (showB) {
    const bl = derived.boll();
    [["BOLL上", bl.map((x) => x && x[0]), "#f57c00"],
     ["BOLL中", bl.map((x) => x && x[1]), "#f9a825"],
     ["BOLL下", bl.map((x) => x && x[2]), "#f57c00"]]
      .forEach(([n, d, c]) => { series.push(line(n, d, c)); legend.push(n); });
  }
  let sub;
  if (showD) {
    const dm = derived.dmi();
    sub = [
      line("+DI", dm.pdi, "#e53935"),
      line("-DI", dm.ndi, "#43a047"),
      line("ADX", dm.adx, "#1e88e5"),
    ].map((item) => Object.assign(item, { xAxisIndex: 1, yAxisIndex: 1 }));
    legend.push("+DI", "-DI", "ADX");
  } else {
    sub = [{
      name: "成交量", type: "bar", xAxisIndex: 1, yAxisIndex: 1, data: vol,
      itemStyle: { color: (p) => (bars[p.dataIndex].c >= bars[p.dataIndex].o ? "#d32f2f" : "#2e7d32") },
    }];
    legend.push("成交量");
  }
  series.push(...sub);
  const option = {
    animation: false,
    legend: { data: legend, top: 0, type: "scroll", textStyle: { fontSize: 11 } },
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "cross" },
      formatter: (params) => {
        const arr = Array.isArray(params) ? params : [params];
        const first = arr[0];
        const idx = first ? first.dataIndex : -1;
        const d = idx >= 0 && bars[idx] ? bars[idx].d : "";
        const lines = [];
        const div = state.divs && state.divs[d];
        if (div) {
          lines.push("<b>" + d + " 除权除息</b>");
          lines.push('<span style="color:#b08500">分红方案：' +
            esc(div.profile || "—") + "</span>");
        } else if (d) {
          lines.push("<b>" + d + "</b>");
        }
        for (const p of arr) {
          const nm = p.seriesName;
          if (nm === "K线" && Array.isArray(p.value)) {
            lines.push("开盘：" + p.value[0]);
            lines.push("收盘：" + p.value[1]);
            lines.push("最低：" + p.value[2]);
            lines.push("最高：" + p.value[3]);
          } else if (nm === "成交量") {
            lines.push(p.marker + nm + "：" +
              (p.value == null ? "—" : Number(p.value).toLocaleString()));
          } else if (nm && nm !== "K线") {
            lines.push(p.marker + nm + "：" +
              (p.value == null ? "—" : Number(p.value).toFixed(2)));
          }
        }
        return lines.join("<br>");
      },
    },
    axisPointer: { link: [{ xAxisIndex: "all" }] },
    grid: [
      { left: 10, right: 14, top: 34, height: "52%", containLabel: true },
      { left: 10, right: 14, top: "74%", height: "14%", containLabel: true },
    ],
    xAxis: [
      {
        type: "category", data: dates, gridIndex: 0, boundaryGap: true,
        axisLine: { onZero: false },
        axisLabel: {
          show: true, fontSize: 10, hideOverlap: true,
          formatter: (v) => (v && v.length > 7 ? v.slice(5) : v),
        },
      },
      { type: "category", data: dates, gridIndex: 1, axisLabel: { show: false }, axisTick: { show: false } },
    ],
    yAxis: [
      { scale: true, gridIndex: 0, splitLine: { lineStyle: { color: "#eef0f2" } } },
      { scale: true, gridIndex: 1, axisLabel: { show: false }, splitLine: { show: false } },
    ],
    dataZoom: [
      { type: "inside", xAxisIndex: [0, 1], start: zoomStart, end: 100 },
      { type: "slider", xAxisIndex: [0, 1], top: "90%", height: 16, start: zoomStart, end: 100 },
    ],
    series,
  };
  state.chart.setOption(option, true);
}

function renderTrends(h) {
  const box = $("#trends");
  box.innerHTML = "";
  if (!h || !h.length) {
    box.innerHTML = '<div class="muted">暂无指标历史</div>';
    return;
  }
  const ds = h.map((x) => x.date);
  const defs = [
    ["股息率TTM%", "dy", "#e53935"],
    ["市盈率TTM", "pe", "#1e5eff"],
    ["ROE%", "roe", "#43a047"],
  ];
  defs.forEach(([title, key, color]) => {
    const wrap = document.createElement("div");
    wrap.className = "t";
    wrap.innerHTML = `<h4>${title}</h4><div></div>`;
    box.appendChild(wrap);
    const chart = echarts.init(wrap.querySelector("div"));
    state.trendCharts.push(chart);
    chart.setOption({
      animation: false,
      grid: { left: 8, right: 12, top: 8, bottom: 4, containLabel: true },
      tooltip: { trigger: "axis" },
      xAxis: { type: "category", data: ds, axisLabel: { fontSize: 10 } },
      yAxis: { type: "value", scale: true, axisLabel: { fontSize: 10 } },
      series: [{
        type: "line", data: h.map((x) => x[key]), showSymbol: false,
        lineStyle: { width: 1.5, color }, areaStyle: { opacity: 0.06 },
      }],
    });
  });
}

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function renderCompany(d) {
  const it = state.currentItem || {};
  renderHolders(d.holders || {});
  renderDividend(d.dividend || {}, it);
  renderFinance(d.finance || {});
  renderExecutives(d.executives || []);
  renderProfile(d.profile || {});
}

function renderHolders(h) {
  const soe = h.is_state_owned ? "（国有）" : "（民营）";
  const ctrl = (h.controller || "—") + soe;
  const cs = (h.controller_shareholder || "—") + soe;
  $("#ci-holders").innerHTML =
    `<div class="holder-facts"><span><b>实际控制人</b>${esc(ctrl)}</span>` +
    `<span><b>控股股东</b>${esc(cs)}</span></div>`;
  const tb = $("#holder-table tbody");
  tb.innerHTML = (h.top10 || []).map((x) => {
    const chg = x.change == null ? "—" : String(x.change);
    const ratio = x.ratio == null ? "—" : fmt(x.ratio) + "%";
    const shares = x.shares == null ? "—" : Math.round(x.shares).toLocaleString();
    return `<tr><td>${x.rank ?? "—"}</td><td>${esc(x.name || "—")}</td>` +
      `<td class="num">${shares}</td><td class="num">${ratio}</td>` +
      `<td>${esc(chg)}</td></tr>`;
  }).join("");
}

function renderDividend(dd, it) {
  const avg = dd.avg5 == null ? "—" : fmt(dd.avg5, 2) + " 亿元";
  const dy = it && it.dy != null ? fmt(it.dy, 2) + "%" : "—";
  const dy5 = it && it.div_yield_5y != null ? fmt(it.div_yield_5y, 2) + "%" : "—";
  const dps = it && it.dps != null ? fmt(it.dps, 3) + " 元" : "—";
  $("#ci-dividend-sum").innerHTML =
    `<span class="pill">股息率(TTM)：<b>${dy}</b></span>` +
    `<span class="pill">近5年平均股息率：<b>${dy5}</b></span>` +
    `<span class="pill">每股分红(含配送股折现)：<b>${dps}</b></span>` +
    `<span class="pill">近5年平均分红额度：<b>${avg}</b></span>` +
    `<span class="pill">历年分红记录：<b>${(dd.years || []).length}</b> 年</span>`;
  const tb = $("#dividend-table tbody");
  tb.innerHTML = (dd.years || []).map((y) => {
    const tot = y.total_div == null ? "—" : fmt(y.total_div, 2);
    const ratio = y.ratio == null ? "—" : fmt(y.ratio, 2) + "%";
    const ps = y.per_share == null ? "—" : fmt(y.per_share, 3);
    // 配送股现金等价 = 除权后开盘价 × 每股配送股数（送股+转增）
    const st = (y.send_ratio || 0) + (y.trans_ratio || 0);
    const extra = (y.ex_open && st) ? fmt(y.ex_open * st, 3) : "—";
    const real = y.per_share_real != null ? fmt(y.per_share_real, 3) : "—";
    const exOpen = y.ex_open == null ? "—" : fmt(y.ex_open, 2);
    // 股息率口径：每股现金分红 ÷ 该年度不复权年末收盘价（本地计算；早年由新浪年线补齐）
    const rate = y.yield_annual != null ? fmt(y.yield_annual, 2) : "—";
    return `<tr><td>${y.year}</td><td class="plan-cell">${y.plan ? esc(y.plan) : "—"}</td>` +
      `<td class="num">${ps}</td><td class="num">${extra}</td>` +
      `<td class="num"><b>${real}</b></td><td class="num">${exOpen}</td>` +
      `<td class="num">${rate}</td><td class="num">${tot}</td>` +
      `<td class="num">${ratio}</td></tr>`;
  }).join("");
}

const FIN_GROUP_TITLES = { key: "关键指标", profit: "盈利能力", risk: "财务风险" };

function getFinChart() {
  const el = $("#finance-chart");
  let c = echarts.getInstanceByDom(el);
  if (!c) c = echarts.init(el);
  state.finChart = c;
  return c;
}

function granLabel(g) {
  return { annual: "年报", half: "二季度", q1: "一季度", q3: "三季度" }[g] || g;
}

function parkFinChart() {
  const el = $("#finance-chart");
  if (el && el.closest(".fin-table")) $("#fin-chart-holder").appendChild(el);
}

function renderFinance(fin) {
  parkFinChart();
  const groups = fin.groups || {};
  const gran = state.finGran;
  const periods = (fin.periods || [])
    .filter((p) => p.type === gran)
    .sort((a, b) => a.date.localeCompare(b.date))
    .slice(-10)
    .reverse(); // 从左到右：新 -> 旧，最多10年
  state.finCols = periods.length + 1;
  const colLabel = (p) => {
    const y = String(p.year || p.date.slice(0, 4));
    return { q1: y + "Q1", half: y + "H1", q3: y + "Q3", annual: y }[gran] || y;
  };
  let html = '<div class="table-wrap fin-wrap"><table class="fin-table">';
  html += "<thead><tr><th>指标</th>" +
    periods.map((p) => `<th class="num">${colLabel(p)}</th>`).join("") +
    "</tr></thead><tbody>";
  for (const gkey of ["key", "profit", "risk"]) {
    const items = groups[gkey] || [];
    if (!items.length) continue;
    html += `<tr class="fin-group-row"><td colspan="${state.finCols}">${FIN_GROUP_TITLES[gkey]}</td></tr>`;
    for (const it of items) {
      const unit = it.unit ? ` <span class="fin-unit">${esc(it.unit)}</span>` : "";
      let cells = "";
      for (const p of periods) {
        const v = (p.vals || {})[it.key];
        const yoy = (p.yoy || {})[it.key];
        let cell = "—";
        if (v != null) {
          cell = fmt(v, 2);
          if (yoy != null) {
            const cls = yoy > 0 ? "red" : yoy < 0 ? "green" : "";
            cell += `<span class="${cls} fin-yoy">(${(yoy > 0 ? "+" : "") + fmt(yoy, 1)}%)</span>`;
          }
        }
        cells += `<td class="num">${cell}</td>`;
      }
      html += `<tr class="fin-row" data-key="${it.key}" data-name="${esc(it.name)}" data-unit="${esc(it.unit || "")}">` +
        `<td>${it.name}${unit}</td>${cells}</tr>`;
    }
  }
  html += "</tbody></table></div>";
  const wrap = $("#ci-finance");
  wrap.innerHTML = html;
  wrap.querySelectorAll(".fin-row").forEach((tr) =>
    tr.addEventListener("click", () => selectMetric(tr))
  );
  // 指标图默认不展示，点击指标行才展示
  getFinChart().clear();
  const cbar = document.querySelector(".finance-chart-bar");
  if (cbar) cbar.hidden = true;
  const holder = $("#fin-chart-holder");
  if (holder) holder.hidden = true;
}

function selectMetric(tr) {
  const cbar = document.querySelector(".finance-chart-bar");
  if (cbar) cbar.hidden = false;
  parkFinChart();
  document.querySelectorAll(".fin-chart-row").forEach((r) => r.remove());
  document.querySelectorAll(".fin-row").forEach((x) => x.classList.remove("active"));
  tr.classList.add("active");
  state.finKey = tr.dataset.key;
  state.finName = tr.dataset.name;
  state.finUnit = tr.dataset.unit;
  const td = document.createElement("td");
  td.colSpan = state.finCols || 2;
  const slot = document.createElement("tr");
  slot.className = "fin-chart-row";
  slot.appendChild(td);
  tr.parentNode.insertBefore(slot, tr.nextSibling);
  td.appendChild($("#finance-chart"));
  renderFinanceChart();
}

function renderFinanceChart() {
  const fin = state.company && state.company.finance;
  if (!fin || !state.finKey) return;
  const gran = state.finGran;
  const series = (fin.periods || [])
    .filter((p) => p.type === gran)
    .sort((a, b) => a.date.localeCompare(b.date));
  if (!series.length) {
    $("#fin-title").textContent = state.finName + "（" + granLabel(gran) + "：无数据）";
    getFinChart().clear();
    return;
  }
  const labels = series.map((p) => String(p.year || p.date.slice(0, 4)));
  const vals = series.map((p) => (p.vals[state.finKey] == null ? null : +p.vals[state.finKey].toFixed(2)));
  const yoys = series.map((p) => (p.yoy[state.finKey] == null ? null : +p.yoy[state.finKey].toFixed(1)));
  $("#fin-title").textContent = `${state.finName}（${granLabel(gran)}）单位：${state.finUnit || ""}`;
  const c = getFinChart();
  c.setOption({
    animation: false,
    legend: { data: ["数值", "同比增长率"], top: 0, textStyle: { fontSize: 11 } },
    tooltip: { trigger: "axis" },
    grid: { left: 10, right: 14, top: 34, bottom: 30, containLabel: true },
    xAxis: { type: "category", data: labels, axisLabel: { fontSize: 10, rotate: labels.length > 8 ? 45 : 0 } },
    yAxis: [
      { type: "value", name: "数值", scale: true, axisLabel: { fontSize: 10 } },
      { type: "value", name: "同比%", axisLabel: { fontSize: 10, formatter: "{value}%" } },
    ],
    series: [
      { name: "数值", type: "bar", data: vals, itemStyle: { color: "#1e5eff" },
        label: { show: vals.length <= 12, position: "top", fontSize: 10 } },
      { name: "同比增长率", type: "line", yAxisIndex: 1, data: yoys, smooth: true,
        symbol: "circle", symbolSize: 6, itemStyle: { color: "#e53935" }, lineStyle: { width: 2 } },
    ],
  }, true);
  c.resize();
}

function renderExecutives(ex) {
  const tb = $("#exec-table tbody");
  if (!ex || !ex.length) { tb.innerHTML = `<tr><td colspan="9" class="muted">暂无高管增减持记录</td></tr>`; return; }
  tb.innerHTML = ex.slice(0, 50).map((e) => {
    const dir = e.direction === "增持" ? `<span class="red">增持</span>`
      : e.direction === "减持" ? `<span class="green">减持</span>` : esc(e.direction || "—");
    const sh = e.shares == null ? "—" : (e.shares > 0 ? "+" : "") + Math.round(e.shares).toLocaleString();
    const price = e.price == null ? "—" : fmt(e.price, 2);
    const amt = e.amount == null ? "—" : Math.round(e.amount).toLocaleString();
    // 变动占流通股本比例：极小值保留足够小数位（去尾零），避免显示 0%
    let rp = "—";
    if (e.ratio_float != null) {
      const v = e.ratio_float;
      const sign = v > 0 ? "+" : "";
      const txt = (Math.abs(v) >= 0.01) ? v.toFixed(2) : v.toFixed(6).replace(/0+$/, "");
      rp = sign + txt + "%";
    }
    const rpCls = e.ratio_float > 0 ? "red" : e.ratio_float < 0 ? "green" : "";
    return `<tr><td>${e.date || "—"}</td><td>${esc(e.name || "—")}</td>` +
      `<td>${esc(e.title || "—")}</td><td>${dir}</td>` +
      `<td class="num">${sh}</td><td class="num">${price}</td>` +
      `<td class="num">${amt}</td><td class="num ${rpCls}">${rp}</td>` +
      `<td>${esc(e.reason || "—")}</td></tr>`;
  }).join("");
}

function renderProfile(p) {
  if (!p || !p.org_name) { $("#ci-profile").innerHTML = `<div class="muted">暂无简介</div>`; return; }
  const row = (k, v) => v ? `<div class="pf-row"><span class="pf-k">${k}</span><span class="pf-v">${esc(v)}</span></div>` : "";
  const web = p.website ? `<a href="${esc(p.website)}" target="_blank" rel="noopener">${esc(p.website)}</a>` : "";
  $("#ci-profile").innerHTML =
    `<div class="pf-head">${esc(p.org_name)}${p.org_name_en ? ' <span class="muted">(' + esc(p.org_name_en) + ")</span>" : ""}</div>` +
    row("法定代表人", p.legal_person) + row("董事长", p.chairman) + row("总经理", p.president) +
    row("董事会秘书", p.secretary) + row("所属行业", p.industry) + row("上市板块", p.listing) +
    row("员工人数", p.emp_num == null ? "" : Math.round(p.emp_num).toLocaleString() + " 人") +
    row("注册地址", p.reg_address || p.address) + row("公司官网", web) +
    (p.business_scope ? `<div class="pf-row"><span class="pf-k">经营范围</span><span class="pf-v">${esc(p.business_scope)}</span></div>` : "") +
    (p.profile ? `<div class="pf-profile">${esc(p.profile)}</div>` : "");
}

// ==================== 港股通模块 ====================
const HK_FIN_ROWS = [
  ["roe", "净资产收益率(加权)", "%"],
  ["eps", "每股收益(基本)", "HKD"],
  ["eps_ttm", "每股收益(TTM)", "HKD"],
  ["bps", "每股净资产", "HKD"],
  ["pe", "市盈率(TTM)", ""],
  ["pb", "市净率", ""],
  ["revenue", "营业收入", "亿"],
  ["profit", "归母净利润", "亿"],
  ["gross_margin", "毛利率", "%"],
  ["net_margin", "净利率", "%"],
  ["debt_ratio", "资产负债率", "%"],
  ["roa", "总资产收益率", "%"],
  ["roic", "投入资本回报率", "%"],
];

function loadHk() {
  return loadOnce("hkLoaded", "港股通", async () => {
    const snap = await readJSON("data/hk/snapshot.json");
    if (!snap || !Array.isArray(snap.items)) throw new Error("港股快照格式不正确");
    state.hkSnap = snap;
    state.hkStocks = snap.items;
    state.hkPy = new Map();
    state.hkStocks.forEach((s) => state.hkPy.set(s.code, initials(s.name || "")));
    const meta = $("#meta");
    if (meta && snap.total) meta.textContent += " · 港股通 " + snap.total + " 只";
  });
}

function hkFiltered() {
  let list = state.hkStocks.slice();
  const q = state.hkSearch.trim().toLowerCase();
  if (q) {
    list = list.filter(
      (s) =>
        s.code.includes(q) ||
        (s.name || "").toLowerCase().includes(q) ||
        ((state.hkPy && state.hkPy.get(s.code)) || "").includes(q) ||
        (s.industry || "").toLowerCase().includes(q)
    );
  }
  const { k, asc } = state.hkSort;
  list.sort((a, b) => {
    const va = a[k], vb = b[k];
    const na = va === null || va === undefined || va === "";
    const nb = vb === null || vb === undefined || vb === "";
    if (na && nb) return 0;
    if (na) return 1;
    if (nb) return -1;
    if (typeof va === "string" || typeof vb === "string")
      return asc ? String(va).localeCompare(String(vb)) : String(vb).localeCompare(String(va));
    return asc ? va - vb : vb - va;
  });
  return list;
}

function hkRowHTML(s) {
  const pct = s.pct == null ? null : Number(s.pct);
  const pctCls = pct > 0 ? "red" : pct < 0 ? "green" : "";
  const pctTxt = pct == null ? "—" : (pct > 0 ? "+" : "") + fmt(pct);
  const m = (v) => v == null ? "—" : (v > 0 ? "+" : "") + fmt(v);
  const mc = (v) => v == null ? "" : v > 0 ? "red" : v < 0 ? "green" : "";
  return `<tr data-code="${s.code}">
    <td class="stock-id">${esc(s.name || "—")}(${s.code})</td>
    <td class="num">${fmt(s.close)}</td>
    <td class="num ${pctCls}">${pctTxt}</td>
    <td class="num ${mc(s.pct_1m)}">${m(s.pct_1m)}</td>
    <td class="num ${mc(s.pct_3m)}">${m(s.pct_3m)}</td>
    <td class="num">${fmt(s.dy)}</td>
    <td class="num">${fmt(s.dps, 3)}</td>
    <td class="num">${fmt(s.div_ratio)}</td>
    <td class="num">${fmt(s.pe)}</td>
    <td class="num">${fmt(s.pb)}</td>
    <td class="num">${fmt(s.mv, 1)}</td>
    <td class="num">${fmt(s.roe)}</td>
    <td class="num ${mc(s.ytd)}">${m(s.ytd)}</td>
    <td>${esc(s.industry || "—")}</td></tr>`;
}

function renderHkList() {
  const tbody = $("#hk-table tbody");
  if (!tbody) return;
  const list = hkFiltered();
  tbody.innerHTML = list.map(hkRowHTML).join("");
  const info = [`显示 ${list.length} / ${state.hkStocks.length} 只`];
  if (state.hkSearch.trim()) info.push("搜索：" + state.hkSearch.trim());
  info.push("数据日期 " + (state.hkSnap?.date || "—"));
  if (state.hkSnap?.kline_date) info.push("K线至 " + state.hkSnap.kline_date);
  if (state.hkSnap?.components_source === "snapshot-cache") {
    info.push("成分及估值沿用 " + (state.hkSnap.components_asof || "—") + " 缓存；收盘价按可用K线更新");
  }
  const el = $("#hk-info");
  if (el) el.textContent = info.join(" · ");
  tbody.querySelectorAll("tr").forEach((tr) =>
    tr.addEventListener("click", () => { location.hash = "#/hk/" + tr.dataset.code; })
  );
}

// 连续至少5周阴线：包含未结束的本周，跌幅较大的排前面。
function weeklyYinBlock(all) {
  const candidates = all.filter(s => s.yin5w_ready && s.yin5w && Number.isFinite(s.pct_5w))
    .sort((a, b) => a.pct_5w - b.pct_5w || String(a.code).localeCompare(String(b.code))).slice(0, 10);
  const unavailable = all.filter(s => !s.yin5w_ready).length;
  const note = "前复权 · 含本周 · 近5周涨跌幅%";
  const rows = candidates.map((s, i) => `<li title="连续${fmt(s.yin_weeks, 0)}周阴线；K线截至${esc(s.yin5w_asof || '—')}">` +
    `<span class="rk">${i + 1}</span><span class="rc" data-code="${esc(s.code)}">${esc(s.name)}(${esc(s.code)})</span>` +
    `<span class="rv num ${s.pct_5w < 0 ? 'green' : s.pct_5w > 0 ? 'red' : ''}">${s.pct_5w > 0 ? '+' : ''}${fmt(s.pct_5w)}%</span></li>`).join("");
  return `<div class="rank-block rank-weekly-yin"><div class="rank-title" style="color:#dc2626">连续5周阴线</div>` +
    `<div class="muted" style="font-size:11px;margin-bottom:6px">${note}</div><ol class="rank-list">` +
    (rows || `<li class="rank-empty">${all.length && unavailable === all.length ? '周K数据不足或过期，暂无法判断' : '当前暂无满足条件的股票'}</li>`) +
    `</ol>${unavailable ? `<div class="muted" style="font-size:11px">${unavailable}只周K数据不足或过期，未参与筛选</div>` : ''}</div>`;
}

function renderHkRankings() {
  const box = $("#hk-rankings");
  if (!box) return;
  const all = state.hkStocks;
  const block = (title, rows, key, emptyText) => {
    if (!rows.length) {
      if (!emptyText) return "";
      return `<div class="rank-block"><div class="rank-title">${title}</div>` +
        `<ol class="rank-list"><li class="rank-empty">${emptyText}</li></ol></div>`;
    }
    const items = rows.map((s, i) => {
      const v = s[key];
      const cls = v > 0 ? "red" : v < 0 ? "green" : "";
      const txt = (v > 0 ? "+" : "") + fmt(v);
      return `<li><span class="rk">${i + 1}</span>` +
        `<span class="rc" data-code="${s.code}">${esc(s.name)}(${s.code})</span>` +
        `<span class="rv num ${cls}">${txt}</span></li>`;
    }).join("");
    return `<div class="rank-block"><div class="rank-title">${title}</div><ol class="rank-list">${items}</ol></div>`;
  };
  const highDy = all.filter((s) => s.dy != null).sort((a, b) => b.dy - a.dy).slice(0, 10);
  const down7 = all.filter((s) => s.down7 && s.pct_7d != null)
    .sort((a, b) => a.pct_7d - b.pct_7d).slice(0, 10);
  const yin7 = all.filter((s) => s.yin7 && s.pct_7d != null)
    .sort((a, b) => a.pct_7d - b.pct_7d).slice(0, 10);
  const yang7 = all.filter((s) => s.yang7 && s.pct_7d != null)
    .sort((a, b) => b.pct_7d - a.pct_7d).slice(0, 10);
  box.innerHTML = block("股息率TTM Top10", highDy, "dy") +
    block("连跌7天", down7, "pct_7d", "今日暂无满足条件的股票") +
    block("连续7天阴线", yin7, "pct_7d", "今日暂无满足条件的股票") +
    block("连续7天阳线", yang7, "pct_7d", "今日暂无满足条件的股票") + weeklyYinBlock(all);
  box.querySelectorAll(".rc").forEach((el) =>
    el.addEventListener("click", () => { location.hash = "#/hk/" + el.dataset.code; })
  );
}

function renderHkCards(it) {
  const pct = it.pct == null ? null : Number(it.pct);
  const cls = pct > 0 ? "red" : pct < 0 ? "green" : "";
  const pctTxt = pct == null ? "—" : (pct > 0 ? "+" : "") + fmt(pct);
  const cards = [
    ["现价(HKD)", fmt(it.close), ""],
    ["涨跌幅%", pctTxt, cls],
    ["股息率TTM%", fmt(it.dy), ""],
    ["每股股息(HKD)", fmt(it.dps, 3), ""],
    ["派息比率%", fmt(it.div_ratio), ""],
    ["市盈率TTM", fmt(it.pe), ""],
    ["市净率", fmt(it.pb), ""],
    ["总市值(亿港元)", fmt(it.mv, 1), ""],
    ["ROE%", fmt(it.roe), ""],
    ["年初至今%", fmt(it.ytd), ""],
  ];
  const el = $("#hk-cards");
  if (el) {
    el.innerHTML = cards
      .map(([k, v, c]) => `<div class="card"><div class="k">${k}</div><div class="v ${c}">${v}</div></div>`)
      .join("");
  }
}

async function openHkDetail(code) {
  showView("hk-detail");
  const requestId = ++state.hkDetailRequest;
  state.hkCurrent = code;
  state.hkK = state.hkRaw = null;
  resetChart("hkChart", "#hk-chart", "K线数据加载中…");
  state.hkFinGran = "annual";
  state.hkFinKey = null;
  state.hkCompany = null;
  const it = state.hkStocks.find((x) => x.code === code) || {};
  const t = $("#hk-title");
  if (t) t.textContent = (it.name || code) + " (" + code + ")";
  const sub = $("#hk-sub");
  if (sub) {
    let ld = it.list_date ? String(it.list_date) : "";
    if (ld.length === 8) ld = ld.slice(0, 4) + "-" + ld.slice(4, 6) + "-" + ld.slice(6, 8);
    sub.textContent = "港股通 · " + (it.industry || "—") +
      (ld ? " · 上市日期 " + ld : "");
  }
  renderHkCards(it);
  const [k, rw, comp] = await Promise.all([
    readJSON("data/hk/kline/" + code + ".json").catch(() => null),
    readJSON("data/hk/kline_raw/" + code + ".json").catch(() => null),
    readJSON("data/hk/company/" + code + ".json").catch(() => null),
  ]);
  if (state.hkCurrent !== code || state.hkDetailRequest !== requestId || state.view !== "hk-detail") return;
  state.hkK = k;
  state.hkRaw = rw;
  state.hkCompany = comp;
  state.hkDivs = (comp && comp.dividend && comp.dividend.records)
    ? comp.dividend.records.reduce((m, x) => { if (x.ex_date) m[x.ex_date] = x; return m; }, {})
    : null;
  try { hkRenderChart(); } catch (e) { console.error("hkRenderChart:", e); }
  renderHkDividend((comp && comp.dividend) || {});
  renderHkFinance((comp && comp.financial) || {});
}

function hkRenderChart() {
  const el = $("#hk-chart");
  if (!el) return;
  const selected = selectKlineData(state.hkK, state.hkRaw, state.hkMode);
  const fqNote = $("#hk-fq-note");
  if (fqNote) fqNote.textContent = (selected.note ? selected.note + " · " : "") +
    "K线数据截至：" + (selected.bars.length ? selected.bars[selected.bars.length - 1].d : "—");
  if (!selected.bars.length) {
    resetChart("hkChart", "#hk-chart", "K线数据尚未获取，等待补齐");
    return;
  }
  if (!state.hkChart) { el.innerHTML = ""; state.hkChart = echarts.init(el); }
  const derived = prepareKlineData(selected.bars, state.hkPeriod);
  const { bars, dates, ohlc, vol } = derived;
  const zoomStart = Math.max(0, 100 - 120 / bars.length * 100);
  const showMA = $("#hk-ck-ma").checked;
  const showB = $("#hk-ck-boll").checked;
  const showD = $("#hk-ck-dmi").checked;
  const markData = (state.hkDivs && state.hkPeriod === "day")
    ? bars.map((b) => (state.hkDivs[b.d] ? { coord: [b.d, b.l], value: "S" } : null))
      .filter(Boolean)
    : [];
  const series = [{
    name: "K线", type: "candlestick", data: ohlc,
    itemStyle: {
      color: "#d32f2f", color0: "#2e7d32",
      borderColor: "#d32f2f", borderColor0: "#2e7d32",
    },
    markPoint: markData.length ? {
      symbol: "circle", symbolSize: 15,
      itemStyle: { color: "#b08500" },
      label: { formatter: "S", color: "#fff", fontSize: 10, position: "inside" },
      data: markData,
    } : undefined,
  }];
  const legend = ["K线"];
  if (showMA) {
    [["MA5", derived.ma(5), "#f6a800"], ["MA10", derived.ma(10), "#e0439e"],
     ["MA20", derived.ma(20), "#1e5eff"], ["MA60", derived.ma(60), "#7b1fa2"]]
      .forEach(([n, d, c]) => { series.push(line(n, d, c)); legend.push(n); });
  }
  if (showB) {
    const bl = derived.boll();
    [["BOLL上", bl.map((x) => x && x[0]), "#f57c00"],
     ["BOLL中", bl.map((x) => x && x[1]), "#f9a825"],
     ["BOLL下", bl.map((x) => x && x[2]), "#f57c00"]]
      .forEach(([n, d, c]) => { series.push(line(n, d, c)); legend.push(n); });
  }
  let sub;
  if (showD) {
    const dm = derived.dmi();
    sub = [
      line("+DI", dm.pdi, "#e53935"),
      line("-DI", dm.ndi, "#43a047"),
      line("ADX", dm.adx, "#1e88e5"),
    ].map((item) => Object.assign(item, { xAxisIndex: 1, yAxisIndex: 1 }));
    legend.push("+DI", "-DI", "ADX");
  } else {
    sub = [{
      name: "成交量", type: "bar", xAxisIndex: 1, yAxisIndex: 1, data: vol,
      itemStyle: { color: (p) => (bars[p.dataIndex].c >= bars[p.dataIndex].o ? "#d32f2f" : "#2e7d32") },
    }];
    legend.push("成交量");
  }
  series.push(...sub);
  const option = {
    animation: false,
    legend: { data: legend, top: 0, type: "scroll", textStyle: { fontSize: 11 } },
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "cross" },
      formatter: (params) => {
        const arr = Array.isArray(params) ? params : [params];
        const first = arr[0];
        const idx = first ? first.dataIndex : -1;
        const d = idx >= 0 && bars[idx] ? bars[idx].d : "";
        const lines = [];
        const div = state.hkDivs && state.hkDivs[d];
        if (div) {
          lines.push("<b>" + d + " 除净</b>");
          lines.push('<span style="color:#b08500">方案：' +
            esc(div.plan || "—") + "</span>");
        } else if (d) {
          lines.push("<b>" + d + "</b>");
        }
        for (const p of arr) {
          const nm = p.seriesName;
          if (nm === "K线" && Array.isArray(p.value)) {
            lines.push("开盘：" + p.value[0]);
            lines.push("收盘：" + p.value[1]);
            lines.push("最低：" + p.value[2]);
            lines.push("最高：" + p.value[3]);
          } else if (nm === "成交量") {
            lines.push(p.marker + nm + "：" +
              (p.value == null ? "—" : Number(p.value).toLocaleString()));
          } else if (nm && nm !== "K线") {
            lines.push(p.marker + nm + "：" +
              (p.value == null ? "—" : Number(p.value).toFixed(2)));
          }
        }
        return lines.join("<br>");
      },
    },
    axisPointer: { link: [{ xAxisIndex: "all" }] },
    grid: [
      { left: 52, right: 16, top: 26, height: "58%" },
      { left: 52, right: 16, top: "72%", height: "20%" },
    ],
    xAxis: [
      {
        type: "category", data: dates, boundaryGap: true,
        axisLabel: { fontSize: 10, showMaxLabel: true },
        axisLine: { lineStyle: { color: "#999" } },
      },
      {
        type: "category", gridIndex: 1, data: dates, boundaryGap: true,
        axisLabel: { show: false }, axisLine: { lineStyle: { color: "#999" } },
      },
    ],
    yAxis: [
      { scale: true, axisLabel: { fontSize: 10 } },
      { gridIndex: 1, scale: true, axisLabel: { fontSize: 10 } },
    ],
    dataZoom: [
      { type: "inside", xAxisIndex: [0, 1], start: zoomStart, end: 100 },
      { type: "slider", xAxisIndex: [0, 1], bottom: 0, height: 18, start: zoomStart, end: 100 },
    ],
    series,
  };
  state.hkChart.setOption(option, true);
}

function renderHkDividend(dd) {
  const sum = $("#hk-div-sum");
  const recs = dd.records || [];
  if (sum) {
    sum.innerHTML =
      `<span class="pill">股息率(TTM)：<b>${fmt(dd.dy, 2)}%</b></span>` +
      `<span class="pill">近12个月每股派息：<b>${fmt(dd.ttm_dps, 3)} HKD</b></span>` +
      `<span class="pill">派息比率(TTM)：<b>${fmt(dd.ttm_div_ratio, 1)}%</b></span>` +
      `<span class="pill">分红记录：<b>${recs.length}</b> 笔</span>`;
  }
  const tb = $("#hk-div-table tbody");
  if (!tb) return;
  tb.innerHTML = recs.map((r) =>
    `<tr><td>${r.year || "—"}</td><td>${esc(r.type || "—")}</td>` +
    `<td class="num">${r.dps == null ? "—" : fmt(r.dps, 4)}</td>` +
    `<td>${r.ex_date || "—"}</td><td>${r.pay_date || "—"}</td>` +
    `<td class="plan-cell">${r.plan ? esc(r.plan) : "—"}</td></tr>`).join("");
}

function hkFinType(p) {
  const t = p.rtype || "";
  if (t.includes("年报")) return "annual";
  if (t.includes("中报")) return "half";
  if (t.includes("一季报")) return "q1";
  if (t.includes("三季报")) return "q3";
  return "annual";
}

function hkFinLabel(p) {
  const y = (p.date || "").slice(0, 4);
  const t = hkFinType(p);
  return { q1: y + "Q1", half: y + "H1", q3: y + "Q3", annual: y }[t] || y;
}

function renderHkFinance(fin) {
  const thead = $("#hk-fin-table thead");
  const tbody = $("#hk-fin-table tbody");
  if (!thead || !tbody) return;
  const gran = state.hkFinGran;
  const periods = (fin.periods || [])
    .filter((p) => hkFinType(p) === gran)
    .sort((a, b) => (a.date || "").localeCompare(b.date || ""))
    .slice(-10)
    .reverse();
  thead.innerHTML = "<tr><th>指标</th>" +
    periods.map((p) => `<th class="num">${hkFinLabel(p)}</th>`).join("") + "</tr>";
  tbody.innerHTML = HK_FIN_ROWS.map(([k, name]) => {
    const sel = state.hkFinKey === k ? ' class="sel"' : "";
    return `<tr data-key="${k}"${sel}><td>${name}</td>` +
      periods.map((p) => {
        const v = p[k];
        return `<td class="num">${v == null ? "—" : fmt(v, 2)}</td>`;
      }).join("") + "</tr>";
  }).join("");
  tbody.querySelectorAll("tr[data-key]").forEach((tr) =>
    tr.addEventListener("click", () => {
      state.hkFinKey = (state.hkFinKey === tr.dataset.key) ? null : tr.dataset.key;
      renderHkFinance(fin);
      renderHkFinChart(fin);
    })
  );
  renderHkFinChart(fin);
}

function renderHkFinChart(fin) {
  const el = $("#hk-fin-chart");
  const btn = $("#hk-fin-chart-toggle");
  if (!el) return;
  const fin2 = fin || {};
  const periods = (fin2.periods || []).slice()
    .sort((a, b) => (a.date || "").localeCompare(b.date || ""));
  const shown = !!state.hkFinKey && periods.length > 0;
  el.hidden = !shown;
  if (btn) btn.textContent = shown ? "收起指标图" : "展示指标图";
  if (!shown) return;
  const k = state.hkFinKey;
  const row = HK_FIN_ROWS.find((r) => r[0] === k) || [k, k, ""];
  if (!state.hkFinChart) {
    state.hkFinChart = echarts.init(el);
  }
  state.hkFinChart.setOption({
    animation: false,
    grid: { left: 10, right: 16, top: 28, bottom: 44, containLabel: true },
    tooltip: { trigger: "axis" },
    legend: { data: [row[1]], top: 0, textStyle: { fontSize: 11 } },
    xAxis: { type: "category", data: periods.map((p) => p.date || ""),
             axisLabel: { fontSize: 10, rotate: 30 } },
    yAxis: { type: "value", scale: true, axisLabel: { fontSize: 10 } },
    series: [{
      name: row[1], type: "line", smooth: true, connectNulls: false,
      data: periods.map((p) => (p[k] == null ? null : p[k])),
    }],
    dataZoom: [{ type: "inside" }],
  }, true);
}

// ==================== 社保基金调仓 ====================
function loadSocial() {
  return loadOnce("socialLoaded", "社保基金", async () => {
    const d = await readJSON("data/meta/social_security.json");
    if (!d || !Array.isArray(d.items)) throw new Error("社保数据格式不正确");
    state.social = d;
    const meta = $("#meta");
    if (meta && d.total) meta.textContent += " · 社保调仓 " + (d.total.inc || 0) + "增/" + (d.total.dec || 0) + "减";
  });
}

function socialFiltered(dir) {
  let list = (state.social.items || []).filter((x) => !isExcludedCode(x.code) && x.direction === dir);
  const q = state.socialSearch.trim().toLowerCase();
  if (q) {
    list = list.filter(
      (x) =>
        x.code.includes(q) ||
        (x.name || "").toLowerCase().includes(q) ||
        (x.holder || "").toLowerCase().includes(q) ||
        initials(x.name || "").includes(q)
    );
  }
  return list;
}

function socialRowHTML(x) {
  const st = (state.socialStockMap && state.socialStockMap.get(x.code)) || {};
  const badges = [];
  if (st.ins_up) badges.push('<span class="bdg bdg-up" title="近1年高管增持">增</span>');
  if (st.ins_down) badges.push('<span class="bdg bdg-down" title="近1年高管减持">减</span>');
  const combo = x.combo_type
    ? x.combo_type + (x.manager ? "·" + x.manager : "")
    : "";
  const comboTitle = x.combo_type
    ? "投资方向：" + x.combo_type +
      (x.manager ? "；受托管理人：" + x.manager : "") +
      (x.nature ? "；" + x.nature : "")
    : "";
  const holderTxt = esc(x.holder || "—") +
    (combo ? ` <span class="nature" title="${comboTitle}">(${combo})</span>` : "");
  const hold = x.hold_num == null ? "—" : fmt(x.hold_num / 1e4, 1);
  const ratio = x.hold_ratio == null ? "—" : fmt(x.hold_ratio, 2);
  const cn = x.change_num;
  const chgCls = cn > 0 ? "red" : cn < 0 ? "green" : "";
  const chgTxt = cn == null ? "—" :
    (cn > 0 ? "+" : "") + fmt(cn / 1e4, 1);
  const cr = x.change_ratio;
  const crTxt = cr == null ? "—" : (cr > 0 ? "+" : "") + fmt(cr, 2);
  return `<tr data-code="${x.code}">
    <td>${x.end_date || "—"}</td>
    <td>${esc(x.name || "—")}(${x.code})${badges.join("")}</td>
    <td>${holderTxt}</td>
    <td class="num">${hold}</td>
    <td class="num">${ratio}</td>
    <td class="num ${chgCls}">${chgTxt}</td>
    <td class="num ${cr > 0 ? "red" : cr < 0 ? "green" : ""}">${crTxt}</td>
    <td class="num">${st.dy == null ? "—" : fmt(st.dy, 2)}</td>
    <td class="num">${st.pe == null ? "—" : fmt(st.pe)}</td>
    <td class="num">${st.pb == null ? "—" : fmt(st.pb)}</td></tr>`;
}

function socialVal(x, k) {
  if (k === "dy" || k === "pe" || k === "pb") {
    const st = (state.socialStockMap && state.socialStockMap.get(x.code)) || {};
    return st[k] == null ? null : st[k];
  }
  const v = x[k];
  return v === undefined ? null : v;
}

function sortSocial(list, cfg) {
  const k = cfg.k;
  const asc = cfg.asc;
  return list.slice().sort((a, b) => {
    const va = socialVal(a, k), vb = socialVal(b, k);
    const na = va === null || va === "";
    const nb = vb === null || vb === "";
    if (na && nb) return 0;
    if (na) return 1;
    if (nb) return -1;
    if (typeof va === "string" || typeof vb === "string")
      return asc ? String(va).localeCompare(String(vb))
                 : String(vb).localeCompare(String(va));
    return asc ? va - vb : vb - va;
  });
}

function updateSocialSortIndicators() {
  document.querySelectorAll("#social-inc-table th[data-k], #social-dec-table th[data-k]")
    .forEach((th) => {
      const m = th.querySelector(".sort-mark");
      if (m) m.remove();
    });
  [["#social-inc-table", state.socialSort.inc],
   ["#social-dec-table", state.socialSort.dec]].forEach(([sel, cfg]) => {
    const th = document.querySelector(sel + ' th[data-k="' + cfg.k + '"]');
    if (th) {
      const sp = document.createElement("span");
      sp.className = "sort-mark";
      sp.textContent = cfg.asc ? " ▲" : " ▼";
      th.appendChild(sp);
    }
  });
}

function renderSocial() {
  state.socialStockMap = new Map((state.stocks || []).map((s) => [s.code, s]));
  const inc = sortSocial(socialFiltered("增持"), state.socialSort.inc);
  const dec = sortSocial(socialFiltered("减持"), state.socialSort.dec);
  const t1 = $("#social-inc-table tbody");
  const t2 = $("#social-dec-table tbody");
  if (t1) t1.innerHTML = inc.map(socialRowHTML).join("");
  if (t2) t2.innerHTML = dec.map(socialRowHTML).join("");
  const info = $("#social-info");
  if (info) {
    const parts = [`报告期 ${state.social.report_date || "—"}`];
    if (state.socialSearch.trim()) parts.push("搜索：" + state.socialSearch.trim());
    parts.push(`增持 ${inc.length} 条 · 减持 ${dec.length} 条`);
    info.textContent = parts.join(" · ");
  }
  [t1, t2].forEach((tb) => {
    if (!tb) return;
    tb.querySelectorAll("tr").forEach((tr) =>
      tr.addEventListener("click", () => { location.hash = "#/stock/" + tr.dataset.code; })
    );
  });
  updateSocialSortIndicators();
}

// ==================== 国资红利（央企/地方国企/政府部门） ====================
function loadSoe() {
  return loadOnce("soeLoaded", "国资红利", async () => {
    const d = await readJSON("data/meta/soe.json");
    if (!d || !Array.isArray(d.items)) throw new Error("国资数据格式不正确");
    state.soe = d;
    const meta = $("#meta");
    if (meta && d.total) meta.textContent += " · 国资红利 " +
      ((d.total["央企"] || 0) + (d.total["地方国企"] || 0) + (d.total["政府部门"] || 0)) + " 只";
  });
}

function soeFiltered() {
  let list = (state.soe.items || []).filter((x) => !isExcludedCode(x.code));
  if (state.soeCat !== "all") {
    list = list.filter((x) => x.category === state.soeCat);
  }
  const q = state.soeSearch.trim().toLowerCase();
  if (q) {
    list = list.filter(
      (x) =>
        x.code.includes(q) ||
        (x.name || "").toLowerCase().includes(q) ||
        (x.controller || "").toLowerCase().includes(q) ||
        initials(x.name || "").includes(q)
    );
  }
  return list;
}

function soeRowHTML(x) {
  const st = (state.soeStockMap && state.soeStockMap.get(x.code)) || {};
  return `<tr data-code="${x.code}">
    <td>${esc(x.category || "—")}</td>
    <td>${esc(x.name || "—")}(${x.code})</td>
    <td>${esc(x.controller || "—")}</td>
    <td class="num">${st.dy == null ? "—" : fmt(st.dy, 2)}</td>
    <td class="num">${st.pe == null ? "—" : fmt(st.pe)}</td>
    <td class="num">${st.pb == null ? "—" : fmt(st.pb)}</td>
    <td class="num">${st.roe == null ? "—" : fmt(st.roe, 2)}</td>
    <td class="num">${st.mv == null ? "—" : fmt(st.mv, 1)}</td>
    <td>${st.industry || "—"}</td></tr>`;
}

function renderSoe() {
  state.soeStockMap = new Map((state.stocks || []).map((s) => [s.code, s]));
  const list = soeFiltered().sort((a, b) =>
    a.category === b.category
      ? ((state.soeStockMap.get(b.code) || {}).dy || 0) -
        ((state.soeStockMap.get(a.code) || {}).dy || 0)
      : a.category.localeCompare(b.category));
  const tb = $("#soe-table tbody");
  if (tb) tb.innerHTML = list.map(soeRowHTML).join("");
  const info = $("#soe-info");
  if (info) {
    const parts = [];
    if (state.soeCat !== "all") parts.push("类别：" + state.soeCat);
    if (state.soeSearch.trim()) parts.push("搜索：" + state.soeSearch.trim());
    const t = state.soe.total || {};
    parts.push(`央企 ${t["央企"] || 0} · 地方国企 ${t["地方国企"] || 0} · 政府部门 ${t["政府部门"] || 0}`);
    parts.push(`显示 ${list.length} 只`);
    info.textContent = parts.join(" · ");
  }
  if (tb) {
    tb.querySelectorAll("tr").forEach((tr) =>
      tr.addEventListener("click", () => { location.hash = "#/stock/" + tr.dataset.code; })
    );
  }
}


// ==================== 优质红利（月月红组合核心标的） ====================
function loadQuality() {
  return loadOnce("qualityLoaded", "优质红利", async () => {
    const d = await readJSON("data/meta/quality_pool.json");
    if (!d || !Array.isArray(d.items)) throw new Error("优质红利数据格式不正确");
    state.quality = d;
    const meta = $("#meta");
    if (meta && d.count) meta.textContent += " · 优质红利 " + d.count + " 只";
  });
}

function qualityFiltered() {
  let list = (state.quality.items || []).slice();
  const q = (state.qualitySearch || "").trim().toLowerCase();
  if (q) {
    list = list.filter(
      (x) =>
        x.code.includes(q) ||
        (x.name || "").toLowerCase().includes(q) ||
        (x.sector || "").toLowerCase().includes(q) ||
        initials(x.name || "").includes(q)
    );
  }
  return list;
}

function qualityRowHTML(x) {
  const st = (state.qualityStockMap && state.qualityStockMap.get(x.code)) || {};
  const industry = st.industry || x.sector || "—";
  return `<tr data-code="${x.code}">
    <td>${esc(x.name || "—")}(${x.code})</td>
    <td class="num">${x.weight_pct == null ? "—" : fmt(x.weight_pct, 2)}</td>
    <td class="num">${st.dy == null ? "—" : fmt(st.dy, 2)}</td>
    <td class="num">${st.pe == null ? "—" : fmt(st.pe)}</td>
    <td class="num">${st.pb == null ? "—" : fmt(st.pb)}</td>
    <td class="num">${st.roe == null ? "—" : fmt(st.roe, 2)}</td>
    <td class="num">${st.mv == null ? "—" : fmt(st.mv, 1)}</td>
    <td>${esc(industry)}</td></tr>`;
}

function renderQuality() {
  state.qualityStockMap = new Map((state.stocks || []).map((s) => [s.code, s]));
  const list = qualityFiltered().sort(
    (a, b) => (Number(b.weight_pct) || 0) - (Number(a.weight_pct) || 0)
  );
  const tb = $("#quality-table tbody");
  if (tb) tb.innerHTML = list.map(qualityRowHTML).join("");
  const info = $("#quality-info");
  if (info) {
    const parts = [];
    if ((state.qualitySearch || "").trim()) parts.push("搜索：" + state.qualitySearch.trim());
    parts.push("池内 " + ((state.quality.items || []).length) + " 只");
    parts.push("显示 " + list.length + " 只");
    const src = state.quality.source || "";
    if (src) parts.push("来源：" + src);
    info.textContent = parts.join(" · ");
  }
  if (tb) {
    tb.querySelectorAll("tr").forEach((tr) =>
      tr.addEventListener("click", () => { location.hash = "#/stock/" + tr.dataset.code; })
    );
  }
}

function importQualityToWatch() {
  const items = state.quality.items || [];
  let added = 0, updated = 0, skipped = 0;
  const note = "优质红利·月月红";
  const today = new Date().toLocaleDateString("zh-CN");
  items.forEach((it) => {
    const code = it.code;
    if (!code) return;
    const existing = state.watch.find((w) => w.code === code);
    if (existing) {
      // 已有：不覆盖用户备忘；备忘为空时补来源标记
      if (!(existing.reason || "").trim()) {
        existing.reason = note;
        updated += 1;
      } else {
        skipped += 1;
      }
      if (!existing.name && it.name) existing.name = it.name;
    } else {
      state.watch.push({
        code,
        name: it.name || code,
        reason: note,
        added_at: today,
      });
      added += 1;
    }
  });
  saveWatch();
  const msg = $("#quality-import-msg");
  if (msg) {
    msg.textContent = `已导入 ${added} 只` +
      (updated ? ` · 更新备忘 ${updated}` : "") +
      (skipped ? ` · 已有跳过 ${skipped}` : "");
  }
  if (state.view === "watchlist") renderWatchlist();
}

// ==================== 自选库（localStorage 持久化） ====================
const WATCH_KEY = "hlg_watch_v1";

function loadWatch() {
  try {
    const raw = localStorage.getItem(WATCH_KEY);
    const arr = raw ? JSON.parse(raw) : [];
    return Array.isArray(arr) ? arr.filter((w) => w && typeof w === "object" && /^\d{6}$/.test(w.code)) : [];
  } catch (e) { return []; }
}

function saveWatch() {
  try { localStorage.setItem(WATCH_KEY, JSON.stringify(state.watch)); }
  catch (e) { /* 存储不可用时静默 */ }
}

function isWatched(code) {
  return state.watch.some((w) => w.code === code);
}

// 详情页关注栏：未关注 → 显示「＋ 加入自选」；已关注 → 显示备忘状态 + 编辑/移除
function renderWatchBar(code, name) {
  state.watchCode = code;
  const btn = $("#watch-add");
  const status = $("#watch-status");
  const form = $("#watch-form");
  if (!btn || !status || !form) return;
  const w = state.watch.find((x) => x.code === code);
  form.hidden = true;
  if (w) {
    btn.style.display = "none";
    status.textContent = "已加入自选 · 备忘：" + (w.reason || "（无）") + " · " + (w.added_at || "");
    status.style.display = "";
  } else {
    btn.style.display = "";
    status.style.display = "none";
  }
}

function openWatchForm(code) {
  const form = $("#watch-form");
  const input = $("#watch-reason");
  if (!form || !input) return;
  const w = state.watch.find((x) => x.code === code);
  input.value = (w && w.reason) || "";
  form.hidden = false;
  input.focus();
}

function closeWatchForm() {
  const form = $("#watch-form");
  if (form) form.hidden = true;
}

function addToWatch(code, name, reason) {
  if (isWatched(code)) return;
  state.watch.push({
    code, name,
    reason: (reason || "").trim(),
    added_at: new Date().toLocaleDateString("zh-CN"),
  });
  saveWatch();
  renderWatchBar(code, name);
}

function removeFromWatch(code) {
  state.watch = state.watch.filter((w) => w.code !== code);
  saveWatch();
  const it = state.stocks.find((s) => s.code === code);
  renderWatchBar(code, (it && it.name) || code);
}

function updateWatchReason(code, reason) {
  const w = state.watch.find((x) => x.code === code);
  if (!w) return;
  w.reason = (reason || "").trim();
  saveWatch();
  const it = state.stocks.find((s) => s.code === code);
  renderWatchBar(code, (it && it.name) || code);
}

// 自选库页面：表格（名称/行情/备忘/时间/操作），行情实时 join 快照
function renderWatchlist() {
  const tbody = $("#watch-table tbody");
  if (!tbody) return;
  const countEl = $("#watch-count");
  if (countEl) countEl.textContent = state.watch.length;
  if (!state.watch.length) {
    tbody.innerHTML = '<tr><td colspan="9" class="muted">自选库为空，可在任意个股详情页点击「＋ 加入自选」添加</td></tr>';
    const info = $("#watch-info");
    if (info) info.textContent = "共 0 只";
    return;
  }
  // 按添加时间倒序（后加的在前）+ 搜索过滤（代码/名称/备忘）
  const q = (state.watchSearch || "").trim().toLowerCase();
  let list = state.watch.filter((w) => !isExcludedCode(w.code)).sort((a, b) =>
    (b.added_at || "").localeCompare(a.added_at || ""));
  if (q) {
    list = list.filter((w) => {
      const it = state.stocks.find((s) => s.code === w.code) || {};
      return w.code.toLowerCase().includes(q) ||
        (w.name || "").toLowerCase().includes(q) ||
        (w.reason || "").toLowerCase().includes(q) ||
        (it.name || "").toLowerCase().includes(q) ||
        (it.industry || "").toLowerCase().includes(q);
    });
  }
  if (!list.length) {
    tbody.innerHTML = '<tr><td colspan="9" class="muted">' +
      (state.watch.length ? "没有匹配「" + esc(state.watchSearch) + "」的自选股" : "自选库为空，可在任意个股详情页点击「＋ 加入自选」添加") +
      "</td></tr>";
    const info = $("#watch-info");
    if (info) info.textContent = "共 " + state.watch.length + " 只" + (q ? " · 搜索命中 0 只" : "");
    return;
  }
  tbody.innerHTML = list.map((w) => {
    const it = state.stocks.find((s) => s.code === w.code) || {};
    const pct = it.pct == null ? null : Number(it.pct);
    const pctCls = pct > 0 ? "red" : pct < 0 ? "green" : "";
    const pctTxt = pct == null ? "—" : (pct > 0 ? "+" : "") + fmt(pct);
    const reason = w.reason ? `<span class="watch-reason">${esc(w.reason)}</span>` : `<span class="muted">—</span>`;
    return `<tr data-code="${w.code}">
      <td class="stock-id">${esc(w.name || it.name || "—")}(${w.code})</td>
      <td class="num">${fmt(it.close)}</td>
      <td class="num ${pctCls}">${pctTxt}</td>
      <td class="num">${fmt(it.dy)}</td>
      <td class="num">${fmt(it.pe)}</td>
      <td>${it.industry || "—"}</td>
      <td>${reason}</td>
      <td class="num">${w.added_at || "—"}</td>
      <td class="num">
        <button class="mini-btn watch-edit" data-code="${w.code}">编辑</button>
        <button class="mini-btn watch-del" data-code="${w.code}">移除</button>
      </td></tr>`;
  }).join("");
  const info = $("#watch-info");
  if (info) info.textContent = "共 " + state.watch.length + " 只 · 点击行查看详情 · 数据存于本浏览器";
  // 行点击 → 详情；编辑/移除按钮不触发跳转
  tbody.querySelectorAll("tr").forEach((tr) => {
    tr.addEventListener("click", (e) => {
      if (e.target.closest(".watch-edit") || e.target.closest(".watch-del")) return;
      location.hash = "#/stock/" + tr.dataset.code;
    });
  });
  tbody.querySelectorAll(".watch-edit").forEach((b) =>
    b.addEventListener("click", () => {
      const code = b.dataset.code;
      const w = state.watch.find((x) => x.code === code);
      const reason = window.prompt("编辑备忘（添加原因）：", (w && w.reason) || "");
      if (reason !== null) updateWatchReason(code, reason);
      renderWatchlist();
    })
  );
  tbody.querySelectorAll(".watch-del").forEach((b) =>
    b.addEventListener("click", () => {
      if (window.confirm("确定从自选库移除 " + b.dataset.code + " 吗？")) {
        removeFromWatch(b.dataset.code);
        renderWatchlist();
      }
    })
  );
}



const BT_DIR = "data/backtest/%E7%BA%A2%E5%88%A9%E6%B1%A0_MA60_%E7%AD%89%E6%9D%83/";
const BT_PUBLIC_PATH = BT_DIR + "summary.public.json";
const BT_EQUITY_PATH = BT_DIR + "equity.csv";

const BT_BIAS_ZH = {
  "survivorship: current_watchlist_applied_historically":
    "幸存者偏差：用当前自选池（watchlist）回溯历史，成分未按当时真实成分还原",
  "pool_sensitivity: untested":
    "池敏感度未测：尚无历史成分序列做对照",
  "primary_benchmark_000922: price_index (not total return)":
    "主基准 000922 为价格指数（非全收益），相对超额不上站",
  "H00922 total-return feed unavailable in this environment":
    "全收益官方码 H00922 在本环境无可用行情",
  "missing_kline: 0 (full coverage)":
    "K 线覆盖完整（缺 K=0）",
  "H30269: fund_nav_proxy":
    "图中 H30269 线为基金净值 proxy（非指数官方全收益），仅供对照",
};

function btBiasText(raw) {
  if (BT_BIAS_ZH[raw]) return BT_BIAS_ZH[raw];
  if (String(raw).startsWith("missing_kline filled")) return "缺 K 已用东财补齐，覆盖完整";
  if (String(raw).startsWith("missing_kline codes")) return "部分代码缺 K，已从回测宇宙剔除";
  if (String(raw).startsWith("H00922 total-return available")) return "全收益 H00922 行情可用";
  return String(raw);
}

function pct1(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return "—";
  return (Number(v) * 100).toFixed(1) + "%";
}

function parseEquityCsv(text) {
  const lines = String(text || "").trim().split(/\r?\n/);
  if (lines.length < 2) return null;
  const header = lines[0].split(",");
  const idx = {};
  header.forEach((h, i) => { idx[h.trim()] = i; });
  if (idx.date == null || idx.equity == null) return null;
  const dates = [];
  const equity = [];
  const bench922 = [];
  const benchH = [];
  let hasH = false;
  for (let i = 1; i < lines.length; i++) {
    const cols = lines[i].split(",");
    if (!cols.length) continue;
    const d = cols[idx.date];
    const eq = Number(cols[idx.equity]);
    if (!d || !Number.isFinite(eq)) continue;
    dates.push(d);
    equity.push(eq);
    let b922 = null;
    if (idx.bench_000922 != null && cols[idx.bench_000922] !== "") {
      const n = Number(cols[idx.bench_000922]);
      b922 = Number.isFinite(n) ? n : null;
    }
    bench922.push(b922);
    let bh = null;
    if (idx.bench_H30269 != null && cols[idx.bench_H30269] !== "") {
      const n = Number(cols[idx.bench_H30269]);
      if (Number.isFinite(n)) { bh = n; hasH = true; }
    }
    benchH.push(bh);
  }
  return { dates, equity, bench922, benchH, hasH };
}

function loadBacktest() {
  return loadOnce("backtestLoaded", "回测", async () => {
    const [data, csvText] = await Promise.all([
      readJSON(BT_PUBLIC_PATH),
      fetch(BT_EQUITY_PATH).then((r) => {
        if (!r.ok) throw new Error("HTTP " + r.status + "：" + BT_EQUITY_PATH);
        return r.text();
      }),
    ]);
    if (!data || !data.display_policy) throw new Error("回测公开摘要格式不正确");
    const sm = Object.assign({}, data.summary || {});
    ["ann_return", "total_return", "final_nav", "excess_total", "excess_ann",
     "bench_total_return", "bench_ann_return", "bench_max_drawdown"].forEach((k) => {
      delete sm[k];
    });
    data.summary = sm;
    state.backtest = data;
    state.backtestEquity = parseEquityCsv(csvText);
  });
}

function renderBacktestChart() {
  const el = $("#bt-chart");
  const note = $("#bt-chart-note");
  if (!el) return;
  const eq = state.backtestEquity;
  if (!eq || !eq.dates.length) {
    resetChart("backtestChart", "#bt-chart", "净值曲线加载失败");
    if (note) note.textContent = "";
    return;
  }
  if (state.backtestChart) {
    try { state.backtestChart.dispose(); } catch (e) { /* ignore */ }
    state.backtestChart = null;
  }
  el.innerHTML = "";
  if (!window.echarts) {
    el.innerHTML = '<div class="muted" style="padding:20px">图表库未加载</div>';
    return;
  }
  state.backtestChart = echarts.init(el);
  const series = [
    {
      name: "策略",
      type: "line",
      data: eq.equity,
      showSymbol: false,
      lineStyle: { width: 1.8, color: "#1f77b4" },
    },
    {
      name: "000922（价格指数）",
      type: "line",
      data: eq.bench922,
      showSymbol: false,
      connectNulls: false,
      lineStyle: { width: 1.5, color: "#d62728" },
    },
  ];
  if (eq.hasH) {
    series.push({
      name: "H30269（基金净值 proxy）",
      type: "line",
      data: eq.benchH,
      showSymbol: false,
      connectNulls: false,
      lineStyle: { width: 1.3, color: "#2ca02c", type: "dashed" },
    });
  }
  state.backtestChart.setOption({
    animation: false,
    grid: { left: 12, right: 16, top: 36, bottom: 48, containLabel: true },
    legend: { top: 0, textStyle: { fontSize: 11 } },
    tooltip: {
      trigger: "axis",
      valueFormatter: (v) => (v == null || !Number.isFinite(Number(v)) ? "—" : Number(v).toFixed(4)),
    },
    xAxis: {
      type: "category",
      data: eq.dates,
      axisLabel: { fontSize: 10, showMaxLabel: true },
    },
    yAxis: {
      type: "value",
      scale: true,
      name: "净值",
      nameTextStyle: { fontSize: 11, color: "#666" },
      axisLabel: { fontSize: 10 },
    },
    dataZoom: [
      { type: "inside", start: 0, end: 100 },
      { type: "slider", start: 0, end: 100, height: 16, bottom: 8 },
    ],
    series,
  }, true);
  if (note) {
    note.textContent = eq.hasH
      ? "图例：策略净值 vs 000922 价格指数；H30269 为基金净值 proxy（非官方全收益指数）。图中不标注年化或超额。"
      : "图例：策略净值 vs 000922 价格指数（非全收益）。图中不标注年化或超额。";
  }
}

function renderBacktest() {
  const d = state.backtest;
  const info = $("#bt-info");
  if (!d) {
    if (info) info.textContent = "回测摘要加载失败或尚未生成 summary.public.json。";
    return;
  }
  const pol = d.display_policy || {};
  const reason = pol.reason || "幸存者偏差未修；主基准为价格指数；禁止展示绝对年化与相对价指超额。";
  $("#bt-policy").innerHTML =
    "<b>研究回放 · 不可部署</b>（deployable=false）。" +
    "禁止展示全期/分段绝对年化，以及相对 000922（或任何价指）超额。" +
    "<br>" + esc(reason);

  const sm = d.summary || {};
  const meta = d.meta || {};
  const cost = d.cost || {};
  const rule =
    "调仓规则：月末收盘后按不复权收盘 ≥ MA60 选股（当前 watchlist 交集），下一交易日开盘等权换仓；" +
    "成本单边 " + (cost.one_way != null ? pct1(cost.one_way) : "0.03%") +
    "，价格口径 " + (meta.price_basis || "bfq") + "。";
  $("#bt-rule").textContent =
    "策略「" + (d.strategy || "红利池_MA60_等权") + "」· 区间 " +
    (sm.start || meta.beg || "—") + " ~ " + (sm.end || meta.end || "—") +
    " · " + rule;

  const cards = [
    ["区间", (sm.start || "—") + " ~ " + (sm.end || "—")],
    ["最大回撤", pct1(sm.max_drawdown)],
    ["平均持仓", sm.avg_holdings != null ? fmt(sm.avg_holdings, 1) + " 只" : "—"],
    ["调仓次数", d.rebalance_count != null ? String(d.rebalance_count) : "—"],
  ];
  $("#bt-cards").innerHTML = cards.map(([k, v]) =>
    '<div class="card"><div class="k">' + esc(k) + '</div><div class="v">' + esc(v) + "</div></div>"
  ).join("");

  renderBacktestChart();

  const bias = Array.isArray(d.bias_list) ? d.bias_list.slice() : [];
  if (state.backtestEquity && state.backtestEquity.hasH &&
      !bias.some((b) => String(b).indexOf("H30269") >= 0)) {
    bias.push("H30269: fund_nav_proxy");
  }
  // 确保幸存者 / 价指两条总有中文
  $("#bt-bias").innerHTML = bias.length
    ? bias.map((b) => "<li>" + esc(btBiasText(b)) + "</li>").join("")
    : "<li>—</li>";

  const fill = d.fill_stats || {};
  const share = fill.share || {};
  const counts = fill.counts || {};
  const uni = meta.universe_size;
  const miss = meta.missing_kline;
  const cover = (uni != null && miss != null)
    ? ("覆盖 " + (uni - miss) + "/" + uni)
    : (uni != null ? ("宇宙 " + uni + " 只") : "");
  const fillParts = ["open", "close", "ffill", "missing"].map((k) => {
    const c = counts[k];
    const s = share[k];
    return k + "=" + (c != null ? c : "—") +
      (s != null ? "（" + pct1(s) + "）" : "");
  });
  $("#bt-fill").textContent =
    (cover ? cover + " · " : "") + fillParts.join(" · ");

  const rows = Array.isArray(d.sample_rebalances) ? d.sample_rebalances : [];
  const tbody = $("#bt-reb-table tbody");
  if (tbody) {
    tbody.innerHTML = rows.map((r) => {
      const head = (r.selected_head || []).slice(0, 8).join(" ");
      const more = r.selected_truncated ? " …+" + r.selected_truncated : "";
      return "<tr><td>" + esc(r.date || "—") + "</td><td>" + esc(r.signal_date || "—") +
        "</td><td class=\"num\">" + esc(r.n != null ? String(r.n) : "—") +
        "</td><td class=\"code-list\">" + esc(head + more) + "</td></tr>";
    }).join("") || "<tr><td colspan=\"4\" class=\"muted\">暂无样本调仓</td></tr>";
  }

  if (info) {
    info.textContent = "本页为研究回放，不构成可实盘或稳健 alpha 结论。" +
      (d.summary_note ? " " + d.summary_note : "");
  }
}


function route() {
  const h = location.hash || "#/";
  if (/^#\/indices(?:\/|$)/.test(h)) {
    showView("indices");
    if (window.IndexDashboard) window.IndexDashboard.open(h.split("/")[2] || "000300");
    else $("#view-indices").textContent = "指数模块加载失败，请刷新页面重试。";
    return;
  }
  const detailRoute = h.match(/^#\/(stock|fund|hk|tag|etf-share)\/(.*)$/);
  if (detailRoute) {
    let code;
    try { code = decodeURIComponent(detailRoute[2]); } catch (e) { code = ""; }
    const valid = detailRoute[1] === "tag" ? Boolean(code) :
      (detailRoute[1] === "hk" ? /^\d{5}$/ : /^\d{6}$/).test(code);
    if (!valid) {
      showView("list");
      $("#list-info").textContent = "链接中的代码或标签无效，请从列表重新选择。";
      return;
    }
  }
  if (h.startsWith("#/backtest")) {
    loadBacktest().then(() => {
      if ((location.hash || "#/") !== h) return;
      renderBacktest();
      showView("backtest");
    });
    return;
  }
  if (h.startsWith("#/watch")) {
    renderWatchlist();
    showView("watchlist");
    return;
  }
  if (h.startsWith("#/quality")) {
    loadQuality().then(() => {
      if ((location.hash || "#/") !== h) return;
      renderQuality();
      showView("quality");
    });
    return;
  }
  if (h.startsWith("#/soe")) {
    loadSoe().then(() => {
      if ((location.hash || "#/") !== h) return;
      renderSoe();
      showView("soe");
    });
    return;
  }
  if (h.startsWith("#/social")) {
    loadSocial().then(() => {
      if ((location.hash || "#/") !== h) return;
      renderSocial();
      showView("social");
    });
    return;
  }
  if (h.startsWith("#/hk/")) {
    loadHk().then(() => { if ((location.hash || "#/") === h) openHkDetail(decodeURIComponent(h.slice(5))); });
    return;
  }
  if (h.startsWith("#/hk")) {
    loadHk().then(() => {
      if ((location.hash || "#/") !== h) return;
      renderHkList();
      try { renderHkRankings(); } catch (e) { /* 榜单异常不影响列表 */ }
      showView("hk");
    });
    return;
  }
  if (h.startsWith("#/fund/")) {
    openFundDetail(decodeURIComponent(h.slice(7)));
    return;
  }
  if (h.startsWith("#/etf-share/")) {
    openEtfShareDetail(decodeURIComponent(h.slice(12)));
    return;
  }
  if (h.startsWith("#/funds")) {
    renderFunds();
    showView("funds");
    return;
  }
  if (h.startsWith("#/cbonds")) {
    renderCbonds();
    showView("cbonds");
    return;
  }
  if (h.startsWith("#/stock/")) {
    openDetail(decodeURIComponent(h.slice(8)));
    return;
  }
  if (h.startsWith("#/tag/")) {
    renderTagView(decodeURIComponent(h.slice(6)));
    return;
  }
  if (h.startsWith("#/boards")) {
    renderBoards();
    showView("boards");
    return;
  }
  renderList();
  try { renderRebalance(); } catch (e) { /* 调仓提醒异常不影响页面 */ }
  try { renderRankings(); } catch (e) { /* 单个榜单异常不影响页面 */ }
  try { renderEtfShareHome(); } catch (e) { console.error("ETF份额表渲染失败:", e); }
  try { renderInsiderRank(); } catch (e) { /* 单个榜单异常不影响页面 */ }
  try { renderHomeCbonds(); } catch (e) { /* 可转债公告表异常不影响页面 */ }
  showView("list");
}

function renderTagView(tag) {
  state.tagFilter = tag;
  const list = state.stocks.filter((s) => (s.tags || []).includes(tag) && stockOK(s));
  $("#tag-title").textContent = "标签：" + tag + "（" + list.length + " 只）";
  const tbody = $("#tag-table tbody");
  tbody.innerHTML = list.map(stockRowHTML).join("");
  $("#tag-info").textContent = "显示 " + list.length + " 只";
  tbody.querySelectorAll("tr").forEach((tr) =>
    tr.addEventListener("click", (e) => {
      if (e.target.closest(".tag")) return;
      location.hash = "#/stock/" + tr.dataset.code;
    })
  );
  showView("tag");
}

function priceDeviationHTML() {
  const payload = state.priceDeviation1000;
  const currentDate = state.snapshot?.date;
  const params = payload?.params;
  const usable = payload && Array.isArray(payload.items) && payload.date === currentDate &&
    params?.window === 1000 && params.ddof === 0 && params.price_basis === "qfq";
  const stocks = new Map(state.stocks.map((stock) => [String(stock.code), stock]));
  const eligible = usable ? payload.items.filter((row) => row &&
    stocks.has(String(row.code)) && !isExcludedCode(row.code) && row.date === currentDate &&
    row.samples === 1000 && typeof row.zscore === "number" && Number.isFinite(row.zscore) &&
    Number.isFinite(row.close) && Number.isFinite(row.mean) && Number.isFinite(row.std) && row.std > 0) : [];
  const bands = [{ min: -2.5, max: -1.7, label: "−2.5 至 −1.7" },
    { min: -1, max: -0.7, label: "−1 至 −0.7" }];
  const cards = bands.map((band, index) => {
    // 用原始精度筛选，四舍五入只用于显示；两个区间均包含端点。
    const rows = eligible.filter((row) => row.zscore >= band.min && row.zscore <= band.max)
      .sort((a, b) => a.zscore - b.zscore || String(a.code).localeCompare(String(b.code)));
    let body;
    if (!usable) {
      body = '<div class="rank-dma-empty" role="status">' +
        (payload && payload.date !== currentDate
          ? "筛选数据尚未更新至 " + esc(currentDate || "最新行情日")
          : "1000 日筛选数据暂不可用") + '</div>';
    } else if (!rows.length) {
      body = '<div class="rank-dma-empty">当前没有满足此区间条件的股票</div>';
    } else {
      body = '<div class="rank-dma-scroll rank-deviation-scroll"><table class="rank-dma-table rank-deviation-table">' +
        '<thead><tr><th>名称（代码）</th><th class="num">近 5 年平均<br>TTM 股息率</th>' +
        '<th class="num">连续盈利年数</th><th>近 5 年<br>有单季亏损</th><th class="num">偏离值</th></tr></thead><tbody>' +
        rows.map((row) => {
          const code = String(row.code);
          const stock = stocks.get(code);
          const financials = state.priceDeviationFundamentals?.[code];
          const yield5 = financials?.dividend_yield_ttm_5y;
          const years = financials?.profitable_years;
          const loss = financials?.quarterly_loss_5y;
          const yieldText = Number.isFinite(yield5) ? fmt(yield5) + '%' : '—';
          const yearsText = Number.isInteger(years) && years >= 0
            ? (financials.profitable_years_at_least ? '≥' : '') + years + ' 年' : '—';
          const lossText = loss === true ? '是' : loss === false ? '否' : '资料不足';
          const lossTitle = loss === true && financials.loss_quarter
            ? ' title="最近亏损季度截至 ' + esc(financials.loss_quarter) + '"' : '';
          return '<tr data-code="' + esc(code) + '"><td class="dma-name"><a href="#/stock/' +
            encodeURIComponent(code) + '">' + esc(stock.name || row.name || code) + '（' + esc(code) + '）</a></td>' +
            '<td class="num">' + yieldText + '</td><td class="num">' + yearsText + '</td>' +
            '<td' + lossTitle + '>' + lossText + '</td><td class="num deviation-value">' + fmt(row.zscore, 4) + '</td></tr>';
        }).join('') + '</tbody></table></div>';
    }
    return '<section class="rank-block rank-dma rank-deviation" aria-labelledby="deviation-band-' + index + '">' +
      '<div class="rank-title"><span id="deviation-band-' + index + '">偏离值 ' + band.label + '</span>' +
      '<span class="rank-dma-count">' + (usable ? rows.length + ' 只' : '—') + '</span></div>' + body + '</section>';
  }).join('');
  const coverage = payload?.coverage;
  let note = '数据日期：' + esc(usable ? payload.date : currentDate || '—') + '。';
  if (usable && coverage) {
    const n = (key) => Number.isInteger(coverage[key]) && coverage[key] >= 0 ? coverage[key] : 0;
    note += '原始快照中可计算 ' + n('eligible') + ' / ' + n('total') + ' 只；未参与：不足 1000 天 ' + n('insufficient') +
      ' 只、日期未对齐 ' + n('stale') + ' 只、标准差为 0 ' + n('zero_std') +
      ' 只、缺失或无效 ' + (n('missing') + n('invalid')) + ' 只。';
  }
  return '<div class="price-deviation-screen"><div class="rank-title">1000 日收盘价偏离筛选</div>' +
    '<p class="deviation-formula">（收盘价 − 1000 日均价）÷ 1000 日标准差</p>' +
    '<p class="deviation-note">前复权 · 最近 1000 个交易日（含当日）· 总体标准差 · 区间含端点</p>' +
    '<div class="price-deviation-grid">' + cards + '</div>' +
    '<p class="deviation-note deviation-coverage">股息率取近 60 个月各月末 TTM 均值（当月截至行情日）。盈利按归母净利润计算，年度记录未覆盖完整时标为“≥”。</p>' +
    '<p class="deviation-note deviation-coverage">' + note + '</p></div>';
}

function renderRankings() {
  const box = $("#rankings");
  if (!box) return;
  const all = state.stocks;
  const banks = all.filter((s) => (s.industry || "").includes("银行") && s.dy != null)
    .sort((a, b) => b.dy - a.dy).slice(0, 10);
  const cons = all.filter((s) => (s.div_years || 0) >= 5);
  const up = cons.filter((s) => s.pct_1m != null).sort((a, b) => b.pct_1m - a.pct_1m).slice(0, 10);
  const down = cons.filter((s) => s.pct_1m != null).sort((a, b) => a.pct_1m - b.pct_1m).slice(0, 10);
  // 连跌7天 / 连续7天阴线 / 连续7天阳线（按近7日涨跌幅升序，跌幅大的排前面）
  const down7 = all.filter((s) => s.down7 && s.pct_7d != null)
    .sort((a, b) => a.pct_7d - b.pct_7d).slice(0, 10);
  const yin7 = all.filter((s) => s.yin7 && s.pct_7d != null)
    .sort((a, b) => a.pct_7d - b.pct_7d).slice(0, 10);
  const yang7 = all.filter((s) => s.yang7 && s.pct_7d != null)
    .sort((a, b) => b.pct_7d - a.pct_7d).slice(0, 10);
  // 连续跌破布林下轨（≥3天，右侧显示连续跌破天数，多的在前）
  const boll3 = all.filter((s) => (s.boll_days || 0) >= 3)
    .sort((a, b) => (b.boll_days || 0) - (a.boll_days || 0)).slice(0, 10);
  const dmaPercentile = (x) => {
    const value = x.percentile ?? x.dma_white_percentile ?? x.current_percentile;
    return value == null || isNaN(value) ? null : Number(value);
  };
  const dmaRows = state.dmaLow30 && Array.isArray(state.dmaLow30.items)
    ? state.dmaLow30.items.filter((x) => !isExcludedCode(x && x.code)).slice().sort((a, b) => {
      const ap = dmaPercentile(a);
      const bp = dmaPercentile(b);
      if (ap == null && bp == null) return String(a.code || "").localeCompare(String(b.code || ""));
      if (ap == null) return 1;
      if (bp == null) return -1;
      return ap - bp || String(a.code || "").localeCompare(String(b.code || ""));
    }) : [];
  const block = (title, rows, key, emptyText, plain) => {
    if (!rows.length) {
      if (!emptyText) return "";
      return `<div class="rank-block"><div class="rank-title">${title}</div>` +
        `<ol class="rank-list"><li class="rank-empty">${emptyText}</li></ol></div>`;
    }
    const items = rows.map((s, i) => {
      const v = s[key];
      const cls = plain ? "" : v > 0 ? "red" : v < 0 ? "green" : "";
      const txt = plain ? fmt(v, 0) : (v > 0 ? "+" : "") + fmt(v);
      return `<li><span class="rk">${i + 1}</span>` +
        `<span class="rc" data-code="${s.code}">${esc(s.name)}(${s.code})</span>` +
        `<span class="rv num ${cls}">${txt}</span></li>`;
    }).join("");
    return `<div class="rank-block"><div class="rank-title">${title}</div><ol class="rank-list">${items}</ol></div>`;
  };
  const dmaTable = (rows) => {
    const payloadMissing = !state.dmaLow30;
    const title = "DMA(5,89,36) · 白线历史最低30% · 数据日期 " + esc(state.dmaLow30?.date || "—");
    const count = rows.length ? `<span class="rank-dma-count">${rows.length} 只</span>` : "";
    let body = "";
    if (payloadMissing) {
      body = '<div class="rank-dma-empty">DMA数据暂不可用</div>';
    } else if (!rows.length) {
      body = '<div class="rank-dma-empty">当前没有满足条件的股票</div>';
    } else {
      const smap = new Map(all.map((s) => [s.code, s]));
      body = `<div class="rank-dma-scroll"><table class="rank-dma-table">` +
        `<thead><tr><th>名称(代码)</th><th class="num">股息率TTM%</th><th class="num">白线(DIF)</th>` +
        `<th class="num">历史30%分位</th><th class="num">当前分位数</th>` +
        `<th class="num">样本数</th></tr></thead><tbody>` +
        rows.map((x) => {
          const code = String(x.code || "");
          const stock = smap.get(code) || {};
          const name = x.name || stock.name || code || "—";
          const white = x.white ?? x.dma_white;
          const threshold = x.threshold ?? x.dma_white_p30;
          const currentPct = dmaPercentile(x);
          const currentPctText = currentPct == null ? "—" : fmt(currentPct, 1) + "%";
          const samples = x.samples ?? x.dma_samples;
          return `<tr data-code="${esc(code)}"><td class="dma-name">${esc(name)}(${esc(code)})</td>` +
            `<td class="num">${fmt(stock.dy)}</td>` +
            `<td class="num">${fmt(white, 4)}</td><td class="num">${fmt(threshold, 4)}</td>` +
            `<td class="num">${currentPctText}</td><td class="num">${fmt(samples, 0)}</td></tr>`;
        }).join("") + `</tbody></table></div>`;
    }
    return `<div class="rank-block rank-dma"><div class="rank-title"><span>${title}</span>${count}</div>${body}</div>`;
  };
  const ma60Rows = state.ma60YearLow && Array.isArray(state.ma60YearLow.items)
    ? state.ma60YearLow.items.filter((x) => !isExcludedCode(x && x.code)).slice().sort((a, b) => {
      const ap = a.premium_pct == null || isNaN(Number(a.premium_pct)) ? null : Number(a.premium_pct);
      const bp = b.premium_pct == null || isNaN(Number(b.premium_pct)) ? null : Number(b.premium_pct);
      if (ap == null && bp == null) return String(a.code || "").localeCompare(String(b.code || ""));
      if (ap == null) return 1;
      if (bp == null) return -1;
      const ad = a.dy == null || isNaN(Number(a.dy)) ? -1e9 : Number(a.dy);
      const bd = b.dy == null || isNaN(Number(b.dy)) ? -1e9 : Number(b.dy);
      return ap - bp || bd - ad || String(a.code || "").localeCompare(String(b.code || ""));
    }) : [];
  const ma60Table = (rows) => {
    const payloadMissing = !state.ma60YearLow;
    const title = "站上60月均且溢价≤10% · 近一年未跌破 · 月线最低（不复权） · 数据日期 " +
      esc(state.ma60YearLow?.date || "—");
    const count = rows.length ? `<span class="rank-dma-count">${rows.length} 只</span>` : "";
    let body = "";
    if (payloadMissing) {
      body = '<div class="rank-dma-empty">月线筛选数据暂不可用</div>';
    } else if (!rows.length) {
      body = '<div class="rank-dma-empty">当前没有满足条件的股票</div>';
    } else {
      const smap = new Map(all.map((s) => [s.code, s]));
      body = `<div class="rank-dma-scroll rank-ma60-scroll"><table class="rank-dma-table rank-ma60-table">` +
        `<thead><tr><th>代码</th><th>名称</th><th class="num">现价</th><th class="num">60月均</th>` +
        `<th class="num">溢价%</th><th class="num">近一年月线最低</th><th class="num">股息率TTM%</th></tr></thead><tbody>` +
        rows.map((x) => {
          const code = String(x.code || "");
          const stock = smap.get(code) || {};
          const name = x.name || stock.name || code || "—";
          const dy = x.dy != null ? x.dy : stock.dy;
          return `<tr data-code="${esc(code)}"><td class="dma-name">${esc(code)}</td>` +
            `<td>${esc(name)}</td>` +
            `<td class="num">${fmt(x.close)}</td><td class="num">${fmt(x.ma60)}</td>` +
            `<td class="num">${fmt(x.premium_pct)}</td>` +
            `<td class="num">${fmt(x.year_low_month_close)}</td>` +
            `<td class="num">${fmt(dy)}</td></tr>`;
        }).join("") + `</tbody></table></div>`;
    }
    return `<div class="rank-block rank-dma rank-ma60"><div class="rank-title"><span>${title}</span>${count}</div>${body}</div>`;
  };
  const bollDmaSide = `<div class="rank-side">` +
    block("连续3天跌破布林下轨", boll3, "boll_days", "今日暂无满足条件的股票", true) +
    dmaTable(dmaRows) + `</div>`;
  box.innerHTML = priceDeviationHTML() + ma60Table(ma60Rows) +
    block("银行股息率 Top10", banks, "dy") +
    block("连续分红≥5年 · 近1月涨幅 Top10", up, "pct_1m") +
    block("连续分红≥5年 · 近1月跌幅 Top10", down, "pct_1m") +
    block("连跌7天", down7, "pct_7d", "今日暂无满足条件的股票") +
    block("连续7天阴线", yin7, "pct_7d", "今日暂无满足条件的股票") +
    block("连续7天阳线", yang7, "pct_7d", "今日暂无满足条件的股票") + weeklyYinBlock(all) + bollDmaSide;
  box.querySelectorAll(".rc").forEach((el) =>
    el.addEventListener("click", () => { location.hash = "#/stock/" + el.dataset.code; }));
  box.querySelectorAll(".rank-dma-table tbody tr").forEach((tr) =>
    tr.addEventListener("click", () => { location.hash = "#/stock/" + tr.dataset.code; }));
}

// 调出：名单缺失时显示 removes_note；有存档来源时附链接。
function rebRemoves(ev) {
  if (!(ev.removes && ev.removes.length) && ev.removes_note) {
    return '<span class="reb-sub">' + esc(ev.removes_note) + "</span>";
  }
  const link = ev.removes_url
    ? ' <a class="reb-sub" href="' + esc(ev.removes_url) + '" target="_blank" rel="noopener">调出依据</a>' : "";
  return rebNames(ev.removes) + link;
}

function rebNames(rows) {
  if (!rows || !rows.length) return "—";
  return rows.map((row) => {
    const code = esc(row.code || "");
    const name = esc(row.name || "");
    const label = code && name ? code + " " + name : (code || name || "—");
    if (/^\d{6}$/.test(String(row.code || ""))) {
      return '<span class="reb-sec"><a href="#/stock/' + code + '">' + label + "</a></span>";
    }
    return '<span class="reb-sec">' + label + "</span>";
  }).join("、");
}

function rebStatusClass(status) {
  if (status === "已公告") return "reb-ann";
  if (status === "已生效") return "reb-done";
  return "reb-wait";
}

// 首页：指数定期审视与已公告调入调出。未来事件在前，近期已生效收在后面。
function renderRebalance() {
  const box = $("#rebalance");
  const table = $("#rebalance-table");
  const tbody = table ? table.querySelector("tbody") : null;
  const meta = $("#rebalance-meta");
  const note = $("#rebalance-note");
  if (!box || !tbody) return;
  const data = state.rebalance;
  if (!data) {
    tbody.innerHTML = '<tr><td colspan="8">调仓数据暂不可用</td></tr>';
    if (meta) meta.textContent = "";
    if (note) note.textContent = "";
    return;
  }
  const events = Array.isArray(data.events) ? data.events : [];
  const future = events.filter((ev) => ev.status !== "已生效");
  const past = events.filter((ev) => ev.status === "已生效");
  const row = (ev) => {
    const etfs = (ev.etfs || []).map((etf) => esc(etf.name || "") + " " + esc(etf.code || "")).join(" · ");
    const effSub = ev.notice_effective && ev.notice_effective !== ev.effective_date
      ? '<span class="reb-sub">' + esc(ev.notice_effective) + " 收市后</span>" : "";
    const src = ev.source_url
      ? '<a href="' + esc(ev.source_url) + '" target="_blank" rel="noopener">公告</a>' : "—";
    const list = ev.list_url && ev.list_url !== ev.source_url
      ? ' · <a href="' + esc(ev.list_url) + '" target="_blank" rel="noopener">名单</a>' : "";
    const cls = ev.status === "已生效" ? "reb-past" : "reb-future";
    return '<tr class="' + cls + '">' +
      '<td><span class="reb-name">' + esc(ev.index_name || "—") + " " + esc(ev.index_code || "") + "</span>" +
      (etfs ? '<span class="reb-etf">' + etfs + "</span>" : "") + "</td>" +
      "<td>" + esc(ev.event_type || "—") +
      (ev.cadence ? '<span class="reb-sub">' + esc(ev.cadence) + "</span>" : "") + "</td>" +
      "<td>" + esc(ev.announce_date || "—") + "</td>" +
      "<td>" + esc(ev.effective_date || "—") + effSub + "</td>" +
      '<td class="reb-names">' + rebNames(ev.adds) + "</td>" +
      '<td class="reb-names">' + rebRemoves(ev) + "</td>" +
      '<td class="reb-src">' + src + list + "</td>" +
      '<td><span class="reb-status ' + rebStatusClass(ev.status) + '">' + esc(ev.status || "—") + "</span></td></tr>";
  };
  let html = "";
  if (future.length) {
    html += '<tr class="reb-group"><td colspan="8">即将到来</td></tr>' + future.map(row).join("");
  }
  if (past.length) {
    html += '<tr class="reb-group"><td colspan="8">近期已生效</td></tr>' + past.map(row).join("");
  }
  if (!html) html = '<tr><td colspan="8">暂无调仓日历</td></tr>';
  tbody.innerHTML = html;
  if (meta) meta.textContent = "数据日 " + (data.as_of || "—");
  if (note) {
    const warns = data.refresh && Array.isArray(data.refresh.warnings) ? data.refresh.warnings : [];
    const warn = warns.length ? "本次刷新：" + warns.join("；") + "。已保留日历和已核对名单。" : "";
    note.textContent = [data.calendar_note, data.low_vol_note, warn].filter(Boolean).join(" ");
  }
}

// 近1年高管增持排名：最近增持的排在最前（全宽表格）
function renderInsiderRank() {
  const box = $("#insider-rank");
  if (!box) return;
  const tbody = box.querySelector("tbody");
  if (!tbody) { box.hidden = true; return; }
  const list = (state.insiders || []).filter((x) => !isExcludedCode(x && x.code));
  if (!list.length) { box.hidden = true; return; }
  box.hidden = false;
  const per = 15;
  const pages = Math.max(1, Math.ceil(list.length / per));
  if (state.insiderPage > pages) state.insiderPage = pages;
  if (state.insiderPage < 1) state.insiderPage = 1;
  const page = state.insiderPage;
  const shown = list.slice((page - 1) * per, page * per);
  const smap = new Map((state.stocks || []).map((s) => [s.code, s]));
  tbody.innerHTML = shown.map((x) => {
    const sh = x.shares == null ? "—" : Math.round(x.shares).toLocaleString();
    const rt = x.ratio == null ? "—" : fmt(x.ratio, 2);
    const st = smap.get(x.code) || {};
    const dy = st.dy == null ? "—" : fmt(st.dy, 2);
    const dy5 = st.div_yield_5y == null ? "—" : fmt(st.div_yield_5y, 2);
    const pe = st.pe == null ? "—" : fmt(st.pe);
    const pb = st.pb == null ? "—" : fmt(st.pb);
    return `<tr data-code="${x.code}">
      <td>${x.date || "—"}</td>
      <td>${esc(x.name || "—")}(${x.code})</td>
      <td>${esc(x.position || "—")}</td>
      <td class="num">${sh}</td>
      <td class="num">${rt}</td>
      <td class="num">${dy}</td>
      <td class="num">${dy5}</td>
      <td class="num">${pe}</td>
      <td class="num">${pb}</td>
      <td>${esc(x.reason || "—")}</td></tr>`;
  }).join("");
  const info = $("#insider-info");
  if (info) {
    info.innerHTML =
      '<span>共 ' + list.length + " 只 · 第 " + page + " / " + pages + " 页</span>" +
      '<button class="mini-btn" id="insider-prev"' + (page <= 1 ? " disabled" : "") + ">上一页</button>" +
      '<button class="mini-btn" id="insider-next"' + (page >= pages ? " disabled" : "") + ">下一页</button>";
    const prevBtn = document.getElementById("insider-prev");
    const nextBtn = document.getElementById("insider-next");
    if (prevBtn) prevBtn.addEventListener("click", () => { state.insiderPage -= 1; renderInsiderRank(); });
    if (nextBtn) nextBtn.addEventListener("click", () => { state.insiderPage += 1; renderInsiderRank(); });
  }
  tbody.querySelectorAll("tr").forEach((tr) =>
    tr.addEventListener("click", () => { location.hash = "#/stock/" + tr.dataset.code; })
  );
}

// 首页：当日新公布的拟上市申购可转债（公告日 = 数据日期）
function cbHomeRowHTML(b) {
  const prCls = b.premium_rt == null ? "" : b.premium_rt > 0 ? "red" : b.premium_rt < 0 ? "green" : "";
  const pr = b.premium_rt == null ? "—" : (b.premium_rt > 0 ? "+" : "") + fmt(b.premium_rt) + "%";
  const pct = (v) => v == null ? "—" : (v > 0 ? "+" : "") + fmt(v) + "%";
  const pctCls = (v) => v == null ? "" : v > 0 ? "red" : v < 0 ? "green" : "";
  const stock = b.stock_name ? `${esc(b.stock_name)}(${esc(b.stock_code)})` : "—";
  return `<tr>
    <td>${esc(b.name || "—")}(${b.code})</td>
    <td>${b.apply_date || "—"}</td>
    <td>${b.record_date || "—"}</td>
    <td>${stock}</td>
    <td class="num">${b.convert_price == null ? "—" : fmt(b.convert_price, 3)}</td>
    <td class="num">${b.convert_value == null ? "—" : fmt(b.convert_value)}</td>
    <td class="num ${prCls}">${pr}</td>
    <td class="num">${b.ration == null ? "—" : fmt(b.ration, 4)}</td>
    <td class="num">${b.amt1 == null ? "—" : Number(b.amt1).toLocaleString()}</td>
    <td class="num">${b.amt2 == null ? "—" : Number(b.amt2).toLocaleString()}</td>
    <td class="num ${pctCls(b.pct5)}">${pct(b.pct5)}</td>
    <td class="num ${pctCls(b.pct10)}">${pct(b.pct10)}</td></tr>`;
}

function renderHomeCbonds() {
  const box = $("#cb-announce");
  if (!box) return;
  const c = state.cbonds || { listed: [], pending: [], date: "" };
  const today = c.date || "";
  const list = (c.pending || []).filter((b) => b.record_date === today);
  const table = $("#cb-announce-table");
  const empty = $("#cb-announce-empty");
  const tbody = table ? table.querySelector("tbody") : null;
  box.hidden = false;
  if (table) table.hidden = !list.length;
  if (empty) empty.textContent = list.length ? "" : "今日暂无新公布申购的可转债";
  if (!tbody) return;
  tbody.innerHTML = list.map(cbHomeRowHTML).join("");
  tbody.querySelectorAll("tr").forEach((tr) =>
    tr.addEventListener("click", () => { location.hash = "#/cbonds"; })
  );
}

// ---------------------------------------------------------------------------
// 红利 / 宽基基金列表 + 净值走势
// ---------------------------------------------------------------------------
function fundVal(f, k) {
  if (k && k.indexOf("scale_cells.") === 0) {
    const cell = f.scale_cells && f.scale_cells[k.slice(12)];
    return cell ? cell.value : null;
  }
  return f[k];
}

function fundFiltered() {
  let list = state.funds;
  const q = state.fundSearch.trim().toLowerCase();
  if (q) {
    list = list.filter((f) =>
      f.code.includes(q) ||
      (f.name || "").toLowerCase().includes(q) ||
      initials(f.name || "").includes(q) ||
      (f.index_name || "").toLowerCase().includes(q) ||
      (f.type || "").toLowerCase().includes(q)
    );
  }
  const { k, asc } = state.fundSort;
  list = list.slice().sort((a, b) => {
    const va = fundVal(a, k), vb = fundVal(b, k);
    const na = va === null || va === undefined || va === "";
    const nb = vb === null || vb === undefined || vb === "";
    if (na && nb) return 0;
    if (na) return 1;
    if (nb) return -1;
    if (typeof va === "string" || typeof vb === "string")
      return asc ? String(va).localeCompare(String(vb)) : String(vb).localeCompare(String(va));
    return asc ? va - vb : vb - va;
  });
  return list;
}

function fundScaleCell(cell) {
  if (!cell) return "—";
  const d = cell.delta, p = cell.pct;
  const cs = d > 0 ? "red" : d < 0 ? "green" : "";
  const sign = d > 0 ? "+" : "";
  return fmt(cell.value, 2) + ' <span class="' + cs + '">(' + sign + fmt(d, 2) +
    ", " + sign + fmt(p, 2) + "%)</span>";
}

function fundRowHTML(f) {
  const m = (v) => v == null ? "—" : (v > 0 ? "+" : "") + fmt(v);
  const mc = (v) => v == null ? "" : v > 0 ? "red" : v < 0 ? "green" : "";
  return `<tr data-code="${f.code}">
    <td>${esc(f.name || "—")}(${f.code})</td>
    <td>${f.nav_date || "—"}</td>
    <td class="num ${mc(f.chg_today)}">${m(f.chg_today)}</td>
    <td>${f.type || "—"}</td>
    <td>${esc(f.index_name || "—")}</td>
    <td class="num ${mc(f.pct_1m)}">${m(f.pct_1m)}</td>
    <td class="num ${mc(f.pct_3m)}">${m(f.pct_3m)}</td>
    <td class="num ${mc(f.pct_6m)}">${m(f.pct_6m)}</td>
    <td class="num ${mc(f.pct_12m)}">${m(f.pct_12m)}</td>
    <td class="num">${f.div_count == null ? "—" : f.div_count}</td>
    <td class="num">${fmt(f.div_ratio)}</td>
    <td class="num">${fmt(f.pe)}</td>
    <td class="num">${fmt(f.pb)}</td>
    <td class="num">${fmt(f.scale_now, 2)}</td>
    <td class="num">${fundScaleCell(f.scale_cells && f.scale_cells["1"])}</td>
    <td class="num">${fundScaleCell(f.scale_cells && f.scale_cells["3"])}</td>
    <td class="num">${fundScaleCell(f.scale_cells && f.scale_cells["6"])}</td>
    <td class="num">${fundScaleCell(f.scale_cells && f.scale_cells["12"])}</td>
  </tr>`;
}

// ===== 可转债 =====
function cbRowHTML(b) {
  const price = b.price == null ? "—" : Number(b.price).toFixed(3);
  const prCls = b.premium_rt == null ? "" : b.premium_rt > 0 ? "red" : b.premium_rt < 0 ? "green" : "";
  const pr = b.premium_rt == null ? "—" : (b.premium_rt > 0 ? "+" : "") + Number(b.premium_rt).toFixed(2) + "%";
  const ration = b.ration == null ? "—" : Number(b.ration).toFixed(4);
  const stock = b.stock_name
    ? `${esc(b.stock_name)}(${esc(b.stock_code)})`
    : "—";
  // 配售1手/2手：需股数(所需资金 = 正股价 × 股数)
  const need = (n, amt) =>
    n == null ? "—" : `${n}股` + (amt != null ? `(${amt.toLocaleString()}元)` : "");
  // 正股涨跌幅（近5/10工作日累计、过会至今）
  const pct = (v) => v == null ? "—" : (v > 0 ? "+" : "") + Number(v).toFixed(2) + "%";
  const pctCls = (v) => v == null ? "" : v > 0 ? "red" : v < 0 ? "green" : "";
  const rd = b.review_date || "—";
  return `<tr data-code="${b.code}">
    <td>${esc(b.name || "—")}(${b.code})</td>
    <td class="num">${price}</td>
    <td class="num ${prCls}">${pr}</td>
    <td>${b.apply_date || "—"}</td>
    <td>${b.list_date || "—"}</td>
    <td>${b.record_date || "—"}</td>
    <td class="num">${ration}</td>
    <td class="num">${need(b.need1, b.amt1)}</td>
    <td class="num">${need(b.need2, b.amt2)}</td>
    <td class="num ${pctCls(b.pct5)}">${pct(b.pct5)}</td>
    <td class="num ${pctCls(b.pct10)}">${pct(b.pct10)}</td>
    <td class="num ${pctCls(b.pct_review)}" title="过会日 ${rd}">${pct(b.pct_review)}</td>
    <td>${stock}</td>
  </tr>`;
}

function renderCbonds() {
  const c = state.cbonds || { listed: [], pending: [] };
  const q = (state.cbondsSearch || "").trim().toLowerCase();
  const hit = (b) => !q ||
    (b.name || "").toLowerCase().includes(q) ||
    (b.code || "").toLowerCase().includes(q) ||
    (b.stock_name || "").toLowerCase().includes(q) ||
    (b.stock_code || "").toLowerCase().includes(q);
  const p = document.querySelector("#cb-table-pending tbody");
  const l = document.querySelector("#cb-table-listed tbody");
  if (p) p.innerHTML = c.pending.filter(hit).map(cbRowHTML).join("");
  if (l) l.innerHTML = c.listed.filter(hit).map(cbRowHTML).join("");
  const pi = document.getElementById("cb-pending-info");
  const li = document.getElementById("cb-listed-info");
  if (pi) pi.textContent = "数据日期 " + (c.date || "—") + " · 已过会 · 未上市（含待申购 / 待上市）共 " + c.pending.length + " 只" +
    (q ? " · 命中 " + c.pending.filter(hit).length + " 只" : "") + "，按申购日期倒序";
  if (li) li.textContent = "数据日期 " + (c.date || "—") + " · 已上市 共 " + c.listed.length + " 只" +
    (q ? " · 命中 " + c.listed.filter(hit).length + " 只" : "") + "，按上市日期倒序";
}

function renderFunds() {
  const tbody = $("#fund-table tbody");
  if (!tbody) return;
  const list = fundFiltered();
  tbody.innerHTML = list.map(fundRowHTML).join("");
  const info = [];
  if (state.fundSearch.trim()) info.push("搜索：" + state.fundSearch.trim());
  info.push("显示 " + list.length + " / " + state.funds.length + " 只");
  $("#fund-info").textContent = info.join(" · ");
  tbody.querySelectorAll("tr").forEach((tr) =>
    tr.addEventListener("click", () => { location.hash = "#/fund/" + tr.dataset.code; })
  );
}

const ETF_SHARE_FALLBACK = [
  ["510050", "上证50ETF", "SSE"], ["510300", "沪深300ETF", "SSE"],
  ["510500", "中证500ETF", "SSE"], ["588000", "科创50ETF", "SSE"],
  ["588080", "科创板50ETF", "SSE"], ["159919", "嘉实沪深300ETF", "SZSE"],
  ["159915", "创业板ETF", "SZSE"], ["159922", "中证500ETF", "SZSE"],
  ["159901", "深证100ETF", "SZSE"],
];

function etfShareYear() {
  return (state.etfShares && state.etfShares.year) || chinaYear();
}

function etfShareRecordMap(item) {
  return new Map((item && Array.isArray(item.records) ? item.records : [])
    .map((r) => [r.date, r.shares_billion]));
}

function renderEtfShareHome() {
  const table = $("#etf-shares-table");
  const info = $("#etf-shares-info");
  if (!table || !info) return;
  const data = state.etfShares;
  const dates = data && Array.isArray(data.calendar) ? data.calendar.slice(-10) : [];
  const items = data && Array.isArray(data.items) ? data.items : [];
  const byCode = new Map(items.map((x) => [x.code, x]));
  const dateHeads = dates.map((d) => `<th title="${esc(d)}">${esc(d.slice(5))}</th>`).join("");
  const rows = ETF_SHARE_FALLBACK.map(([code, fallbackName, market]) => {
    const item = byCode.get(code);
    const values = etfShareRecordMap(item);
    return `<tr data-code="${code}" tabindex="0" role="link" aria-label="查看${esc(item && item.name || fallbackName)}年度总份额">
      <td>${esc(item && item.name || fallbackName)} (${code})<span class="muted"> · ${market}</span></td>
      ${dates.length ? dates.map((day) => {
        const value = values.get(day);
        return `<td class="num">${value == null ? "—" : fmt(value, 2)}</td>`;
      }).join("") : "<td class=\"muted\">—</td>"}
    </tr>`;
  }).join("");
  table.innerHTML = `<thead><tr><th>ETF（期权标的）</th>${dateHeads || "<th>暂无交易日数据</th>"}</tr></thead><tbody>${rows}</tbody>`;
  if (!data) {
    info.textContent = "本年度份额快照尚未生成或暂时无法读取。";
  } else {
    const latest = dates[dates.length - 1] || "—";
    info.textContent = `数据日期 ${latest} · 更新于 ${toBJ(data.updated_at || "")} · 原始单位万份，展示亿份 · 深市T日份额以T+1早间更新为准，近14天持续复核` +
      (data.stale ? " · 本次抓取未完整，保留已保存数据；空白表示缺少该日数据，不代表0" : "") +
      " · 点击ETF查看" + data.year + "年曲线";
    if (data.stale && Array.isArray(data.errors) && data.errors.length) {
      info.title = data.errors.join("\n");
    } else info.removeAttribute("title");
  }
  table.querySelectorAll("tbody tr[data-code]").forEach((tr) => {
    const go = () => { location.hash = "#/etf-share/" + tr.dataset.code; };
    tr.addEventListener("click", go);
    tr.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
  });
}

async function openEtfShareDetail(code) {
  showView("etf-share-detail");
  const requestId = ++state.etfShareDetailRequest;
  if (state.etfShareChart) { state.etfShareChart.dispose(); state.etfShareChart = null; }
  const year = etfShareYear();
  const fallback = ETF_SHARE_FALLBACK.find((x) => x[0] === code);
  const item = (state.etfShares && Array.isArray(state.etfShares.items)
    ? state.etfShares.items.find((x) => x.code === code) : null) ||
    (fallback ? { code, name: fallback[1], exchange: fallback[2], records: [] } : null);
  if (!item) {
    showView("list");
    $("#list-info").textContent = "这不是已配置的沪深 ETF 期权标的。";
    return;
  }
  $("#etf-share-title").textContent = `${item.name || code} (${code})`;
  $("#etf-share-chart-title").textContent = year + " 年每日总份额（亿份）";
  $("#etf-share-sub").textContent = `${item.exchange || ""} · ${year}年 · 单位：亿份`;
  $("#etf-share-detail-note").textContent = "总份额按交易所公布的万份数据折算（÷10,000）；不等同成交量或资产规模。深市T日份额以T+1早间更新为准，近14天持续复核。";
  resetChart("etfShareChart", "#etf-share-chart", "份额曲线加载中…");
  let data = state.etfShares;
  if (!data || data.year !== year) {
    try {
      data = await readJSON(`data/meta/etf_shares_${year}.json`);
      state.etfShares = data;
    } catch (e) { data = null; }
  }
  if (state.etfShareDetailRequest !== requestId || state.view !== "etf-share-detail") return;
  const freshItem = data && Array.isArray(data.items) ? data.items.find((x) => x.code === code) : item;
  const records = freshItem && Array.isArray(freshItem.records) ? freshItem.records : [];
  const recordMap = etfShareRecordMap(freshItem);
  const dates = data && Array.isArray(data.calendar) ? data.calendar : records.map((r) => r.date);
  const values = dates.map((day) => recordMap.has(day) ? recordMap.get(day) : null);
  const latest = records.length ? records[records.length - 1].date : "—";
  const missingCount = values.filter((v) => v == null).length;
  $("#etf-share-sub").textContent += ` · 曲线截至 ${latest}` +
    ` · 交易日缺数 ${missingCount} 天` +
    (data && data.stale ? " · 数据抓取有缺失，空白日期未补零" : "");
  const note = $("#etf-share-detail-note");
  if (data && data.stale && Array.isArray(data.errors) && data.errors.length) {
    note.textContent += " 本次抓取不完整，保留了可用历史点。详情：" + data.errors.join("；");
  }
  if (!dates.length || !records.length) {
    resetChart("etfShareChart", "#etf-share-chart", "暂无本年度份额数据");
    return;
  }
  const el = $("#etf-share-chart");
  el.replaceChildren();
  state.etfShareChart = echarts.init(el);
  state.etfShareChart.setOption({
    animation: false,
    grid: { left: 12, right: 20, top: 28, bottom: 48, containLabel: true },
    tooltip: { trigger: "axis", valueFormatter: (v) => v == null ? "—" : Number(v).toFixed(4) + " 亿份" },
    xAxis: { type: "category", data: dates, axisLabel: { fontSize: 10, showMaxLabel: true } },
    yAxis: { type: "value", scale: true, name: "亿份", axisLabel: { fontSize: 10 } },
    dataZoom: [{ type: "inside", start: 0, end: 100 },
      { type: "slider", start: 0, end: 100, height: 16, bottom: 8 }],
    series: [{ type: "line", data: values, showSymbol: false, smooth: false,
      connectNulls: false, name: "总份额", lineStyle: { width: 2, color: "#2878d0" },
      areaStyle: { opacity: 0.08, color: "#2878d0" } }],
  });
}

async function openFundDetail(code) {
  showView("fund-detail");
  const requestId = ++state.fundDetailRequest;
  resetChart("fundChart", "#fd-chart", "净值数据加载中…");
  const it = state.funds.find((x) => x.code === code) || {};
  state.fundCurrent = it;
  $("#fd-title").textContent = (it.name || code) + " (" + code + ")";
  $("#fd-sub").textContent =
    "类型：" + (it.type || "—") +
    " · 跟踪指数：" + (it.index_name || "—") +
    " · 近12月分红 " + (it.div_count == null ? "—" : it.div_count) + " 次" +
    " · 当前规模 " + (it.scale_now == null ? "—" : fmt(it.scale_now, 2) + " 亿");
  try {
    const d = await readJSON("data/fund_nav/" + code + ".json");
    if (state.fundDetailRequest !== requestId || state.view !== "fund-detail") return;
    if (d && Array.isArray(d.nav) && d.nav.length) {
      $("#fd-sub").textContent += " · 净值曲线截至 " + d.nav[d.nav.length - 1][0];
    }
    renderFundNav(d);
  } catch (e) {
    if (state.fundDetailRequest !== requestId || state.view !== "fund-detail") return;
    resetChart("fundChart", "#fd-chart", "暂无净值走势数据");
  }
}

function renderFundNav(d) {
  const el = $("#fd-chart");
  if (!el) return;
  if (!d || !d.nav || !d.nav.length) {
    resetChart("fundChart", "#fd-chart", "暂无净值走势数据");
    return;
  }
  if (!state.fundChart) {
    state.fundChart = echarts.init(el);
  }
  const dates = d.nav.map((x) => x[0]);
  const vals = d.nav.map((x) => x[1]);
  state.fundChart.setOption({
    animation: false,
    grid: { left: 10, right: 14, top: 24, bottom: 44, containLabel: true },
    tooltip: { trigger: "axis" },
    xAxis: { type: "category", data: dates, axisLabel: { fontSize: 10, showMaxLabel: true } },
    yAxis: { type: "value", scale: true, axisLabel: { fontSize: 10 } },
    dataZoom: [
      { type: "inside", start: 35, end: 100 },
      { type: "slider", start: 35, end: 100, height: 16, bottom: 8 },
    ],
    series: [{
      type: "line", data: vals, showSymbol: false, smooth: true,
      lineStyle: { width: 1.5, color: "#1e5eff" },
      areaStyle: { opacity: 0.06 },
    }],
  }, true);
}

// 表头吸顶：页面下滚时把表头行钉在「顶部 header 框下方」（header 框本身 sticky 常驻最上方）
function pinTableHeaders() {
  const off = (document.querySelector("header") || { offsetHeight: 0 }).offsetHeight || 0;
  document.querySelectorAll("#stock-table thead, #tag-table thead, #fund-table thead, #cb-table-pending thead, #cb-table-listed thead").forEach((thead) => {
    const wrap = thead.closest(".table-wrap");
    const r = wrap.getBoundingClientRect();
    const th = thead.getBoundingClientRect();
    if (r.top < off && r.bottom > off + th.height) {
      thead.style.position = "relative";
      thead.style.transform = "translateY(" + (off - r.top) + "px)";
      thead.style.zIndex = "20"; // 盖过站点头部条(z10)
      thead.style.background = "#fafbfc";
      thead.style.boxShadow = "0 2px 6px rgba(0,0,0,.12)";
    } else {
      thead.style.transform = "";
      thead.style.zIndex = "";
      thead.style.background = "";
      thead.style.boxShadow = "";
    }
  });
}
let pinHeadersFrame = 0;
window.addEventListener("scroll", () => {
  if (pinHeadersFrame) return;
  pinHeadersFrame = requestAnimationFrame(() => { pinHeadersFrame = 0; pinTableHeaders(); });
}, { passive: true });
window.addEventListener("resize", pinTableHeaders);

function setupEvents() {
  window.addEventListener("resize", () => {
    centerActiveTab();
    [state.chart, state.hkChart, state.fundChart, state.etfShareChart, state.finChart, state.hkFinChart, ...state.trendCharts]
      .forEach((chart) => { if (chart) chart.resize(); });
  });
  // 表格容器滚轮处理：鼠标在列表上「上下滚动」→ 列表左右平移看指标；
  // 左右手势/横滑 → 表格上下翻行；无横向溢出的小表保持页面滚动。
  document.querySelectorAll(".table-wrap").forEach((wrap) => {
    wrap.addEventListener("wheel", (e) => {
      e.preventDefault();
      const horiz = wrap.scrollWidth > wrap.clientWidth;
      const vert = wrap.scrollHeight > wrap.clientHeight;
      if (Math.abs(e.deltaY) >= Math.abs(e.deltaX)) {
        if (horiz) wrap.scrollLeft += e.deltaY;      // 上下滚轮 → 左右平移
        else if (vert) wrap.scrollTop += e.deltaY;   // 仅纵向溢出 → 正常翻行
        else window.scrollBy(0, e.deltaY);           // 无溢出 → 交给页面
      } else {
        if (vert) wrap.scrollTop += e.deltaX;        // 左右手势 → 上下翻行
        else if (horiz) wrap.scrollLeft += e.deltaX;
      }
    }, { passive: false });
  });
  pinTableHeaders();
  $("#search").addEventListener("input", (e) => {
    const q = e.target.value;
    if (state.view === "indices") {
      state.indicesSearch = q;
    } else if (state.view === "funds" || state.view === "fund-detail") {
      state.fundSearch = q;
      if (state.view === "fund-detail") showView("funds");
      renderFunds();
    } else if (state.view === "hk" || state.view === "hk-detail") {
      state.hkSearch = q;
      if (state.view === "hk-detail") showView("hk");
      renderHkList();
    } else if (state.view === "social") {
      state.socialSearch = q;
      renderSocial();
    } else if (state.view === "soe") {
      state.soeSearch = q;
      renderSoe();
    } else if (state.view === "quality") {
      state.qualitySearch = q;
      renderQuality();
    } else if (state.view === "watchlist") {
      state.watchSearch = q;
      renderWatchlist();
    } else if (state.view === "boards") {
      state.boardsSearch = q;
      renderBoards();
    } else if (state.view === "cbonds") {
      state.cbondsSearch = q;
      renderCbonds();
    } else if (state.view === "detail" || state.view === "tag") {
      state.search = q;
      showView("list");
      renderList();
    } else {
      state.search = q;
      renderList();
    }
  });
  // 回车：精确匹配股票名/代码，直接跳个股详情页
  $("#search").addEventListener("keydown", async (e) => {
    if (e.key !== "Enter") return;
    const q = e.target.value.trim().toLowerCase();
    if (!q) return;
    if (state.view === "indices") {
      const code = window.IndexDashboard && window.IndexDashboard.find(q);
      if (code) { e.preventDefault(); location.hash = "#/indices/" + code; }
      return;
    }
    const exact = (list) => (list || []).find(
      (s) => (s.name || "").replace(/\s+/g, "").toLowerCase() === q
        || (s.code || "").toLowerCase() === q
    );
    if (state.view === "funds" || state.view === "fund-detail") {
      const hit = exact(state.funds);
      if (hit) { e.preventDefault(); location.hash = "#/fund/" + hit.code; }
      return;
    }
    const searchView = state.view;
    const searchValue = e.target.value;
    const ahit = exact(state.stocks);
    if (ahit) {
      e.preventDefault();
      location.hash = "#/stock/" + ahit.code;
      return;
    }
    await loadHk();
    if (state.view !== searchView || e.target.value !== searchValue) return;
    const hhit = exact(state.hkStocks);
    if (hhit) {
      e.preventDefault();
      location.hash = "#/hk/" + hhit.code;
    }
  });
  document.querySelectorAll("#stock-table th[data-k]").forEach((th) =>
    th.addEventListener("click", () => {
      const k = th.dataset.k;
      if (state.sort.k === k) state.sort.asc = !state.sort.asc;
      else state.sort = { k, asc: k === "code" || k === "name" || k === "industry" };
      renderList();
    })
  );
  $("#tab-list").addEventListener("click", () => { location.hash = "#/"; });
  $("#tab-boards").addEventListener("click", () => { location.hash = "#/boards"; });
  $("#tab-funds").addEventListener("click", () => { location.hash = "#/funds"; });
  $("#tab-indices").addEventListener("click", () => { location.hash = "#/indices/000300"; });
  $("#tab-cbonds").addEventListener("click", () => { location.hash = "#/cbonds"; });
  $("#tab-hk").addEventListener("click", () => { location.hash = "#/hk"; });
  $("#tab-social").addEventListener("click", () => { location.hash = "#/social"; });
  $("#tab-soe").addEventListener("click", () => { location.hash = "#/soe"; });
  const tabQualityBtn = $("#tab-quality");
  if (tabQualityBtn) tabQualityBtn.addEventListener("click", () => { location.hash = "#/quality"; });
  const qualityImportBtn = $("#quality-import-watch");
  if (qualityImportBtn) qualityImportBtn.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    importQualityToWatch();
  });
  $("#tab-watch").addEventListener("click", () => { location.hash = "#/watch"; });
  const tabBacktest = $("#tab-backtest");
  if (tabBacktest) tabBacktest.addEventListener("click", () => { location.hash = "#/backtest"; });
  // 详情页关注栏：加入自选 / 确定 / 取消
  $("#watch-add").addEventListener("click", () => openWatchForm(state.watchCode));
  $("#watch-ok").addEventListener("click", () => {
    const code = state.watchCode;
    const it = state.stocks.find((s) => s.code === code);
    addToWatch(code, (it && it.name) || code, $("#watch-reason").value);
    closeWatchForm();
  });
  $("#watch-cancel").addEventListener("click", closeWatchForm);
  $("#watch-reason").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("#watch-ok").click();
  });
  $("#back").addEventListener("click", () => { location.hash = "#/"; });
  $("#etf-share-back").addEventListener("click", () => { location.hash = "#/"; });
  $("#back-fund").addEventListener("click", () => { location.hash = "#/funds"; });
  $("#hk-back").addEventListener("click", () => { location.hash = "#/hk"; });
  $("#tag-back").addEventListener("click", () => { location.hash = "#/"; });
  document.querySelectorAll("#hk-table th[data-k]").forEach((th) =>
    th.addEventListener("click", () => {
      const k = th.dataset.k;
      if (state.hkSort.k === k) state.hkSort.asc = !state.hkSort.asc;
      else state.hkSort = { k, asc: k === "code" || k === "name" || k === "industry" };
      renderHkList();
    })
  );
  [["#social-inc-table", "inc"], ["#social-dec-table", "dec"]].forEach(([sel, side]) => {
    document.querySelectorAll(sel + " th[data-k]").forEach((th) =>
      th.addEventListener("click", () => {
        const k = th.dataset.k;
        const cfg = state.socialSort[side];
        if (cfg.k === k) cfg.asc = !cfg.asc;
        else state.socialSort[side] = { k, asc: k === "name" || k === "holder" || k === "end_date" };
        renderSocial();
      })
    );
  });
  document.querySelectorAll("#fund-table th[data-k]").forEach((th) =>
    th.addEventListener("click", () => {
      const k = th.dataset.k;
      if (state.fundSort.k === k) state.fundSort.asc = !state.fundSort.asc;
      else state.fundSort = { k, asc: k === "code" || k === "name" || k === "type" || k === "index_name" };
      renderFunds();
    })
  );
  ["ck-ma", "ck-boll", "ck-dmi"].forEach((id) =>
    document.getElementById(id).addEventListener("change", renderChart)
  );
  ["hk-ck-ma", "hk-ck-boll", "hk-ck-dmi"].forEach((id) =>
    document.getElementById(id).addEventListener("change", hkRenderChart)
  );
  document.querySelectorAll("#k-period button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("#k-period button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.kPeriod = b.dataset.p;
      renderChart();
    })
  );
  document.querySelectorAll("#k-fq button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("#k-fq button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.kMode = b.dataset.m;
      renderChart();
    })
  );
  document.querySelectorAll("#hk-period button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("#hk-period button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.hkPeriod = b.dataset.p;
      hkRenderChart();
    })
  );
  document.querySelectorAll("#hk-fq button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("#hk-fq button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.hkMode = b.dataset.m;
      hkRenderChart();
    })
  );
  document.querySelectorAll("#fin-gran button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("#fin-gran button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.finGran = b.dataset.g;
      if (state.company) renderFinance(state.company.finance || {});
    })
  );
  document.querySelectorAll("#soe-filter button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("#soe-filter button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.soeCat = b.dataset.c;
      renderSoe();
    })
  );
  document.querySelectorAll("#hk-fin-gran button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("#hk-fin-gran button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.hkFinGran = b.dataset.g;
      if (state.hkCompany) renderHkFinance(state.hkCompany.financial || {});
    })
  );
  $("#hk-fin-chart-toggle").addEventListener("click", () => {
    if (!state.hkFinKey) state.hkFinKey = "roe";
    else state.hkFinKey = null;
    renderHkFinance((state.hkCompany && state.hkCompany.financial) || {});
  });
  // 标签点击 -> 站内标签页（事件委托，兼容列表/标签页）
  document.addEventListener("click", (e) => {
    const t = e.target.closest && e.target.closest(".tag");
    if (t && t.dataset.tag) location.hash = "#/tag/" + encodeURIComponent(t.dataset.tag);
  });
  window.addEventListener("hashchange", route);
}

setupEvents();
// The index page can load independently of the stock snapshot.
if (/^#\/indices(?:\/|$)/.test(location.hash || "")) route();
load();
