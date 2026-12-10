/**
 * The offer to archive a mini-project, after its last planned session is ticked done.
 *
 * The server answers a session marked done with ``archive_offer`` when that was
 * the last session planned for its mini-project and the mini-project had all
 * the sessions it needs planned. This asks once - archive it now, or not - and
 * archives its plan section on a yes. It comes after the next-session question,
 * which stays as it was: that one decides whether the session can end, this one
 * only what to do with the mini-project once it has.
 *
 * ``window.offerMiniProjectArchive(offer)`` resolves to true once archived,
 * false when declined or refused (the reason is alerted).
 */
(function () {
    "use strict";

    let dialog = null;

    function build() {
        const element = document.createElement("div");
        element.className = "planner-backdrop";
        element.hidden = true;
        element.innerHTML = `
            <div class="planner-dialog" role="dialog" aria-modal="true" aria-labelledby="archiveOfferTitle">
                <header class="planner-header">
                    <h2 class="h6 mb-0" id="archiveOfferTitle">Mini-project's sessions done</h2>
                    <button type="button" class="icon-button" data-archive-answer="" aria-label="Close">&times;</button>
                </header>
                <p class="next-session-gate-text" data-archive-text></p>
                <div class="next-session-gate-actions">
                    <button type="button" class="btn btn-outline-secondary btn-sm" data-archive-answer="">Not now</button>
                    <button type="button" class="btn btn-primary btn-sm" data-archive-answer="archive">Archive mini-project</button>
                </div>
            </div>
        `;
        document.body.appendChild(element);
        return element;
    }

    function ask(offer) {
        dialog = dialog || build();
        // A private project's plan stays veiled in safe mode, its headings too.
        const veiled = offer.is_private && document.documentElement.getAttribute("data-safe-mode") === "on";
        const name = veiled ? "this mini-project" : `“${offer.title}”`;
        dialog.querySelector("[data-archive-text]").textContent =
            `That was the last session planned for ${name} (${offer.sessions_done} done of ` +
            `${offer.sessions_needed} needed). Archive it? Its section moves to the plan's archive, ` +
            "where you can restore it to the top of the plan.";
        dialog.hidden = false;
        dialog.querySelector('[data-archive-answer="archive"]').focus();

        return new Promise((resolve) => {
            const finish = (answer) => {
                dialog.hidden = true;
                dialog.removeEventListener("click", onClick);
                document.removeEventListener("keydown", onKey);
                resolve(answer);
            };
            const onClick = (event) => {
                if (event.target === dialog) {
                    finish(false);
                    return;
                }
                const button = event.target.closest("[data-archive-answer]");
                if (button) {
                    finish(button.dataset.archiveAnswer === "archive");
                }
            };
            const onKey = (event) => {
                if (event.key === "Escape") {
                    finish(false);
                }
            };
            dialog.addEventListener("click", onClick);
            document.addEventListener("keydown", onKey);
        });
    }

    window.offerMiniProjectArchive = async function (offer) {
        if (!offer || !(await ask(offer))) {
            return false;
        }
        try {
            const response = await fetch(`/projects/${offer.project_id}/archive-section`, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-Requested-With": "XMLHttpRequest",
                },
                body: JSON.stringify({ mini_project_id: offer.mini_project_id }),
            });
            const payload = await response.json().catch(() => ({}));
            if (!response.ok || !payload.ok) {
                throw new Error(payload.message || "Could not archive the mini-project.");
            }
            return true;
        } catch (error) {
            window.alert(error.message);
            return false;
        }
    };
})();
