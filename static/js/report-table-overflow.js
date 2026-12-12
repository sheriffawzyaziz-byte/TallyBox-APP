(() => {
    const wrappers = document.querySelectorAll("[data-horizontal-overflow-cue]");
    if (!wrappers.length) return;

    const updateOverflowState = (wrapper) => {
        const table = wrapper.querySelector("table");
        const cue = wrapper.querySelector(".report-overflow-cue");
        const hasOverflow = Boolean(
            table
            && cue
            && table.scrollWidth > wrapper.clientWidth + 1
        );
        wrapper.classList.toggle("has-horizontal-overflow", hasOverflow);

        if (hasOverflow) {
            wrapper.tabIndex = 0;
            wrapper.setAttribute(
                "aria-describedby",
                cue.id
            );
            wrapper.setAttribute("aria-keyshortcuts", "ArrowLeft ArrowRight");
        } else {
            wrapper.removeAttribute("tabindex");
            wrapper.removeAttribute("aria-describedby");
            wrapper.removeAttribute("aria-keyshortcuts");
        }
    };

    const resizeObserver = new ResizeObserver((entries) => {
        for (const entry of entries) {
            const wrapper = entry.target.matches("[data-horizontal-overflow-cue]")
                ? entry.target
                : entry.target.closest("[data-horizontal-overflow-cue]");
            if (wrapper) updateOverflowState(wrapper);
        }
    });

    for (const wrapper of wrappers) {
        resizeObserver.observe(wrapper);
        const table = wrapper.querySelector("table");
        if (table) resizeObserver.observe(table);
        updateOverflowState(wrapper);
    }
})();
