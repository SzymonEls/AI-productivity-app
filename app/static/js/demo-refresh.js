// The demo's waiting page: has the sample data rebuilt, then opens the page the
// visitor asked for. See _register_daily_refresh in app/demo.py.
(() => {
    const card = document.querySelector("[data-demo-refresh]");
    if (!card) {
        return;
    }

    // Long enough to read the message; the rebuild itself takes a moment.
    const MIN_WAIT_MS = 1500;
    const wait = new Promise((resolve) => setTimeout(resolve, MIN_WAIT_MS));

    const refresh = fetch(card.dataset.url, {
        method: "POST",
        headers: { "X-Requested-With": "fetch" },
    }).then((response) => {
        // 401: signed out meanwhile, and the page asked for leads to the login form.
        if (!response.ok && response.status !== 401) {
            throw new Error(`Refresh failed: ${response.status}`);
        }
    });

    Promise.all([refresh, wait])
        // replace(), so that Back does not return to the waiting page.
        .then(() => window.location.replace(card.dataset.next))
        .catch(() => {
            card.querySelector("[data-demo-refresh-spinner]").hidden = true;
            card.querySelector("[data-demo-refresh-status]").textContent =
                "The sample data could not be refreshed, so some dates may be out of date.";
            card.querySelector("[data-demo-refresh-continue]").hidden = false;
        });
})();
