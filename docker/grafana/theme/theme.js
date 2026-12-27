/*
  What the project's dashboards can do beyond Grafana: the floating menu, the light that follows the pointer, links to
  one card of a page, buttons to enlarge a card or download its data, and an Esc key that doesn't throw people out.

  Only on addresses such as /d/overview?kiosk. "kiosk" is Grafana's own word for "without its menu". Take it away
  and you see the normal Grafana; that is what "Open full Grafana" does.
*/
(() => {
  "use strict";

  // Icons: Lucide (ISC licence)
  const ICONS = {
    overview: '<rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/>',
    enrollment: '<rect width="8" height="4" x="8" y="2" rx="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><path d="m9 14 2 2 4-4"/>',
    allowances: '<path d="M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1"/><path d="M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4"/>',
    updates: '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
    accuracy: '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>',
    system: '<rect width="20" height="8" x="2" y="2" rx="2"/><rect width="20" height="8" x="2" y="14" rx="2"/><path d="M6 6h.01M6 18h.01"/>',
    bell: '<path d="M10.268 21a2 2 0 0 0 3.464 0"/><path d="M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326"/>',
    schedule: '<rect width="18" height="18" x="3" y="4" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>',
    mail: '<rect width="20" height="16" x="2" y="4" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/>',
    enlarge: '<path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/>',
    download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"/>',
    back: '<path d="m12 19-7-7 7-7M19 12H5"/>',
    out: '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  };
  const MENU = [
    ["", [["overview", "Overview"]]],
    ["Business", [["enrollment", "Enrollment"], ["allowances", "Allowances"]]],
    ["Data", [["updates", "Updates"], ["accuracy", "Accuracy"], ["system", "System"]]],
  ];
  const PAGES = MENU.flatMap(([, items]) => items.map(([id]) => id));
  const root = document.documentElement;
  const icon = (name) =>
    `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;

  /** The page of this project that is open now, or "" on any other page of Grafana. */
  function openPage() {
    const [, d, id] = location.pathname.split("/");
    return d === "d" && PAGES.includes(id) && new URLSearchParams(location.search).has("kiosk") ? id : "";
  }

  /** The plan year and the company somebody chose stay chosen on the next page. */
  const choicesNow = () => [...new URLSearchParams(location.search)].filter(([name]) => name === "var-year" || name === "var-company");

  function address(id) {
    const kept = choicesNow();
    return `/d/${id}?${["kiosk", "theme=light", ...kept.map(([name, value]) => `${name}=${encodeURIComponent(value)}`)].join("&")}`;
  }

  /** This page as it is now, with something added (or taken away with null). */
  function addressWith(changes) {
    const query = new URLSearchParams(location.search);
    for (const [name, value] of Object.entries(changes)) value === null ? query.delete(name) : query.set(name, value);
    return `${location.pathname}?${query}`.replace("kiosk=&", "kiosk&");
  }

  // The cards get their figures from the database, as 551,407. Grafana writes the ones in charts and tables the way the
  // computer's region does, for example 5,51,407. One page needs one way.
  const asTheRegionDoes = Number.prototype.toLocaleString;
  Number.prototype.toLocaleString = function (region, options) {
    return asTheRegionDoes.call(this, region ?? (shown ? "en-US" : undefined), options);
  };

  // ------------------------------------------------------------------ jumping to a card
  const CARD = 'section[data-testid^="data-testid Panel header"]';
  const titleOf = (card) => card.dataset.testid.replace("data-testid Panel header ", "");

  /** Scrolls to the card with this title and lights it up for a moment. On a new page the cards need time to appear. */
  function jump(title, patience = 60) {
    const card = [...document.querySelectorAll(CARD)].find((found) => titleOf(found) === title);
    if (!card) {
      if (patience) setTimeout(jump, 150, title, patience - 1);
      return;
    }
    const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
    card.scrollIntoView({ block: "start", behavior: calm ? "auto" : "smooth" });
    card.toggleAttribute("data-lh-found", true);
    setTimeout(() => card.toggleAttribute("data-lh-found", false), 2200);
  }

  // Links in cards. "#Title" leads to a card on the same page. To other pages the choices made here go along. The address
  // has to be complete before the click: the middle button and "Copy link" don't tell us that they were used.
  const linkIn = (event) => event.target instanceof Element && event.target.closest('section a[href^="#"], section a[href^="/d/"]');

  function complete(event) {
    const link = linkIn(event);
    if (!link || link.getAttribute("href").startsWith("#")) return;
    const [path, card] = link.getAttribute("href").split("#");
    const missing = choicesNow().filter(([name]) => !path.includes(`${name}=`));
    const added = missing.map(([name, value]) => `&${name}=${encodeURIComponent(value)}`).join("");
    if (added) link.setAttribute("href", path + added + (card ? `#${card}` : ""));
  }
  for (const moment of ["pointerdown", "focusin", "click"]) document.addEventListener(moment, complete, true);

  document.addEventListener("click", (event) => {
    const link = linkIn(event);
    if (!link || !link.getAttribute("href").startsWith("#")) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    jump(decodeURIComponent(link.getAttribute("href").slice(1)));
  }, true);

  // ------------------------------------------------------------------ enlarge, download, and the way back
  let tools;
  function buildTools() {
    tools = document.createElement("div");
    tools.className = "lh-tools";
    tools.innerHTML = `<a data-enlarge title="Enlarge" aria-label="Enlarge">${icon("enlarge")}</a>
      <button type="button" data-download title="Download all rows for Excel" aria-label="Download all rows for Excel">${icon("download")}</button>`;
    tools.querySelector("[data-download]").addEventListener("click", (event) => download(event.currentTarget));
    const back = document.createElement("a");
    back.className = "lh-back";
    back.innerHTML = `${icon("back")}<span>Back to the whole page</span>`;
    back.addEventListener("pointerdown", () => back.setAttribute("href", addressWith({ viewPanel: null })));
    back.addEventListener("focus", () => back.setAttribute("href", addressWith({ viewPanel: null })));
    back.setAttribute("href", "#");
    document.body.append(tools, back);
  }

  /** The two buttons are one element that moves to the card under the pointer. Cards belong to Grafana; adding to them breaks it.
      Only charts and tables get them: a figure doesn't become clearer when it is bigger. */
  function offerTools(card) {
    const { vizPanelKey: id, pluginId } = card.closest("[data-viz-panel-key]")?.dataset ?? {};
    const box = card.getBoundingClientRect();
    const buttons = { barchart: 2, table: 2, timeseries: 1 }[pluginId] ?? 0;
    // The buttons lie on top of the card. On the "i" next to the title they would take the pointer away from it
    const title = Math.max(...[...card.querySelectorAll("h2, [data-testid$='header-container'] svg")].map((part) => part.getBoundingClientRect().right));
    if (!id || !buttons || box.top < 50 || title + 12 > box.right - 12 - buttons * 30) return tools.classList.remove("on");
    tools.querySelector("[data-enlarge]").setAttribute("href", addressWith({ viewPanel: id }));
    const button = tools.querySelector("[data-download]");
    button.hidden = buttons < 2;
    button.dataset.download = id;
    tools.style.left = `${box.right + scrollX - 10}px`;
    tools.style.top = `${box.top + scrollY + 17}px`;
    tools.classList.add("on");
  }

  async function getJson(url, body) {
    const post = body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
    const answer = await fetch(url, post || undefined);
    if (!answer.ok) throw new Error(`${url}: ${answer.status}`);
    return answer.json();
  }

  /** 2026-12-27 02:35:02, on the clock of whoever reads it, as on the page. */
  const onTheClock = (moment) => new Date(moment - moment.getTimezoneOffset() * 60000).toISOString().slice(0, 19).replace("T", " ");

  /** The whole table, or the figures behind a chart, as a file: asks the question of this card once more. */
  async function download(button) {
    button.classList.add("busy");
    try {
      const board = (await getJson(`/api/dashboards/uid/${shown}`)).dashboard;
      const card = board.panels.find((panel) => `panel-${panel.id}` === button.dataset.download);
      const now = new URLSearchParams(location.search);
      const ask = async (rawSql) => {
        const question = { refId: "A", datasource: card.datasource, format: "table", rawSql, intervalMs: 60000, maxDataPoints: 500 };
        const answer = await getJson("/api/ds/query", { queries: [question], from: now.get("from") ?? "now-24h", to: now.get("to") ?? "now" });
        const { schema, data } = answer.results.A.frames[0];
        return { fields: schema.fields, columns: data.values };
      };
      let question = card.targets[0].rawSql;
      for (const { name, query, includeAll } of board.templating.list) {
        if (!question.includes(`\${${name}:sqlstring}`)) continue;
        let chosen = now.getAll(`var-${name}`);
        if (!chosen.length || chosen.includes("$__all")) {
          const [options] = (await ask(query)).columns;
          chosen = includeAll ? options : options.slice(0, 1);
        }
        const text = chosen.map((value) => `'${String(value).replaceAll("'", "''")}'`).join(",");
        question = question.replaceAll(`\${${name}:sqlstring}`, () => text);
      }
      const { fields, columns } = await ask(question);
      const wanted = fields.map((field, i) => ({ ...field, values: columns[i] ?? [] })).filter(({ name }) => name !== "run");  // only a link needs it
      // "00000064|1 min 4 s" is made for the screen (see duration() in blocks.py). A computer wants the 64
      for (const column of wanted) {
        if (!column.values.some((value) => /^\d{8}\|/.test(value))) continue;
        column.name += " (seconds)";
        column.values = column.values.map((value) => (value ? Number.parseInt(value, 10) : ""));
      }
      const cell = ({ type, values }, row) => {
        const value = type === "time" && values[row] ? onTheClock(new Date(values[row])) : values[row] ?? "";
        // Excel would run a text that starts with = + - or @
        const safe = typeof value === "string" && /^[=+\-@]/.test(value) ? `'${value}` : String(value);
        return `"${safe.replaceAll('"', '""')}"`;
      };
      const rows = Array.from(wanted[0]?.values ?? [], (_, row) => wanted.map((column) => cell(column, row)).join(","));
      const content = [wanted.map(({ name }) => `"${name}"`).join(","), ...rows].join("\r\n");
      const file = document.createElement("a");
      file.href = URL.createObjectURL(new Blob(["\ufeff", content], { type: "text/csv" }));
      file.download = `${card.title.replace(/[^\w ]/g, "")} ${onTheClock(new Date()).slice(0, 10)}.csv`;
      file.click();
      setTimeout(() => URL.revokeObjectURL(file.href), 10_000);
    } catch (error) {
      alert(`The download didn't work: ${error.message}`);
    } finally {
      button.classList.remove("busy");
    }
  }

  document.addEventListener("pointerover", (event) => {
    if (!shown || !tools || !(event.target instanceof Element) || event.target.closest(".lh-tools")) return;
    const card = event.target.closest(CARD);
    if (card) offerTools(card);
    else tools.classList.remove("on");
  }, { passive: true });

  // With the keyboard: a card that has the focus shows its buttons, and Enter enlarges it.
  document.addEventListener("focusin", (event) => {
    if (shown && tools && event.target instanceof Element && event.target.matches(CARD)) offerTools(event.target);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && shown && event.target instanceof Element && event.target.matches(CARD) && tools.classList.contains("on")) {
      tools.querySelector("[data-enlarge]").click();
    }
  });

  // Esc closes what is open, and then goes back from one card to the whole page. After that Grafana would leave this
  // view, and the menu would be gone. Its shortcuts look at the number of the key, everything that can be closed at its
  // name: without the number, only the shortcut doesn't notice.
  addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !shown) return;
    // After a click on a chart its figures stay on the screen, with a cross to close them. Grafana forgot the key.
    const kept = [...document.querySelectorAll('#grafana-portal-container [aria-label="Close"]')].find((cross) => !cross.closest('[role="dialog"]'));
    if (kept) kept.click();
    const open = kept || document.querySelector('[aria-expanded="true"], [role="dialog"], [role="listbox"], [role="menu"]');
    if (!open && new URLSearchParams(location.search).has("viewPanel")) return;
    for (const number of ["which", "keyCode"]) Object.defineProperty(event, number, { value: 0 });
  }, true);

  // ------------------------------------------------------------------ charts
  /** Where the bars of a chart are, read from the picture itself: for every column of pixels the top of its bar. */
  function findBars(over) {
    const canvas = over.parentElement.querySelector("canvas");
    const [whole, plot] = [canvas.getBoundingClientRect(), over.getBoundingClientRect()];
    const scale = canvas.width / whole.width;
    const [width, height] = [Math.floor(plot.width * scale), Math.floor(plot.height * scale)];
    const { data } = canvas.getContext("2d").getImageData((plot.left - whole.left) * scale, (plot.top - whole.top) * scale, width, height);
    const coloured = (x, y) => {
      const at = (y * width + x) * 4;
      return data[at + 3] > 200 && Math.max(data[at], data[at + 1], data[at + 2]) - Math.min(data[at], data[at + 1], data[at + 2]) > 40;
    };
    const bars = [];
    for (let x = 0; x < width; x++) {
      let top = 0;
      while (top < height && !coloured(x, top)) top++;
      if (top === height) continue;
      const last = bars.at(-1);
      if (last && last.to === x - 1) Object.assign(last, { to: x, top: Math.min(last.top, top) });
      else bars.push({ from: x, to: x, top });
    }
    return { scale, height, bars, at: performance.now() };
  }

  // Grafana only shows the figures of a stacked bar when the pointer is exactly on it. A week with three people is a bar
  // of one pixel, and nobody can hit that. So the pointer counts for the nearest bar, also from above it.
  const barsOf = new WeakMap();
  document.addEventListener("mousemove", (event) => {
    if (!shown || !event.isTrusted || event.buttons || !(event.target instanceof Element)) return;
    const over = event.target.closest('[data-plugin-id="barchart"] .u-over');
    if (!over) return;
    let found = barsOf.get(over);
    if (!found || performance.now() - found.at > 1000) barsOf.set(over, found = findBars(over));
    const { scale, height, bars } = found;
    const plot = over.getBoundingClientRect();
    const [x, y] = [(event.clientX - plot.left) * scale, (event.clientY - plot.top) * scale];
    const away = (bar) => Math.max(bar.from - x, x - bar.to, 0);
    const bar = bars.reduce((best, other) => (!best || away(other) < away(best) ? other : best), null);
    if (!bar || (away(bar) === 0 && y > bar.top + 1)) return;
    const middle = (bar.from + bar.to) / 2;
    if (away(bar) > Math.max(40 * scale, bar.to - bar.from)) return;
    event.stopImmediatePropagation();
    over.dispatchEvent(new MouseEvent("mousemove", {
      bubbles: true, view: window, movementX: 1, movementY: 1,
      clientX: plot.left + middle / scale, clientY: plot.top + Math.min(Math.max(y, bar.top + 1), height - 1) / scale,
    }));
  }, true);

  // The first time Grafana doesn't know yet how big the box with the figures will be, and near the edge of the window half
  // of it is outside. The next move of the pointer repairs that. If the pointer stays where it is, we make that move.
  let settling, repeating = false;
  document.addEventListener("mousemove", (event) => {
    if (repeating) return;
    clearTimeout(settling);
    const over = shown && !event.buttons && event.target instanceof Element && event.target.closest(".u-over");
    if (!over) return;
    settling = setTimeout(() => {
      const outside = [...document.querySelectorAll("#grafana-portal-container > *")].some((box) => {
        const { right, bottom } = box.getBoundingClientRect();
        return right > innerWidth || bottom > innerHeight;
      });
      if (!outside) return;
      repeating = true;
      over.dispatchEvent(new MouseEvent("mousemove", { bubbles: true, view: window, movementX: 1, movementY: 1, clientX: event.clientX, clientY: event.clientY }));
      repeating = false;
    }, 60);
  }, true);

  // The last text below a chart stands under the last bar, and half of it was outside the picture: "02:0" for 02:00
  const write = CanvasRenderingContext2D.prototype.fillText;
  CanvasRenderingContext2D.prototype.fillText = function (text, x, ...rest) {
    if (shown && this.textAlign === "center" && this.getTransform().b === 0 && this.canvas.closest?.(".uplot")) {
      const half = this.measureText(text).width / 2;
      x = Math.max(half, Math.min(x, this.canvas.width - half - 1));
    }
    return write.call(this, text, x, ...rest);
  };

  // The bar with the choices stays at the top. It only needs a background when something moves under it.
  addEventListener("scroll", () => root.classList.toggle("lh-scrolled", scrollY > 6), { passive: true });

  // ------------------------------------------------------------------ the menu
  function buildMenu() {
    const menu = document.createElement("aside");
    menu.className = "lh-menu";
    const groups = MENU.map(([label, items]) => {
      const links = items.map(([id, name]) => `<a href="/d/${id}?kiosk&theme=light" data-page="${id}">${icon(id)}<span>${name}</span></a>`);
      return (label ? `<h2>${label}</h2>` : "") + links.join("");
    });
    const other = (port, name, symbol) =>
      `<a href="http://${location.hostname}:${port}" target="_blank" rel="noopener">${icon(symbol)}<span>${name}</span></a>`;
    menu.innerHTML = `
      <div class="lh-brand">
        <svg viewBox="0 0 34 34" aria-hidden="true"><rect width="34" height="34" rx="10" fill="#016a71"/>
          <path d="M8 13.5c3-3 6-3 9 0s6 3 9 0M8 20.5c3-3 6-3 9 0s6 3 9 0" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round"/></svg>
        <div><b>Health Plan</b><span>Cost History</span></div>
      </div>
      <nav aria-label="Pages">${groups.join("")}</nav>
      <div class="lh-foot">
        <a class="lh-status" href="/d/overview?kiosk&theme=light" data-page-status><i></i><span>Checking …</span></a>
        <a href="/alerting/list" target="_blank" rel="noopener">${icon("bell")}<span>All alert rules</span></a>
        ${other(8080, "Schedule (Airflow)", "schedule")}
        ${other(8025, "Alert mail", "mail")}
        <a href="/dashboards" data-full>${icon("out")}<span>Open full Grafana</span></a>
        <p>All people and companies in here are invented.</p>
      </div>`;
    // Set the address at the last moment, so that it has the choices made on this page
    menu.addEventListener("pointerdown", refreshLinks);
    menu.addEventListener("focusin", refreshLinks);
    document.body.prepend(menu);  // first on the screen, so first for the keyboard too
    return menu;
  }

  function refreshLinks() {
    menu.querySelectorAll("[data-page]").forEach((link) => link.setAttribute("href", address(link.dataset.page)));
    menu.querySelector("[data-full]").setAttribute("href", location.pathname);
  }

  // ------------------------------------------------------------------ what needs attention
  // Grafana's own list of alerts is about rules, instances and labels. The one in our card says what is wrong and what
  // to do, and leads to the card that shows it.
  let attention = "";
  const boards = new Map();
  const plain = (text) => text.replace(/[&<>"]/g, (letter) => `&#${letter.charCodeAt(0)};`);

  /** A moment as people say it, as ago() in blocks.py does. */
  function ago(moment) {
    const seconds = (Date.now() - new Date(moment)) / 1000;
    if (seconds < 90) return "just now";
    if (seconds < 5400) return `${Math.round(seconds / 60)} minutes ago`;
    return seconds < 172800 ? `${Math.round(seconds / 3600)} hours ago` : `${Math.round(seconds / 86400)} days ago`;
  }

  /** Everything that is wrong now. An alert that can't be checked is bad news too: it would never tell us anything. */
  function whatIsWrong(rules) {
    // One alert of its own says that nothing can be checked. Then a line for each of the others would only hide it.
    const toldAlready = rules.some(({ uid, state }) => uid === "cannot-check" && state !== "inactive");
    return rules.flatMap(({ name, health, labels, annotations, alerts }) => {
      const urgent = labels?.severity === "critical";
      const on = (alerts ?? []).filter(({ state }) => !/^(Normal|Pending|Recovering)/.test(state));
      const checked = on.filter(({ state }) => state.startsWith("Alerting")).map(({ activeAt, annotations: notes }) => {
        const { summary = "", description = "", __dashboardUid__: page, __panelId__: card } = notes ?? {};
        const known = !summary.includes("[no value]");  // when there is no answer at all, there is no name to fill in either
        return { name, urgent, since: activeAt, page, card, note: `${known ? summary : ""} ${description}`.trim() };
      });
      // "Normal (Error, KeepLast)": the question got no answer, and the alert stayed as it was
      const unknown = health === "error" || on.length || (alerts ?? []).some(({ state }) => state.includes("Error"));
      if (checked.length || toldAlready || !unknown) return checked;
      const { __dashboardUid__: page, __panelId__: card } = annotations ?? {};
      return [{ name, unknown: true, page, card, note: "This can't be checked at the moment, so it may be true or not." }];
    }).sort((a, b) => Boolean(b.urgent) - Boolean(a.urgent) || new Date(b.since ?? 0) - new Date(a.since ?? 0));
  }

  async function addressOf({ page, card }) {
    if (!page) return "/alerting/list";
    if (!boards.has(page)) await getJson(`/api/dashboards/uid/${page}`).then((board) => boards.set(page, board.dashboard.panels), () => {});
    const title = boards.get(page)?.find(({ id }) => String(id) === card)?.title;
    return `/d/${page}?kiosk&theme=light${title ? `#${encodeURIComponent(title)}` : ""}`;
  }

  async function describe(wrong) {
    if (!wrong.length) return '<div class="lh-empty">No alert is on right now.</div>';
    const rows = await Promise.all(wrong.map(async (one) => {
      const [tone, word] = one.unknown ? ["idle", "Unknown"] : one.urgent ? ["bad", "Urgent"] : ["warn", "Look soon"];
      return `<li><div><strong><a href="${plain(await addressOf(one))}">${plain(one.name)}</a></strong><small>${plain(one.note)}</small></div>
        <div class="lh-side"><span class="lh-pill ${tone}">${word}</span>${one.since ? `<small>Began ${ago(one.since)}</small>` : ""}</div></li>`;
    }));
    return `<ul class="lh-list">${rows.join("")}</ul>`;
  }

  /** Puts the list into its card. Grafana builds the card when somebody scrolls to it, and can build it again. */
  function showAttention() {
    if (shown !== "overview" || !attention) return;
    const place = document.querySelector('[data-plugin-id="alertlist"] [data-testid="data-testid panel content"]');
    if (!place) return;
    let list = place.querySelector(":scope > .lh-alerts");
    if (!list) {
      list = document.createElement("div");
      list.className = "lh-alerts";
      place.append(list);
    }
    if (list.shows !== attention) list.innerHTML = list.shows = attention;
  }

  /** The pages of a narrow table are "1 … 3", also when the dots stand for a single page. Then that page can stand there. */
  function showMiddlePage() {
    document.querySelectorAll(".lh-page").forEach((button) => button.previousElementSibling?.matches("svg") || button.remove());
    for (const dots of shown ? document.querySelectorAll('section li > [data-testid="pagination-ellipsis-icon"]:only-child') : []) {
      const [before, after] = [dots.parentElement.previousElementSibling, dots.parentElement.nextElementSibling].map((item) => item?.querySelector("button"));
      const page = Number(before?.innerText) + 1;
      if (page + 1 !== Number(after?.innerText)) continue;
      const other = before.hasAttribute("aria-current") ? after : before;
      const step = before.hasAttribute("aria-current") ? "next page" : "previous page";
      const button = document.createElement("button");
      Object.assign(button, { type: "button", className: `${other.className} lh-page`, innerHTML: other.innerHTML });
      (button.querySelector("span") ?? button).textContent = page;
      button.addEventListener("click", () => dots.closest("ol").querySelector(`[aria-label="${step}"]`).click());
      dots.after(button);
    }
  }

  /** Good or bad, in one line of the menu, and the list on the page Overview. */
  async function refreshStatus() {
    if (!openPage() || document.hidden) return;
    const box = menu.querySelector(".lh-status");
    let state = "", text = "State unknown";
    try {
      const answer = await fetch("/api/prometheus/grafana/api/v1/rules");
      if (answer.ok) {
        const rules = (await answer.json()).data.groups.flatMap((group) => group.rules);
        const wrong = whatIsWrong(rules);
        state = wrong.length || !rules.length ? "bad" : "good";
        text = !rules.length ? "No alerts are set up" : !wrong.length ? "No alerts" : wrong.length === 1 ? "1 thing needs attention" : `${wrong.length} things need attention`;
        attention = rules.length ? await describe(wrong) : '<div class="lh-empty">No alerts are set up, so nobody would be told.</div>';
      }
    } catch { /* Grafana is restarting; the next try is a minute away */ }
    if (!state) attention = '<div class="lh-empty">Grafana doesn\'t answer, so we don\'t know. The next try is in a minute.</div>';
    showAttention();
    box.href = `/d/overview?kiosk&theme=light${state === "bad" ? "#Needs%20attention" : ""}`;
    box.className = `lh-status ${state}`;
    box.lastElementChild.textContent = text;
  }

  let menu;
  let shown = null;
  let company = "";
  /** On a phone the menu is a row that is wider than the screen. The open page should be in sight. */
  function showCurrent() {
    const current = menu.querySelector("[aria-current]");
    if (current) menu.scrollLeft = current.offsetLeft - (menu.clientWidth - current.offsetWidth) / 2;
  }
  /** Called whenever the address changes: Grafana moves between pages without loading a new one. */
  function follow(moved, hash = "") {
    const page = openPage();
    root.classList.toggle("lh-one", page !== "" && new URLSearchParams(location.search).has("viewPanel"));
    if (tools) tools.classList.remove("on");
    if (page && hash) jump(decodeURIComponent(hash.slice(1)));
    // Without this a new page, or the same page about one company, starts as far down as the last one was
    const before = company;
    company = new URLSearchParams(location.search).get("var-company") ?? "$__all";
    if (moved && !hash && (page !== shown || company !== before)) scrollTo(0, 0);
    if (page === shown) return;
    shown = page;
    root.classList.toggle("lh", page !== "");
    if (!page) return;
    if (!menu) {
      menu = buildMenu();
      new ResizeObserver(showCurrent).observe(menu.querySelector("nav"));  // it gets wider when the font arrives
      buildTools();
      new MutationObserver(() => { showAttention(); showMiddlePage(); }).observe(document.body, { childList: true, subtree: true });
    }
    menu.querySelectorAll("[data-page]").forEach((link) => {
      if (link.dataset.page === page) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    showCurrent();
    refreshStatus();
  }

  // The light: each card gets the pointer's place inside it, at most once per frame
  const CARDS = 'section[data-testid^="data-testid Panel header"], .lh-menu';
  let waiting = false;
  document.addEventListener("pointermove", (event) => {
    if (waiting || !shown || event.pointerType === "touch") return;
    waiting = true;
    requestAnimationFrame(() => {
      waiting = false;
      const card = event.target instanceof Element ? event.target.closest(CARDS) : null;
      if (!card) return;
      const box = card.getBoundingClientRect();
      card.style.setProperty("--lg-x", `${event.clientX - box.left}px`);
      card.style.setProperty("--lg-y", `${event.clientY - box.top}px`);
    });
  }, { passive: true });

  for (const name of ["pushState", "replaceState"]) {
    const original = history[name];
    history[name] = function (...args) {
      const result = original.apply(this, args);
      const hash = args[2] ? new URL(args[2], location.href).hash : "";
      follow(name === "pushState", name === "pushState" ? hash : "");
      return result;
    };
  }
  addEventListener("popstate", () => follow(false));
  document.addEventListener("visibilitychange", refreshStatus);
  setInterval(refreshStatus, 60_000);
  follow(false, location.hash);
})();
