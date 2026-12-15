"use strict";

const byId = id => document.getElementById(id);
const names = ["Orquestador", "Trabajador 1", "Trabajador 2", "Trabajador 3"];
const defaultRoles = ["Orquestador", "Análisis", "Propuesta", "Revisión"];
const roleChoices = ["Automática", "Análisis", "Propuesta", "Implementación", "Pruebas", "Revisión"];
const effortLabels = {none:"Sin razonamiento", low:"Bajo", medium:"Medio", high:"Alto", xhigh:"Muy alto", max:"Máximo", ultra:"Ultra"};
const phaseNames = {
  planning: "Preparando el plan",
  staffing: "Hace falta un trabajador",
  approval: "En espera de aprobación",
  working: "Equipo en marcha",
  synthesis: "Reuniendo los informes",
  delivered: "Entrega lista para validar",
  partial: "Entrega parcial",
  accepted: "Entrega validada",
  stopped: "Encargo detenido",
  error: "El encargo encontró un error",
};
let limits = {brief:12000, count:16, bytes:100000};
const activePhases = new Set(["planning", "approval", "working", "synthesis"]);
const tabs = ["brief", "plan", "work"];
const terminalProviders = {
  codex: "Codex",
  claude: "Claude Code",
  deepseek: "DeepSeek",
  openrouter: "OpenRouter",
};
const defaults = names.map((name, slot) => ({engine: "", model: "", role: defaultRoles[slot]}));
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
const savedKey = sessionStorage.getItem("contrapunto-key") || "";
sessionStorage.removeItem("contrapunto-key");

function takeLinkKey() {
  const key = location.hash.slice(1);
  if (!/^[\w-]{43}$/.test(key)) return "";
  history.replaceState(null, "", location.pathname + location.search);
  return key;
}
const state = {
  credentialStatus: {}, savingCredentials: false, localDesktop: false, picking: false, supportsAttachments: false, attachments: [], readingAttachments: false,
  id: null, run: null, runs: [], engines: [], selectedTab: "brief",
  workspace: localStorage.getItem("contrapunto-workspace") || "",
  team: loadTeam(), providerError: "", authenticated: false, pending: false, expanded: null, request: 0,
  powered: loadPower(),
};

function loadPower() {
  try {
    const saved = JSON.parse(localStorage.getItem("econexo-power"));
    if (Array.isArray(saved) && saved.length === 4 && saved[0] === true
        && saved.every(value => typeof value === "boolean")) return saved;
  } catch { /* Use the initial console layout if the saved switches are unreadable. */ }
  return [true, false, false, true];
}

function agentAt(slot) {
  return state.run?.agents.find(agent => (agent.terminal ?? agent.slot) === slot);
}

function loadTeam() {
  try {
    const saved = JSON.parse(localStorage.getItem("contrapunto-team"));
    if (Array.isArray(saved) && saved.length === names.length && saved.every(a => a && Object.hasOwn(terminalProviders, a.engine) && typeof a.role === "string" && typeof a.model === "string")) return saved;
  } catch {
    // Older or damaged local settings fall back to the default roles.
  }
  return defaults.map(agent => ({...agent}));
}

async function api(path, body, headers = {}) {
  const options = {headers, cache: "no-store"};
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401 && path !== "/api/session") {
      state.authenticated = false;
      state.providerError = data.error;
      state.engines = [];
      state.runs = [];
      state.run = null;
      state.id = null;
      state.request += 1;
      if (!byId("login-dialog").open) byId("login-dialog").showModal();
      notice(data.error, true);
      render();
      if (byId("team-dialog").open) renderTeamFields(state.team);
    }
    throw new Error(data.error || "El servicio local no respondió.");
  }
  return data;
}

function notice(message = "Tú decides cuándo empieza el equipo.", isError = false) {
  byId("notice").textContent = message;
  byId("notice").dataset.error = String(isError);
}

function element(tag, value) {
  const node = document.createElement(tag);
  node.textContent = value;
  return node;
}

const terminals = names.map((name, slot) => {
  const tv = byId("terminal-template").content.firstElementChild.cloneNode(true);
  tv.dataset.slot = slot;
  const power = tv.querySelector(".power-rocker");
  if (slot) {
    power.hidden = false;
    power.setAttribute("aria-label", "Alimentación de " + name);
    power.addEventListener("click", () => {
      state.powered[slot] = !state.powered[slot];
      localStorage.setItem("econexo-power", JSON.stringify(state.powered));
      render();
      notice();
    });
  }
  const button = tv.querySelector(".terminal-expand");
  button.textContent = name;
  button.setAttribute("aria-label", `Ver terminal de ${name}`);
  const output = tv.querySelector(".terminal-output");
  output.setAttribute("aria-label", `Salida de ${name}`);
  const identity = element("div", "");
  const assignment = element("div", "");
  identity.className = assignment.className = "terminal-meta";
  tv.querySelector(".terminal-state").after(identity, assignment);
  button.addEventListener("click", () => {
    state.expanded = slot;
    renderExpanded();
    byId("terminal-dialog").showModal();
  });
  return {
    tv, output, identity, assignment, label: tv.querySelector(".terminal-state"),
    provider: tv.querySelector(".terminal-provider"),
    logo: tv.querySelector(".terminal-provider use"),
    providerName: tv.querySelector(".terminal-provider-name"),
    modelName: tv.querySelector(".terminal-model"),
  };
});
const pair = element("div", "");
pair.className = "worker-pair";
pair.append(terminals[2].tv, terminals[3].tv);
byId("channels").append(terminals[0].tv, terminals[1].tv, pair);

function terminalState(agent, slot) {
  if (!state.run && !state.powered[slot]) return ["off", "Apagado"];
  if (!state.run) {
    const engine = state.team[slot]?.engine;
    const available = state.engines.some(item => item.id === engine && item.available);
    return available ? ["waiting", "En espera"] : ["off", "Apagado"];
  }
  if (!agent || agent.status === "standby" || (agent.standby && !activePhases.has(state.run.phase)) || agent.status === "stopped") return ["off", "Apagado"];
  if (agent.status === "error") return ["error", "Error"];
  if (agent.status === "running") return ["running", "Funcionando"];
  if (agent.status === "done") {
    return activePhases.has(state.run.phase) ? ["waiting", "Turno completado"] : ["off", "Turno completado"];
  }
  return ["waiting", "En espera"];
}

function renderStandby(terminal, config, status, log) {
  const {provider, logo, providerName, modelName} = terminal;
  const engine = config?.engine;
  provider.hidden = status !== "waiting" || Boolean(log) || !Object.hasOwn(terminalProviders, engine);
  if (provider.hidden) return;
  provider.dataset.engine = engine;
  logo.setAttribute("href", `#provider-${engine}`);
  providerName.textContent = terminalProviders[engine];
  modelName.hidden = true;
}

function terminalMetadata(config, agent) {
  const provider = terminalProviders[config?.engine] || "";
  if (!provider) return null;
  const standard = state.engines.find(item => item.id === config.engine)?.defaultModel;
  const requested = config.model || standard || "Predeterminado del proveedor";
  const effective = agent?.model_used || "Sin confirmar";
  const role = agent?.active_role || config.role || "";
  const effort = effortLabels[config.effort] || config.effort || "Predeterminado";
  return {
    compact: `${provider} · ${agent?.model_used ? effective
      : config.model || standard ? requested + " (solicitado)" : "Modelo predet."}`,
    assignment: `${role} · Esfuerzo ${effort.toLowerCase()}`,
    details: `Proveedor: ${provider}\nModelo solicitado: ${requested}\nModelo efectivo: ${effective}\nFunción: ${role}\nEsfuerzo configurado: ${effort}`,
  };
}

function renderTerminals() {
  terminals.forEach((terminal, slot) => {
    const {tv, label, output} = terminal;
    const agent = agentAt(slot);
    const powered = state.run ? Boolean(agent && agent.status !== "standby" && (!agent.standby || activePhases.has(state.run.phase))) : state.powered[slot];
    tv.dataset.power = powered ? "on" : "off";
    const rocker = tv.querySelector(".power-rocker");
    rocker.setAttribute("aria-checked", String(powered));
    rocker.disabled = Boolean(state.id) || state.pending || !state.authenticated;
    rocker.title = (powered ? "Apagar " : "Encender ") + names[slot];
    const [status, description] = terminalState(agent, slot);
    if (tv.dataset.state !== status) {
      tv.dataset.state = status;
      const color = {running: "green", waiting: "amber", error: "red"}[status];
      if (color && window.gsap && !reducedMotion.matches) {
        gsap.fromTo(tv.querySelector(`.lamp-${color} .pulse`), {opacity: 0}, {
          opacity: .52, duration: .25, clearProps: "opacity", overwrite: true,
        });
      }
    }
    label.textContent = `› ${description}`;
    const log = agent?.log || "";
    const config = agent ?? state.team[slot];
    renderStandby(terminal, config, status, log);
    const metadata = terminalMetadata(config, agent);
    terminal.identity.hidden = terminal.assignment.hidden = !metadata;
    if (metadata) {
      if (terminal.identity.textContent !== metadata.compact) terminal.identity.textContent = metadata.compact;
      if (terminal.assignment.textContent !== metadata.assignment) terminal.assignment.textContent = metadata.assignment;
      terminal.identity.title = terminal.assignment.title = metadata.details;
    }
    if (output.textContent !== log) {
      const wasAtBottom = output.scrollHeight - output.scrollTop - output.clientHeight < 18;
      output.textContent = log;
      output.hidden = !log;
      if (wasAtBottom) output.scrollTop = output.scrollHeight;
    }
  });
  renderExpanded();
}

function renderExpanded() {
  if (state.expanded === null) return;
  const agent = agentAt(state.expanded);
  const [status, description] = terminalState(agent, state.expanded);
  byId("terminal-title").textContent = names[state.expanded];
  const output = byId("terminal-log");
  const metadata = terminalMetadata(agent ?? state.team[state.expanded], agent);
  const text = (metadata ? metadata.details + "\n\n" : "") + (agent?.log || description);
  if (output.textContent !== text) {
    const wasAtBottom = output.scrollHeight - output.scrollTop - output.clientHeight < 18;
    output.textContent = text;
    if (wasAtBottom || status === "running" && !output.scrollTop) output.scrollTop = output.scrollHeight;
  }
}

function selectTab(tab, focus = false) {
  state.selectedTab = tab;
  tabs.forEach(name => {
    const selected = name === tab;
    const control = byId(`tab-${name}`);
    control.setAttribute("aria-selected", String(selected));
    control.tabIndex = selected ? 0 : -1;
    byId(`panel-${name}`).hidden = !selected;
  });
  if (focus) byId(`tab-${tab}`).focus();
}

function defaultTab(phase) {
  if (["planning", "approval"].includes(phase)) return "plan";
  return phase ? "work" : "brief";
}

function renderHistory() {
  const historySelect = byId("history");
  const options = [
    new Option("Nuevo encargo", ""),
    ...state.runs.map(run => new Option(`#${run.id} · ${run.brief.slice(0, 68)}`, run.id)),
  ];
  const entries = JSON.stringify(options.map(option => [option.value, option.text]));
  if (historySelect.dataset.entries !== entries) {
    historySelect.replaceChildren(...options);
    historySelect.dataset.entries = entries;
  }
  historySelect.disabled = state.pending;
  historySelect.value = state.id ?? "";
}

function renderRadioText(id, text) {
  const field = byId(id);
  // Keep the text node when its content is unchanged so selections survive polling.
  if (field.textContent !== text) field.textContent = text;
}

let attachmentDisplay = "";
function renderAttachments(run) {
  const locked = Boolean(state.id || run);
  byId("attach").hidden = locked;
  byId("attach").disabled = !state.authenticated || !state.supportsAttachments || state.pending || state.readingAttachments;
  byId("attach").title = state.authenticated && !state.supportsAttachments
    ? "Reabre E.C.O.-NEXO con el paquete actualizado para adjuntar documentos."
    : "Adjuntar documento (.md o .txt)";
  const names = locked ? run?.attachmentNames || [] : state.attachments.map(doc => doc.name);
  const key = JSON.stringify([locked, state.pending || state.readingAttachments, names]);
  if (key === attachmentDisplay) return;
  attachmentDisplay = key;
  const list = byId("attachment-list");
  list.replaceChildren();
  list.hidden = names.length === 0;
  for (const name of names) {
    const item = element("li", "");
    const label = element("span", name);
    label.title = name;
    item.append(label);
    if (!locked) {
      const remove = element("button", "×");
      remove.type = "button";
      remove.disabled = state.pending || state.readingAttachments;
      remove.setAttribute("aria-label", "Quitar " + name);
      remove.addEventListener("click", () => {
        state.attachments = state.attachments.filter(doc => doc.name !== name);
        render();
        byId("attach").focus();
      });
      item.append(remove);
    }
    list.append(item);
  }
}

function render() {
  const run = state.run;
  const phase = run?.phase;
  renderAttachments(run);
  byId("run-status").textContent = phaseNames[phase] || "Sin encargo activo";
  byId("run-status").parentElement.dataset.phase = phase || "";
  const amend = run?.autonomous && ["planning","working","synthesis"].includes(phase);
  renderRadioText("brief-heading", amend ? "Encargo y ampliaciones" : run ? "Encargo original" : "Nuevo encargo");
  byId("brief").hidden = Boolean(run) && !amend;
  byId("brief").disabled = Boolean(run) && !amend;
  byId("saved-brief").hidden = !run;
  renderRadioText("saved-brief", run?.brief || "");
  byId("workspace").readOnly = state.localDesktop || Boolean(run);
  byId("workspace").placeholder = state.localDesktop ? "Elige una carpeta del PC" : "Carpeta del servidor";
  byId("choose-pc").disabled = Boolean(run) || state.picking || !state.authenticated;
  byId("workspace").value = run?.workspace ?? state.workspace;
  byId("server-folder").hidden = state.localDesktop || !state.authenticated;
  radioDial.update(byId("workspace").value, state.picking);
  renderRadioText("plan", run?.plan || (phase === "planning"
    ? "El orquestador está preparando el plan." : "Aún no hay un plan."));

  const headings = {
    error: "Error de ejecución", partial: "Entrega parcial", accepted: "Entrega validada",
    delivered: "Entrega para revisar", stopped: "Encargo detenido",
  };
  renderRadioText("work-heading", headings[phase] || "Ejecución");
  const progress = {
    working: "Los trabajadores preparan sus informes.",
    synthesis: "El orquestador está reuniendo los informes.",
    staffing: run?.plan,
    stopped: "La ejecución se detuvo. Los registros siguen disponibles.",
  };
  renderRadioText("report", run?.report || run?.error || progress[phase] ||
    "El equipo seguirá las instrucciones del encargo.");

  const available = state.engines.filter(engine => engine.available).map(engine => engine.id);
  const teamReady = !state.providerError
    && state.team.every((agent, slot) => !state.powered[slot] || available.includes(agent.engine));
  const blockingRun = state.runs.some(item => activePhases.has(item.phase));
  byId("prepare").hidden = Boolean(run) && !amend;
  byId("prepare").textContent = amend ? "Enviar indicación" : "Iniciar encargo";
  byId("prepare").disabled = state.pending || state.readingAttachments || (!amend && (!teamReady || blockingRun || Boolean(state.id)
    || (state.localDesktop && (!state.workspace || state.picking))));
  byId("approve").hidden = phase !== "approval" && !run?.resumable;
  byId("approve").textContent = run?.autonomous ? "Reanudar" : "Aprobar plan";
  byId("accept").hidden = !run?.can_accept;
  byId("new-run").hidden = !phase || activePhases.has(phase);
  const needsAction = !byId("approve").hidden || !byId("accept").hidden;
  const secondary = Boolean(run) && needsAction && !byId("new-run").hidden;
  const next = byId("new-run");
  const parent = secondary ? document.querySelector(".receiver-footer") : byId("run-form");
  if (next.parentElement !== parent) parent.append(next);
  next.className = secondary ? "stop-button" : "action-key";
  next.textContent = phase === "accepted" ? "Finalizado" : "Nuevo encargo";
  if (phase === "staffing") next.textContent = "Ajustar equipo";
  next.title = phase === "staffing" ? run.plan : "Iniciar un nuevo encargo";
  next.setAttribute("aria-label", phase === "accepted" ? "Finalizado. Iniciar un nuevo encargo" : next.textContent);
  byId("run-form").dataset.tone = needsAction || phase === "staffing" ? "mustard" : phase === "accepted" ? "petrol" : "green";
  byId("process-status").hidden = !phase || !byId("prepare").hidden || needsAction || !next.hidden;
  byId("process-status").textContent = phaseNames[phase] || "";
  byId("stop").hidden = !activePhases.has(phase);
  byId("stop").textContent = phase === "approval" ? "Descartar plan" : "Detener";
  for (const id of ["approve", "accept", "new-run", "stop"]) byId(id).disabled = state.pending;

  renderHistory();
  renderTerminals();
}

async function refresh() {
  const request = ++state.request;
  try {
    const runs = await api("/api/runs");
    if (request !== state.request) return;
    state.runs = runs;
    const chosen = state.id;
    const run = chosen ? await api(`/api/runs/${chosen}`) : null;
    if (request !== state.request) return;
    if (run?.phase !== state.run?.phase) {
      selectTab(defaultTab(run?.phase));
      if (run && !state.pending) notice(run.phase === "approval"
        ? "Ningún trabajador arrancará hasta tu aprobación." : phaseNames[run.phase]);
    }
    state.run = run;
    render();
  } catch (error) {
    if (request === state.request) notice(error.message, true);
  }
}

async function selectRun(id) {
  state.id = id;
  state.run = null;
  sessionStorage.setItem("contrapunto-run", id ?? "");
  selectTab("brief");
  if (!id) notice(state.runs.some(run => activePhases.has(run.phase))
    ? "Hay un encargo activo en el historial." : undefined);
  render();
  await refresh();
}

async function changeRun(action, body = {}) {
  if (state.pending) return;
  state.pending = true;
  ++state.request;
  render();
  try {
    const route = action === "create" ? "/api/runs" : `/api/runs/${state.id}/${action}`;
    const data = await api(route, body);
    if (action === "instruct") byId("brief").value = "";
    notice({instruct:"Indicación recibida por el equipo.",create: "El orquestador está preparando el plan.", approve: "Plan aprobado. Arrancando trabajadores.",
      stop: "Encargo detenido.", accept: "Entrega validada."}[action]);
    if (action === "create") {
      state.attachments = [];
      byId("brief").value = "";
      await selectRun(data.id);
    } else await refresh();
  } catch (error) {
    notice(error.message, true);
  } finally {
    state.pending = false;
    render();
  }
}

function providerOptions() {
  return state.engines.map(engine => {
    const suffix = " · " + (engine.reason || "no disponible");
    const option = new Option(engine.available ? engine.name : engine.name + suffix, engine.id);

    return option;
  });
}

function teamNotice(message) {
  const status = byId("team-notice");
  status.textContent = message;
  status.hidden = !message;
}

function updateProviderPicker(team) {
  const picker = byId("team-provider");
  const shared = team[0].engine && team.every(agent => agent.engine === team[0].engine);
  const mixed = !shared && team.every(agent => agent.engine);
  const available = state.engines.filter(engine => engine.available);
  picker.replaceChildren(new Option(mixed ? "Equipo personalizado" : "Selecciona un proveedor", ""),
    ...providerOptions());
  picker.value = shared ? team[0].engine : "";
  picker.disabled = !state.authenticated;
  byId("save-team").disabled = !state.authenticated || team.some(a => !Object.hasOwn(terminalProviders, a.engine));
  byId("logout").hidden = !state.authenticated;
  const provider = available.find(engine => engine.id === picker.value);
  byId("provider-note").textContent = provider?.defaultModel
    ? `Se aplica a los cuatro puestos. Modelo predeterminado: ${provider.defaultModel}.`
    : "Elige un proveedor para el orquestador y los tres trabajadores.";
  teamNotice(state.providerError || (state.engines.length && !available.length
    ? "Puedes guardar el equipo antes de conectar sus proveedores." : ""));
}

let openRouterCatalogRequest;

function loadOpenRouterCatalog() {
  if (!openRouterCatalogRequest) {
    openRouterCatalogRequest = api("/api/openrouter/models").finally(() => { openRouterCatalogRequest = null; });
  }
  return openRouterCatalogRequest;
}

function renderTeamFields(team) {
  const rows = team.map((agent, slot) => {
    const row = element("fieldset", "");
    row.className = "team-row";
    const title = element("legend", names[slot]);
    const label = element("label", "Proveedor");
    const select = element("select", "");
    select.name = `engine-${slot}`;
    select.required = true;
    select.append(new Option("Selecciona un proveedor", ""), ...providerOptions());
    select.value = agent.engine || "";
    label.append(select);

    const modelLabel = element("label", "Modelo");
    const model = element("input", "");
    const modelPicker = element("select", "");
    const modelField = `model-${slot}`;
    model.maxLength = 128;
    model.pattern = "[A-Za-z0-9][A-Za-z0-9_:.\\/@\\-]{0,127}";
    model.value = agent.model || "";
    const suggestions = element("datalist", "");
    suggestions.id = `models-${slot}`;
    model.setAttribute("list", suggestions.id);
    // Keep distinct labels so each label has exactly one associated form control.
    const modelPickerLabel = element("label", "Modelo");
    modelPickerLabel.append(modelPicker);
    modelLabel.append(model, suggestions);
    row.append(title, label, modelLabel);
    row.append(modelPickerLabel);
    const effortLabel = element("label", "Esfuerzo de razonamiento");
    const effort = element("select", "");
    effort.name = `effort-${slot}`;
    effortLabel.append(effort);
    row.append(effortLabel);

    const filterLabel = element("label", "Catálogo OpenRouter");
    const catalogFilter = element("select", "");
    const catalogStatus = element("small", "");
    catalogStatus.setAttribute("role", "status");
    catalogFilter.append(new Option("Todos los modelos", "all"), new Option("Solo gratuitos", "free"));
    filterLabel.append(catalogFilter, catalogStatus);
    row.append(filterLabel);
    let catalog = [];

    const updateOptions = (current = effort.value, keepStored = false) => {
      const engine = state.engines.find(item => item.id === select.value);
      model.placeholder = engine?.defaultModel || "Predeterminado";
      const profiles = engine?.effortProfiles || {};
      const modelId = modelPicker.disabled ? model.value.trim() : modelPicker.value;
      const levels = Object.hasOwn(profiles, modelId) ? profiles[modelId] : [];
      const effortName = level => select.value === "claude" && level === "xhigh" ? "Extra" : effortLabels[level] || level;
      effort.replaceChildren(new Option("Predeterminado", ""),
        ...levels.map(level => new Option(effortName(level), level)));
      if (keepStored && current && !levels.includes(current)) {
        effort.append(new Option(`${effortName(current)} · conservado`, current));
      }
      effort.value = keepStored || levels.includes(current) ? current : "";
      effort.disabled = !levels.length && !effort.value;
      effortLabel.title = levels.length ? "" : "Sin niveles de esfuerzo verificados para este modelo.";
    };
    const selectModelField = (saved = "") => {
      const isOpenRouter = select.value === "openrouter";
      const freeOnly = isOpenRouter && catalogFilter.value === "free";
      const usePicker = freeOnly || select.value === "codex" || select.value === "claude";
      const engine = state.engines.find(item => item.id === select.value);
      filterLabel.hidden = !isOpenRouter;
      modelPickerLabel.hidden = modelPicker.disabled = !usePicker;
      modelLabel.hidden = model.disabled = usePicker;
      modelPicker.name = usePicker ? modelField : "";
      model.name = usePicker ? "" : modelField;
      modelPicker.required = freeOnly;
      if (freeOnly) {
        const freeModels = catalog.filter(item => item.free);
        modelPicker.replaceChildren(new Option("Selecciona un modelo gratuito", ""),
          ...freeModels.map(item => new Option(item.name, item.id)));
        modelPicker.value = freeModels.some(item => item.id === saved) ? saved : "";
        return;
      }
      const choices = engine?.modelSuggestions || [];
      if (!usePicker) {
        suggestions.replaceChildren(...(isOpenRouter ? catalog.map(item => new Option(item.name, item.id))
          : choices.map(id => new Option(id, id))));
        model.value = saved;
        return;
      }
      modelPicker.replaceChildren(new Option("Predeterminado", ""),
        ...choices.map(id => new Option(engine?.modelNames?.[id] || id, id)));
      if (saved && !choices.includes(saved)) modelPicker.append(new Option(`Guardado · ${saved}`, saved));
      modelPicker.value = saved;
    };
    const refreshOpenRouter = async () => {
      if (select.value !== "openrouter") return;
      catalogStatus.textContent = "Cargando catálogo…";
      try {
        const result = await loadOpenRouterCatalog();
        if (select.value !== "openrouter") return;
        catalog = result.models;
        selectModelField(modelPicker.disabled ? model.value : modelPicker.value);
        catalogStatus.textContent = result.available ? "" : "Catálogo temporalmente no disponible.";
      } catch {
        catalogStatus.textContent = "Catálogo temporalmente no disponible.";
      }
    };
    selectModelField(agent.model || "");
    updateOptions(agent.effort || "", true);
    refreshOpenRouter();
    model.addEventListener("input", () => updateOptions());
    modelPicker.addEventListener("change", () => updateOptions());
    catalogFilter.addEventListener("change", () => {
      selectModelField(modelPicker.disabled ? model.value : modelPicker.value);
      updateOptions();
    });
    select.addEventListener("change", () => {
      catalogFilter.value = "all";
      selectModelField();
      updateOptions("");
      refreshOpenRouter();
    });
    if (slot > 0) {
      const wakeLabel = element("label", "Permitir encendido automático");
      const wake = element("input", "");
      wake.type = "checkbox";
      wake.name = `wake-${slot}`;
      wake.checked = agent.autoWake !== false;
      const updateWake = () => {
        wakeLabel.hidden = !["codex", "claude", "openrouter"].includes(select.value);
        wakeLabel.title = select.value === "openrouter" ? "Solo modelos gratuitos" : "Solo con sesión de suscripción";
      };
      updateWake();
      select.addEventListener("change", updateWake);
      wakeLabel.className = "wake-permission";
      wakeLabel.prepend(wake);
      row.append(wakeLabel);
      const roleLabel = element("label", "Función");
      const choice = element("select", "");
      choice.name = `role-choice-${slot}`;
      choice.append(...roleChoices.map(value => new Option(value, value)), new Option("Personalizada", "_custom"));
      const role = element("input", "");
      role.name = `role-${slot}`;
      const saved = agent.role || defaultRoles[slot];
      choice.value = agent.rolePrompt || !roleChoices.includes(saved) ? "_custom" : saved;
      role.value = choice.value === "_custom" ? saved : "";
      role.maxLength = 60;
      const custom = element("label", "Nombre de la función");
      const promptLabel = element("label", "Prompt de la función (opcional)");
      const rolePrompt = element("textarea", "");
      rolePrompt.name = `role-prompt-${slot}`;
      rolePrompt.rows = 3;
      rolePrompt.maxLength = 2000;
      rolePrompt.value = agent.rolePrompt || "";
      promptLabel.append(rolePrompt);
      const toggleCustom = () => {
        custom.hidden = promptLabel.hidden = choice.value !== "_custom";
        role.required = !custom.hidden;
        role.disabled = rolePrompt.disabled = custom.hidden;
      };
      custom.append(role);
      roleLabel.append(choice);
      toggleCustom();
      choice.addEventListener("change", toggleCustom);
      row.append(roleLabel, custom, promptLabel);
    }
    return row;
  });
  byId("team-fields").replaceChildren(...rows);
  updateProviderPicker(team);
}

function readTeam(form) {
  const data = new FormData(form);
  return names.map((name, slot) => ({
    engine: data.get(`engine-${slot}`) || "",
    model: (data.get(`model-${slot}`) || "").trim(),
    effort: data.get(`effort-${slot}`) || "",
    autoWake: slot > 0 && data.has(`wake-${slot}`),
    role: slot ? (data.get(`role-choice-${slot}`) === "_custom"
      ? (data.get(`role-${slot}`) || "").trim() : data.get(`role-choice-${slot}`)) : name,
    rolePrompt: (data.get(`role-prompt-${slot}`) || "").trim(),
  }));
}

async function detectEngines() {
  try {
    state.engines = await api("/api/engines");
    state.authenticated = true;
    state.providerError = "";
  } catch (error) {
    state.providerError = error.message;
    render();
    throw error;
  }
  const available = state.engines.filter(item => item.available);
  const first = available.find(item => item.kind === "cli") || available.find(item => item.id === "openrouter");
  state.team = state.team.map(agent => agent.engine || !first ? agent :
    {...agent, engine: first.id, model: first.id === "openrouter" ? "openrouter/free" : ""});
  render();
}

function enteredCredentials() {
  return Object.fromEntries(Object.keys(terminalProviders)
    .map(id => [id, byId("key-" + id).value.trim()]).filter(([, value]) => value));
}

function showCredentialStatus() {
  const place = state.localDesktop ? "este PC" : "el servidor";
  byId("credential-location").textContent = "Las claves se guardan en " + place + ". Introduce solo las que quieras añadir o cambiar.";
  for (const id of Object.keys(terminalProviders)) {
    const status = state.credentialStatus?.[id];
    byId("credential-" + id).textContent = ({saved: "Guardada", environment: "Configurada en el entorno", empty: "Sin clave guardada"})[status] || "";
  }
  byId("save-credentials").disabled = !state.authenticated || state.savingCredentials;
}

byId("save-credentials").addEventListener("click", async () => {
  const credentials = enteredCredentials();
  const feedback = byId("credential-feedback");
  if (!Object.keys(credentials).length) { feedback.textContent = "Introduce al menos una clave."; return; }
  if (state.savingCredentials) return;
  state.savingCredentials = true;
  showCredentialStatus();
  try {
    const result = await api("/api/credentials", credentials);
    state.credentialStatus = result.credentialStatus;
    for (const id of Object.keys(credentials)) byId("key-" + id).value = "";
    feedback.textContent = state.localDesktop ? "Claves guardadas en este PC." : "Claves guardadas en el servidor.";
    const draft = readTeam(byId("team-form"));
    await detectEngines();
    renderTeamFields(draft.map((agent, slot) => agent.engine ? agent : {...agent, engine: state.team[slot].engine, model: state.team[slot].model}));
  } catch (error) {
    feedback.textContent = error.message;
  } finally { state.savingCredentials = false; showCredentialStatus(); }
});

byId("open-team").addEventListener("click", () => {
  byId("credential-feedback").textContent = "";
  showCredentialStatus();
  byId("team-advanced").open = false;
  renderTeamFields(state.team);
  byId("team-dialog").showModal();
});
byId("team-provider").addEventListener("change", event => {
  const engine = event.target.value;
  const draft = readTeam(byId("team-form"));
  if (!engine) {
    updateProviderPicker(draft);
    return;
  }
  renderTeamFields(draft.map(agent => agent.engine === engine ? agent : {...agent, engine, model: "", effort: ""}));
});
byId("team-fields").addEventListener("change", event => {
  if (event.target.matches("select")) updateProviderPicker(readTeam(byId("team-form")));
});
byId("team-form").addEventListener("invalid", () => { byId("team-advanced").open = true; }, true);
byId("detect").addEventListener("click", async () => {
  const button = byId("detect");
  const before = readTeam(byId("team-form"));
  button.disabled = true;
  try {
    await detectEngines();
    renderTeamFields(before.map((agent, slot) => ({...agent, engine: agent.engine || state.team[slot].engine})));
  } catch {
    updateProviderPicker(before);
  } finally {
    button.disabled = false;
  }
});
byId("logout").addEventListener("click", async event => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await api("/api/session/logout", {});
    location.reload();
  } catch (error) {
    teamNotice(error.message);
    button.disabled = false;
  }
});
byId("team-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (byId("save-team").disabled) return;
  const team = readTeam(event.currentTarget);
  if (team.some(agent => !agent.role)) {
    byId("team-advanced").open = true;
    teamNotice("Escribe la función de cada trabajador.");
    return;
  }
  const credentials = enteredCredentials();
  byId("save-team").disabled = true;
  try {
    await api("/api/team", {team, credentials});
    state.team = team;
    for (const id of Object.keys(credentials)) state.credentialStatus[id] = "saved";
    for (const id of Object.keys(terminalProviders)) byId("key-" + id).value = "";
    byId("team-dialog").close();
    notice(state.localDesktop ? "Equipo guardado en este PC." : "Equipo guardado en el servidor.");
    await detectEngines();
  } catch (error) {
    if (byId("team-dialog").open) teamNotice(error.message); else notice(error.message, true);
  } finally { byId("save-team").disabled = !state.authenticated; }
  render();
});
document.querySelectorAll("[data-close]").forEach(button => {
  button.addEventListener("click", () => byId(button.dataset.close).close());
});
byId("terminal-dialog").addEventListener("close", () => { state.expanded = null; });
async function chooseFolder() {
  if (state.picking || state.run || !state.authenticated) return;
  state.picking = true;
  render();
  try {
    const result = await api("/api/workspace/pick", {});
    state.workspace = result.workspace || "";
    if (state.workspace) notice("Carpeta de trabajo en este PC: " + state.workspace);
  } catch (error) { notice(error.message, true); }
  finally { state.picking = false; render(); }
}
byId("choose-pc").addEventListener("click", () => {
  if (state.localDesktop) { chooseFolder(); return; }
  const fragment = new URLSearchParams({encargo: byId("brief").value});
  byId("open-pc").href = "http://127.0.0.1:8129/#elegir?" + fragment;
  byId("pc-transfer-status").hidden = !state.attachments.length;
  byId("pc-transfer-status").textContent = "Los adjuntos pasarán directamente a la pestaña del PC. Si allí aún no aparece el clip, descarga el paquete actualizado.";
  byId("pc-dialog").showModal();
});
// Mantener los documentos en el navegador al pasar del panel público al motor del PC.
const pcOrigin = "http://127.0.0.1:8129";
let pcTransfer = null;
byId("open-pc").addEventListener("click", event => {
  if (!state.attachments.length) return;
  event.preventDefault();
  const ticket = Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16).padStart(8, "0")).join("");
  const params = new URLSearchParams({encargo: byId("brief").value, origen: location.origin, ticket});
  const target = window.open(pcOrigin + "/#elegir-adjuntos?" + params, "_blank");
  if (!target) { notice("Permite abrir la pestaña del PC para llevar los adjuntos.", true); return; }
  pcTransfer = {target, ticket, docs: state.attachments.slice()};
});
window.addEventListener("message", event => {
  if (!pcTransfer || event.origin !== pcOrigin || event.source !== pcTransfer.target ||
      event.data?.type !== "econexo-pedir-adjuntos" || event.data.ticket !== pcTransfer.ticket) return;
  pcTransfer.target.postMessage({type: "econexo-adjuntos", ticket: pcTransfer.ticket, docs: pcTransfer.docs}, pcOrigin);
  pcTransfer = null;
});

function receivePcAttachments(params) {
  const origin = params.get("origen");
  const ticket = params.get("ticket");
  if (!ticket) return Promise.resolve([]);
  const opener = window.opener;
  if (!opener || !/^https?:\/\//.test(origin || "") || new URL(origin).origin !== origin) {
    throw new Error("Vuelve a elegir los adjuntos con el clip del panel local.");
  }
  return new Promise((resolve, reject) => {
    const stop = () => { clearTimeout(timer); window.removeEventListener("message", receive); };
    const receive = event => {
      if (event.source !== opener || event.origin !== origin || event.data?.type !== "econexo-adjuntos" ||
          event.data.ticket !== ticket) return;
      stop();
      const docs = event.data.docs;
      if (!Array.isArray(docs) || docs.length > limits.count || !docs.every(doc => doc && typeof doc.name === "string" &&
          /\.(md|txt)$/i.test(doc.name) && typeof doc.content === "string") ||
          docs.reduce((sum, doc) => sum + new TextEncoder().encode(doc.content).length, 0) > limits.bytes) {
        reject(new Error("Vuelve a elegir los adjuntos con el clip del panel local."));
      } else resolve(docs);
    };
    const timer = setTimeout(() => {
      stop();
      reject(new Error("El panel de origen no respondió. Vuelve a elegir los adjuntos con el clip local."));
    }, 5000);
    window.addEventListener("message", receive);
    opener.postMessage({type: "econexo-pedir-adjuntos", ticket}, origin);
  });
}
byId("login-pc").hidden = location.origin === "http://127.0.0.1:8129";
byId("login-pc").addEventListener("click", () => byId("pc-dialog").showModal());
byId("workspace").addEventListener("input", event => {
  state.workspace = event.target.value;
  localStorage.setItem("contrapunto-workspace", state.workspace);
  radioDial.update(state.workspace, false);
});
byId("history").addEventListener("change", event => selectRun(Number(event.target.value) || null));
byId("attach").addEventListener("click", () => byId("attachment-picker").click());
byId("attachment-picker").addEventListener("change", async event => {
  const files = Array.from(event.target.files);
  event.target.value = "";
  if (!files.length || state.readingAttachments || state.id || state.pending) return;
  state.readingAttachments = true;
  render();
  try {
    const docs = [...state.attachments];
    const names = new Set(docs.map(doc => doc.name.toLowerCase()));
    let total = docs.reduce((sum, doc) => sum + new TextEncoder().encode(doc.content).length, 0);
    if (docs.length + files.length > limits.count) throw new Error("Se admiten hasta " + limits.count + " documentos adjuntos.");
    for (const file of files) {
      if (!/\.(md|txt)$/i.test(file.name)) throw new Error("Elige archivos .md o .txt.");
      if (names.has(file.name.toLowerCase())) throw new Error("Ya hay un adjunto con el nombre " + file.name + ".");
      total += file.size;
      if (total > limits.bytes) throw new Error("Los adjuntos superan los " + limits.bytes.toLocaleString("es-ES") + " bytes disponibles.");
      const bytes = await file.arrayBuffer();
      let content;
      try { content = new TextDecoder("utf-8", {fatal: true}).decode(bytes); } catch { /* Informar junto al encargo. */ }
      if (content === undefined || content.includes("\0")) throw new Error(file.name + " debe ser texto UTF-8.");
      names.add(file.name.toLowerCase());
      docs.push({name: file.name, content});
    }
    if (!state.id) state.attachments = docs;
  } catch (error) { notice(error.message, true); }
  finally { state.readingAttachments = false; render(); }
});
byId("run-form").addEventListener("submit", event => {
  event.preventDefault();
  if (byId("prepare").disabled) return;
  if (state.id) { changeRun("instruct",{message: byId("brief").value}); return; }
  const agents = state.team.map((agent, terminal) => ({...agent, terminal, standby: !state.powered[terminal]}))
    .filter(agent => !agent.standby || (agent.autoWake !== false && ["codex", "claude", "openrouter"].includes(agent.engine)));
  changeRun("create", {brief: byId("brief").value, workspace: state.workspace, agents, attachments: state.attachments});
});
byId("approve").addEventListener("click", () => changeRun("approve"));
byId("accept").addEventListener("click", () => changeRun("accept"));
byId("stop").addEventListener("click", () => changeRun("stop"));
byId("new-run").addEventListener("click", async () => {
  const previous = state.run?.phase === "staffing" ? state.run : null;
  if (previous?.attachmentNames?.length) {
    try { state.attachments = await api("/api/runs/" + previous.id + "/attachments"); }
    catch (error) { notice(error.message, true); return; }
  }
  await selectRun(null);
  if (previous) {
    byId("brief").value = previous.brief;
    state.workspace = previous.workspace;
    notice(previous.plan);
    render();
  }
  byId("brief").focus();
});
tabs.forEach((tab, index) => {
  const button = byId(`tab-${tab}`);
  button.addEventListener("click", () => selectTab(tab));
  button.addEventListener("keydown", event => {
    const direction = {ArrowLeft: -1, ArrowRight: 1}[event.key];
    if (!direction && !["Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
      : (index + direction + tabs.length) % tabs.length;
    selectTab(tabs[next], true);
  });
});

async function start(key) {
  render();
  if (key) {
    try {
      await api("/api/session", {}, {"X-Contrapunto-Key": key});
    } catch (error) {
      notice(error.message, true);
    }
  }
  try {
    const config = await api("/api/team");
    state.authenticated = true;
    state.supportsAttachments = config.supportsAttachments === true;
    limits = config.limits || {brief:12000, count:16, bytes:100000};
    byId("brief").maxLength = limits.brief;
    state.credentialStatus = config.credentialStatus || {};
    state.localDesktop = config.localDesktop === true;
    if (state.localDesktop) state.workspace = config.selectedFolder || "";
    if (config.team) state.team = config.team;
    else if (loadTeam().every(a => Object.hasOwn(terminalProviders, a.engine))) {
      await api("/api/team", {team: loadTeam(), onlyIfEmpty: true});
      state.team = (await api("/api/team")).team;
    }
    await detectEngines();
    const runs = await api("/api/runs");
    state.runs = runs;
    const lastId = Number(sessionStorage.getItem("contrapunto-run"));
    const last = runs.find(run => run.id === lastId) || runs.find(run => activePhases.has(run.phase));
    await selectRun(last?.id ?? null);
    if (state.localDesktop && /^#elegir(?:-adjuntos)?(?:\?|$)/.test(location.hash)) {
      const params = new URLSearchParams(location.hash.split("?")[1] || "");
      const draft = params.get("encargo");
      history.replaceState(null, "", location.pathname);
      if (!runs.some(run => activePhases.has(run.phase))) {
        await selectRun(null);
        if (draft) byId("brief").value = draft;
        if (params.has("ticket") && !state.supportsAttachments) {
          throw new Error("Reabre el panel con el paquete de Windows actualizado para recibir los adjuntos.");
        }
        state.attachments = await receivePcAttachments(params);
        render();
        await chooseFolder();
      } else {
        notice("Termina o detén el encargo activo antes de cambiar de carpeta.", true);
      }
    }
    if (!state.engines.some(item => item.available)) {
      notice("Abre Equipo para conectar un proveedor y preparar el primer plan.", true);
    }
  } catch (error) {
    notice(error.message, true);
  }
  if (byId("team-dialog").open) renderTeamFields(state.team);
}

byId("login-form").addEventListener("submit", async event => {
  event.preventDefault();
  const field = byId("login-password");
  try {
    await api("/api/session", {password: field.value});
    field.value = "";
    byId("login-error").textContent = "";
    byId("login-dialog").close();
    await start("");
  } catch (error) { byId("login-error").textContent = error.message; }
});
byId("open-team").addEventListener("click", () => {
  if (!state.authenticated && !byId("login-dialog").open) byId("login-dialog").showModal();
});
byId("team-dialog").addEventListener("close", () => {
  for (const id of Object.keys(terminalProviders)) byId("key-" + id).value = "";
});

function createRadioDial() {
  const button = byId("choose-pc");
  const ctx = byId("dial-face").getContext("2d");
  const strip = document.createElement("canvas");
  let path, searching = false, started = 0, ticker = 0;
  let needle = 0.59, origin = needle, destination = needle;
  let frame = 0, lastDraw = -100;

  function makeLettering(name) {
    const ink = strip.getContext("2d");
    const font = 'bold 12px Consolas, monospace';
    ink.font = font;
    strip.width = Math.ceil(ink.measureText(name).width) + 2;
    strip.height = 16;
    ink.font = font;
    ink.fillText(name, 1, 12);
    const mask = ink.getImageData(0, 0, strip.width, strip.height);
    const dots = document.createElement("canvas");
    dots.width = strip.width * 4;
    dots.height = 64;
    const paint = dots.getContext("2d");
    paint.fillStyle = "#ecdec4";
    for (let y = 0; y < 16; y++) {
      for (let x = 0; x < strip.width; x++) {
        if (mask.data[(y * strip.width + x) * 4 + 3] < 65) continue;
        paint.beginPath();
        paint.arc(4*x + 2, 4*y + 2, 1.55, 0, 2*Math.PI);
        paint.fill();
      }
    }
    return dots;
  }
  let lettering = makeLettering("Elegir carpeta");

  function draw(now) {
    frame = 0;
    const reduced = reducedMotion.matches;
    if (now - lastDraw >= 32 || reduced) {
      lastDraw = now;
      const elapsed = Math.max(0, (now - started) / 1000);
      if (searching && !reduced) {
        needle = (1 - Math.cos(Math.acos(1 - 2*origin) + 2.35*elapsed)) / 2;
      } else {
        const ease = reduced ? 1 : 1 - Math.pow(1 - Math.min(1, elapsed / 0.85), 3);
        needle = origin + (destination - origin)*ease;
      }
      ctx.clearRect(0, 0, 600, 144);
      const width = lettering.width;
      const period = Math.max(630, width + 76);
      const initial = Math.max(5, (600 - width)/2);
      const left = reduced ? initial : (path ? 598 : initial) - ((now - ticker)*0.043 % period);
      for (let x = left - period; x < 600; x += period) {
        if (x + width > 0) ctx.drawImage(lettering, x, 0);
      }
      ctx.fillStyle = "#c8b699";
      for (let i = 0; i <= 50; i++) {
        ctx.fillRect(23 + i*11.05, 78, i%10 ? 1.6 : 2.6, i%10 ? (i%2 ? 10 : 16) : 22);
      }
      ctx.textAlign = "center";
      ctx.font = "bold 22px Georgia, serif";
      for (let i = 0; i <= 5; i++) ctx.fillText(String(88 + i*4), 23 + i*110.5, 129);
      const x = 23 + 552.5*needle;
      ctx.fillStyle = "#7b291e";
      ctx.fillRect(x-4, 54, 9, 81);
      ctx.fillStyle = "#ca4f37";
      ctx.fillRect(x-4, 54, 6, 79);
      ctx.fillStyle = "#e08a69";
      ctx.fillRect(x-4, 54, 1.4, 76);
    }
    if (!reduced && !document.hidden) frame = requestAnimationFrame(draw);
  }
  function wake() {
    if (!frame && !document.hidden) frame = requestAnimationFrame(draw);
  }
  document.addEventListener("visibilitychange", wake);
  reducedMotion.addEventListener("change", wake);
  return {
    update(value, picking) {
      if (value === path && picking === searching) return;
      const now = performance.now();
      if (value !== path) {
        const name = value.split(/[\\/]/).filter(Boolean).pop() || value || "Elegir carpeta";
        lettering = makeLettering(name);
        path = value;
        ticker = now;
        button.title = value || "Elegir carpeta";
        button.setAttribute("aria-label", value ? "Elegir carpeta. Actual: " + value : "Elegir carpeta");
      }
      let hash = 0;
      for (const ch of value) hash = (Math.imul(31, hash) + ch.codePointAt(0)) >>> 0;
      destination = value ? 0.1 + (hash % 801)/1000 : 0.59;
      origin = needle;
      started = now;
      searching = picking;
      wake();
    },
  };
}
const radioDial = createRadioDial();
let startup = start(takeLinkKey() || savedKey);
window.addEventListener("hashchange", () => {
  const key = takeLinkKey();
  if (key) startup = startup.then(() => start(key));
});
startup.finally(() => {
  setInterval(() => { if (state.authenticated && !state.pending) refresh(); }, 950);
});
