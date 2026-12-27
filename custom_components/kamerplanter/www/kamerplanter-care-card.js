/**
 * Kamerplanter Care Card — Custom Lovelace Card (REQ-030)
 *
 * Displays overdue, today, and upcoming care tasks grouped by urgency.
 * Each row shows plant name + task type. With `interactive: true` every row
 * also renders state-dependent action buttons (▶ start / ✓ complete / ⏭ skip)
 * wired to the kamerplanter.start_task / complete_task / skip_task services.
 * With `interactive: false` (default) the card is read-only (no buttons).
 *
 * Data sources:
 *   - hub sensor "tasks_due_today" (today + upcoming)
 *   - hub sensor "tasks_overdue" (overdue tasks)
 * Both are found by translation key; entity_due / entity_overdue override that.
 *
 * Configuration (in Lovelace YAML):
 *   type: custom:kamerplanter-care-card
 *   title: Pflege-Dashboard         # optional
 *   upcoming_days: 3                # optional, default 3
 *   interactive: true               # optional, default false (read-only)
 */

import {
  KamerplanterCardEditor,
  escapeAttr,
  escapeHtml,
  findEntityId,
  isUnavailable,
  t,
} from "./kamerplanter-card-common.js";

const CARD_VERSION = "1.4.0";

/**
 * English entity IDs that earlier versions used as fixed defaults. The editor
 * wrote them into saved configs, so they mean "default" and not an override.
 */
const DEFAULT_ENTITY_DUE = "sensor.kamerplanter_tasks_due_today";
const DEFAULT_ENTITY_OVERDUE = "sensor.kamerplanter_tasks_overdue";

/** Calendar day (YYYY-MM-DD) ``days`` from today in the HA time zone. */
function localDay(hass, days) {
  // The "sv" locale formats dates as YYYY-MM-DD.
  const today = new Intl.DateTimeFormat("sv", {
    timeZone: hass.config?.time_zone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
  // Plain calendar arithmetic; UTC keeps DST changes out of it.
  const day = new Date(`${today}T00:00:00Z`);
  day.setUTCDate(day.getUTCDate() + days);
  return day.toISOString().slice(0, 10);
}

/* ================================================================== *
 *  i18n — card-local de/en catalog (WP-16)                            *
 * ================================================================== */

/**
 * Card-lokaler Übersetzungskatalog. Auflösung über ``t(CATALOG, key, hass)``
 * aus dem gemeinsamen Modul — deutsche HA-Nutzer sehen deutsche Texte,
 * alle anderen Locales fallen auf Englisch zurück. ``{0}``-Platzhalter
 * werden über die positionsbasierten Argumente von ``t`` ersetzt.
 */
const CATALOG = {
  de: {
    default_title: "Kamerplanter Pflege",
    preview_title: "Pflege-Dashboard",
    all_done_title: "Alles erledigt!",
    all_done_subtitle: "Keine Pflegeaufgaben ausstehend.",
    unavailable_title: "Pflegedaten nicht verfügbar",
    unavailable_subtitle: "Die Aufgaben-Sensoren sind derzeit nicht erreichbar.",
    section_overdue: "Überfällig ({0})",
    section_today: "Heute fällig ({0})",
    section_upcoming: "Anstehend ({0})",
    task_care: "Pflege",
    // Konkrete Pflegeart je ReminderType-Slug (Backend liefert engl. Slugs im
    // Task-Namen "<Pflanze> — <slug>"). Fehlt ein Slug, greift ein aufbereiteter
    // Fallback (Unterstriche → Leerzeichen) in ``_taskTypeLabel``.
    tasktype_watering: "Gießen",
    tasktype_fertilizing: "Düngen",
    tasktype_repotting: "Umtopfen",
    tasktype_pest_check: "Schädlingskontrolle",
    tasktype_location_check: "Standortkontrolle",
    tasktype_humidity_check: "Luftfeuchte prüfen",
    tasktype_deadheading: "Verblühtes entfernen",
    tasktype_tuber_dig: "Knollen ausgraben",
    tasktype_storage_check: "Lagerkontrolle",
    tasktype_spring_uncover: "Frühjahr: abdecken entfernen",
    tasktype_winter_protection: "Winterschutz",
    tasktype_dormancy_health_check: "Ruhephase prüfen",
    tasktype_quarter_climate_check: "Winterquartier-Klima prüfen",
    unknown_plant: "Unbekannt",
    status_in_progress: "In Arbeit",
    action_start: "Starten",
    action_complete: "Erledigt",
    action_skip: "Überspringen",
    skip_confirm: "Zum Bestätigen erneut tippen",
    action_failed: 'Aktion „{0}“ fehlgeschlagen: {1}',
    unknown_error: "Unbekannter Fehler",
    badge_overdue: "{0} überfällige Aufgaben",
    badge_due: "{0} heute fällige Aufgaben",
    badge_ok: "Keine offenen Aufgaben",
    badge_warn: "Pflegedaten nicht verfügbar",
  },
  en: {
    default_title: "Kamerplanter Care",
    preview_title: "Care dashboard",
    all_done_title: "All done!",
    all_done_subtitle: "No care tasks pending.",
    unavailable_title: "Care data unavailable",
    unavailable_subtitle: "The task sensors are currently unreachable.",
    section_overdue: "Overdue ({0})",
    section_today: "Due today ({0})",
    section_upcoming: "Upcoming ({0})",
    task_care: "Care",
    // Concrete care activity per ReminderType slug (see the German block above).
    tasktype_watering: "Watering",
    tasktype_fertilizing: "Fertilizing",
    tasktype_repotting: "Repotting",
    tasktype_pest_check: "Pest check",
    tasktype_location_check: "Location check",
    tasktype_humidity_check: "Humidity check",
    tasktype_deadheading: "Deadheading",
    tasktype_tuber_dig: "Dig up tubers",
    tasktype_storage_check: "Storage check",
    tasktype_spring_uncover: "Spring uncover",
    tasktype_winter_protection: "Winter protection",
    tasktype_dormancy_health_check: "Dormancy check",
    tasktype_quarter_climate_check: "Winter-quarter climate check",
    unknown_plant: "Unknown",
    status_in_progress: "In progress",
    action_start: "Start",
    action_complete: "Complete",
    action_skip: "Skip",
    skip_confirm: "Tap again to confirm",
    action_failed: 'Action "{0}" failed: {1}',
    unknown_error: "Unknown error",
    badge_overdue: "{0} overdue tasks",
    badge_due: "{0} tasks due today",
    badge_ok: "No pending tasks",
    badge_warn: "Care data unavailable",
  },
};

/* ================================================================== *
 *  Styles (shared between preview and live render)                    *
 * ================================================================== */

const CARE_STYLES = `
        :host {
          display: block;
          overflow: hidden;
          box-sizing: border-box;
        }
        ha-card {
          padding: 16px;
          overflow: hidden;
        }
        /* Collapse the last section's trailing margin so the card's bottom
           padding is not doubled — matches upstream card density (issue #64). */
        ha-card > *:last-child {
          margin-bottom: 0;
        }
        .header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          margin-bottom: 12px;
        }
        .header-title {
          font-size: 1.1rem;
          font-weight: 500;
          color: var(--primary-text-color);
        }
        .badge {
          display: inline-flex;
          align-items: center;
          justify-content: center;
          min-width: 24px;
          height: 24px;
          border-radius: 12px;
          padding: 0 6px;
          font-size: 0.8rem;
          font-weight: 600;
          color: #fff;
        }
        .badge-overdue {
          background-color: var(--error-color, #f44336);
        }
        .badge-due {
          background-color: var(--warning-color, #ff9800);
        }
        .badge-ok {
          background-color: var(--success-color, #4caf50);
        }
        .badge-warn {
          background-color: var(--warning-color, #ff9800);
        }
        .section-label {
          font-size: 0.75rem;
          font-weight: 600;
          text-transform: uppercase;
          letter-spacing: 0.08em;
          margin: 12px 0 6px 0;
          padding: 0;
        }
        .section-overdue .section-label {
          color: var(--error-color, #f44336);
        }
        .section-today .section-label {
          color: var(--warning-color, #ff9800);
        }
        .section-upcoming .section-label {
          color: var(--info-color, var(--primary-color, #03a9f4));
        }
        .task-row {
          display: flex;
          align-items: center;
          padding: 8px 0;
          border-bottom: 1px solid var(--divider-color, rgba(0,0,0,0.12));
          gap: 12px;
        }
        .task-row:last-child {
          border-bottom: none;
        }
        .task-icon {
          --mdc-icon-size: 20px;
          color: var(--secondary-text-color);
          flex-shrink: 0;
        }
        .overdue .task-icon {
          color: var(--error-color, #f44336);
        }
        .today .task-icon {
          color: var(--warning-color, #ff9800);
        }
        .task-info {
          flex: 1;
          display: flex;
          flex-direction: column;
          min-width: 0;
        }
        .plant-name {
          font-size: 0.9rem;
          font-weight: 500;
          color: var(--primary-text-color);
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .task-type {
          font-size: 0.75rem;
          color: var(--secondary-text-color);
          /* Labels are already correctly cased & localised in JS
             (_taskTypeLabel), so no CSS capitalize — it would mis-case
             multi-word German labels like "Knollen ausgraben". */
        }
        .task-status {
          font-weight: 600;
          color: var(--primary-color, #03a9f4);
        }
        .task-actions {
          display: flex;
          align-items: center;
          gap: 6px;
          flex-shrink: 0;
        }
        .action-btn {
          /* A11y (WP-17, Finding B3): >=44px Touch-Ziel. Die farbige Flaeche
             bleibt optisch bei ~34px — das 5px-Padding vergroessert nur die
             klickbare Hit-Area, waehrend background-clip: content-box den
             Hintergrund weiter auf den inneren Kreis begrenzt. */
          box-sizing: border-box;
          display: inline-flex;
          align-items: center;
          justify-content: center;
          width: 44px;
          height: 44px;
          min-width: 44px;
          padding: 5px;
          background-clip: content-box;
          border-radius: 50%;
          border: none;
          cursor: pointer;
          transition: background-color 0.2s, opacity 0.2s;
          color: #fff;
        }
        .action-btn:hover {
          opacity: 0.85;
        }
        .action-btn:active {
          opacity: 0.7;
        }
        .action-btn:disabled {
          opacity: 0.4;
          cursor: not-allowed;
        }
        /* Sichtbarer Tastaturfokus (WP-17, Finding B4). :focus-visible zeigt
           den Ring nur bei Keyboard-Navigation, nicht bei Maus-/Touch-Klick. */
        .action-btn:focus-visible {
          outline: 2px solid var(--primary-color, #03a9f4);
          outline-offset: 2px;
        }
        .start-btn {
          background-color: var(--primary-color, #03a9f4);
        }
        .complete-btn {
          background-color: var(--success-color, #4caf50);
        }
        .skip-btn {
          /* Theme-taugliche Flaeche: --secondary-background-color kontrastiert
             in Light- UND Dark-Mode zuverlaessig mit --secondary-text-color
             (Icon-Farbe unten), anders als die frueher genutzte Textfarbe mit
             weissem Icon. */
          background-color: var(--secondary-background-color, #e0e0e0);
        }
        .skip-btn .btn-icon {
          color: var(--secondary-text-color);
        }
        .skip-btn.confirm {
          background-color: var(--warning-color, #ff9800);
        }
        .skip-btn.confirm .btn-icon {
          color: #fff;
        }
        .btn-icon {
          --mdc-icon-size: 18px;
          color: #fff;
        }
        .empty-state {
          display: flex;
          flex-direction: column;
          align-items: center;
          padding: 24px 16px;
          color: var(--secondary-text-color);
          text-align: center;
        }
        .empty-state ha-icon {
          --mdc-icon-size: 48px;
          color: var(--success-color, #4caf50);
          margin-bottom: 12px;
        }
        .empty-state .title {
          font-size: 1rem;
          font-weight: 500;
          margin-bottom: 4px;
        }
        .empty-state .subtitle {
          font-size: 0.85rem;
        }
        .warning-state {
          display: flex;
          flex-direction: column;
          align-items: center;
          padding: 24px 16px;
          color: var(--secondary-text-color);
          text-align: center;
        }
        .warning-state ha-icon {
          --mdc-icon-size: 48px;
          color: var(--warning-color, #ff9800);
          margin-bottom: 12px;
        }
        .warning-state .title {
          font-size: 1rem;
          font-weight: 500;
          margin-bottom: 4px;
          color: var(--primary-text-color);
        }
        .warning-state .subtitle {
          font-size: 0.85rem;
        }
`;

/** Care card editor schema (built per-render so the entity picker can be
 *  filtered against the live hass states). */
function careCardSchema(hass) {
  // The card needs the two hub task-aggregate sensors (tasks_due_today /
  // tasks_overdue) -- they are the only sensors exposing a `plants` list
  // attribute, which the card renders as the grouped task list. Per-plant IPM
  // sensors (pest pressure, Karenz, days-since-inspection) carry a single
  // value and would leave the card empty, so we steer the entity picker to the
  // aggregate sensors and spell out the default in a helper text.
  const taskSensors = hass
    ? Object.keys(hass.states).filter(
        (eid) =>
          eid.startsWith("sensor.") &&
          Array.isArray(hass.states[eid]?.attributes?.plants),
      )
    : [];
  // Restrict the picker to the aggregate sensors when we can find them;
  // otherwise fall back to all sensors so the field is never empty/unusable.
  const sensorSelector = taskSensors.length
    ? { entity: { include_entities: taskSensors } }
    : { entity: { domain: ["sensor"] } };
  return [
    { name: "title",         label: "Titel",         selector: { text: {} } },
    { name: "upcoming_days", label: "Vorschau Tage", selector: { number: { min: 1, max: 14, step: 1 } } },
    {
      name: "interactive",
      label: "Interaktiv (Aktions-Buttons)",
      helper:
        "Aktiviert pro Aufgabe Start-/Erledigt-/Überspringen-Buttons. Aus (Standard): schreibgeschützte Ansicht ohne Buttons.",
      selector: { boolean: {} },
    },
    {
      name: "entity_due",
      label: "F\u00e4llig-Heute Sensor (optional)",
      helper:
        "Standard: automatisch erkannter Hub-Sensor mit heute & demn\u00e4chst f\u00e4lligen Aufgaben. Leer lassen f\u00fcr den Standard; keine Einzelpflanzen-Sensoren w\u00e4hlen.",
      selector: sensorSelector,
    },
    {
      name: "entity_overdue",
      label: "\u00dcberf\u00e4llig Sensor (optional)",
      helper:
        "Standard: automatisch erkannter Hub-Sensor mit \u00fcberf\u00e4lligen Aufgaben. Leer lassen f\u00fcr den Standard; keine Einzelpflanzen-Sensoren w\u00e4hlen.",
      selector: sensorSelector,
    },
  ];
}

/**
 * Kamerplanter Care Card Editor — shared ha-form editor base
 * (UI-NFR-015 §2.1). No Shadow DOM (UI-NFR-015 R-022).
 */
class KamerplanterCareCardEditor extends KamerplanterCardEditor {
  _defaultConfig() {
    // Kein Default-Titel: der leere Titel wird im Live-Render lokalisiert
    // (WP-16) auf die Locale des Nutzers aufgeloest.
    return {
      title: "",
      upcoming_days: 3,
      interactive: false,
    };
  }

  _schema(hass) {
    return careCardSchema(hass);
  }

  get _usesHelpers() {
    return true;
  }
}
customElements.define("kamerplanter-care-card-editor", KamerplanterCareCardEditor);

class KamerplanterCareCard extends HTMLElement {
  static get properties() {
    return {
      hass: {},
      config: {},
    };
  }

  set hass(hass) {
    const oldHass = this._hass;
    const oldDue = oldHass?.states[this._entityDue];
    const oldOverdue = oldHass?.states[this._entityOverdue];
    this._hass = hass;
    // Scan the entity registry only when it changed, not on every state update.
    if (oldHass?.entities !== hass.entities) this._resolveEntities();
    const newDue = hass.states[this._entityDue];
    const newOverdue = hass.states[this._entityOverdue];

    if (oldDue !== newDue || oldOverdue !== newOverdue || !this._rendered) {
      this._render();
      this._rendered = true;
    }
  }

  setConfig(config) {
    this._config = {
      // Leerer Titel bleibt leer und wird im Render lokalisiert (WP-16).
      title: config.title || "",
      upcoming_days: config.upcoming_days || 3,
      // Read-only by default so existing dashboards keep the glanceable view.
      // interactive: true opts into per-task start/complete/skip buttons.
      interactive: config.interactive === true,
      entity_due: config.entity_due,
      entity_overdue: config.entity_overdue,
    };
    this._resolveEntities();
    this._rendered = false;
    // State-basierter Doppelklick-/Race-Schutz: haelt die task_keys, deren
    // start/complete/skip-Service gerade laeuft. Ueberlebt ein Re-Render (der
    // DOM-`disabled`-Flags verwirft), weil _buildActionButtons ihn abfragt.
    this._pendingActions = this._pendingActions || new Set();
  }

  /** Determine both sensor IDs: override, then registry, then English default. */
  _resolveEntities() {
    const resolve = (configured, translationKey, defaultId) =>
      // The old editor saved the English default ID; keep it while it exists
      // (it may belong to another hub than the first registry match).
      configured && (configured !== defaultId || this._hass?.states?.[configured])
        ? configured
        : findEntityId(this._hass, "sensor", translationKey) || defaultId;
    this._entityDue = resolve(
      this._config?.entity_due,
      "tasks_due_today",
      DEFAULT_ENTITY_DUE,
    );
    this._entityOverdue = resolve(
      this._config?.entity_overdue,
      "tasks_overdue",
      DEFAULT_ENTITY_OVERDUE,
    );
  }

  getCardSize() {
    return 3;
  }

  getGridOptions() {
    // Sections-View: the task list has content-dependent height, so use
    // rows:"auto". A fixed rows count sets the .fit-rows class (fixed height)
    // and the overflowing content pushes HA's edit-mode overlays into the card.
    // Matches hui-entities-card. getCardSize() stays as the masonry/panel legacy.
    return { columns: 12, rows: "auto", min_columns: 6 };
  }

  static getConfigElement() {
    return document.createElement("kamerplanter-care-card-editor");
  }

  static getStubConfig() {
    // Note: do NOT emit __preview here. HA persists getStubConfig as the
    // card's starting config, so a __preview flag would stick and pin the card
    // to the static mock on a real dashboard. The card-picker gallery is
    // detected at render time via the HA-set `preview` element property.
    return {
      upcoming_days: 3,
      interactive: false,
    };
  }

  connectedCallback() {
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
    }
    this._render();
  }

  /** Kurzform fuer die lokalisierte Katalog-Aufloesung (WP-16). */
  _t(key, ...args) {
    return t(CATALOG, key, this._hass, ...args);
  }

  _getTaskIcon(activity) {
    const icons = {
      watering: "mdi:watering-can",
      fertilizing: "mdi:bottle-tonic",
      repotting: "mdi:flower-pollen",
      pest_check: "mdi:bug",
      pruning: "mdi:content-cut",
      location_check: "mdi:map-marker",
      humidity_check: "mdi:water-percent",
      deadheading: "mdi:flower-outline",
      tuber_dig: "mdi:shovel",
      storage_check: "mdi:package-variant-closed",
      spring_uncover: "mdi:weather-sunny",
      winter_protection: "mdi:snowflake",
      dormancy_health_check: "mdi:sleep",
      quarter_climate_check: "mdi:home-thermometer",
    };
    const key = (activity || "").toLowerCase();
    return icons[key] || "mdi:clipboard-check-outline";
  }

  /**
   * Human-readable, localised care-activity label for a task row. The aggregate
   * sensors expose the concrete activity slug (``watering``, ``pest_check``, …)
   * in ``task.activity``; the older/generic ``task.category`` ("care_reminder")
   * is only a last-resort fallback. Unknown slugs are prettified (underscores →
   * spaces, first letter upper-cased) rather than shown raw.
   */
  _taskTypeLabel(task) {
    const slug = String(task.activity || task.category || "").trim();
    if (!slug) return this._t("task_care");
    const key = `tasktype_${slug.toLowerCase()}`;
    const label = this._t(key);
    // ``t`` returns the key itself on a miss — fall back to a prettified slug.
    if (label !== key) return label;
    const pretty = slug.replace(/[_-]+/g, " ").trim();
    return pretty.charAt(0).toUpperCase() + pretty.slice(1);
  }

  _buildTaskRows(tasks, colorClass) {
    if (!tasks || tasks.length === 0) return "";
    return tasks
      .map(
        (task) => `
      <div class="task-row ${colorClass}">
        <ha-icon icon="${this._getTaskIcon(task.activity || task.category)}" class="task-icon"></ha-icon>
        <div class="task-info">
          <span class="plant-name">${escapeHtml(task.name || this._t("unknown_plant"))}</span>
          <span class="task-type">${escapeHtml(this._taskTypeLabel(task))}${this._isTaskStarted(task) ? this._startedMarker() : ""}</span>
        </div>
        ${this._config.interactive ? this._buildActionButtons(task) : ""}
      </div>
    `
      )
      .join("");
  }

  /**
   * Whether a task has been started; hides the ▶ start button. Only the status
   * counts: a reopened task is pending again but keeps its ``started_at``.
   */
  _isTaskStarted(task) {
    return task.status === "in_progress";
  }

  /** Visible marker appended to the task type of a started task. */
  _startedMarker() {
    return ` · <span class="task-status">${escapeHtml(this._t("status_in_progress"))}</span>`;
  }

  /**
   * State-dependent action buttons for a task row (interactive mode only):
   *   ▶ start   — only while the task has not been started yet
   *   ✓ complete — for not-started and started tasks
   *   ⏭ skip     — for not-started and started tasks (two-tap confirm)
   */
  _buildActionButtons(task) {
    const taskKey = escapeAttr(task.task_key || "");
    if (!taskKey) return "";
    // Laeuft fuer diese Aufgabe bereits ein Service-Call, werden die Buttons
    // auch nach einem Re-Render deaktiviert gerendert (State-basierter Schutz).
    const pending = this._pendingActions && this._pendingActions.has(task.task_key);
    const disabledAttr = pending ? "disabled" : "";
    const started = this._isTaskStarted(task);
    // aria-label (lokalisiert) statt nur title fuer Screenreader (WP-17).
    const startLabel = escapeAttr(this._t("action_start"));
    const completeLabel = escapeAttr(this._t("action_complete"));
    const skipLabel = escapeAttr(this._t("action_skip"));
    const startBtn = started
      ? ""
      : `<button class="action-btn start-btn" data-action="start" data-task-key="${taskKey}" aria-label="${startLabel}" title="${startLabel}" ${disabledAttr}>
           <ha-icon icon="mdi:play" class="btn-icon" aria-hidden="true"></ha-icon>
         </button>`;
    return `
      <div class="task-actions">
        ${startBtn}
        <button class="action-btn complete-btn" data-action="complete" data-task-key="${taskKey}" aria-label="${completeLabel}" title="${completeLabel}" ${disabledAttr}>
          <ha-icon icon="mdi:check" class="btn-icon" aria-hidden="true"></ha-icon>
        </button>
        <button class="action-btn skip-btn" data-action="skip" data-task-key="${taskKey}" aria-label="${skipLabel}" title="${skipLabel}" ${disabledAttr}>
          <ha-icon icon="mdi:skip-next" class="btn-icon" aria-hidden="true"></ha-icon>
        </button>
      </div>
    `;
  }

  _renderPreview() {
    if (!this.shadowRoot) return;
    this.shadowRoot.innerHTML = `
      <style>${CARE_STYLES}</style>
      <ha-card>
        <div class="header">
          <span class="header-title">${escapeHtml(this._t("preview_title"))}</span>
          <span class="badge badge-overdue" aria-label="${escapeAttr(this._t("badge_overdue", 3))}">3</span>
        </div>
        <div class="section-overdue">
          <div class="section-label">${escapeHtml(this._t("section_overdue", 1))}</div>
          <div class="task-row overdue">
            <ha-icon icon="mdi:watering-can" class="task-icon"></ha-icon>
            <div class="task-info">
              <span class="plant-name">Monstera deliciosa</span>
              <span class="task-type">Giessen</span>
            </div>
            <div class="task-actions">
              <button class="action-btn start-btn"><ha-icon icon="mdi:play" class="btn-icon"></ha-icon></button>
              <button class="action-btn complete-btn"><ha-icon icon="mdi:check" class="btn-icon"></ha-icon></button>
              <button class="action-btn skip-btn"><ha-icon icon="mdi:skip-next" class="btn-icon"></ha-icon></button>
            </div>
          </div>
        </div>
        <div class="section-today">
          <div class="section-label">${escapeHtml(this._t("section_today", 2))}</div>
          <div class="task-row today">
            <ha-icon icon="mdi:bottle-tonic" class="task-icon"></ha-icon>
            <div class="task-info">
              <span class="plant-name">Basil 'Genovese'</span>
              <span class="task-type">Duengen${this._startedMarker()}</span>
            </div>
            <div class="task-actions">
              <button class="action-btn complete-btn"><ha-icon icon="mdi:check" class="btn-icon"></ha-icon></button>
              <button class="action-btn skip-btn"><ha-icon icon="mdi:skip-next" class="btn-icon"></ha-icon></button>
            </div>
          </div>
          <div class="task-row today">
            <ha-icon icon="mdi:bug" class="task-icon"></ha-icon>
            <div class="task-info">
              <span class="plant-name">Tomate 'San Marzano'</span>
              <span class="task-type">Schaedlingskontrolle${this._startedMarker()}</span>
            </div>
            <div class="task-actions">
              <button class="action-btn complete-btn"><ha-icon icon="mdi:check" class="btn-icon"></ha-icon></button>
              <button class="action-btn skip-btn"><ha-icon icon="mdi:skip-next" class="btn-icon"></ha-icon></button>
            </div>
          </div>
        </div>
      </ha-card>
    `;
  }

  _render() {
    if (!this.shadowRoot) return;
    // `this.preview` is set by HA only when the card is shown in the card-picker
    // gallery. A persisted __preview flag is intentionally ignored so cards that
    // captured the old getStubConfig still recover to live data on reload.
    if (this.preview) {
      this._renderPreview();
      return;
    }
    if (!this._hass || !this._config) return;

    const overdueState = this._hass.states[this._entityOverdue];
    const dueTodayState = this._hass.states[this._entityDue];

    // Stoerung (fehlender/unavailable/unknown Sensor) explizit von "wirklich
    // leer" unterscheiden: liefert mindestens ein Aggregat-Sensor keine
    // belastbaren Daten, darf der Erfolgs-Empty-State nicht erscheinen.
    const dataUnavailable =
      isUnavailable(overdueState) || isUnavailable(dueTodayState);

    // The two sensors poll independently, so around a day change a task can
    // briefly be in both. Show it once, in the most urgent section.
    const seen = new Set();
    const unseen = (tasks) =>
      (tasks || []).filter((task) => {
        if (!task.task_key) return true;
        if (seen.has(task.task_key)) return false;
        seen.add(task.task_key);
        return true;
      });
    const overdueTasks = unseen(overdueState?.attributes?.plants);
    const dueTodayTasks = unseen(dueTodayState?.attributes?.plants);
    const allUpcoming = unseen(dueTodayState?.attributes?.upcoming);

    // Limit the "upcoming" list to the configured preview window (by due date).
    const upcomingCutoff = localDay(this._hass, this._config.upcoming_days || 3);
    const upcomingTasks = allUpcoming.filter(
      (task) => !task.due_date_local || task.due_date_local <= upcomingCutoff,
    );

    const totalCount =
      overdueTasks.length + dueTodayTasks.length + upcomingTasks.length;
    const overdueCount = overdueTasks.length;
    const dueCount = dueTodayTasks.length;

    const hasData = totalCount > 0;

    // Titel-Fallback lokalisieren, wenn der Nutzer keinen Titel gesetzt hat.
    const title = this._config.title || this._t("default_title");

    // Badge inkl. aria-label: der Status wird nicht nur ueber die Farbe,
    // sondern zusaetzlich per Screenreader-Text vermittelt (WP-17).
    const badgeHtml =
      dataUnavailable && !hasData
        ? `<span class="badge badge-warn" role="status" aria-label="${escapeAttr(this._t("badge_warn"))}">!</span>`
        : overdueCount > 0
          ? `<span class="badge badge-overdue" role="status" aria-label="${escapeAttr(this._t("badge_overdue", overdueCount))}">${overdueCount}</span>`
          : dueCount > 0
            ? `<span class="badge badge-due" role="status" aria-label="${escapeAttr(this._t("badge_due", dueCount))}">${dueCount}</span>`
            : `<span class="badge badge-ok" role="status" aria-label="${escapeAttr(this._t("badge_ok"))}">0</span>`;

    this.shadowRoot.innerHTML = `
      <style>${CARE_STYLES}</style>
      <ha-card>
        <div class="header">
          <span class="header-title">${escapeHtml(title)}</span>
          ${badgeHtml}
        </div>
        ${
          !hasData
            ? dataUnavailable
              ? `
          <div class="warning-state">
            <ha-icon icon="mdi:alert-circle-outline" aria-hidden="true"></ha-icon>
            <div class="title">${escapeHtml(this._t("unavailable_title"))}</div>
            <div class="subtitle">${escapeHtml(this._t("unavailable_subtitle"))}</div>
          </div>
        `
              : `
          <div class="empty-state">
            <ha-icon icon="mdi:check-circle-outline" aria-hidden="true"></ha-icon>
            <div class="title">${escapeHtml(this._t("all_done_title"))}</div>
            <div class="subtitle">${escapeHtml(this._t("all_done_subtitle"))}</div>
          </div>
        `
            : `
          ${
            overdueTasks.length > 0
              ? `
            <div class="section-overdue">
              <div class="section-label">${escapeHtml(this._t("section_overdue", overdueTasks.length))}</div>
              ${this._buildTaskRows(overdueTasks, "overdue")}
            </div>
          `
              : ""
          }
          ${
            dueTodayTasks.length > 0
              ? `
            <div class="section-today">
              <div class="section-label">${escapeHtml(this._t("section_today", dueTodayTasks.length))}</div>
              ${this._buildTaskRows(dueTodayTasks, "today")}
            </div>
          `
              : ""
          }
          ${
            upcomingTasks.length > 0
              ? `
            <div class="section-upcoming">
              <div class="section-label">${escapeHtml(this._t("section_upcoming", upcomingTasks.length))}</div>
              ${this._buildTaskRows(upcomingTasks, "upcoming")}
            </div>
          `
              : ""
          }
        `
        }
      </ha-card>
    `;

    // Interactive mode: wire the per-task start/complete/skip buttons.
    // Read-only mode renders no action buttons, so there is nothing to bind.
    if (this._config.interactive) {
      this.shadowRoot.querySelectorAll(".action-btn").forEach((btn) => {
        btn.addEventListener("click", (e) => this._handleActionClick(e));
      });
    }
  }

  _handleActionClick(event) {
    const btn = event.currentTarget;
    const action = btn.dataset.action;
    const taskKey = btn.dataset.taskKey;
    if (!action || !taskKey || !this._hass) return;

    // State-basierter Race-Schutz: laeuft fuer diese Aufgabe bereits ein
    // Service-Call, wird jeder weitere Tap (auch das Skip-Armen) ignoriert.
    if (this._pendingActions && this._pendingActions.has(taskKey)) return;

    // Skip is destructive on a touch dashboard, so require a two-tap confirm:
    // the first tap arms the button (icon + colour change), a second tap within
    // the timeout actually skips. start/complete execute on the first tap.
    if (action === "skip" && btn.dataset.confirm !== "1") {
      this._armSkipConfirm(btn);
      return;
    }

    this._executeAction(btn, action, taskKey);
  }

  _armSkipConfirm(btn) {
    btn.dataset.confirm = "1";
    btn.classList.add("confirm");
    const confirmLabel = this._t("skip_confirm");
    btn.title = confirmLabel;
    btn.setAttribute("aria-label", confirmLabel);
    btn.innerHTML = '<ha-icon icon="mdi:skip-next-circle" class="btn-icon" aria-hidden="true"></ha-icon>';
    this._skipTimers = this._skipTimers || new WeakMap();
    clearTimeout(this._skipTimers.get(btn));
    this._skipTimers.set(
      btn,
      setTimeout(() => this._resetSkipConfirm(btn), 3000),
    );
  }

  _resetSkipConfirm(btn) {
    if (!btn.isConnected) return;
    btn.dataset.confirm = "";
    btn.classList.remove("confirm");
    const skipLabel = this._t("action_skip");
    btn.title = skipLabel;
    btn.setAttribute("aria-label", skipLabel);
    btn.innerHTML = '<ha-icon icon="mdi:skip-next" class="btn-icon" aria-hidden="true"></ha-icon>';
  }

  _executeAction(btn, action, taskKey) {
    this._pendingActions = this._pendingActions || new Set();
    // State-basierter Doppelklick-Schutz: eine bereits laufende Aufgabe wird
    // nicht erneut ausgeloest (ueberlebt auch ein zwischenzeitliches Re-Render).
    if (this._pendingActions.has(taskKey)) return;
    this._pendingActions.add(taskKey);

    // Ein evtl. armiertes Skip-Confirm zuruecksetzen, damit die Zeile einen
    // sauberen Spinner zeigt und kein Timer spaeter das Icon ueberschreibt.
    if (this._skipTimers) clearTimeout(this._skipTimers.get(btn));
    btn.classList.remove("confirm");
    btn.dataset.confirm = "";

    // Optimistic UI: disable every button in the row so the task cannot be
    // double-actioned while the coordinator refresh is in flight. The card
    // re-renders from live sensor data once the status changes.
    const row = btn.closest(".task-row");
    if (row) {
      row.querySelectorAll(".action-btn").forEach((b) => {
        b.disabled = true;
      });
    }
    btn.innerHTML = '<ha-icon icon="mdi:check-all" class="btn-icon" aria-hidden="true"></ha-icon>';

    const service = `${action}_task`;
    // Den Promise auswerten: bei Erfolg raeumt der Live-State-Refresh die Zeile
    // auf; bei Fehler werden Buttons re-aktiviert, das Original-Icon wieder-
    // hergestellt und der Nutzer per Notification informiert (kein stiller Erfolg).
    this._hass
      .callService("kamerplanter", service, { task_key: taskKey })
      .then(() => {
        this._pendingActions.delete(taskKey);
      })
      .catch((err) => {
        this._pendingActions.delete(taskKey);
        this._handleActionError(btn, action, row, err);
      });
  }

  /** Standard-Icon (ungestoerter Zustand) je Aktionstyp. */
  _actionIcon(action) {
    const map = { start: "mdi:play", complete: "mdi:check", skip: "mdi:skip-next" };
    return map[action] || "mdi:check";
  }

  /** Menschenlesbarer, lokalisierter Aktionsname (Titel + Fehlermeldung). */
  _actionTitle(action) {
    const map = {
      start: "action_start",
      complete: "action_complete",
      skip: "action_skip",
    };
    return map[action] ? this._t(map[action]) : action;
  }

  /**
   * Schlaegt ein Service-Call fehl: die ganze Zeile wieder aktivieren, das
   * geklickte Button-Icon auf seinen Ausgangszustand zuruecksetzen und den
   * Fehler ueber ein `hass-notification`-Event sichtbar machen.
   */
  _handleActionError(btn, action, row, err) {
    if (row) {
      row.querySelectorAll(".action-btn").forEach((b) => {
        b.disabled = false;
      });
    }
    if (btn && btn.isConnected) {
      btn.disabled = false;
      btn.classList.remove("confirm");
      btn.dataset.confirm = "";
      const actionLabel = this._actionTitle(action);
      btn.title = actionLabel;
      btn.setAttribute("aria-label", actionLabel);
      btn.innerHTML = `<ha-icon icon="${this._actionIcon(action)}" class="btn-icon" aria-hidden="true"></ha-icon>`;
    }
    const message =
      err && err.message ? err.message : String(err || this._t("unknown_error"));
    this._showError(this._t("action_failed", this._actionTitle(action), message));
  }

  /** Fehler-Feedback an den Nutzer via HA-Notification-Toast. */
  _showError(message) {
    const event = new Event("hass-notification", { bubbles: true, composed: true });
    event.detail = { message };
    this.dispatchEvent(event);
  }
}

customElements.define("kamerplanter-care-card", KamerplanterCareCard);

window.customCards = window.customCards || [];
window.customCards.push({
  type: "kamerplanter-care-card",
  name: "Kamerplanter Care Card",
  description:
    "Displays overdue, today and upcoming plant care tasks grouped by urgency. " +
    "Optional interactive mode adds per-task start/complete/skip buttons.",
  preview: true,
});

console.info(
  `%c KAMERPLANTER-CARE-CARD %c v${CARD_VERSION} `,
  "color: white; background: #4CAF50; font-weight: bold;",
  "color: #4CAF50; background: white; font-weight: bold;"
);
