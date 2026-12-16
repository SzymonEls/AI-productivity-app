/**
 * The question after a matter's last planned session is ticked done.
 *
 * The server sends ``matter_offer`` (or the matter page renders it, asking
 * before the tick) when nothing open is booked for the matter after that
 * session. Three answers: the matter is done, plan more sessions, or only the
 * session - plus closing the window, which on the matter page leaves the
 * session as it was and elsewhere means "only the session".
 *
 * ``window.askMatterLastSession(offer)`` resolves to "done", "plan", "session"
 * or null. Built once, in the planner's dialog frame like the next-session
 * question and the mini-project archive offer.
 */
(function () {
    "use strict";

    let dialog = null;

    function build() {
        const element = document.createElement("div");
        element.className = "planner-backdrop";
        element.hidden = true;
        element.innerHTML = `
            <div class="planner-dialog matter-last-session" role="dialog" aria-modal="true" aria-labelledby="matterLastSessionTitle">
                <header class="planner-header">
                    <h2 class="h6 mb-0" id="matterLastSessionTitle">The last planned session</h2>
                    <button type="button" class="icon-button" data-last-answer="" aria-label="Close">&times;</button>
                </header>
                <p class="next-session-gate-text" data-last-text></p>
                <div class="matter-last-session-actions">
                    <button type="button" class="btn btn-sm" data-last-answer="done">
                        <span class="matter-last-session-label">✓ Matter done</span>
                        <span class="matter-last-session-hint">It is finished - close it</span>
                    </button>
                    <button type="button" class="btn btn-sm" data-last-answer="plan">
                        <span class="matter-last-session-label">Plan more sessions</span>
                        <span class="matter-last-session-hint">It is not finished yet</span>
                    </button>
                    <button type="button" class="btn btn-sm btn-outline-secondary" data-last-answer="session">
                        <span class="matter-last-session-label">Only the session</span>
                        <span class="matter-last-session-hint">Mark it done, nothing else</span>
                    </button>
                </div>
            </div>
        `;
        document.body.appendChild(element);
        return element;
    }

    window.askMatterLastSession = function (offer) {
        dialog = dialog || build();
        const count = `${offer.sessions_done} of ${offer.sessions_needed} needed session${offer.sessions_needed === 1 ? "" : "s"} done`;
        dialog.querySelector("[data-last-text]").textContent =
            `That is the last session planned for “${offer.title}” (${count}), ` +
            "and nothing is booked after it. Is the matter done?";
        // The likelier answer leads: done once it has all the sessions it needs,
        // more sessions while it is short of them.
        const done = dialog.querySelector('[data-last-answer="done"]');
        const plan = dialog.querySelector('[data-last-answer="plan"]');
        done.className = `btn btn-sm ${offer.enough ? "btn-success" : "btn-outline-success"}`;
        plan.className = `btn btn-sm ${offer.enough ? "btn-outline-primary" : "btn-primary"}`;
        dialog.hidden = false;
        (offer.enough ? done : plan).focus();

        return new Promise((resolve) => {
            const finish = (answer) => {
                dialog.hidden = true;
                dialog.removeEventListener("click", onClick);
                document.removeEventListener("keydown", onKey);
                resolve(answer || null);
            };
            const onClick = (event) => {
                if (event.target === dialog) {
                    finish(null);
                    return;
                }
                const button = event.target.closest("[data-last-answer]");
                if (button) {
                    finish(button.dataset.lastAnswer);
                }
            };
            const onKey = (event) => {
                if (event.key === "Escape") {
                    finish(null);
                }
            };
            dialog.addEventListener("click", onClick);
            document.addEventListener("keydown", onKey);
        });
    };

    /**
     * After the session is already ticked (the schedule archive): act on the
     * answer. Resolves to the message to show, or "" when nothing more was done.
     */
    window.followMatterLastSession = async function (offer) {
        const answer = await window.askMatterLastSession(offer);
        if (answer === "plan") {
            // The matter page opens its planner on ?plan=1.
            window.location.href = `${offer.url}?plan=1`;
            return "";
        }
        if (answer !== "done") {
            return "";
        }
        const response = await fetch(`/matters/${offer.matter_id}/done`, {
            method: "POST",
            headers: { "X-Requested-With": "XMLHttpRequest" },
        });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok || !payload.ok) {
            throw new Error(payload.message || "Could not mark the matter done.");
        }
        return payload.message;
    };
})();
