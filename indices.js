/* Index market history. Valuation observations always retain their original dates. */
(function () {
  "use strict";
  const CATALOG = [
    ["000016", "上证 50"], ["000300", "沪深 300"], ["399330", "深证 100"],
    ["000001", "上证综指"], ["399106", "深证综指"], ["000680", "科创综指"], ["000688", "科创 50"],
  ];
  const METRICS = { dy: { name: "股息率", unit: "%", color: "#157f79" }, pe: { name: "PE", unit: "倍", color: "#255fd2" },
    pb: { name: "PB", unit: "倍", color: "#aa7020" }, roe: { name: "ROE", unit: "%", color: "#8953a5" } };
  const s = { active: false, seq: 0, code: "000300", manifest: null, data: null, rawData: null, valuationSelection: new Map(), chart: null,
    metric: "pe", period: "day", range: "5", window: "5", pinned: null, rows: [], ranked: {}, cache: new Map() };
  const escape = (value) => String(value == null ? "" : value).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const number = (value) => value !== null && value !== undefined && value !== "" && Number.isFinite(Number(value)) ? Number(value) : null;
  const valid = (value, key) => { const n = number(value); return n !== null && (!(key === "pe" || key === "pb") || n > 0) && (key !== "dy" || n >= 0); };
  const fmt = (value, digits = 2) => number(value) === null ? "—" : Number(value).toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const el = (name) => document.getElementById("idx-" + name);
  const dateOK = (value) => {
    if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
    const date = new Date(value + "T00:00:00Z");
    return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
  };
  function beijingTime(value) {
    if (!value) return "";
    if (dateOK(value)) return value + "（仅日期）";
    // Existing pipeline timestamps without an offset were generated in Beijing time.
    let text = String(value).trim().replace(" ", "T");
    if (/^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?$/.test(text)) text += "+08:00";
    const date = new Date(text);
    if (!Number.isFinite(date.getTime())) return "时间格式未知";
    const parts = new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).formatToParts(date);
    const p = Object.fromEntries(parts.map((part) => [part.type, part.value]));
    return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}:${p.second}（北京时间）`;
  }
  function yearsBefore(date, years) {
    if (years === "all" || !Number(years)) return "0000-00-00";
    const d = new Date(date + "T00:00:00Z"), month = d.getUTCMonth();
    d.setUTCFullYear(d.getUTCFullYear() - Number(years));
    if (d.getUTCMonth() !== month) d.setUTCDate(0);
    return d.toISOString().slice(0, 10);
  }
  function normalizeRows(rows) {
    const map = new Map();
    for (const row of Array.isArray(rows) ? rows : []) if (row && dateOK(row.date)) map.set(row.date, { ...row });
    return Array.from(map.values()).sort((a, b) => a.date.localeCompare(b.date));
  }
  function weekKey(date) {
    const d = new Date(date + "T00:00:00Z");
    d.setUTCDate(d.getUTCDate() - (d.getUTCDay() + 6) % 7);
    return d.toISOString().slice(0, 10);
  }
  function aggregate(prices, period) {
    const rows = normalizeRows(prices).filter((r) => ["open", "high", "low", "close"].every((key) => number(r[key]) !== null));
    if (period === "day") return rows;
    const result = []; let current, key;
    for (const row of rows) {
      const group = period === "week" ? weekKey(row.date) : row.date.slice(0, 7);
      if (group !== key) {
        current = { ...row, volume: number(row.volume), first_date: row.date };
        result.push(current); key = group;
      } else {
        current.high = Math.max(Number(current.high), Number(row.high));
        current.low = Math.min(Number(current.low), Number(row.low));
        current.close = row.close; current.date = row.date;
        current.volume = number(current.volume) === null && number(row.volume) === null ? null : (number(current.volume) || 0) + (number(row.volume) || 0);
      }
    }
    return result;
  }
  // A rolling empirical CDF with a Fenwick tree: future rows never enter the sample.
  function rankSeries(input, key, years) {
    const rows = normalizeRows(input);
    const values = Array.from(new Set(rows.filter((r) => valid(r[key], key)).map((r) => Number(r[key])))).sort((a, b) => a - b);
    const positions = new Map(values.map((v, i) => [v, i + 1]));
    const tree = new Array(values.length + 1).fill(0), output = new Map(), queue = [];
    const add = (pos, amount) => { for (let i = pos; i < tree.length; i += i & -i) tree[i] += amount; };
    const sum = (pos) => { let n = 0; for (let i = pos; i; i -= i & -i) n += tree[i]; return n; };
    let head = 0, count = 0;
    const first = rows.find((r) => valid(r[key], key));
    for (const row of rows) {
      const cutoff = yearsBefore(row.date, years);
      while (head < queue.length && queue[head].date < cutoff) { add(queue[head].pos, -1); ++head; --count; }
      const value = valid(row[key], key) ? Number(row[key]) : null;
      if (value !== null) { const pos = positions.get(value); add(pos, 1); queue.push({ date: row.date, pos }); ++count; }
      output.set(row.date, { value, percentile: value === null || !count ? null : sum(positions.get(value)) / count * 100,
        count, start: count ? queue[head].date : null, end: row.date,
        shortWindow: years !== "all" && !!first && first.date > cutoff });
    }
    return output;
  }
  function matchedValue(data, date) { return normalizeRows(data.valuations).find((row) => row.date === date) || null; }
  function metricSamples(rows, key) { return normalizeRows(rows).filter((row) => valid(row[key], key)); }
  function lowerBound(rows, date, inclusive) {
    let left = 0, right = rows.length;
    while (left < right) { const middle = (left + right) >> 1; if (rows[middle].date < date || inclusive && rows[middle].date === date) left = middle + 1; else right = middle; }
    return left;
  }
  function metricSnapshot(samples, key, date, years, ranks) {
    if (!dateOK(date)) return { value: null, percentile: null, count: 0, start: null, latestDate: null,
      firstDate: samples[0] && samples[0].date, shortWindow: false, totalCount: samples.length };
    const right = lowerBound(samples, date, true), left = lowerBound(samples, yearsBefore(date, years), false);
    const latest = right ? samples[right - 1] : null, sameDay = latest && latest.date === date;
    const rank = ranks && ranks.get(date);
    return { value: sameDay ? Number(latest[key]) : null,
      percentile: sameDay && rank ? rank.percentile : null,
      count: Math.max(0, right - left), start: right > left ? samples[left].date : null,
      latestDate: latest && latest.date, firstDate: samples[0] && samples[0].date,
      shortWindow: years !== "all" && !!samples.length && samples[0].date > yearsBefore(date, years),
      totalCount: samples.length };
  }
  function staleWarning(data, item, manifest, referenceDate) {
    const latest = data.prices && data.prices[data.prices.length - 1];
    const expected = [item && item.target_trade_date, manifest && manifest.target_trade_date,
      item && item.trade_date, manifest && manifest.trade_date, referenceDate].filter(dateOK).sort().at(-1);
    if (latest && expected && latest.date < expected) return `该指数行情暂更新至 ${latest.date}，早于参考交易日 ${expected}；可继续查看已有历史。`;
    if (item && item.stale || data.stale) return "该指数行情更新有延迟，请以标注的最新行情日期为准。";
    return "";
  }
  function find(query) {
    const text = String(query || "").replace(/\s+/g, "").toLowerCase();
    const aliases = { "深圳100": "399330", "深圳综指": "399106", "上证指数": "000001" };
    if (aliases[text]) return aliases[text];
    const match = CATALOG.find(([code, name]) => { const title = name.replace(/\s+/g, "").toLowerCase(); return text === code || text === title || text === title + "指数"; });
    return match ? match[0] : null;
  }
  function metricName(key) { return key === "roe" && s.data && s.data.roe_method === "pb_pe_proxy" ? "ROE（PB/PE 推算）" : METRICS[key].name; }
  function sourceLink(source) {
    if (!source) return "未提供";
    const sources = Array.isArray(source) ? source : [source];
    return sources.filter(Boolean).map((item) => {
      if (typeof item === "string") return escape(item);
      const url = /^https?:\/\//i.test(item.url || "") ? item.url : "";
      const link = url ? `<a href="${escape(url)}" target="_blank" rel="noopener noreferrer">${escape(item.name || url)}</a>` : escape(item.name || "未提供");
      return link + (item.basis ? "<br>" + escape(item.basis) : "");
    }).join("、");
  }
  async function read(path, force) {
    if (!force && s.cache.has(path)) return s.cache.get(path);
    const promise = fetch(path, { cache: force ? "reload" : "default" }).then((r) => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); });
    s.cache.set(path, promise);
    try { return await promise; } catch (error) { if (s.cache.get(path) === promise) s.cache.delete(path); throw error; }
  }
  function shell() {
    const root = document.getElementById("view-indices");
    if (!root) return false;
    if (el("overview")) return true;
    root.classList.add("index-dashboard");
    root.innerHTML = `<div class="idx-heading"><div><div class="idx-eyebrow">市场与估值</div><h2>指数行情</h2><p>沿着行情，看估值所处的位置。</p></div><div class="idx-heading-actions"><span id="idx-updated"></span><button id="idx-retry" type="button">重新读取</button></div></div>
      <div id="idx-overview" class="idx-overview" aria-label="选择指数"></div>
      <div id="idx-status" class="idx-status" role="status" aria-live="polite"></div>
      <div id="idx-body" hidden><div class="idx-panel idx-summary"><div><span id="idx-code" class="idx-eyebrow"></span><h3 id="idx-name"></h3><div class="idx-quote"><strong id="idx-close"></strong><span id="idx-change"></span></div><span id="idx-price-date" class="idx-muted"></span></div><div class="idx-summary-note" id="idx-coverage"></div></div>
      <div class="idx-controls"><label id="idx-valuation-control" hidden>估值来源<select id="idx-valuation-source"></select></label><label>行情范围<select id="idx-range"><option value="1">近 1 年</option><option value="3">近 3 年</option><option value="5" selected>近 5 年</option><option value="10">近 10 年</option><option value="all">全部历史</option></select></label><label>K 线周期<select id="idx-period"><option value="day">日 K</option><option value="week">周 K</option><option value="month">月 K</option></select></label><label>分位窗口<select id="idx-window"><option value="3">近 3 年</option><option value="5" selected>近 5 年</option><option value="10">近 10 年</option><option value="all">全部历史</option></select></label><button id="idx-export" type="button">下载历史 CSV</button></div>
      <div class="idx-observation"><span id="idx-observation"></span><button id="idx-unpin" type="button" hidden>返回最新日期</button></div><div id="idx-metrics" class="idx-metrics"></div>
      <div class="idx-panel idx-chart-panel"><div class="idx-chart-top"><span id="idx-chart-label"></span><span class="idx-muted">滑动缩放 · 悬停联动 · 点击固定日期</span></div><div id="idx-chart" class="idx-chart" role="img" aria-label="指数历史 K 线、估值与历史分位联动图"></div><div class="idx-chart-note" id="idx-chart-note"></div></div>
      <details class="idx-panel idx-method"><summary>数据来源与计算口径</summary><div id="idx-sources"></div><p>历史分位 = 截至所选日期、窗口内小于或等于当日指标的有效观测数 ÷ 窗口内有效观测总数 × 100%。四项指标分别计数，包含当日，不使用未来数据。分位越高表示该指标在自己的历史样本中越高，不直接代表投资好坏。</p><p>行情范围只控制图表显示；分位窗口独立计算。日 K 对应当日估值，周 K、月 K 对应周期最后一个实际交易日估值，缺失日期留空。窗口不足时使用已有样本，并标明实际覆盖期。PE、PB 仅纳入正值；股息率允许为 0，缺失值不按 0 处理。切换估值来源会重新计算该序列的分位。</p><p id="idx-roe-method"></p><ul id="idx-notes"></ul></details>
      <details class="idx-panel idx-history"><summary>查看最近 20 个交易日明细</summary><div class="table-wrap"><table><thead><tr><th>行情日期</th><th class="num">收盘</th><th class="num">股息率 %</th><th class="num">PE</th><th class="num">PB</th><th class="num">ROE %</th><th>估值日期</th></tr></thead><tbody id="idx-history"></tbody></table></div></details></div>`;
    el("retry").addEventListener("click", () => open(s.code, true));
    for (const name of ["range", "period", "window"]) el(name).addEventListener("change", () => {
      s[name] = el(name).value; s.pinned = null; if (name === "window") computeRanks(); draw(); renderObservation();
    });
    el("valuation-source").addEventListener("change", () => chooseValuation(el("valuation-source").value));
    el("export").addEventListener("click", downloadCSV);
    el("unpin").addEventListener("click", () => { s.pinned = null; renderObservation(); });
    return true;
  }
  function renderOverview() {
    const items = s.manifest && Array.isArray(s.manifest.items) ? s.manifest.items : [];
    el("overview").innerHTML = CATALOG.map(([code, name]) => {
      const item = items.find((r) => r.code === code), last = item && item.latest;
      const pct = last && number(last.pct);
      return `<button type="button" data-code="${code}" class="idx-index${code === s.code ? " selected" : ""}" aria-pressed="${code === s.code}"><span>${escape(item && item.name || name)}</span><span class="idx-index-code">${code}</span><strong>${fmt(last && last.close)}</strong><small class="${pct === null || pct === undefined ? "" : pct >= 0 ? "idx-up" : "idx-down"}">${pct === null || pct === undefined ? "行情待更新" : (pct > 0 ? "+" : "") + fmt(pct) + "%"}</small></button>`;
    }).join("");
    el("overview").querySelectorAll("button").forEach((button) => button.addEventListener("click", () => {
      const hash = "#/indices/" + button.dataset.code;
      if (location.hash !== hash) location.hash = hash; else open(button.dataset.code);
    }));
    el("updated").textContent = s.manifest && s.manifest.updated_at ? "数据生成：" + beijingTime(s.manifest.updated_at) : "";
  }
  function status(message, error) { el("status").textContent = message; el("status").classList.toggle("idx-warning", !!error); el("status").hidden = !message; }
  async function open(code, force) {
    if (!shell()) return;
    s.active = true; const request = ++s.seq;
    disposeChart();
    s.code = code || "000300"; s.pinned = null;
    if (!CATALOG.some(([c]) => c === s.code)) { renderOverview(); status("未找到这个指数，请从上方选择。", true); el("body").hidden = true; return; }
    status("正在读取指数历史行情…"); el("body").hidden = true; renderOverview();
    try {
      const manifest = await read("data/indices/manifest.json", force);
      if (!s.active || request !== s.seq) return;
      if (!manifest || !Array.isArray(manifest.items)) throw new Error("指数目录格式不正确");
      s.manifest = manifest; renderOverview();
      const item = manifest.items.find((r) => r.code === s.code);
      if (!item) throw new Error("该指数尚未生成数据");
      const path = "data/indices/" + s.code + ".json";
      const data = await read(path, force);
      if (!s.active || request !== s.seq) return;
      if (!data || data.code !== s.code || !Array.isArray(data.prices) || !Array.isArray(data.valuations)) throw new Error("指数历史格式不正确");
      s.rawData = { ...data, prices: normalizeRows(data.prices) };
      const choices = valuationChoices(s.rawData);
      el("valuation-control").hidden = choices.length < 2;
      el("valuation-source").innerHTML = choices.map(([id, series]) =>
        '<option value="' + escape(id) + '">' + escape(series.label) + '</option>').join("");
      selectValuation(s.valuationSelection.get(s.code) || defaultValuation(choices, s.rawData.prices.at(-1)?.date));
      el("body").hidden = false;
      const partial = data.refresh_error || item.refresh_error || Object.keys(data.public_refresh_errors || {}).length;
      const warnings = partial ? ["部分数据存在缺口，详情见“数据来源与计算口径”。"] : [];
      const referenceDate = typeof state !== "undefined" && state.snapshot ? state.snapshot.date : null;
      const stale = staleWarning(data, item, manifest, referenceDate);
      if (stale) warnings.unshift(stale);
      status(warnings.length ? Array.from(new Set(warnings)).join("；") : "", warnings.length);
      renderData(); draw();
    } catch (error) {
      if (!s.active || request !== s.seq) return;
      status("指数数据暂时无法读取：" + (error.message || error) + "。请点击“重新读取”；本地运行时需先执行指数更新脚本。", true);
      el("body").hidden = true;
    }
  }
  function valuationChoices(data) {
    const official = { label: data.market === "sz" ? "国证指数公开估值" : "中证指数公开估值",
      valuations: data.valuations, valuation_source: data.valuation_source, metric_sources: data.metric_sources,
      roe_method: data.roe_method, notes: data.notes };
    if (data.valuation_source && (data.valuation_source.id || "").startsWith("csv:")) official.label = "已导入的估值数据";
    return [["primary", official], ...Object.entries(data.valuation_sets || {}).filter(([, series]) =>
      series && Array.isArray(series.valuations) && series.valuations.length)];
  }
  function defaultValuation(choices, latestDate) {
    const score = ([id, series]) => {
      const last = series.valuations.at(-1);
      const sameDay = last && last.date === latestDate ? Object.keys(METRICS).filter((key) => valid(last[key], key)).length : 0;
      return sameDay * 100000 + (id === "primary" ? 15000 : 0) + series.valuations.length;
    };
    return choices.reduce((best, choice) => score(choice) > score(best) ? choice : best)[0];
  }
  function selectValuation(id) {
    const choices = valuationChoices(s.rawData);
    const [selected, series] = choices.find(([key]) => key === id) || choices[0];
    el("valuation-source").value = selected;
    s.valuationSelection.set(s.code, selected);
    s.data = { ...s.rawData, ...series, valuation_label: series.label, valuations: normalizeRows(series.valuations) };
    s.valueByDate = new Map(s.data.valuations.map((r) => [r.date, r]));
    s.pinned = null;
    computeRanks();
  }
  function chooseValuation(id) {
    if (!s.active || !s.rawData || s.rawData.code !== s.code) return;
    selectValuation(id); renderData(); draw();
  }
  function computeRanks() { s.ranked = {}; s.samples = {}; for (const key of Object.keys(METRICS)) { s.ranked[key] = rankSeries(s.data.valuations, key, s.window); s.samples[key] = metricSamples(s.data.valuations, key); } }
  function renderData() {
    const d = s.data, prices = d.prices, last = prices[prices.length - 1], prev = prices[prices.length - 2];
    el("code").textContent = d.code + (d.market ? " · " + d.market : ""); el("name").textContent = d.name;
    el("close").textContent = fmt(last && last.close);
    const pct = last && prev && Number(prev.close) ? (Number(last.close) / Number(prev.close) - 1) * 100 : null;
    el("change").textContent = pct === null ? "" : (pct > 0 ? "+" : "") + fmt(pct) + "%";
    el("change").className = pct === null ? "" : pct >= 0 ? "idx-up" : "idx-down";
    el("price-date").textContent = last ? "最新行情 " + last.date + " · 较前一交易日" : "暂无历史行情";
    const v = d.valuations, vl = v[v.length - 1];
    el("coverage").innerHTML = `<div>行情 <b>${prices.length.toLocaleString()} 个交易日</b></div><div>${prices.length ? escape(prices[0].date + " — " + last.date) : "暂无数据"}</div><div>估值 ${v.length.toLocaleString()} 个观测日${vl ? " · 最新 " + escape(vl.date) : " · 暂无公开历史"}</div>`;
    el("sources").innerHTML = `<p>行情来源：${sourceLink(d.price_source)}</p><div class="table-wrap idx-source-table"><table><thead><tr><th>指标</th><th>公开来源</th><th>有效历史覆盖</th></tr></thead><tbody>${Object.keys(METRICS).map((key) => {
      const rows = s.samples[key], source = d.metric_sources && d.metric_sources[key] || d.valuation_source;
      return `<tr><td>${escape(metricName(key))}</td><td>${sourceLink(source)}</td><td>${rows.length ? `${escape(rows[0].date)} — ${escape(rows[rows.length - 1].date)}<br>${rows.length.toLocaleString()} 个有效观测日` : "暂无公开历史"}</td></tr>`;
    }).join("")}</tbody></table></div><p>各指标公开覆盖可能不同；短期记录只计算已有样本分位，不能视为完整的多年历史。</p>`;
    el("roe-method").textContent = d.roe_method === "pb_pe_proxy" ? "ROE（PB/PE 推算）= 同一来源同日 PB ÷ PE × 100%。采用当前估值序列的加权口径，分位按当前序列计算。" : s.samples.roe.length ? "ROE 采用数据源披露口径，具体报告期和计算方法以来源说明为准。" : "ROE 暂无公开可用历史，数值与分位留空。";
    const details = [...(Array.isArray(d.notes) ? d.notes : []), ...Object.values(d.public_refresh_errors || {})];
    if (d.refresh_error) details.push(d.refresh_error.slice(0, 500));
    el("notes").innerHTML = details.map((note) => `<li>${escape(note)}</li>`).join("");
    el("history").innerHTML = prices.slice(-20).reverse().map((r) => { const vrow = s.valueByDate.get(r.date); return `<tr><td>${escape(r.date)}</td><td class="num">${fmt(r.close)}</td>${["dy", "pe", "pb", "roe"].map((key) => `<td class="num">${fmt(vrow && vrow[key])}</td>`).join("")}<td>${vrow ? escape(vrow.date) : "当日缺失"}</td></tr>`; }).join("") || '<tr><td colspan="7">暂无历史行情</td></tr>';
    renderObservation();
  }
  function renderObservation(date) {
    if (!s.data) return;
    const price = s.data.prices[s.data.prices.length - 1];
    const chosen = s.pinned || date || (price && price.date) || (s.data.valuations.at(-1) || {}).date;
    const observation = s.valueByDate.get(chosen);
    el("observation").textContent = (s.pinned ? "已固定：" : date ? "查看日期：" : "最新行情日期：") + (chosen || "—") + (observation ? " · 估值日期：" + chosen : " · 当日估值缺失");
    el("unpin").hidden = !s.pinned;
    el("metrics").innerHTML = Object.keys(METRICS).map((key) => {
      const ranked = metricSnapshot(s.samples[key], key, chosen, s.window, s.ranked[key]), value = ranked.value;
      const percentile = ranked.percentile;
      let sample = ranked.count ? `${ranked.count.toLocaleString()} 个有效样本 · ${ranked.start} 起` : "截至该日无有效样本";
      if (ranked.shortWindow) sample += " · 窗口未满";
      if (ranked.count > 0 && ranked.count < 20) sample += " · 样本较少";
      const recent = ranked.latestDate && s.valueByDate.get(ranked.latestDate);
      const lastAvailable = recent ? ranked.latestDate + " " + fmt(recent[key]) + METRICS[key].unit : ranked.latestDate;
      const availability = value !== null ? "估值日期 " + chosen : ranked.latestDate ? "当日缺失 · 最近可得 " + lastAvailable : ranked.totalCount ? "当日缺失 · 首次可得 " + ranked.firstDate : "暂无公开历史";
      return `<button type="button" class="idx-metric${s.metric === key ? " selected" : ""}" data-metric="${key}" aria-pressed="${s.metric === key}" style="--metric-color:${METRICS[key].color}"><span class="idx-metric-label">${escape(metricName(key))}</span><span class="idx-metric-value">${fmt(value)}<small>${value === null ? "" : METRICS[key].unit}</small></span><span class="idx-percentile">历史分位 <b>${percentile === null ? "—" : fmt(percentile, 1) + "%"}</b></span><span class="idx-meter"><i style="width:${percentile === null ? 0 : Math.max(0, Math.min(100, percentile))}%"></i></span><span class="idx-availability">${escape(availability)}</span><span class="idx-sample">${escape(sample)}</span></button>`;
    }).join("");
    el("metrics").querySelectorAll("button").forEach((button) => button.addEventListener("click", () => { s.metric = button.dataset.metric; draw(); renderObservation(chosen); }));
  }
  function tooltip(params) {
    const first = Array.isArray(params) ? params[0] : params, row = first && s.rows[first.dataIndex];
    if (!row) return "";
    if (!s.pinned) renderObservation(row.date);
    const obs = s.valueByDate.get(row.date), ranked = s.ranked[s.metric].get(row.date);
    return `<strong>${escape(row.date)}</strong><br>开 ${fmt(row.open)}　收 ${fmt(row.close)}<br>高 ${fmt(row.high)}　低 ${fmt(row.low)}<br>${escape(metricName(s.metric))}：${fmt(obs && obs[s.metric])}${obs && valid(obs[s.metric], s.metric) ? METRICS[s.metric].unit : ""}<br>历史分位：${ranked && ranked.percentile !== null ? fmt(ranked.percentile, 1) + "%" : "—"}`;
  }
  function draw() {
    if (!s.data || !s.active) return;
    const all = aggregate(s.data.prices, s.period), latest = all[all.length - 1];
    const cutoff = latest ? yearsBefore(latest.date, s.range) : "0000-00-00";
    s.rows = all.filter((row) => row.date >= cutoff);
    const target = el("chart"), metric = METRICS[s.metric];
    el("chart-label").textContent = metricName(s.metric) + " · " + (s.window === "all" ? "全部历史" : "近 " + s.window + " 年") + "分位";
    el("chart-note").textContent = "估值缺失处断线；周、月指标取周期最后交易日。拖动底部滑块可同时缩放三张图。";
    if (!window.echarts) { target.innerHTML = '<div class="idx-empty">图表组件未加载，请检查网络后刷新。下方明细和 CSV 仍可查看真实历史数据。</div>'; return; }
    if (!s.rows.length) { if (s.chart) { s.chart.dispose(); s.chart = null; } target.innerHTML = '<div class="idx-empty">暂无可用历史行情，请查看数据状态或重新读取。</div>'; return; }
    if (!s.chart) {
      target.innerHTML = ""; s.chart = window.echarts.init(target);
      s.chart.on("click", (params) => { const row = s.rows[params.dataIndex]; if (row) { s.pinned = row.date; renderObservation(); } });
      s.chart.getZr().on("globalout", () => { if (!s.pinned) renderObservation(); });
    }
    const dates = s.rows.map((r) => r.date);
    const x = (gridIndex) => ({ type: "category", gridIndex, data: dates, boundaryGap: true, axisLine: { lineStyle: { color: "#dfe5ed" } }, axisTick: { show: false }, axisLabel: { show: gridIndex === 2, color: "#7a818c", fontSize: 11 }, axisPointer: { show: true, label: { show: gridIndex === 2 } } });
    const y = (gridIndex, name, extra) => ({ scale: true, gridIndex, name, nameLocation: "end", nameGap: 12, nameTextStyle: { color: "#758091", align: "left", fontSize: 11 }, splitLine: { lineStyle: { color: "#eef1f5" } }, axisLabel: { color: "#7a818c", fontSize: 10 }, ...extra });
    const data = (key, field) => s.rows.map((r) => { const row = s.ranked[key].get(r.date); return row ? row[field] : null; });
    const validPoints = data(s.metric, "value").filter((value) => value !== null).length;
    const sparseMetric = validPoints <= 60 || validPoints < s.rows.length * 0.65;
    s.chart.setOption({ animation: false, backgroundColor: "transparent", tooltip: { trigger: "axis", axisPointer: { type: "cross" }, confine: true, formatter: tooltip },
      axisPointer: { link: [{ xAxisIndex: [0, 1, 2] }] },
      grid: [{ left: 68, right: 28, top: 30, height: "43%" }, { left: 68, right: 28, top: "54%", height: "16%" }, { left: 68, right: 28, top: "79%", height: "12%" }],
      xAxis: [x(0), x(1), x(2)], yAxis: [y(0, "指数点位"), y(1, metricName(s.metric) + " / " + metric.unit), y(2, "历史分位 / %", { min: 0, max: 100, interval: 50 })],
      dataZoom: [{ type: "inside", xAxisIndex: [0, 1, 2], start: 0, end: 100, filterMode: "none" }, { type: "slider", xAxisIndex: [0, 1, 2], bottom: 0, height: 21, start: 0, end: 100, borderColor: "#e3e9f1", fillerColor: "rgba(37,95,210,.10)", filterMode: "none" }],
      series: [{ name: "行情", type: "candlestick", xAxisIndex: 0, yAxisIndex: 0, data: s.rows.map((r) => [Number(r.open), Number(r.close), Number(r.low), Number(r.high)]), itemStyle: { color: "#d34b4b", color0: "#25866d", borderColor: "#d34b4b", borderColor0: "#25866d" } },
        { name: metricName(s.metric), type: "line", xAxisIndex: 1, yAxisIndex: 1, data: data(s.metric, "value"), showSymbol: sparseMetric, symbolSize: 4, connectNulls: false, lineStyle: { color: metric.color, width: 1.6 }, itemStyle: { color: metric.color } },
        { name: "历史分位", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: data(s.metric, "percentile"), showSymbol: sparseMetric, symbolSize: 4, connectNulls: false, lineStyle: { color: metric.color, width: 1.4 }, itemStyle: { color: metric.color }, areaStyle: { color: metric.color, opacity: .07 }, markLine: { silent: true, symbol: "none", label: { show: false }, lineStyle: { color: "#bfc8d5", type: "dashed" }, data: [{ yAxis: 50 }] } }],
    }, true);
    s.chart.resize();
  }
  function csvText(data, years) {
    const prices = normalizeRows(data.prices), valuations = normalizeRows(data.valuations), byPrice = new Map(prices.map((r) => [r.date, r])), byValue = new Map(valuations.map((r) => [r.date, r]));
    const days = Array.from(new Set([...byPrice.keys(), ...byValue.keys()])).sort(), ranked = {};
    for (const key of Object.keys(METRICS)) ranked[key] = rankSeries(valuations, key, years);
    const rows = [["指数代码", "指数名称", "日期", "开盘", "最高", "最低", "收盘", "成交量", "估值日期", "股息率%", "PE", "PB", "ROE%", "股息率分位%", "PE分位%", "PB分位%", "ROE分位%", "股息率样本数", "PE样本数", "PB样本数", "ROE样本数", "分位窗口年数", "ROE口径", "估值来源", "估值系列"]];
    for (const date of days) {
      const p = byPrice.get(date) || {}, v = byValue.get(date) || {};
      rows.push([data.code, data.name, date, p.open, p.high, p.low, p.close, p.volume, v.date,
        ...["dy", "pe", "pb", "roe"].map((key) => valid(v[key], key) ? Number(v[key]) : null),
        ...["dy", "pe", "pb", "roe"].map((key) => { const r = ranked[key].get(date); return r && r.percentile; }),
        ...["dy", "pe", "pb", "roe"].map((key) => { const r = ranked[key].get(date); return r && r.count; }), years === "all" ? "全部" : years, data.roe_method || "", data.valuation_source?.name || "", data.valuation_label || ""]);
    }
    return "\uFEFF" + rows.map((row) => row.map((value) => '"' + String(value == null ? "" : value).replace(/"/g, '""') + '"').join(",")).join("\r\n");
  }
  function downloadCSV() {
    if (!s.data) return;
    const blob = new Blob([csvText(s.data, s.window)], { type: "text/csv;charset=utf-8" }), url = URL.createObjectURL(blob), a = document.createElement("a");
    a.href = url; a.download = s.code + "-指数行情与估值.csv"; document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function disposeChart() { if (s.chart) { s.chart.dispose(); s.chart = null; } }
  function leave() { s.active = false; ++s.seq; s.pinned = null; disposeChart(); }
  if (typeof window.addEventListener === "function") window.addEventListener("resize", () => { if (s.active && s.chart) s.chart.resize(); });
  window.IndexDashboard = { open, leave, find, math: { dateOK, beijingTime, yearsBefore, normalizeRows, aggregate, rankSeries, metricSamples, metricSnapshot, staleWarning, matchedValue, csvText, valuationChoices, defaultValuation } };
})();
