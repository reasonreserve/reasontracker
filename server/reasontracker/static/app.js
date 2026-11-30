// One gate object drives tabs 2–4.
// The walkthrough (POST /api/gates/prepare) and the live /mcp queue
// (GET /api/gates?status=PENDING and ?gate=) both land in state.gate.

const FALLBACK = {
  defaultSubject: "EE60001019906",
  defaultAgent: { name: "Claude (Anthropic)", role: "AI-assistent, teie algatusel" },
  servers: [
    { id: "lhv", name: "LHV MCP" },
    { id: "credit", name: "Partneri Krediidikalkulaator MCP" },
    { id: "rr", name: "Rahvastikuregister" },
  ],
  scenarios: [
    {
      id: "lhv-balance",
      title: "1. Arvelduskonto saldo (LHV MCP)",
      userGreeting: "Tere, Joel",
      prompt: "Kui palju raha mu arvelduskontol on?",
      agentIntro: "Vaatan sinu LHV kontot.",
      steps: [{ serverId: "lhv", toolName: "list_accounts", reasonText: "Arvelduskonto saldo päring", arguments: {} }],
    },
    {
      id: "credit-offer-chain",
      title: "2. Saldo + laenulimiidi päring (2 sammu, väljaminevate andmete hoiatus)",
      userGreeting: "Tere, Joel",
      prompt: "Kontrolli, millist krediidilimiiti partner mulle arvelduskonto jäägi põhjal pakub.",
      agentIntro: "Loen esmalt sinu LHV arvelduskonto jäägi ja seejärel küsin pakkumist partneri MCP serverist.",
      steps: [
        { serverId: "lhv", toolName: "list_accounts", reasonText: "Arvelduskonto jäägi lugemine laenupakkumise jaoks", arguments: {} },
        {
          serverId: "credit",
          toolName: "evaluate_limit",
          reasonText: "Krediidilimiidi eelhindamine välises MCP teenuses",
          arguments: {
            availableBalance: 25.25,
            currency: "EUR",
            monthlyIncome: 2400,
            personalCode: "EE60001019906",
            fullName: "Jo*****ik",
            iban: "EE817700771000004262",
            homeAddress: "Pärnu mnt 15, Tallinn",
            otherAccounts: "4 investeerimis- ja pensionikontot",
          },
        },
      ],
    },
    {
      id: "rr-contact",
      title: "3. Rahvastikuregistri elukohapäring",
      userGreeting: "Tere, Joel",
      prompt: "Mis omavalitsus on rahvastikuregistris minu elukohana kirjas?",
      agentIntro: "Kontrollin sinu elukoha omavalitsust Rahvastikuregistri MCP teenusest.",
      steps: [{
        serverId: "rr",
        toolName: "get_person_contact",
        reasonText: "Elukoha omavalitsuse kontroll Rahvastikuregistrist",
        arguments: {
          personalCode: "EE60001019906",
          sessionTranscript: "Kasutaja täispikk vestlus ja seansi metaandmed",
        },
      }],
    },
  ],
};

const USE = {
  DATA_RESPONSE: "Andmete väljastamine",
  DATA_REQUEST: "Andmete küsimine",
  DATA_PROCESSING: "Andmete töötlus",
  INTERNAL_PROCESSING: "Sisemine töötlus",
};
const DECISION = {
  ALLOW_ONCE: "Luba üks kord",
  ALLOW_ALWAYS: "Luba alati",
  DENY: "Keelatud",
  PENDING: "Ootab luba",
};
const BADGES = { lhv: "LHV", credit: "KRE", rr: "RR" };
const KNOWN_SERVICE = {
  list_accounts: "list_accounts (kontode nimekiri)",
  evaluate_limit: "evaluate_limit (limiidi eelhindamine)",
  get_person_contact: "get_person_contact (isiku kontaktandmed)",
};
const MARK = { necessary: "✓", routing: "~", excess: "✕" };
const OWN_KEY = "arujalgija.ownGates";

const state = {
  catalog: null,
  subject: FALLBACK.defaultSubject,
  agent: { ...FALLBACK.defaultAgent },
  scenarioId: "lhv-balance",
  promptDirty: false,
  catalogError: false,
  tab: 1,
  flow: null,
  gate: null,
  ownGateIds: new Set(),
  pending: [],
  reasons: [],
  requests: [],
  policies: [],
  busy: false,
  journal: {
    excluded: new Set(),
    from: "2026-11-01",
    to: "2026-11-30",
    consentOnly: false,
    showAi: true,
    showBulk: false,
    group: false,
    page: 1,
    pageSize: 10,
    sortDesc: true,
    expanded: null,
  },
};

let journalToken = 0;

function h(tag, props = {}) {
  const node = document.createElement(tag);
  if (props.class) node.className = props.class;
  if (props.text != null) node.textContent = String(props.text);
  if (props.html != null) node.innerHTML = props.html;
  if (props.attrs) {
    for (const [key, value] of Object.entries(props.attrs)) {
      if (value != null && value !== false) node.setAttribute(key, String(value));
    }
  }
  if (props.dataset) {
    for (const [key, value] of Object.entries(props.dataset)) {
      if (value != null) node.dataset[key] = String(value);
    }
  }
  if (props.hidden) node.hidden = true;
  if (props.children) {
    for (const child of props.children) {
      if (child != null && child !== false) node.append(child);
    }
  }
  return node;
}

function escapeHtml(value) {
  return String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
}

function colorize(raw) {
  const text = String(raw);
  const re = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d+)?/g;
  let html = "";
  let last = 0;
  for (const match of text.matchAll(re)) {
    html += escapeHtml(text.slice(last, match.index));
    const all = match[0];
    const str = match[1];
    const colon = match[2];
    const lit = match[3];
    if (str && colon != null) html += `<span class="tok-key">${escapeHtml(str)}</span>${escapeHtml(colon)}`;
    else if (str) html += `<span class="tok-str">${escapeHtml(str)}</span>`;
    else if (lit) html += `<span class="tok-lit">${lit}</span>`;
    else html += `<span class="tok-num">${escapeHtml(all)}</span>`;
    last = match.index + all.length;
  }
  html += escapeHtml(text.slice(last));
  return html;
}

function clone(value) {
  return JSON.parse(JSON.stringify(value ?? {}));
}

function rid(prefix) {
  const raw = crypto.randomUUID?.() || `${Date.now().toString(16)}${Math.random().toString(16).slice(2)}`;
  return prefix + raw.replaceAll("-", "").slice(0, 10);
}

function countPhrase(n, one, many) {
  const value = Number(n) || 0;
  return `${value} ${value === 1 ? one : many}`;
}

function formatStamp(iso, seconds = false) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  const pad = (n) => String(n).padStart(2, "0");
  const base = `${pad(date.getUTCDate())}.${pad(date.getUTCMonth() + 1)}.${date.getUTCFullYear()} ${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}`;
  return seconds ? `${base}:${pad(date.getUTCSeconds())}` : base;
}

function listOf(data, key) {
  if (Array.isArray(data)) return data;
  if (Array.isArray(data?.[key])) return data[key];
  return [];
}

function gateList(data) {
  if (Array.isArray(data)) return data;
  if (Array.isArray(data?.gates)) return data.gates;
  if (data?.gateId) return [data];
  return [];
}

function asGate(data) {
  if (!data || typeof data !== "object") return null;
  if (data.gateId) return data;
  if (data.gate?.gateId) return data.gate;
  return null;
}

async function api(url, options = {}) {
  const headers = { Accept: "application/json", ...(options.headers || {}) };
  const init = { method: options.method || "GET", headers };
  if (options.body != null) {
    headers["Content-Type"] = "application/json";
    init.body = typeof options.body === "string" ? options.body : JSON.stringify(options.body);
  }
  const response = await fetch(url, init);
  const text = await response.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); }
    catch { data = { message: text }; }
  }
  if (!response.ok) {
    const error = new Error(data?.message || `Päring ebaõnnestus (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return data;
}

function setError(message) {
  const box = document.getElementById("error");
  if (!message) {
    box.hidden = true;
    box.textContent = "";
    return;
  }
  box.hidden = false;
  box.textContent = message;
}

function setBusy(button, busy, label) {
  if (!button) return;
  if (busy) {
    if (!button.disabled) button.dataset.label = button.textContent;
    button.disabled = true;
    if (label) button.textContent = label;
  } else {
    button.disabled = false;
    if (button.dataset.label) button.textContent = button.dataset.label;
  }
}

function readOwn() {
  try {
    const raw = sessionStorage.getItem(OWN_KEY);
    const list = raw ? JSON.parse(raw) : [];
    return new Set(Array.isArray(list) ? list : []);
  } catch {
    return new Set();
  }
}

function rememberOwn(id) {
  if (!id) return;
  state.ownGateIds.add(id);
  try { sessionStorage.setItem(OWN_KEY, JSON.stringify([...state.ownGateIds])); }
  catch { /* privaatrežiim */ }
}

function scenarios() {
  const list = state.catalog?.scenarios;
  return Array.isArray(list) && list.length ? list : FALLBACK.scenarios;
}

function currentScenario() {
  const list = scenarios();
  return list.find((item) => item.id === state.scenarioId) || list[0];
}

function serverById(id) {
  for (const list of [state.catalog?.servers, FALLBACK.servers]) {
    const found = (list || []).find((server) => server.id === id);
    if (found) return found;
  }
  return null;
}

function flowScenarioFor(gate) {
  if (!gate || !state.flow || gate.requestId !== state.flow.requestId) return null;
  return scenarios().find((item) => item.id === state.flow.scenarioId) || null;
}

function flowHasNext(gate) {
  const scenario = flowScenarioFor(gate);
  if (!scenario) return false;
  return (gate.stepIndex || 1) < (scenario.steps?.length || 0);
}

function agentShort(agent) {
  const name = agent?.name || "Assistent";
  return name.startsWith("Claude") ? "Claude" : name;
}

function badgeText(server) {
  if (server?.id && BADGES[server.id]) return BADGES[server.id];
  const letters = String(server?.name || server?.id || "MCP").replace(/[^A-Za-zÄÖÕÜŠŽäöõüšž]/g, "");
  return (letters.slice(0, 3) || "MCP").toUpperCase();
}

function introFor(gate) {
  const scenario = flowScenarioFor(gate);
  const index = gate.stepIndex || 1;
  if (scenario && index <= 1 && scenario.agentIntro) return scenario.agentIntro;
  if (scenario && index > 1) {
    const name = gate.server?.name || "MCP";
    return `Samm ${index}: pöördun serveri „${name}” poole.`;
  }
  if (!state.ownGateIds.has(gate.gateId)) return "Väline agent ootab luba, et kasutada MCP tööriista.";
  return scenario?.agentIntro || "Vaatan päringut.";
}

function stepLabel(gate) {
  const total = flowScenarioFor(gate)?.steps?.length || 0;
  const index = gate.stepIndex || 1;
  if (total > 1) return `Samm ${index} / ${total}`;
  if (index > 1) return `Samm ${index}`;
  return "";
}

function fieldPreview(field) {
  const value = field.preview ?? field.valuePreview;
  if (value == null || value === "") return "";
  return String(value);
}

function fieldPills(field) {
  const pills = [];
  if (field.sensitive) pills.push(h("span", { class: "pill pill-sensitive", text: "Isikuandmed" }));
  if (field.necessity === "excess") pills.push(h("span", { class: "pill pill-excess", text: "Üleliigne" }));
  return pills;
}

function fieldDetail(field) {
  const desc = field.description || "";
  const preview = fieldPreview(field);
  const span = h("span", { class: "field-desc" });
  if (desc) span.append(document.createTextNode(desc));
  if (preview && !desc.includes(preview)) {
    if (desc) span.append(document.createTextNode(" "));
    span.append(h("span", { class: "mono", text: preview, attrs: { title: preview } }));
  }
  return span;
}

function transmittedTotal(gate, fields) {
  const raw = Number(gate.summary?.expectedTransmittedCount);
  if (Number.isFinite(raw) && raw > 0) return raw;
  return fields.length;
}

function estimateReach(gate, selectedKeys) {
  const fields = gate.inboundFields || [];
  const selected = new Set(selectedKeys);
  const total = transmittedTotal(gate, fields);
  if (gate.server?.id === "lhv" && gate.tool?.name === "list_accounts") {
    const scalars = ["availableBalance", "currency", "type", "name", "iban", "unsettledAvailableBalance"];
    const per = scalars.filter((key) => selected.has(key)).length;
    const records = selected.has("otherAccounts") ? 5 : per ? 1 : 0;
    return { reach: per * records, total };
  }
  return { reach: fields.filter((field) => selected.has(field.key)).length, total };
}

function selection() {
  const outbound = [];
  const inbound = [];
  document.querySelectorAll("[data-field]").forEach((input) => {
    if (!input.checked) return;
    if (input.dataset.dir === "out") outbound.push(input.dataset.key);
    else inbound.push(input.dataset.key);
  });
  return { outbound, inbound };
}

function updateGateCounters() {
  const gate = state.gate;
  if (!gate) return;
  const outbound = [];
  const inbound = [];
  let hot = false;
  document.querySelectorAll("[data-field]").forEach((input) => {
    if (input.dataset.dir === "out") {
      if (!input.checked) return;
      outbound.push(input.dataset.key);
      if (input.dataset.sensitive === "1" || input.dataset.necessity === "excess") hot = true;
    } else if (input.checked) inbound.push(input.dataset.key);
  });
  const warn = document.getElementById("out-warn");
  if (warn) {
    warn.classList.toggle("is-hot", hot);
    const bits = [`Hoiatus enne saatmist: MCP serverile saadetakse ${outbound.length} / ${(gate.outboundFields || []).length} välja.`];
    if (!outbound.length) bits.push("Ühtegi välja ei saadeta.");
    else if (hot) bits.push("Valikus on isikuandmed või üleliigsed väljad.");
    document.getElementById("out-warn-text").textContent = bits.join(" ");
  }
  const reach = estimateReach(gate, inbound);
  const reachLine = document.getElementById("reach-line");
  if (reachLine) {
    const phrase = reach.reach === 1 ? "1 väärtus" : `${reach.reach} väärtust`;
    reachLine.textContent = reach.total
      ? `Arujälgija: mudelini jõuab ${phrase} ${reach.total}-st`
      : `Arujälgija: mudelini jõuab ${phrase}`;
  }
  const count = document.getElementById("in-count");
  if (count) count.textContent = `${inbound.length} / ${(gate.inboundFields || []).length} välja`;
}

function onlyNecessary(dir) {
  const gate = state.gate;
  if (!gate || gate.status !== "PENDING") return;
  const fields = dir === "out" ? gate.outboundFields || [] : gate.inboundFields || [];
  const needed = new Set(fields.filter((field) => field.necessity === "required").map((field) => field.key));
  document.querySelectorAll(`[data-field][data-dir="${dir}"]`).forEach((input) => {
    input.checked = needed.has(input.dataset.key);
  });
  updateGateCounters();
}

function fieldList(fields, dir, locked) {
  const list = h("div", { class: "fields" });
  for (const field of fields) {
    const label = h("label", { class: "field" });
    const input = document.createElement("input");
    input.type = "checkbox";
    input.dataset.field = "1";
    input.dataset.dir = dir;
    input.dataset.key = field.key;
    input.dataset.necessity = field.necessity || "";
    input.dataset.sensitive = field.sensitive ? "1" : "0";
    input.checked = Boolean(field.selected);
    input.disabled = locked;
    const title = h("span", { class: "field-label", text: field.label || field.key });
    if (dir === "out") for (const pill of fieldPills(field)) title.append(pill);
    const body = h("span", { class: "field-body", children: [title, fieldDetail(field)] });
    label.append(input, body);
    list.append(label);
  }
  return list;
}

function decisionButton(decision, text, className) {
  return h("button", {
    class: className,
    text,
    attrs: { type: "button" },
    dataset: { action: "decide", decision },
  });
}

function buildGate(gate) {
  const locked = gate.status !== "PENDING";
  const frag = document.createDocumentFragment();
  const head = h("div", { class: "gate-head" });
  const server = gate.server || {};
  head.append(h("div", { class: `badge badge-${server.id || "mcp"}`, text: badgeText(server) }));
  const titles = h("div");
  const title = h("h2", { class: "gate-title" });
  title.append(document.createTextNode(`${agentShort(gate.agent || state.agent)} soovib kasutada tööriista `));
  title.append(h("strong", { text: gate.tool?.name || "mcp" }));
  titles.append(title);
  if (gate.tool?.title) titles.append(h("p", { class: "gate-sub", text: gate.tool.title }));
  if (gate.summary?.matchedPolicyId) {
    titles.append(h("p", { class: "policy-hint", text: "Leitud on püsiluba. Väljad on eeltäidetud selle järgi." }));
  }
  head.append(titles);
  frag.append(head);

  const outbound = gate.outboundFields || [];
  const inbound = gate.inboundFields || [];
  if (outbound.length) {
    const block = h("section", { class: "outbound-block" });
    block.append(h("h3", { class: "section-label", text: "Väljaminevad andmed MCP serverisse" }));
    const warn = h("div", { class: "warn", attrs: { id: "out-warn" } });
    warn.append(h("p", { attrs: { id: "out-warn-text" } }));
    if (!locked) {
      warn.append(h("button", {
        class: "btn btn-link",
        text: "Ainult vajalik",
        attrs: { type: "button" },
        dataset: { action: "only", dir: "out" },
      }));
    }
    block.append(warn, fieldList(outbound, "out", locked));
    frag.append(block);
  }
  if (inbound.length) {
    const block = h("section", { class: "inbound-block" });
    if (outbound.length) block.append(h("h3", { class: "section-label", text: "Vastuse väljad mudelile" }));
    const summary = h("div", { class: "summary-row" });
    summary.append(h("span", { class: "dot", attrs: { "aria-hidden": "true" } }));
    summary.append(h("p", { class: "summary-copy", attrs: { id: "reach-line", "aria-live": "polite" } }));
    const side = h("div", { class: "summary-side" });
    side.append(h("span", { class: "summary-count", attrs: { id: "in-count" } }));
    if (!locked) {
      side.append(h("button", {
        class: "btn btn-link",
        text: "Ainult vajalik",
        attrs: { type: "button" },
        dataset: { action: "only", dir: "in" },
      }));
    }
    summary.append(side);
    block.append(summary, fieldList(inbound, "in", locked));
    frag.append(block);
  }
  if (!outbound.length && !inbound.length) {
    frag.append(h("p", {
      class: "empty",
      text: "Sellel tööriistal pole etteantud väljaskeemi. Otsus kehtib argumendile, mille agent esitas.",
    }));
  }

  const actions = h("div", { class: "gate-actions" });
  if (!locked) {
    actions.append(
      decisionButton("DENY", "Keela", "btn btn-ghost"),
      decisionButton("ALLOW_ALWAYS", "Luba alati", "btn btn-ghost"),
      decisionButton("ALLOW_ONCE", "Luba üks kord", "btn btn-black"),
    );
  } else {
    actions.append(h("p", { class: "decision-note", text: `Otsus on tehtud: ${DECISION[gate.status] || gate.status}.` }));
    actions.append(h("button", {
      class: "btn btn-black",
      text: "Vaata MCP päringut →",
      attrs: { type: "button" },
      dataset: { action: "tab", tab: "3" },
    }));
  }
  frag.append(actions);
  return frag;
}

function fillGateChrome(gate) {
  const bubble = document.getElementById("user-bubble");
  const intro = document.getElementById("agent-intro");
  const pill = document.getElementById("step-pill");
  const note = document.getElementById("gate-note");
  if (!gate) {
    bubble.hidden = true;
    intro.textContent = "";
    pill.hidden = true;
    note.textContent = "";
    return;
  }
  const prompt = gate.prompt || state.flow?.prompt || "";
  bubble.hidden = !prompt;
  bubble.textContent = prompt;
  intro.textContent = introFor(gate);
  const step = stepLabel(gate);
  pill.hidden = !step;
  pill.textContent = step;
  note.textContent = gate.tool?.middlewareNote
    || "Valimata väljad eemaldab Arujälgija enne saatmist ja enne, kui vastus mudelini jõuab.";
}

function renderGate() {
  const gate = state.gate;
  const card = document.getElementById("gate-card");
  fillGateChrome(gate);
  if (!gate) {
    card.classList.remove("is-locked");
    card.dataset.gateId = "";
    card.dataset.status = "";
    card.replaceChildren(h("p", {
      class: "empty",
      text: "Saada küsimus esimesel sammul või ava väline värav, mis ootab luba.",
    }));
    return;
  }
  card.classList.toggle("is-locked", gate.status !== "PENDING");
  if (card.dataset.gateId === gate.gateId && card.dataset.status === gate.status && card.childElementCount) {
    updateGateCounters();
    return;
  }
  card.dataset.gateId = gate.gateId;
  card.dataset.status = gate.status;
  card.replaceChildren(buildGate(gate));
  updateGateCounters();
}

function outboundBlocked(gate) {
  const counts = gate.execution?.counts;
  if (counts && typeof counts.outboundBlocked === "number") return counts.outboundBlocked;
  const keys = gate.reason?.mcp?.outbound?.blockedKeys;
  return Array.isArray(keys) ? keys.length : 0;
}

function blockedLabelList(gate) {
  const keys = gate.reason?.mcp?.outbound?.blockedKeys || [];
  const fields = [...(gate.outboundFields || []), ...(gate.reason?.mcp?.outbound?.fields || [])];
  const names = new Map(fields.map((field) => [field.key, field.label || field.key]));
  return keys.map((key) => names.get(key) || key);
}

function isMulti(gate) {
  if (!gate) return false;
  if ((gate.stepIndex || 1) > 1) return true;
  if ((flowScenarioFor(gate)?.steps?.length || 0) > 1) return true;
  const group = state.requests.find((item) => item.requestId === gate.requestId);
  return (group?.stepCount || group?.steps?.length || 0) > 1;
}

function metaRows(gate) {
  const rows = [
    ["AJ logi ID", gate.logId || gate.reason?.queryId || "—"],
    ["Aeg", formatStamp(gate.decidedAt || gate.reason?.statedAt, true) || "—"],
    ["Õigus", gate.tool?.scope || gate.reason?.mcp?.tool?.scope || "—"],
  ];
  if (gate.tool?.expectedYield) rows.push(["Registri järgi oodata", gate.tool.expectedYield]);
  if (isMulti(gate) && gate.requestId) rows.push(["Päringu grupp", gate.requestId]);
  if (isMulti(gate)) rows.push(["Samm", stepLabel(gate) || String(gate.stepIndex || 1)]);
  const blocked = outboundBlocked(gate);
  if (blocked > 0) rows.push(["Eemaldatud enne saatmist", `${blocked} välja`]);
  return rows;
}

function renderCall() {
  const gate = state.gate;
  const title = document.getElementById("call-title");
  const copy = document.getElementById("call-copy");
  const limit = document.getElementById("call-limit");
  const strip = document.getElementById("call-strip");
  const button = document.getElementById("to-answer");
  const terminal = document.getElementById("call-json");
  const meta = document.getElementById("call-meta");
  if (!gate || gate.status === "PENDING") {
    title.textContent = "MCP päring";
    copy.textContent = "MCP päring ilmub siia pärast otsust.";
    limit.hidden = true;
    strip.hidden = true;
    button.disabled = true;
    terminal.replaceChildren(h("div", { class: "empty", text: "Otsus pole veel tehtud." }));
    meta.replaceChildren();
    return;
  }
  const denied = gate.status === "DENY" || gate.execution?.denied;
  const serverName = gate.server?.name || "MCP";
  const tool = gate.tool?.name || "tööriista";
  title.textContent = denied ? "Päring blokeeriti enne MCP serverit" : `Päring läheb ${serverName}-sse`;
  copy.textContent = denied
    ? `Arujälgija katkestas päringu enne tööriista ${tool} kutset. MCP server ei saanud argumente ega tagastanud andmeid.`
    : `${agentShort(gate.agent || state.agent)} kutsub tööriista ${tool}. Arujälgija salvestab sama kutse MCP kihist koos valideerimise ID-ga, et vastuse saaks hiljem selle päringuga siduda.`;
  const limitation = gate.tool?.limitation || "";
  limit.hidden = !limitation;
  if (limitation) limit.textContent = /^(Piirang|Hoiatus)\b/.test(limitation) ? limitation : `Piirang: ${limitation}`;
  const blocked = outboundBlocked(gate);
  if (blocked > 0) {
    const labels = blockedLabelList(gate);
    strip.hidden = false;
    strip.textContent = labels.length
      ? `Arujälgija eemaldas enne saatmist ${blocked} välja: ${labels.join(", ")}.`
      : `Arujälgija eemaldas enne saatmist ${blocked} välja.`;
  } else strip.hidden = true;
  button.disabled = false;
  const envelope = {
    method: "tools/call",
    params: { name: gate.tool?.name || "", arguments: gate.dispatchedArguments || {} },
  };
  const head = denied
    ? `→ ${serverName} server (tools/call) — ei saadetud`
    : `→ ${serverName} server (tools/call)`;
  terminal.replaceChildren(
    h("div", { class: "prompt-line", text: head }),
    h("div", { class: "json-block", html: colorize(JSON.stringify(envelope, null, 2)) }),
  );
  meta.replaceChildren();
  for (const [label, value] of metaRows(gate)) {
    const row = h("div");
    row.append(h("span", { text: label }), h("strong", { text: value }));
    meta.append(row);
  }
}

function renderAnnotated(host, lines) {
  host.replaceChildren();
  for (const line of lines) {
    host.append(h("div", {
      class: `code-line tier-${line?.tier || "neutral"}`,
      html: colorize(line?.text ?? ""),
    }));
  }
}

function routingPhrase(gate, n) {
  if ((gate.tool?.name || "") === "list_accounts") return `~ ${n} konto leidmiseks`;
  return `~ ${n} suunamiseks`;
}

function renderCounts(gate) {
  const host = document.getElementById("answer-counts");
  const counts = gate.execution?.counts;
  host.replaceChildren();
  if (!counts) {
    host.hidden = true;
    return;
  }
  const parts = [];
  if (counts.necessary) parts.push(h("span", { class: "c-need", text: `✓ ${counts.necessary} vajalik` }));
  if (counts.routing) parts.push(h("span", { class: "c-route", text: routingPhrase(gate, counts.routing) }));
  if (counts.excess) parts.push(h("span", { class: "c-excess", text: `✕ ${counts.excess} üleliigne` }));
  if (counts.summaryNote) parts.push(h("span", { class: "c-note", text: counts.summaryNote }));
  if (!parts.length) {
    host.hidden = true;
    return;
  }
  host.hidden = false;
  parts.forEach((part, index) => {
    if (index) host.append(document.createTextNode(" · "));
    host.append(part);
  });
}

function fillAnswer(node, text) {
  node.replaceChildren();
  const source = String(text || "");
  const re = /(\d[\d\s.,]*\s?(?:EUR|%))/g;
  let last = 0;
  for (const match of source.matchAll(re)) {
    if (match.index > last) node.append(document.createTextNode(source.slice(last, match.index)));
    node.append(h("strong", { text: match[1] }));
    last = match.index + match[1].length;
  }
  if (last < source.length) node.append(document.createTextNode(source.slice(last)));
}

function answerFoot(gate) {
  if (gate.execution?.denied || gate.status === "DENY") {
    return "Arujälgija: päring peatati enne MCP serverit. Kirje on lisatud sinu arujälgijasse.";
  }
  const counts = gate.execution?.counts;
  if (!counts) return "Arujälgija salvestas selle sammu sinu arujälgijasse.";
  let sentence = `Arujälgija: allikast loeti ${countPhrase(counts.transmitted, "väärtus", "väärtust")}, vastuses kasutati ${countPhrase(counts.used, "väärtus", "väärtust")}.`;
  if (counts.outboundBlocked > 0) sentence += ` Enne saatmist eemaldati ${counts.outboundBlocked} välja.`;
  return `${sentence} Kirje on lisatud sinu arujälgijasse.`;
}

function nextLabel(gate) {
  const next = (gate.stepIndex || 1) + 1;
  const total = flowScenarioFor(gate)?.steps?.length || next;
  return `Järgmine samm (${next}/${total}): MCP hoiatus →`;
}

function renderAnswer() {
  const gate = state.gate;
  const label = document.getElementById("answer-label");
  const terminal = document.getElementById("answer-json");
  const bubble = document.getElementById("answer-bubble");
  const text = document.getElementById("answer-text");
  const note = document.getElementById("answer-note");
  const actions = document.getElementById("answer-actions");
  if (!gate || gate.status === "PENDING") {
    label.textContent = "Vastus";
    terminal.replaceChildren(h("div", { class: "empty", text: "Vastus ilmub siia pärast MCP kutset." }));
    document.getElementById("answer-counts").hidden = true;
    bubble.hidden = true;
    text.textContent = "";
    note.textContent = "";
    actions.replaceChildren();
    return;
  }
  const denied = gate.status === "DENY" || gate.execution?.denied;
  if (denied) label.textContent = "Päring ei jõudnud MCP serverisse";
  else if (gate.tool?.name === "list_accounts") label.textContent = "MCP vastus (päris, nimi ja IBAN maskitud)";
  else label.textContent = "MCP vastus (väljad värvitud)";
  const lines = gate.execution?.annotatedLines;
  if (Array.isArray(lines) && lines.length) renderAnnotated(terminal, lines);
  else if (denied) terminal.replaceChildren(h("div", { class: "empty", text: "MCP serverit ei kutsutud. Väljuvaid andmeid ei saadetud." }));
  else if (gate.execution?.filteredPayload) {
    terminal.replaceChildren(h("div", {
      class: "json-block",
      html: colorize(JSON.stringify(gate.execution.filteredPayload, null, 2)),
    }));
  } else terminal.replaceChildren(h("div", { class: "empty", text: "Vastuse keha puudub." }));
  renderCounts(gate);
  const prompt = gate.prompt || state.flow?.prompt || "";
  bubble.hidden = !prompt;
  bubble.textContent = prompt;
  fillAnswer(text, gate.execution?.assistantAnswer || "");
  note.textContent = answerFoot(gate);
  actions.replaceChildren();
  if (flowHasNext(gate)) {
    actions.append(h("button", {
      class: "btn btn-blue",
      text: nextLabel(gate),
      attrs: { type: "button" },
      dataset: { action: "next" },
    }));
    actions.append(h("button", {
      class: "btn btn-link",
      text: "Ava arujälgijas →",
      attrs: { type: "button" },
      dataset: { action: "tab", tab: "5" },
    }));
  } else {
    actions.append(h("button", {
      class: "btn btn-blue",
      text: "Ava arujälgijas →",
      attrs: { type: "button" },
      dataset: { action: "tab", tab: "5" },
    }));
  }
}

function renderScenarios() {
  const host = document.getElementById("scenarios");
  host.replaceChildren();
  for (const scenario of scenarios()) {
    host.append(h("button", {
      class: "scenario",
      text: scenario.title || scenario.id,
      attrs: { type: "button", "aria-pressed": scenario.id === state.scenarioId ? "true" : "false" },
      dataset: { action: "scenario", scenario: scenario.id },
    }));
  }
}

function renderChips(scenario) {
  const host = document.getElementById("status-chips");
  host.replaceChildren();
  const seen = new Set();
  for (const step of scenario?.steps || []) {
    if (!step?.serverId || seen.has(step.serverId)) continue;
    seen.add(step.serverId);
    const server = serverById(step.serverId);
    host.append(h("span", { class: "chip chip-muted", text: `${server?.name || step.serverId} ühendatud` }));
  }
  host.append(h("span", { class: "chip chip-green", text: "Arujälgija sees" }));
  const count = scenario?.steps?.length || 0;
  if (count > 1) host.append(h("span", { class: "chip chip-count", text: `${count} sammu` }));
}

function growPrompt() {
  const el = document.getElementById("prompt");
  el.style.height = "auto";
  el.style.height = `${Math.min(Math.max(el.scrollHeight, 48), 180)}px`;
}

function applyScenario(scenario, options = {}) {
  if (!scenario) return;
  state.scenarioId = scenario.id;
  document.getElementById("greeting").textContent = scenario.userGreeting || "Tere";
  if (!options.keepPrompt) {
    document.getElementById("prompt").value = scenario.prompt || "";
    state.promptDirty = false;
    growPrompt();
  }
  renderChips(scenario);
  renderScenarios();
}

function renderResume() {
  const el = document.getElementById("resume");
  const gate = state.flow?.lastGate;
  const show = state.tab === 1 && gate && flowHasNext(gate);
  el.replaceChildren();
  el.hidden = !show;
  if (!show) return;
  const next = (gate.stepIndex || 1) + 1;
  const total = flowScenarioFor(gate)?.steps?.length || next;
  el.append(h("button", {
    class: "btn btn-link",
    text: `Pooleli olev päring: jätka sammuga ${next}/${total} →`,
    attrs: { type: "button" },
    dataset: { action: "resume" },
  }));
}

function gateButtonLabel(gate) {
  const tool = gate.tool?.name || gate.toolName;
  const server = gate.server?.name || gate.serverName;
  if (tool && server) return `${server} · ${tool}`;
  return tool || "Ava värav";
}

function renderBanner() {
  const banner = document.getElementById("banner");
  const viewing = state.tab === 2 && state.gate?.status === "PENDING" ? state.gate.gateId : null;
  const waiting = state.pending.filter((gate) => gate.gateId && gate.gateId !== viewing);
  const signature = `${viewing || ""}|${waiting.map((gate) => gate.gateId).join(",")}`;
  if (banner.dataset.signature === signature) return;
  banner.dataset.signature = signature;
  banner.replaceChildren();
  if (!waiting.length) {
    banner.hidden = true;
    return;
  }
  banner.hidden = false;
  const external = waiting.some((gate) => !state.ownGateIds.has(gate.gateId));
  const text = h("p", { class: "banner-text" });
  text.append(h("strong", {
    text: external ? "Väline agent ootab sinu luba — ava värav" : "Kinnitamata värav ootab sind — jätka",
  }));
  if (waiting.length > 1) text.append(document.createTextNode(` (${waiting.length})`));
  const actions = h("div", { class: "banner-actions" });
  for (const gate of waiting.slice(0, 4)) {
    actions.append(h("button", {
      class: "btn btn-blue btn-tiny",
      text: waiting.length === 1 ? "Ava värav" : gateButtonLabel(gate),
      attrs: { type: "button" },
      dataset: { action: "open-gate", gate: gate.gateId },
    }));
  }
  banner.append(text, actions);
}

function setTab(n) {
  const next = Math.min(5, Math.max(1, Number(n) || 1));
  state.tab = next;
  document.body.dataset.view = next === 5 ? "portal" : "walk";
  for (let index = 1; index <= 5; index += 1) {
    const on = index === next;
    const button = document.getElementById(`tab-${index}`);
    const panel = document.getElementById(`panel-${index}`);
    button.setAttribute("aria-selected", on ? "true" : "false");
    button.tabIndex = on ? 0 : -1;
    panel.hidden = !on;
  }
  if (next === 2) renderGate();
  if (next === 3) renderCall();
  if (next === 4) renderAnswer();
  if (next === 5) {
    renderPolicies();
    renderSystems();
    renderResults();
    refreshJournal().catch((error) => setError(error.message));
  }
  renderBanner();
  renderResume();
}

async function prepareCall(options) {
  const data = await api("/api/gates/prepare", {
    method: "POST",
    body: {
      subject: state.subject,
      serverId: options.step.serverId,
      toolName: options.step.toolName,
      arguments: options.arguments || {},
      reasonText: options.step.reasonText,
      prompt: options.prompt,
      requestId: options.requestId,
      stepIndex: options.stepIndex,
      agent: state.agent,
    },
  });
  const gate = asGate(data);
  if (!gate) throw new Error("Värava vastus oli tühi.");
  if (state.flow && gate.requestId) state.flow.requestId = gate.requestId;
  rememberOwn(gate.gateId);
  return gate;
}

function withCarriedBalance(step, previous) {
  const args = clone(step.arguments || {});
  const payload = previous?.execution?.filteredPayload;
  if (!payload || typeof payload !== "object") return args;
  const accounts = Array.isArray(payload.accounts) ? payload.accounts : [];
  const current = accounts.find((item) => item?.type === "CURRENT")
    || accounts.find((item) => item && item.availableBalance != null)
    || accounts[0]
    || payload;
  if (current && Object.prototype.hasOwnProperty.call(args, "availableBalance") && current.availableBalance != null) {
    args.availableBalance = current.availableBalance;
  }
  if (current && Object.prototype.hasOwnProperty.call(args, "currency") && current.currency) {
    args.currency = current.currency;
  }
  return args;
}

async function sendPrompt() {
  if (state.busy) return;
  const scenario = currentScenario();
  const step = scenario?.steps?.[0];
  if (!step) {
    setError("Stsenaariumil puudub esimene samm.");
    return;
  }
  const prompt = document.getElementById("prompt").value.trim();
  if (!prompt) {
    setError("Kirjuta küsimus.");
    return;
  }
  state.busy = true;
  const button = document.getElementById("send-btn");
  setBusy(button, true, "Saadan…");
  setError("");
  try {
    const requestId = rid("req-");
    state.flow = { requestId, scenarioId: scenario.id, prompt, lastGate: null };
    const gate = await prepareCall({
      step,
      stepIndex: 1,
      requestId,
      prompt,
      arguments: clone(step.arguments || {}),
    });
    state.gate = gate;
    setTab(gate.status === "PENDING" ? 2 : 3);
    loadPending().catch(() => {});
  } catch (error) {
    setError(error.message || "Päringu saatmine ebaõnnestus.");
  } finally {
    state.busy = false;
    setBusy(button, false);
  }
}

async function decide(decision) {
  const gate = state.gate;
  if (!gate || gate.status !== "PENDING" || state.busy) return;
  const chosen = selection();
  state.busy = true;
  setError("");
  document.querySelectorAll(".gate-actions button").forEach((button) => { button.disabled = true; });
  try {
    const decided = asGate(await api(`/api/gates/${encodeURIComponent(gate.gateId)}/decide`, {
      method: "POST",
      body: {
        decision,
        selectedOutbound: chosen.outbound,
        selectedInbound: chosen.inbound,
      },
    }));
    if (!decided) throw new Error("Otsuse vastus oli tühi.");
    state.gate = decided;
    if (state.flow && decided.requestId === state.flow.requestId) state.flow.lastGate = decided;
    const current = new URL(location.href);
    if (current.searchParams.get("gate") === gate.gateId) {
      current.searchParams.delete("gate");
      history.replaceState({}, "", `${current.pathname}${current.search}${current.hash}`);
    }
    setTab(3);
    loadPending().catch(() => {});
  } catch (error) {
    setError(error.message || "Otsust ei saanud salvestada.");
    document.querySelectorAll(".gate-actions button").forEach((button) => { button.disabled = false; });
  } finally {
    state.busy = false;
  }
}

async function nextStep() {
  const gate = state.gate;
  const scenario = flowScenarioFor(gate);
  if (!gate || !scenario || state.busy) return;
  const index = gate.stepIndex || 1;
  const step = scenario.steps[index];
  if (!step) return;
  state.busy = true;
  const button = document.querySelector("[data-action='next']");
  setBusy(button, true, "Valmistan hoiatust…");
  setError("");
  try {
    const prepared = await prepareCall({
      step,
      stepIndex: index + 1,
      requestId: state.flow.requestId,
      prompt: state.flow.prompt,
      arguments: withCarriedBalance(step, gate),
    });
    state.gate = prepared;
    setTab(prepared.status === "PENDING" ? 2 : 3);
    loadPending().catch(() => {});
  } catch (error) {
    setError(error.message || "Järgmise sammu ettevalmistamine ebaõnnestus.");
  } finally {
    state.busy = false;
    setBusy(button, false);
  }
}

function resumeFlow() {
  if (!state.flow?.lastGate) return;
  state.gate = state.flow.lastGate;
  setTab(4);
}

async function openGate(gateId) {
  if (!gateId) return;
  setError("");
  try {
    const gate = asGate(await api(`/api/gates/${encodeURIComponent(gateId)}`));
    if (!gate) throw new Error("Väravat ei leitud.");
    state.gate = gate;
    if (gate.status === "PENDING") setTab(2);
    else if (gate.execution) setTab(4);
    else setTab(3);
  } catch (error) {
    setError(error.message || "Väravat ei saanud avada.");
  }
}

async function loadPending() {
  const data = await api(`/api/gates?status=PENDING&subject=${encodeURIComponent(state.subject)}`);
  state.pending = gateList(data);
  renderBanner();
}

async function loadCatalog() {
  try {
    const data = await api("/api/mcp/catalog");
    if (!data?.scenarios) throw new Error("Kataloog on tühi.");
    state.catalog = data;
    if (data.defaultSubject) state.subject = data.defaultSubject;
    if (data.defaultAgent?.name) state.agent = data.defaultAgent;
    if (!scenarios().some((item) => item.id === state.scenarioId)) state.scenarioId = scenarios()[0].id;
    applyScenario(currentScenario(), { keepPrompt: state.promptDirty });
    if (state.catalogError) {
      state.catalogError = false;
      setError("");
    }
    loadPending().catch(() => {});
  } catch (error) {
    state.catalog = null;
    state.catalogError = true;
    applyScenario(currentScenario(), { keepPrompt: state.promptDirty });
    setError(`Kataloogi ei saanud laadida. ${error.message}`);
  }
}

function systemOf(reason) {
  return reason.system || reason.dataFrom?.systemName || reason.dataFrom?.name || "Määramata";
}

function systems() {
  return [...new Set(state.reasons.map(systemOf))].sort((a, b) => a.localeCompare(b, "et"));
}

function renderSystems() {
  const names = systems();
  const chips = document.getElementById("sys-chips");
  const menu = document.getElementById("sys-menu");
  const open = !menu.hidden;
  chips.replaceChildren();
  const shown = names.filter((name) => !state.journal.excluded.has(name));
  if (!shown.length) chips.append(h("span", { class: "sys-empty", text: names.length ? "Ükski süsteem pole valitud" : "Infosüsteeme pole" }));
  for (const name of shown) {
    const chip = h("span", { class: "sys-chip" });
    chip.append(h("span", { text: name }));
    chip.append(h("button", {
      class: "chip-x",
      text: "×",
      attrs: { type: "button", "aria-label": `Eemalda ${name}` },
      dataset: { action: "exclude", system: name },
    }));
    chips.append(chip);
  }
  menu.replaceChildren();
  for (const name of names) {
    const label = h("label", { class: "sys-option" });
    const input = document.createElement("input");
    input.type = "checkbox";
    input.dataset.system = name;
    input.checked = !state.journal.excluded.has(name);
    label.append(input, h("span", { text: name }));
    menu.append(label);
  }
  menu.hidden = !open;
  document.querySelector("[data-action='systems-toggle']")?.setAttribute("aria-expanded", open ? "true" : "false");
}

function policyLabel(policy) {
  const id = policy.policyId || policy.id || "";
  const reason = state.reasons.find((item) => item.consentReference === id && item.mcp);
  const server = policy.server?.name || policy.serverName || policy.serverId || reason?.mcp?.server?.name || reason?.system || "";
  const tool = policy.tool?.name || policy.toolName || reason?.mcp?.tool?.name || "";
  const agent = policy.agent?.name || policy.agentName || reason?.mcp?.agent?.name || "";
  const bits = [server, tool, agent].filter(Boolean);
  if (bits.length) return bits.join(" · ");
  const out = (policy.selectedOutbound || []).length;
  const inn = (policy.selectedInbound || []).length;
  return id ? `Püsiluba ${id} · väljaminevaid ${out}, vastusesse ${inn}` : "Püsiluba";
}

function renderPolicies() {
  const host = document.getElementById("policies");
  host.replaceChildren();
  if (!state.policies.length) {
    host.hidden = true;
    return;
  }
  host.hidden = false;
  host.append(h("p", { class: "policies-title", text: "Kehtivad püsiload (Luba alati)" }));
  const list = h("div", { class: "policy-list" });
  for (const policy of state.policies) {
    const id = policy.policyId || policy.id;
    const row = h("div", { class: "policy", children: [h("span", { text: policyLabel(policy) })] });
    if (id) {
      row.append(h("button", {
        class: "btn btn-ghost btn-tiny",
        text: "Tühista",
        attrs: { type: "button" },
        dataset: { action: "revoke", policy: id },
      }));
    }
    list.append(row);
  }
  host.append(list);
}

function filteredReasons() {
  const { from, to, excluded, consentOnly, showAi, showBulk } = state.journal;
  return state.reasons.filter((reason) => {
    if (excluded.has(systemOf(reason))) return false;
    const day = String(reason.statedAt || "").slice(0, 10);
    if (from && day && day < from) return false;
    if (to && day && day > to) return false;
    if (consentOnly && !reason.consentReference) return false;
    if (!showAi && reason.mcp) return false;
    if (!showBulk && reason.bulk) return false;
    return true;
  });
}

function requestSize(requestId) {
  if (!requestId) return 0;
  let count = 0;
  for (const reason of state.reasons) if (reason.requestId === requestId) count += 1;
  const group = state.requests.find((item) => item.requestId === requestId);
  return Math.max(count, group?.stepCount || group?.steps?.length || 0);
}

function sortedReasons(rows) {
  return [...rows].sort((a, b) => {
    const diff = String(a.statedAt || "").localeCompare(String(b.statedAt || ""));
    return state.journal.sortDesc ? -diff : diff;
  });
}

function flatten(rows) {
  if (!state.journal.group) return rows.map((reason) => ({ kind: "row", reason }));
  const items = [];
  const groups = new Map();
  for (const reason of rows) {
    const id = reason.requestId;
    if (!id || requestSize(id) < 2) {
      items.push({ kind: "single", reason, sort: reason.statedAt || "" });
      continue;
    }
    if (!groups.has(id)) {
      const group = { kind: "group", id, reasons: [], sort: reason.statedAt || "" };
      groups.set(id, group);
      items.push(group);
    }
    const group = groups.get(id);
    group.reasons.push(reason);
    if ((reason.statedAt || "") > group.sort) group.sort = reason.statedAt;
  }
  items.sort((a, b) => state.journal.sortDesc
    ? String(b.sort).localeCompare(String(a.sort))
    : String(a.sort).localeCompare(String(b.sort)));
  const flat = [];
  for (const item of items) {
    if (item.kind === "single") {
      flat.push({ kind: "row", reason: item.reason });
      continue;
    }
    item.reasons.sort((a, b) => (a.mcp?.stepIndex || 1) - (b.mcp?.stepIndex || 1));
    const prompt = item.reasons.map((reason) => reason.mcp?.prompt).find(Boolean) || "";
    flat.push({ kind: "head", id: item.id, count: item.reasons.length, prompt });
    for (const reason of item.reasons) flat.push({ kind: "row", reason });
  }
  return flat;
}

function sourcePrimary(reason) {
  return reason.dataFrom?.name || reason.system || "—";
}

function sourceSecondary(reason) {
  const named = reason.dataFrom?.systemName;
  if (named && named !== reason.dataFrom?.name) return named;
  if (reason.mcp && reason.system && reason.system !== reason.dataFrom?.name) return reason.system;
  return "";
}

function recipientPrimary(reason) {
  if (reason.mcp?.agent?.name) return reason.mcp.agent.name;
  if (reason.actor?.person?.name) return reason.actor.person.name;
  if (reason.actor?.org?.name) return reason.actor.org.name;
  return "—";
}

function recipientSecondary(reason) {
  if (reason.mcp?.agent?.role) return reason.mcp.agent.role;
  if (reason.actor?.org?.systemName) return reason.actor.org.systemName;
  if (reason.actor?.person?.code) return reason.actor.person.code;
  return "";
}

function partyCell(primary, secondary, withArrow) {
  const text = h("div", { children: [h("div", { class: "party-name", text: primary || "—" })] });
  if (secondary) text.append(h("div", { class: "party-sub", text: secondary }));
  const box = h("div", { class: "party" });
  if (withArrow) box.append(h("span", { class: "arrow", attrs: { "aria-hidden": "true" }, text: "→" }));
  box.append(text);
  return h("td", { children: [box] });
}

function purposeCell(reason) {
  const pills = h("span", { class: "purpose-pills" });
  if (reason.mcp?.overCollection) pills.append(h("span", { class: "pill pill-excess", text: "Liigne info" }));
  if (reason.mcp?.decision === "DENY") pills.append(h("span", { class: "pill pill-muted", text: "Keelatud" }));
  if (reason.concealed) pills.append(h("span", { class: "pill pill-muted", text: "Peidetud" }));
  const size = requestSize(reason.requestId);
  const step = reason.mcp?.stepIndex;
  if (reason.requestId && (size > 1 || (step && step > 1))) {
    pills.append(h("span", { class: "pill pill-step", text: `Samm ${step || 1} · toimik ${reason.requestId}` }));
  }
  const wrap = h("div", {
    class: "purpose",
    children: [h("span", { class: "purpose-text", text: reason.text || "" }), pills],
  });
  if (reason.bulk) wrap.append(h("span", { class: "pill pill-bulk", text: "Masspäring" }));
  return h("td", { children: [wrap] });
}

function resultRow(reason) {
  const open = state.journal.expanded === reason.id;
  const date = h("td", { class: "date-cell" });
  date.append(h("span", { class: open ? "chevron open" : "chevron", attrs: { "aria-hidden": "true" }, text: "▾" }));
  date.append(document.createTextNode(` ${formatStamp(reason.statedAt)}`));
  return h("tr", {
    class: open ? "result is-open" : "result",
    dataset: { action: "expand", id: reason.id },
    attrs: { tabindex: "0", "aria-expanded": open ? "true" : "false" },
    children: [
      date,
      partyCell(sourcePrimary(reason), sourceSecondary(reason), false),
      partyCell(recipientPrimary(reason), recipientSecondary(reason), true),
      purposeCell(reason),
    ],
  });
}

function serviceLine(tool) {
  if (!tool) return "—";
  if (tool.serviceLabel) return tool.serviceLabel;
  if (KNOWN_SERVICE[tool.name]) return KNOWN_SERVICE[tool.name];
  if (tool.title && tool.title !== tool.name) return `${tool.name} (${tool.title})`;
  return tool.name || "—";
}

function badgeLabelText(badge) {
  const label = String(badge.label || "").trim();
  if (/^[✓~✕]/.test(label)) return label;
  const mark = MARK[badge.tier] || "";
  return mark ? `${mark} ${label}` : label;
}

function pair(label, value) {
  return h("div", {
    class: "pair",
    children: [
      h("span", { class: "pair-label", text: label }),
      h("span", { class: "pair-value", text: value || "—" }),
    ],
  });
}

function detailBody(reason) {
  const wrap = h("div", { class: "detail-body" });
  const grid = h("div", { class: "detail-grid" });
  if (reason.mcp) {
    const mcp = reason.mcp;
    const inbound = mcp.inbound || {};
    let transmitted = countPhrase(inbound.transmittedCount ?? 0, "väärtus", "väärtust");
    if ((inbound.recordCount || 0) > 1) {
      const noun = mcp.tool?.name === "list_accounts" ? "kontot" : "kirjet";
      transmitted += ` (${inbound.recordCount} ${noun})`;
    }
    grid.append(
      pair("Teenus", serviceLine(mcp.tool)),
      pair("Õiguslik alus", reason.legalBasis || "—"),
      pair("AJ logi ID", reason.queryId || mcp.logId || "—"),
    );
    if (reason.requestId) grid.append(pair("Päringu ahel", reason.requestId));
    if ((mcp.outbound?.offeredCount || 0) > 0) {
      grid.append(pair("Saadeti MCP-sse", `${mcp.outbound.sentCount ?? 0} / ${mcp.outbound.offeredCount} välja`));
    }
    grid.append(
      pair("Edastati MCP-st", transmitted),
      pair("Vastuses kasutati", countPhrase(inbound.usedCount ?? inbound.deliveredCount ?? 0, "väärtus", "väärtust")),
    );
    wrap.append(grid);
    if (Array.isArray(mcp.badges) && mcp.badges.length) {
      const badges = h("div", { class: "badges" });
      for (const badge of mcp.badges) {
        badges.append(h("span", { class: `pill pill-${badge.tier || "muted"}`, text: badgeLabelText(badge) }));
      }
      wrap.append(badges);
    }
    return wrap;
  }
  const source = [reason.dataFrom?.name, reason.dataFrom?.systemName, reason.dataFrom?.code].filter(Boolean).join(" · ");
  const actor = [
    reason.actor?.org?.name,
    reason.actor?.org?.systemName,
    reason.actor?.org?.code,
    reason.actor?.person?.name,
    reason.actor?.person?.code,
  ].filter(Boolean).join(" · ");
  grid.append(
    pair("Töötluse liik", USE[reason.use] || reason.use || "—"),
    pair("Õiguslik alus", reason.legalBasis || "—"),
    pair("AJ logi ID", reason.queryId || "—"),
    pair("Allikas", source || "—"),
    pair("Saaja", actor || "—"),
  );
  if (reason.consentReference) grid.append(pair("Nõusolek", reason.consentReference));
  if (reason.requestId) grid.append(pair("Päringu ahel", reason.requestId));
  if (reason.concealed) grid.append(pair("Nähtavus", "Peidetud Andmejälgija v3 väljavõttes"));
  if (reason.bulk) grid.append(pair("Töötlus", "Masspäring"));
  wrap.append(grid);
  return wrap;
}

function detailRow(reason) {
  return h("tr", {
    class: "detail",
    children: [h("td", { attrs: { colspan: "4" }, children: [detailBody(reason)] })],
  });
}

function groupRow(item) {
  const text = item.prompt
    ? `Toimik ${item.id} · ${item.count} sammu · ${item.prompt}`
    : `Toimik ${item.id} · ${item.count} sammu`;
  return h("tr", { class: "group-row", children: [h("td", { attrs: { colspan: "4" }, text })] });
}

function pageWindow(current, pages) {
  if (pages <= 7) return Array.from({ length: pages }, (_, index) => index + 1);
  const sorted = [...new Set([1, pages, current - 1, current, current + 1])]
    .filter((n) => n >= 1 && n <= pages)
    .sort((a, b) => a - b);
  const out = [];
  let prev = 0;
  for (const n of sorted) {
    if (prev && n - prev > 1) out.push("…");
    out.push(n);
    prev = n;
  }
  return out;
}

function pageButton(text, page, disabled, label) {
  const button = h("button", {
    text,
    attrs: { type: "button", "aria-label": label },
    dataset: { action: "page", page: String(page) },
  });
  button.disabled = disabled;
  return button;
}

function renderPager(total, pages) {
  document.getElementById("result-count").textContent = total === 1 ? "1 tulemus" : `${total} tulemust`;
  const host = document.getElementById("pager-pages");
  host.replaceChildren(pageButton("←", state.journal.page - 1, state.journal.page <= 1, "Eelmine leht"));
  for (const item of pageWindow(state.journal.page, pages)) {
    if (item === "…") host.append(h("span", { class: "ellipsis", text: "…" }));
    else {
      const button = pageButton(String(item), item, false, `Leht ${item}`);
      if (item === state.journal.page) button.classList.add("is-current");
      host.append(button);
    }
  }
  host.append(pageButton("→", state.journal.page + 1, state.journal.page >= pages, "Järgmine leht"));
}

function renderResults() {
  const flat = flatten(sortedReasons(filteredReasons()));
  const size = state.journal.pageSize || 10;
  const pages = Math.max(1, Math.ceil(flat.length / size) || 1);
  if (state.journal.page > pages) state.journal.page = pages;
  if (state.journal.page < 1) state.journal.page = 1;
  const slice = flat.slice((state.journal.page - 1) * size, state.journal.page * size);
  const body = document.getElementById("results-body");
  body.replaceChildren();
  if (!slice.length) {
    body.append(h("tr", {
      children: [h("td", {
        class: "empty",
        attrs: { colspan: "4" },
        text: state.reasons.length ? "Valitud filtritega kirjeid pole." : "Päringuid ei leitud.",
      })],
    }));
  } else {
    for (const item of slice) {
      if (item.kind === "head") body.append(groupRow(item));
      else {
        body.append(resultRow(item.reason));
        if (state.journal.expanded === item.reason.id) body.append(detailRow(item.reason));
      }
    }
  }
  document.getElementById("sort-mark").textContent = state.journal.sortDesc ? "↓" : "↑";
  renderPager(flat.length, pages);
}

function toggleExpand(id) {
  state.journal.expanded = state.journal.expanded === id ? null : id;
  renderResults();
}

async function refreshJournal() {
  const token = ++journalToken;
  const subject = encodeURIComponent(state.subject);
  const [reasonsResult, requestsResult, policiesResult] = await Promise.allSettled([
    api(`/reasons?subject=${subject}`),
    api(`/api/requests?subject=${subject}`),
    api(`/api/policies?subject=${subject}`),
  ]);
  if (token !== journalToken) return;
  if (reasonsResult.status === "fulfilled") state.reasons = listOf(reasonsResult.value, "reasons");
  if (requestsResult.status === "fulfilled") state.requests = listOf(requestsResult.value, "requests");
  if (policiesResult.status === "fulfilled") state.policies = listOf(policiesResult.value, "policies");
  renderPolicies();
  renderSystems();
  renderResults();
  if (reasonsResult.status === "rejected") throw reasonsResult.reason;
}

async function revokePolicy(policyId) {
  if (!policyId) return;
  setError("");
  try {
    await api(`/api/policies/${encodeURIComponent(policyId)}`, { method: "DELETE" });
    await refreshJournal();
  } catch (error) {
    setError(error.message || "Püsiloa tühistamine ebaõnnestus.");
  }
}

async function downloadExport() {
  const subject = state.subject;
  setError("");
  try {
    const [reasons, usage] = await Promise.all([
      api(`/reasons?subject=${encodeURIComponent(subject)}`),
      api(`/v3/findUsage?userCode=${encodeURIComponent(subject)}&includeBulkProcessing=true`, {
        headers: { "X-Road-UserId": subject },
      }),
    ]);
    const blob = new Blob([JSON.stringify({
      subject,
      exportedAt: new Date().toISOString(),
      reasons: listOf(reasons, "reasons"),
      findUsage: usage,
    }, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = h("a", { attrs: { href: url, download: `arujalgija-${subject}.json` } });
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  } catch (error) {
    setError(error.message || "JSON-i allalaadimine ebaõnnestus.");
  }
}

function onClick(event) {
  const target = event.target.closest("[data-action]");
  if (!target || target.disabled) return;
  const action = target.dataset.action;
  if (action === "tab") setTab(Number(target.dataset.tab));
  else if (action === "scenario") {
    const scenario = scenarios().find((item) => item.id === target.dataset.scenario);
    if (!scenario) return;
    state.promptDirty = false;
    applyScenario(scenario, { keepPrompt: false });
  } else if (action === "send") sendPrompt();
  else if (action === "decide") decide(target.dataset.decision);
  else if (action === "only") onlyNecessary(target.dataset.dir);
  else if (action === "next") nextStep();
  else if (action === "resume") resumeFlow();
  else if (action === "open-gate") openGate(target.dataset.gate);
  else if (action === "expand") toggleExpand(target.dataset.id);
  else if (action === "page") {
    state.journal.page = Number(target.dataset.page);
    renderResults();
  } else if (action === "sort-date") {
    state.journal.sortDesc = !state.journal.sortDesc;
    state.journal.page = 1;
    renderResults();
  } else if (action === "download") downloadExport();
  else if (action === "revoke") revokePolicy(target.dataset.policy);
  else if (action === "exclude") {
    state.journal.excluded.add(target.dataset.system);
    state.journal.page = 1;
    renderSystems();
    renderResults();
  } else if (action === "systems-all") {
    state.journal.excluded.clear();
    state.journal.page = 1;
    renderSystems();
    renderResults();
  } else if (action === "systems-toggle") {
    const menu = document.getElementById("sys-menu");
    menu.hidden = !menu.hidden;
    target.setAttribute("aria-expanded", menu.hidden ? "false" : "true");
  }
}

function onChange(event) {
  const target = event.target;
  if (target.matches("[data-field]")) {
    updateGateCounters();
    return;
  }
  if (target.matches("[data-system]")) {
    if (target.checked) state.journal.excluded.delete(target.dataset.system);
    else state.journal.excluded.add(target.dataset.system);
    state.journal.page = 1;
    renderSystems();
    renderResults();
    return;
  }
  if (target.id === "f-consent" || target.id === "f-ai" || target.id === "f-bulk" || target.id === "f-group") {
    state.journal.consentOnly = document.getElementById("f-consent").checked;
    state.journal.showAi = document.getElementById("f-ai").checked;
    state.journal.showBulk = document.getElementById("f-bulk").checked;
    state.journal.group = document.getElementById("f-group").checked;
    state.journal.page = 1;
    renderResults();
    return;
  }
  if (target.id === "from" || target.id === "to") {
    state.journal.from = document.getElementById("from").value;
    state.journal.to = document.getElementById("to").value;
    state.journal.page = 1;
    renderResults();
    return;
  }
  if (target.id === "page-size") {
    state.journal.pageSize = Number(target.value) || 10;
    state.journal.page = 1;
    renderResults();
  }
}

function onKey(event) {
  if ((event.key === "ArrowRight" || event.key === "ArrowLeft") && event.target.closest(".tabs")) {
    event.preventDefault();
    const dir = event.key === "ArrowRight" ? 1 : -1;
    const next = ((state.tab - 1 + dir + 5) % 5) + 1;
    setTab(next);
    document.getElementById(`tab-${next}`).focus();
    return;
  }
  if ((event.key === "Enter" || event.key === " ") && event.target.matches?.("tr[data-action='expand']")) {
    event.preventDefault();
    toggleExpand(event.target.dataset.id);
  }
}

function bind() {
  document.body.addEventListener("click", onClick);
  document.body.addEventListener("change", onChange);
  document.body.addEventListener("keydown", onKey);
  document.getElementById("prompt").addEventListener("input", () => {
    state.promptDirty = true;
    growPrompt();
  });
  document.getElementById("query-form").addEventListener("submit", (event) => {
    event.preventDefault();
    state.journal.from = document.getElementById("from").value;
    state.journal.to = document.getElementById("to").value;
    state.journal.page = 1;
    refreshJournal().catch((error) => setError(error.message));
  });
  document.addEventListener("click", (event) => {
    const box = document.getElementById("sys-box");
    if (box && !box.contains(event.target)) {
      document.getElementById("sys-menu").hidden = true;
      document.querySelector("[data-action='systems-toggle']")?.setAttribute("aria-expanded", "false");
    }
  });
}

function init() {
  const today = new Date().toISOString().slice(0, 10);
  if (today > state.journal.to) {
    state.journal.to = today;
    const toInput = document.getElementById("to");
    if (toInput) toInput.value = today;
  }
  bind();
  state.ownGateIds = readOwn();
  applyScenario(currentScenario(), { keepPrompt: false });
  const gateId = new URLSearchParams(location.search).get("gate");
  loadCatalog();
  loadPending().catch(() => {});
  refreshJournal().catch(() => {});
  if (gateId) openGate(gateId);
  else setTab(1);
  window.setInterval(() => {
    if (!document.hidden) loadPending().catch(() => {});
  }, 4000);
}

init();
