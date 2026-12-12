(() => {
    document.querySelectorAll(".report-daily-trend [data-bar-height]").forEach(bar => {
        const height = Number(bar.dataset.barHeight);
        bar.style.height = `${Math.max(0, Math.min(100, height))}%`;
    });

    document.querySelectorAll("[data-report-trend-scroll]").forEach(region => {
        const cue = document.getElementById("report-daily-trend-overflow-cue");
        if (!cue) return;

        const updateOverflowState = () => {
            const hasOverflow = region.scrollWidth > region.clientWidth + 1;
            cue.classList.toggle("is-visible", hasOverflow);
            if (hasOverflow) {
                region.tabIndex = 0;
                region.setAttribute(
                    "aria-describedby",
                    `report-daily-trend-summary ${cue.id}`,
                );
                region.setAttribute(
                    "aria-keyshortcuts",
                    "ArrowLeft ArrowRight",
                );
            } else {
                region.removeAttribute("tabindex");
                region.setAttribute(
                    "aria-describedby",
                    "report-daily-trend-summary",
                );
                region.removeAttribute("aria-keyshortcuts");
            }
        };

        new ResizeObserver(updateOverflowState).observe(region);
        updateOverflowState();
    });
})();
