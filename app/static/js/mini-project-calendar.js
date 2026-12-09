/*
 * New plan mode: the window a mini-project's "planned sessions" chip opens.
 *
 * A month calendar with the mini-project's sessions marked on their days -
 * planned, done, failed, missed - and its deadline, the same sessions listed
 * underneath, and a button that opens the planner (day-planner.js) for this
 * mini-project alone. Everything it shows comes with the mini-project from the
 * server (``serialize_mini_projects``); it fetches nothing itself.
 */
(() => {
    "use strict";

    const modalEl = document.getElementById("miniProjectSessionsModal");
    if (!modalEl) return;

    const titleEl = modalEl.querySelector("[data-mini-calendar-title]");
    const monthEl = modalEl.querySelector("[data-mini-calendar-month]");
    const gridEl = modalEl.querySelector("[data-mini-calendar-grid]");
    const listEl = modalEl.querySelector("[data-mini-calendar-list]");
    const planButton = modalEl.querySelector("[data-mini-calendar-plan]");
    const WEEKDAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];
    const STATE_LABEL = { planned: "Planned", done: "Done", failed: "Failed", missed: "Missed" };

    let current = null;
    let shown = null; // first day of the month on screen

    const iso = (day) => `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")}`;
    const parse = (value) => { const [y, m, d] = value.split("-").map(Number); return new Date(y, m - 1, d); };
    const label = (value) => {
        const day = parse(value);
        return day.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
    };

    function renderMonth() {
        const today = iso(new Date());
        const byDay = new Map();
        current.mini.sessions.forEach((session) => {
            if (!byDay.has(session.date)) byDay.set(session.date, []);
            byDay.get(session.date).push(session);
        });
        monthEl.textContent = shown.toLocaleDateString("en-GB", { month: "long", year: "numeric" });
        gridEl.innerHTML = "";
        WEEKDAYS.forEach((name) => {
            const head = document.createElement("div");
            head.className = "mini-cal-weekday";
            head.textContent = name;
            gridEl.appendChild(head);
        });
        const lead = (shown.getDay() + 6) % 7; // Monday first
        for (let i = 0; i < lead; i += 1) gridEl.appendChild(document.createElement("div"));
        const days = new Date(shown.getFullYear(), shown.getMonth() + 1, 0).getDate();
        for (let date = 1; date <= days; date += 1) {
            const value = iso(new Date(shown.getFullYear(), shown.getMonth(), date));
            const cell = document.createElement("div");
            cell.className = "mini-cal-day";
            if (value === today) cell.classList.add("is-today");
            if (value < today) cell.classList.add("is-past");
            if (current.mini.deadline === value) {
                cell.classList.add("is-deadline");
                cell.title = "Deadline";
            }
            const number = document.createElement("span");
            number.textContent = String(date);
            cell.appendChild(number);
            const sessions = byDay.get(value) || [];
            if (sessions.length) {
                const session = sessions[0];
                cell.classList.add("has-session", `is-${session.state}`);
                const slot = document.createElement("span");
                slot.className = "mini-cal-slot";
                slot.textContent = sessions.map((entry) => entry.slot).join("");
                cell.appendChild(slot);
                cell.title = sessions.map((entry) => `${STATE_LABEL[entry.state]} · block ${entry.slot}`).join("\n")
                    + (current.mini.deadline === value ? "\nDeadline" : "");
            }
            gridEl.appendChild(cell);
        }
    }

    function renderList() {
        listEl.innerHTML = "";
        const sessions = current.mini.sessions;
        if (!sessions.length) {
            const empty = document.createElement("li");
            empty.className = "mini-cal-empty";
            empty.textContent = "No sessions planned for this mini-project yet.";
            listEl.appendChild(empty);
            return;
        }
        sessions.forEach((session) => {
            const row = document.createElement("li");
            row.className = `mini-cal-row is-${session.state}${session.is_today ? " is-today" : ""}`;
            const when = document.createElement("span");
            when.className = "mini-cal-row-date";
            when.textContent = session.is_today ? `Today · ${label(session.date)}` : label(session.date);
            const slot = document.createElement("span");
            slot.className = "mini-cal-row-slot";
            slot.textContent = `Block ${session.slot}`;
            const state = document.createElement("span");
            state.className = "mini-cal-row-state";
            state.textContent = session.is_planned_here || session.state !== "done"
                ? STATE_LABEL[session.state]
                : "Done · project session";
            row.append(when, slot, state);
            listEl.appendChild(row);
        });
    }

    function open(mini, project) {
        current = { mini, project };
        titleEl.textContent = mini.title;
        const next = mini.sessions.find((session) => session.state === "planned");
        shown = parse((next || mini.sessions[mini.sessions.length - 1] || { date: iso(new Date()) }).date);
        shown = new Date(shown.getFullYear(), shown.getMonth(), 1);
        modalEl.querySelector("[data-mini-calendar-summary]").textContent =
            `${mini.sessions_done} / ${mini.sessions_needed} sessions done` +
            (mini.planned_count ? ` · ${mini.planned_count} planned` : "") +
            (mini.deadline ? ` · deadline ${mini.deadline_label}` : "");
        planButton.dataset.projectId = project.id;
        planButton.dataset.projectTitle = project.title;
        planButton.dataset.miniProjectId = mini.id;
        renderMonth();
        renderList();
        bootstrap.Modal.getOrCreateInstance(modalEl).show();
    }

    modalEl.querySelector("[data-mini-calendar-prev]").addEventListener("click", () => {
        shown = new Date(shown.getFullYear(), shown.getMonth() - 1, 1);
        renderMonth();
    });
    modalEl.querySelector("[data-mini-calendar-next]").addEventListener("click", () => {
        shown = new Date(shown.getFullYear(), shown.getMonth() + 1, 1);
        renderMonth();
    });
    // The planner is its own dialog (day-planner.js listens for the click on
    // [data-plan-session]); this one steps aside for it.
    planButton.addEventListener("click", () => bootstrap.Modal.getInstance(modalEl)?.hide());

    window.MiniProjectCalendar = { open };
})();
