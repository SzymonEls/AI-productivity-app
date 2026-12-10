/**
 * The session picker.
 *
 * Opened from anything carrying [data-plan-session] (the dashboard slots, the
 * "not scheduled" list, the project page, a mini-project's strip) or through
 * window.SessionPlanner.open. Renders a month calendar of days and their
 * blocks and books a free one without leaving the page.
 *
 * Freeing a block used to live here too. It moved to schedule-board.js, the only
 * page with those buttons, because emptying a block in place keeps edit mode -
 * the reload this module does after booking would end it.
 */
(function () {
    "use strict";

    const SLOT_ENDPOINTS = {
        window: (projectId, miniProjectId) =>
            `/projects/${projectId}/schedule-window${miniProjectId ? `?mini_project_id=${encodeURIComponent(miniProjectId)}` : ""}`,
        candidates: (date, slot) =>
            `/projects/schedule/candidates?date=${encodeURIComponent(date)}&slot=${encodeURIComponent(slot)}`,
        assign: "/projects/schedule/assign",
        clear: "/projects/schedule/clear",
        assignMini: "/projects/schedule/session-mini-project",
    };

    let dialog = null;
    let currentProjectId = null;
    let currentMiniProjectId = "";
    // What to do once a session has been booked from the planner: set when
    // the planner was opened to plan the next session before ending today's,
    // so booking one goes straight on to marking today's done or failed.
    let afterBook = null;

    /**
     * Ask before booking a session past its project's deadline.
     *
     * A deadline warns rather than refuses, but the warning comes as a question
     * before anything is sent: a late booking made by accident should never
     * need undoing. The server checks the same rule and would warn again, so
     * once this says yes the answer is reported as a plain success.
     */
    function confirmLate(title, deadlineLabel, dayLabel) {
        return window.confirm(
            `The session deadline for ${title} is ${deadlineLabel}.\n\nPlan it for ${dayLabel} anyway?`
        );
    }

    // "2026-10-16" as the server spells a day: "16 Oct".
    function shortDate(iso) {
        return new Date(`${iso}T00:00:00`).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
    }

    function getJson(url) {
        return fetch(url, { headers: { "X-Requested-With": "XMLHttpRequest" } }).then(async (response) => {
            const payload = await response.json().catch(() => ({}));
            if (!response.ok || !payload.ok) {
                throw new Error(payload.message || "Could not load the schedule.");
            }
            return payload;
        });
    }

    function postJson(url, body) {
        return fetch(url, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Requested-With": "XMLHttpRequest",
            },
            body: JSON.stringify(body),
        }).then(async (response) => {
            const payload = await response.json().catch(() => ({}));
            if (!response.ok || !payload.ok) {
                const error = new Error(payload.message || "Could not update the schedule.");
                // The server's "plan the next session first" - answered with a
                // question rather than an alert.
                error.needsNextSession = Boolean(payload.needs_next_session);
                throw error;
            }
            return payload;
        });
    }

    /**
     * The question before today's session ends with nothing planned after it.
     *
     * Ending it - done or failed - needs the next session booked, or a
     * deliberate "leave it unplanned". Resolves to "plan", "skip" or null for
     * cancel. Built once, in the planner's own dialog frame.
     */
    let gate = null;
    function askNextSession(kind) {
        if (!gate) {
            gate = document.createElement("div");
            gate.className = "planner-backdrop";
            gate.hidden = true;
            gate.innerHTML = `
                <div class="planner-dialog" role="dialog" aria-modal="true" aria-labelledby="nextSessionGateTitle">
                    <header class="planner-header">
                        <h2 class="h6 mb-0" id="nextSessionGateTitle">No next session planned</h2>
                        <button type="button" class="icon-button" data-gate-answer="" aria-label="Close">&times;</button>
                    </header>
                    <p class="next-session-gate-text" data-gate-text></p>
                    <div class="next-session-gate-actions">
                        <button type="button" class="btn btn-outline-secondary btn-sm" data-gate-answer="">Cancel</button>
                        <button type="button" class="btn btn-outline-danger btn-sm" data-gate-answer="skip" data-gate-skip></button>
                        <button type="button" class="btn btn-primary btn-sm" data-gate-answer="plan">Plan next session</button>
                    </div>
                </div>
            `;
            document.body.appendChild(gate);
        }

        const verb = kind === "failed" ? "failed" : "done";
        gate.querySelector("[data-gate-text]").textContent =
            `Before marking today's session ${verb}, plan the next one - or leave it unplanned on purpose.`;
        gate.querySelector("[data-gate-skip]").textContent = `Skip planning, mark ${verb}`;
        gate.hidden = false;
        gate.querySelector('[data-gate-answer="plan"]').focus();

        return new Promise((resolve) => {
            const finish = (answer) => {
                gate.hidden = true;
                gate.removeEventListener("click", onClick);
                document.removeEventListener("keydown", onKey);
                resolve(answer);
            };
            const onClick = (event) => {
                if (event.target === gate) {
                    finish(null);
                    return;
                }
                const button = event.target.closest("[data-gate-answer]");
                if (button) {
                    finish(button.dataset.gateAnswer || null);
                }
            };
            const onKey = (event) => {
                if (event.key === "Escape") {
                    finish(null);
                }
            };
            gate.addEventListener("click", onClick);
            document.addEventListener("keydown", onKey);
        });
    }

    /**
     * End today's session (done or failed) through the next-session question.
     *
     * ``send(skipNext)`` posts the change. Tried first as it is: with a session
     * already booked after today the server just agrees. When it answers that
     * the next session is missing, the question decides - plan one (the
     * planner opens, and booking a block there sends the change after it), or
     * skip on purpose (sent again with skip_next).
     */
    function endSession(kind, button, send, onDone) {
        button.disabled = true;
        return send(false)
            .then(onDone)
            .catch(async (error) => {
                if (!error.needsNextSession) {
                    window.alert(error.message);
                    return;
                }
                const answer = await askNextSession(kind);
                if (answer === "skip") {
                    return send(true).then(onDone).catch((again) => window.alert(again.message));
                }
                if (answer === "plan") {
                    afterBook = () => send(false).then(onDone);
                    openPlanner(button.dataset.projectId, button.dataset.projectTitle);
                }
            })
            .finally(() => {
                button.disabled = false;
            });
    }

    /*
     * The session picker.
     *
     * One dialog for every way a session gets planned: "Plan next session" on a
     * project, a project in the home page's Not scheduled list, a mini-project's
     * planned-sessions chip, the question before today's session ends. It is a
     * month calendar - each day with its three blocks, the project's sessions
     * on them by state, its deadline - with the chosen day's blocks beside it
     * and the sessions listed underneath.
     *
     * In new plan mode a session booked for no mini-project is a *reserved*
     * one, drawn dashed: planning the project itself books those, and planning
     * a mini-project lists the project's reserved sessions to give to it.
     *
     * The same dialog frame also carries the other picker - the projects for
     * one empty block (openSlotPicker) - whose rows each get a strip of days
     * in the same colours.
     */
    const WEEKDAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];
    const STATE_LABEL = { planned: "Planned", done: "Done", failed: "Failed", missed: "Missed" };
    const view = {
        payload: null,
        month: null, // first day of the month on screen
        selected: "", // the day whose blocks are shown beside the calendar
    };

    const pad = (value) => String(value).padStart(2, "0");
    const isoOf = (day) => `${day.getFullYear()}-${pad(day.getMonth() + 1)}-${pad(day.getDate())}`;
    const dayOf = (iso) => {
        const [year, month, date] = iso.split("-").map(Number);
        return new Date(year, month - 1, date);
    };
    const addDays = (day, count) => new Date(day.getFullYear(), day.getMonth(), day.getDate() + count);
    const mondayOf = (day) => addDays(day, -((day.getDay() + 6) % 7));
    const firstOfMonth = (day) => new Date(day.getFullYear(), day.getMonth(), 1);
    // "Thu 11 Dec" and "Thu 11.12".
    const longLabel = (iso) => dayOf(iso).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
    const shortLabel = (iso) => {
        const day = dayOf(iso);
        return `${day.toLocaleDateString("en-GB", { weekday: "short" })} ${pad(day.getDate())}.${pad(day.getMonth() + 1)}`;
    };
    const daysBetween = (fromIso, toIso) => Math.round((dayOf(toIso) - dayOf(fromIso)) / 86400000);
    const safeMode = () => document.documentElement.getAttribute("data-safe-mode") === "on";

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function buildDialog() {
        const element = document.createElement("div");
        element.className = "planner-backdrop";
        element.hidden = true;
        element.innerHTML = `
            <div class="planner-dialog" role="dialog" aria-modal="true" aria-labelledby="plannerTitle">
                <header class="planner-header">
                    <div class="planner-heading">
                        <h2 class="h6 mb-0" id="plannerTitle">Plan next session</h2>
                        <div class="planner-chips" data-planner-chips></div>
                    </div>
                    <button type="button" class="icon-button" data-planner-close aria-label="Close">&times;</button>
                </header>
                <p class="planner-status" data-planner-status role="status"></p>
                <p class="planner-note" data-planner-note hidden></p>
                <div class="planner-grid" data-planner-grid></div>
                <div class="planner-body" data-planner-body hidden>
                    <div class="planner-cal">
                        <div class="planner-cal-nav">
                            <button type="button" class="icon-button" data-cal-prev aria-label="Previous month">&#8249;</button>
                            <span class="planner-cal-month" data-cal-month></span>
                            <button type="button" class="icon-button" data-cal-next aria-label="Next month">&#8250;</button>
                        </div>
                        <div class="planner-cal-grid" data-cal-grid></div>
                        <div class="planner-cal-legend" data-cal-legend></div>
                    </div>
                    <div class="planner-side">
                        <section class="planner-dayview" data-dayview></section>
                        <section class="planner-list" data-session-list></section>
                        <section class="planner-list planner-list-reserved" data-reserved-list></section>
                    </div>
                </div>
            </div>
        `;
        document.body.appendChild(element);

        element.addEventListener("click", (event) => {
            if (event.target === element || event.target.closest("[data-planner-close]")) {
                closeDialog();
            }
        });
        element.querySelector("[data-cal-prev]").addEventListener("click", () => showMonth(-1));
        element.querySelector("[data-cal-next]").addEventListener("click", () => showMonth(1));
        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && !element.hidden) {
                closeDialog();
            }
        });
        return element;
    }

    function ensureDialog() {
        if (!dialog) {
            dialog = buildDialog();
        }
        return dialog;
    }

    function setStatus(message, tone) {
        const status = ensureDialog().querySelector("[data-planner-status]");
        status.textContent = message || "";
        status.className = `planner-status${tone ? ` planner-status-${tone}` : ""}`;
    }

    /**
     * Where the project already stands, said once above the calendar.
     *
     * The rule blocks whole days at a time, so this used to be printed inside a
     * day row - next to an arbitrary date, reading as if that one day were the
     * problem. The server sends it as a single line instead.
     */
    function setNote(text) {
        const note = ensureDialog().querySelector("[data-planner-note]");
        note.textContent = text || "";
        note.hidden = !text;
    }

    /** Which of the two pickers the frame shows: the calendar, or a list of projects. */
    function setMode(mode) {
        const element = ensureDialog();
        element.querySelector(".planner-dialog").classList.toggle("planner-dialog-calendar", mode === "calendar");
        element.querySelector("[data-planner-body]").hidden = mode !== "calendar";
        element.querySelector("[data-planner-grid]").hidden = mode === "calendar";
        element.querySelector("[data-planner-chips]").innerHTML = "";
    }

    // ---- the calendar ------------------------------------------------------

    /** The window the month on screen needs: six whole weeks from its first Monday. */
    function monthWindow(month) {
        return { start: isoOf(mondayOf(month)), days: 42 };
    }

    function windowUrl(month) {
        const { start, days } = monthWindow(month);
        const params = new URLSearchParams({ start, days: String(days) });
        if (currentMiniProjectId) params.set("mini_project_id", currentMiniProjectId);
        return `/projects/${currentProjectId}/schedule-window?${params}`;
    }

    /** What every write sends along, so its answer is the month on screen again. */
    function windowFields() {
        const { start, days } = monthWindow(view.month);
        return {
            project_id: currentProjectId,
            mini_project_id: currentMiniProjectId || "",
            window_start: start,
            window_days: days,
        };
    }

    function loadMonth(month) {
        view.month = month;
        setStatus("Loading…", "");
        return getJson(windowUrl(month))
            .then((payload) => {
                apply(payload);
                setStatus("", "");
            })
            .catch((error) => setStatus(error.message, "danger"));
    }

    function showMonth(step) {
        if (!view.month) return;
        loadMonth(new Date(view.month.getFullYear(), view.month.getMonth() + step, 1));
    }

    /** Draw everything from one answer of the server. */
    function apply(payload) {
        view.payload = payload;
        const days = payload.days;
        if (!view.selected || !days.some((day) => day.date === view.selected)) {
            // The first day from today on the project can still take a block,
            // else today - the dialog opens where a click books something.
            const month = view.month.getMonth();
            const bookable = days.find((day) => !day.is_past && dayOf(day.date).getMonth() === month && day.slots.some((slot) => slot.can_take));
            const today = days.find((day) => day.is_today);
            view.selected = (bookable || today || days.find((day) => dayOf(day.date).getMonth() === month) || days[0]).date;
        }
        renderTitle();
        renderChips();
        // The one line about where the project already stands is what the
        // calendar now shows day by day, and the day's blocks say why a free
        // one cannot be taken: it is left out here.
        setNote("");
        renderCalendar();
        renderDay();
        renderSessions();
        renderReserved();
        renderLegend();
    }

    function renderTitle() {
        const payload = view.payload;
        const title = ensureDialog().querySelector("#plannerTitle");
        title.innerHTML = "";
        if (payload.mini_project_id) {
            title.append(`Plan a session · ${payload.project_name} › `);
            const mini = el("span", payload.is_private ? "private-plan-heading" : "", payload.mini_title);
            title.appendChild(mini);
        } else if (payload.is_new_plan_mode) {
            title.textContent = `Reserve a session · ${payload.project_name}`;
        } else {
            title.textContent = `Plan next session · ${payload.project_name}`;
        }
    }

    // No icon font here: the dialog opens on pages that load none. A dot in
    // the chip's colour says the same.
    function chip(className, text, title) {
        const node = el("span", `planner-chip ${className}`);
        if (title) node.title = title;
        node.appendChild(el("span", "planner-chip-dot"));
        node.appendChild(el("span", "", text));
        return node;
    }

    function renderChips() {
        const payload = view.payload;
        const box = ensureDialog().querySelector("[data-planner-chips]");
        box.innerHTML = "";
        if (payload.deadline) {
            const left = daysBetween(payload.today, payload.deadline);
            const when = left === 0 ? "today" : left > 0 ? `in ${left} d` : `${-left} d ago`;
            box.appendChild(chip(
                `is-deadline${left < 0 ? " is-over" : ""}`,
                `${longLabel(payload.deadline)} · ${when}`,
                `Deadline ${payload.deadline_label}`
            ));
        }
        if (payload.summary) {
            const { done, planned, needed } = payload.summary;
            box.appendChild(chip(
                `is-count${planned < needed ? " is-short" : ""}`,
                `${done} done / ${planned} planned / ${needed} needed`,
                planned < needed ? `${needed - planned} more to plan` : "Every session it needs is planned"
            ));
        } else {
            const next = payload.sessions.find((session) => session.state === "planned" && session.date > payload.today);
            box.appendChild(next
                ? chip("is-next", `Next: ${longLabel(next.date)} · ${next.slot}`)
                : chip("is-unplanned", "Nothing planned after today"));
        }
        if (payload.is_new_plan_mode && payload.reserved.length) {
            box.appendChild(chip(
                "is-reserved",
                `${payload.reserved.length} reserved`,
                "Sessions of the project kept for no mini-project yet"
            ));
        }
    }

    /** What the project's own session in a block is, for the colours. */
    function sessionKind(slot) {
        const payload = view.payload;
        if (!slot.is_this_project) return "";
        // A session that ended without being done - failed, or never ticked
        // off on a day gone by - counts for nothing: grey like a taken block.
        if (slot.state === "failed" || slot.state === "missed") return "";
        if (slot.is_reserved && slot.state === "planned") return "reserved";
        // Another mini-project's session is grey like any other block taken
        // by something else; only a reserved one stands out, to be assigned.
        if (payload.mini_project_id && slot.state === "planned" && slot.mini_project_id !== payload.mini_project_id) return "";
        return slot.state;
    }

    function renderCalendar() {
        const payload = view.payload;
        const element = ensureDialog();
        const month = view.month;
        element.querySelector("[data-cal-month]").textContent =
            month.toLocaleDateString("en-GB", { month: "long", year: "numeric" });
        // The past is there to read: one month back from today at most.
        const today = dayOf(payload.today);
        element.querySelector("[data-cal-prev]").disabled =
            month <= new Date(today.getFullYear(), today.getMonth() - 1, 1);

        const grid = element.querySelector("[data-cal-grid]");
        grid.innerHTML = "";
        WEEKDAYS.forEach((name) => grid.appendChild(el("div", "planner-cal-weekday", name)));

        payload.days.forEach((day) => {
            const cell = el("button", "planner-cal-day");
            cell.type = "button";
            const inMonth = dayOf(day.date).getMonth() === month.getMonth();
            const mine = day.slots.find((slot) => slot.is_this_project);
            const kind = mine ? sessionKind(mine) : "";
            const free = day.slots.some((slot) => slot.can_take);
            cell.classList.toggle("is-outside", !inMonth);
            cell.classList.toggle("is-past", day.is_past);
            // A day gone by without a session of this one done is greyed,
            // like the days after the deadline.
            cell.classList.toggle("is-lost", day.is_past && kind !== "done");
            cell.classList.toggle("is-today", day.is_today);
            cell.classList.toggle("is-late", day.after_deadline);
            cell.classList.toggle("is-deadline", day.is_deadline);
            cell.classList.toggle("is-full", !day.is_past && !free && !mine);
            cell.classList.toggle("is-selected", day.date === view.selected);
            if (kind) cell.classList.add("has-session", `is-${kind}`);

            cell.appendChild(el("span", "planner-cal-number", String(dayOf(day.date).getDate())));
            if (day.is_deadline) cell.appendChild(el("span", "planner-cal-flag", "D"));

            const bars = el("span", "planner-cal-blocks");
            day.slots.forEach((slot) => {
                const bar = el("span", "planner-cal-block");
                const own = sessionKind(slot);
                if (own) bar.classList.add(`is-${own}`);
                else if (slot.project_id || slot.is_task) bar.classList.add("is-taken");
                else if (slot.can_take) bar.classList.add("is-free");
                else bar.classList.add("is-closed");
                bars.appendChild(bar);
            });
            cell.appendChild(bars);

            const lines = [longLabel(day.date)];
            day.slots.forEach((slot) => {
                lines.push(`${slot.slot}: ${slot.project_title || (slot.can_take ? "free" : "-")}${slot.is_reserved ? " (reserved)" : ""}`);
            });
            if (day.is_deadline) lines.push("Deadline");
            else if (day.after_deadline) lines.push("After the deadline");
            cell.title = lines.join("\n");
            cell.addEventListener("click", () => {
                view.selected = day.date;
                if (!inMonth) {
                    loadMonth(firstOfMonth(dayOf(day.date)));
                    return;
                }
                renderCalendar();
                renderDay();
            });
            grid.appendChild(cell);
        });
    }

    function renderLegend() {
        const payload = view.payload;
        const legend = ensureDialog().querySelector("[data-cal-legend]");
        const keys = [
            ["is-planned", payload.mini_project_id ? "This mini-project" : "Planned"],
            ["is-done", "Done"],
        ];
        if (payload.is_new_plan_mode) keys.push(["is-reserved", "Reserved"]);
        keys.push(["is-taken", "Taken"], ["is-free", "Free"], ["is-deadline", "Deadline"], ["is-late", "Past / after deadline"]);
        legend.innerHTML = "";
        keys.forEach(([className, text]) => {
            const item = el("span", "planner-legend-item");
            item.appendChild(el("i", `planner-legend-key ${className}`));
            item.append(text);
            legend.appendChild(item);
        });
    }

    /** The chosen day's three blocks, each with what can be done about it. */
    function renderDay() {
        const payload = view.payload;
        const box = ensureDialog().querySelector("[data-dayview]");
        box.innerHTML = "";
        const day = payload.days.find((entry) => entry.date === view.selected);
        if (!day) return;

        const head = el("div", "planner-dayview-head");
        head.appendChild(el("strong", "", longLabel(day.date)));
        if (day.is_today) head.appendChild(el("span", "planner-tag is-today", "Today"));
        if (day.is_deadline) head.appendChild(el("span", "planner-tag is-deadline", "Deadline"));
        else if (day.after_deadline) head.appendChild(el("span", "planner-tag is-late", "After the deadline"));
        if (day.is_past) head.appendChild(el("span", "planner-tag", "Past"));
        box.appendChild(head);

        const blockedBy = day.slots.find((slot) => slot.is_this_project);
        const list = el("ul", "planner-blocks list-unstyled mb-0");
        day.slots.forEach((slot) => {
            const row = el("li", `planner-block${slot.is_optional ? " is-optional" : ""}`);
            row.appendChild(el("span", "planner-block-letter", slot.slot));
            const body = el("span", "planner-block-body");
            const actions = el("span", "planner-block-actions");
            const kind = sessionKind(slot);

            if (slot.project_id) {
                row.classList.add("is-booked");
                if (kind) row.classList.add("is-mine", `is-${kind}`);
                const name = el("span", "planner-block-name", slot.project_title);
                if (slot.is_this_project && payload.is_private) name.classList.add("private-plan-heading");
                body.appendChild(name);
                if (kind === "reserved") body.appendChild(el("span", "planner-block-meta", "Reserved - no mini-project yet"));
                else if (slot.is_this_project) body.appendChild(el("span", "planner-block-meta", STATE_LABEL[slot.state]));
                else if (slot.is_done) body.appendChild(el("span", "planner-block-meta", "Done"));

                if (!day.is_past && slot.is_this_project && slot.state === "planned") {
                    if (payload.mini_project_id && slot.mini_project_id !== payload.mini_project_id) {
                        actions.appendChild(actionButton(
                            kind === "reserved" ? "Assign here" : "Move here",
                            "btn-primary",
                            () => assignSession(day.date, slot.slot, payload.mini_project_id)
                        ));
                    } else if (payload.mini_project_id) {
                        actions.appendChild(actionButton("Unassign", "btn-outline-secondary", () => assignSession(day.date, slot.slot, null),
                            "Keep the session for the project, for no mini-project"));
                    } else if (kind === "reserved" && payload.mini_projects.length) {
                        actions.appendChild(assignSelect(day.date, slot.slot));
                    }
                }
                if (!day.is_past) {
                    const remove = el("button", "planner-slot-remove");
                    remove.type = "button";
                    remove.innerHTML = "&times;";
                    remove.title = `Free block ${slot.slot}`;
                    remove.setAttribute("aria-label", `Remove ${slot.project_title} from block ${slot.slot} on ${day.label}`);
                    remove.addEventListener("click", () => releaseSlot(day.date, slot.slot));
                    actions.appendChild(remove);
                }
            } else if (slot.is_task) {
                row.classList.add("is-task");
                body.appendChild(el("span", "planner-block-name", slot.project_title));
                body.appendChild(el("span", "planner-block-meta", "Task"));
            } else if (slot.can_take) {
                row.classList.add("is-free");
                body.appendChild(el("span", "planner-block-name is-muted", slot.is_optional ? "Free · spare block" : "Free"));
                const label = payload.mini_project_id ? "Book" : payload.is_new_plan_mode ? "Reserve" : "Take";
                actions.appendChild(actionButton(label, "btn-outline-primary", () => {
                    if (day.after_deadline && !confirmLate(payload.project_title, payload.deadline_label, shortDate(day.date))) {
                        return;
                    }
                    takeSlot(day.date, slot.slot);
                }));
            } else {
                row.classList.add("is-closed");
                body.appendChild(el("span", "planner-block-name is-muted",
                    day.is_past ? "Free" : blockedBy ? `Free - the project has block ${blockedBy.slot} this day` : "Free"));
            }
            row.append(body, actions);
            list.appendChild(row);
        });
        box.appendChild(list);
    }

    function actionButton(text, tone, onClick, title) {
        const button = el("button", `btn btn-sm ${tone} planner-action`, text);
        button.type = "button";
        if (title) button.title = title;
        button.addEventListener("click", onClick);
        return button;
    }

    /** A reserved session, planned from the project itself: which mini-project gets it. */
    function assignSelect(date, slot) {
        const payload = view.payload;
        const select = el("select", "form-select form-select-sm planner-assign");
        select.setAttribute("aria-label", "Give this session to a mini-project");
        if (payload.is_private && safeMode()) select.classList.add("private-plan-heading");
        select.appendChild(new Option("Assign to…", ""));
        payload.mini_projects.forEach((mini) => select.appendChild(new Option(mini.title, String(mini.id))));
        select.addEventListener("change", () => {
            if (select.value) assignSession(date, slot, Number(select.value));
        });
        return select;
    }

    function sessionRow(session, options = {}) {
        const payload = view.payload;
        const state = session.is_reserved && session.state === "planned" ? "reserved" : session.state;
        const row = el("li", `planner-session is-${state}${session.is_today ? " is-today" : ""}${session.date === view.selected ? " is-selected" : ""}`);
        const jump = el("button", "planner-session-jump");
        jump.type = "button";
        jump.title = "Show this day";
        jump.appendChild(el("span", "planner-session-dot"));
        jump.appendChild(el("span", "planner-session-date", session.is_today ? `Today · ${session.slot}` : `${shortLabel(session.date)} · ${session.slot}`));
        const meta = state === "reserved"
            ? "Reserved"
            : !payload.mini_project_id && session.mini_title
                ? session.mini_title
                : STATE_LABEL[session.state];
        const metaNode = el("span", "planner-session-meta", meta);
        if (!payload.mini_project_id && session.mini_title && payload.is_private) metaNode.classList.add("private-plan-heading");
        jump.appendChild(metaNode);
        jump.addEventListener("click", () => {
            view.selected = session.date;
            const month = firstOfMonth(dayOf(session.date));
            if (month.getTime() !== view.month.getTime()) {
                loadMonth(month);
            } else {
                renderCalendar();
                renderDay();
                renderSessions();
                renderReserved();
            }
        });
        row.appendChild(jump);
        if (options.action) row.appendChild(options.action);
        return row;
    }

    function renderSessions() {
        const payload = view.payload;
        const box = ensureDialog().querySelector("[data-session-list]");
        box.innerHTML = "";
        const sessions = payload.sessions;
        box.appendChild(el("h3", "planner-list-title",
            payload.mini_project_id ? "This mini-project's sessions" : "Sessions from today on"));
        if (!sessions.length) {
            box.appendChild(el("p", "planner-list-empty", payload.mini_project_id
                ? "None yet - book a free block, or give it a reserved session below."
                : "Nothing booked from today on."));
            return;
        }
        const list = el("ul", "list-unstyled mb-0");
        sessions.forEach((session) => {
            let action = null;
            if (!payload.mini_project_id && session.is_reserved && session.state === "planned" && payload.mini_projects.length) {
                action = assignSelect(session.date, session.slot);
            }
            list.appendChild(sessionRow(session, { action }));
        });
        box.appendChild(list);
    }

    /** Planning a mini-project: the project's reserved sessions, each one click from being its. */
    function renderReserved() {
        const payload = view.payload;
        const box = ensureDialog().querySelector("[data-reserved-list]");
        box.innerHTML = "";
        box.hidden = !(payload.mini_project_id && payload.reserved.length);
        if (box.hidden) return;
        box.appendChild(el("h3", "planner-list-title", `Reserved sessions of ${payload.project_name}`));
        const list = el("ul", "list-unstyled mb-0");
        payload.reserved.forEach((session) => {
            const action = actionButton("Assign here", "btn-outline-primary", () =>
                assignSession(session.date, session.slot, payload.mini_project_id));
            list.appendChild(sessionRow({ ...session, is_reserved: true }, { action }));
        });
        box.appendChild(list);
    }

    // ---- writes --------------------------------------------------------------

    function afterWrite(payload) {
        if (payload.days) apply(payload);
        setStatus(payload.message, "success");
        // The dashboard, the switcher and the schedule page all read
        // from the server, so refresh once the user closes the dialog.
        dialog.dataset.dirty = "true";
    }

    function takeSlot(date, slot) {
        setStatus("Saving…", "");
        postJson(SLOT_ENDPOINTS.assign, { ...windowFields(), date, slot })
            .then((payload) => {
                afterWrite(payload);
                // Opened to plan the next session before ending today's: now
                // there is one, so today's is ended and the page reloaded.
                if (afterBook) {
                    const then = afterBook;
                    afterBook = null;
                    setStatus(`${payload.message} Marking today's session…`, "success");
                    then().catch((error) => setStatus(error.message, "danger"));
                }
            })
            .catch((error) => setStatus(error.message, "danger"));
    }

    /**
     * Free a block from inside the dialog.
     *
     * Any booked block can go, not just this project's own: the calendar shows
     * the whole day, and "that Tuesday belongs to something else" is exactly the
     * thing you want to undo while planning. The endpoint answers with a fresh
     * window when it knows which project the dialog is about, so the calendar
     * can be redrawn without closing it.
     */
    function releaseSlot(date, slot) {
        setStatus("Removing…", "");
        postJson(SLOT_ENDPOINTS.clear, { ...windowFields(), date, slot })
            .then(afterWrite)
            .catch((error) => setStatus(error.message, "danger"));
    }

    /** New plan mode: give a session to a mini-project, or (null) reserve it again. */
    function assignSession(date, slot, miniProjectId) {
        setStatus("Saving…", "");
        postJson(SLOT_ENDPOINTS.assignMini, { ...windowFields(), date, slot, assign: miniProjectId || "" })
            .then(afterWrite)
            .catch((error) => setStatus(error.message, "danger"));
    }

    // ---- the other picker: projects for one empty block -----------------------

    /**
     * A row's fortnight: its sessions from today on, its deadline, and the day
     * being filled, in the calendar's colours.
     */
    function candidateStrip(project, date) {
        const today = isoOf(new Date());
        let start = dayOf(date) < addDays(dayOf(today), 6) ? dayOf(today) : addDays(dayOf(date), -6);
        const strip = el("span", "picker-strip");
        strip.setAttribute("aria-hidden", "true");
        const byDay = new Map((project.sessions || []).map((session) => [session.date, session]));
        for (let index = 0; index < 14; index += 1) {
            const value = isoOf(addDays(start, index));
            const cell = el("span", "picker-strip-day");
            const session = byDay.get(value);
            if (session) cell.classList.add(`is-${session.is_reserved && session.state === "planned" ? "reserved" : session.state}`);
            if (value === date) cell.classList.add("is-target");
            if (project.deadline && value === project.deadline) cell.classList.add("is-deadline");
            else if (project.deadline && value > project.deadline) cell.classList.add("is-late");
            if (dayOf(value).getDay() === 1) cell.classList.add("is-monday");
            strip.appendChild(cell);
        }
        const parts = [];
        if (project.sessions && project.sessions.length) {
            parts.push(`Next: ${project.sessions.slice(0, 3).map((session) => `${shortLabel(session.date)} ${session.slot}`).join(", ")}`);
        }
        if (project.deadline) parts.push(`deadline ${shortLabel(project.deadline)}`);
        strip.parentTitle = parts.join(" · ");
        return strip;
    }

    function renderCandidates(projects, date, slot) {
        const grid = ensureDialog().querySelector("[data-planner-grid]");
        grid.innerHTML = "";

        if (!projects.length) {
            setStatus("You have no active projects yet.", "");
            return;
        }

        const list = el("div", "picker-list");

        projects.forEach((project, index) => {
            // A light line where one part of the list ends: the projects with no
            // session after today, the ones with a deadline, the rest, the blocked.
            if (index > 0 && project.group !== projects[index - 1].group) {
                list.appendChild(el("hr", "picker-divider"));
            }

            const row = el(project.can_take ? "button" : "div", `picker-row${project.can_take ? "" : " picker-row-blocked"}`);
            if (project.can_take) {
                row.type = "button";
                row.addEventListener("click", () => {
                    if (
                        project.deadline_warning &&
                        !confirmLate(project.title, project.deadline_label, shortDate(date))
                    ) {
                        return;
                    }
                    takeSlotFor(project.id, date, slot, project.mini_project_id);
                });
            }

            const text = el("span", "picker-row-text");
            const title = el("span", "picker-row-title", project.title);
            if (project.is_starred) {
                const star = el("span", "switcher-badge", "★");
                star.setAttribute("aria-hidden", "true");
                title.appendChild(star);
            }
            // A mini-project of a project in new plan mode: its own row, named
            // after its project, a step in from it.
            if (project.mini_project_id) {
                row.classList.add("picker-row-mini");
                const mini = el("span", "picker-row-mini-title", ` › ${project.mini_title}`);
                if (project.is_private) {
                    mini.classList.add("private-plan-heading");
                }
                title.appendChild(mini);
            } else if (project.is_reserving) {
                // The project itself in new plan mode: what it books is reserved.
                row.classList.add("picker-row-reserving");
                title.appendChild(el("span", "picker-row-tag", "Reserve"));
            }
            text.appendChild(title);

            let note;
            if (!project.can_take) {
                note = project.reason;
            } else if (project.mini_project_id) {
                note = project.sessions_label + (project.reserved_count ? ` · ${project.reserved_count} reserved to assign` : "");
            } else if (project.is_reserving) {
                note = "A reserved session - give it to a mini-project later";
            } else {
                note = project.is_private && safeMode()
                    ? project.last_session
                    : project.plan_heading || project.last_session;
            }
            text.appendChild(el("span", "picker-row-note", note));

            if (project.can_take && project.deadline_warning) {
                text.appendChild(el("span", "picker-row-deadline", project.deadline_warning));
            }

            row.appendChild(text);
            const strip = candidateStrip(project, date);
            if (strip.parentTitle) row.title = strip.parentTitle;
            row.appendChild(strip);
            list.appendChild(row);
        });

        grid.appendChild(list);
    }

    function takeSlotFor(projectId, date, slot, miniProjectId) {
        setStatus("Saving…", "");
        postJson(SLOT_ENDPOINTS.assign, { project_id: projectId, mini_project_id: miniProjectId || "", date, slot })
            .then(() => window.location.reload())
            .catch((error) => setStatus(error.message, "danger"));
    }

    function openSlotPicker(date, slot) {
        const element = ensureDialog();
        element.hidden = false;
        delete element.dataset.dirty;
        setMode("list");
        element.querySelector("#plannerTitle").textContent = `Choose a project for block ${slot} · ${longLabel(date)}`;
        element.querySelector("[data-planner-grid]").innerHTML = "";
        element.querySelector("[data-planner-note]").hidden = true;
        setStatus("Loading…", "");

        getJson(SLOT_ENDPOINTS.candidates(date, slot))
            .then((payload) => {
                renderCandidates(payload.projects, payload.date, payload.slot);
                setStatus("", "");
            })
            .catch((error) => setStatus(error.message, "danger"));
    }

    function openPlanner(projectId, projectTitle, miniProjectId) {
        currentProjectId = projectId;
        // Planning for one mini-project of a project in new plan mode, or "".
        currentMiniProjectId = miniProjectId || "";
        const element = ensureDialog();
        element.hidden = false;
        delete element.dataset.dirty;
        setMode("calendar");
        element.querySelector("#plannerTitle").textContent = projectTitle
            ? `Plan next session · ${projectTitle}`
            : "Plan next session";
        element.querySelector("[data-planner-note]").hidden = true;
        view.payload = null;
        view.selected = "";
        loadMonth(firstOfMonth(new Date()));
    }

    function closeDialog() {
        if (!dialog) {
            return;
        }
        dialog.hidden = true;
        // Closing without booking leaves today's session as it was.
        afterBook = null;
        if (dialog.dataset.dirty === "true") {
            window.location.reload();
        }
    }

    window.SessionPlanner = { open: openPlanner };

    document.addEventListener("click", (event) => {
        const trigger = event.target.closest("[data-plan-session]");
        if (trigger) {
            event.preventDefault();
            openPlanner(trigger.dataset.projectId, trigger.dataset.projectTitle, trigger.dataset.miniProjectId);
            return;
        }

        const doneButton = event.target.closest("[data-session-done]");
        if (doneButton) {
            event.preventDefault();
            const next = doneButton.dataset.done === "1" ? 0 : 1;
            const applyDone = (payload) => {
                doneButton.dataset.done = payload.is_done ? "1" : "0";
                doneButton.classList.toggle("btn-success", payload.is_done);
                doneButton.classList.toggle("btn-outline-secondary", !payload.is_done);
                doneButton.querySelector("[data-session-done-label]").textContent =
                    payload.is_done ? "Done" : "Mark done";
                // A session done meets the deadline, and the server has just
                // cleared it - the badge saying otherwise goes too. It also
                // ends a failed session and the project being problematic,
                // which the page draws in several places, and moves the plan
                // button on from today's session, so then it is simpler to
                // load the page again. Its mini-project's last planned session
                // done offers archiving the mini-project first.
                if (payload.is_done) {
                    const offer = payload.archive_offer && window.offerMiniProjectArchive;
                    Promise.resolve(offer ? window.offerMiniProjectArchive(payload.archive_offer) : false).then(() =>
                        window.location.reload()
                    );
                }
            };
            if (!next) {
                // Reopening needs no next session.
                doneButton.disabled = true;
                postJson(`/projects/${doneButton.dataset.projectId}/session-done`, { done: 0 })
                    .then(applyDone)
                    .catch((error) => window.alert(error.message))
                    .finally(() => {
                        doneButton.disabled = false;
                    });
                return;
            }
            endSession(
                "done",
                doneButton,
                (skipNext) =>
                    postJson(`/projects/${doneButton.dataset.projectId}/session-done`, {
                        done: 1,
                        skip_next: skipNext ? 1 : 0,
                    }),
                applyDone
            );
            return;
        }

        // The ⋯ menu's alternative to done. Failing it marks the project
        // problematic - a banner and a switch the server draws - so the page
        // is loaded again rather than patched.
        const failedButton = event.target.closest("[data-session-failed]");
        if (failedButton) {
            event.preventDefault();
            const next = failedButton.dataset.failed === "1" ? 0 : 1;
            if (!next) {
                failedButton.disabled = true;
                postJson(`/projects/${failedButton.dataset.projectId}/session-failed`, { failed: 0 })
                    .then(() => window.location.reload())
                    .catch((error) => {
                        window.alert(error.message);
                        failedButton.disabled = false;
                    });
                return;
            }
            if (!window.confirm("Mark today's session as failed? The project will be marked problematic until a session of it is done.")) {
                return;
            }
            endSession(
                "failed",
                failedButton,
                (skipNext) =>
                    postJson(`/projects/${failedButton.dataset.projectId}/session-failed`, {
                        failed: 1,
                        skip_next: skipNext ? 1 : 0,
                    }),
                () => window.location.reload()
            );
            return;
        }

        const emptySlot = event.target.closest("[data-fill-slot]");
        if (emptySlot) {
            event.preventDefault();
            openSlotPicker(emptySlot.dataset.date, emptySlot.dataset.slot);
        }
    });
})();
