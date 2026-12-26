/**
 * The "+ Matter" button beside "Today" on the home page: it reveals a one-line
 * form under the header. The form is an ordinary POST to /matters/create, which
 * answers with the new matter's page, so only showing and hiding it is done here.
 */
(function () {
    "use strict";

    const button = document.querySelector("[data-new-matter-open]");
    const form = document.querySelector("[data-new-matter-form]");
    if (!button || !form) {
        return;
    }

    function setOpen(open) {
        form.hidden = !open;
        button.setAttribute("aria-expanded", String(open));
        if (open) {
            form.elements.title.focus();
        } else {
            form.reset();
        }
    }

    button.addEventListener("click", () => setOpen(form.hidden));
    form.querySelector("[data-new-matter-cancel]").addEventListener("click", () => setOpen(false));
    form.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
            event.preventDefault();
            setOpen(false);
            button.focus();
        }
    });
})();
