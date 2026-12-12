(() => {
    const root = document.documentElement;
    const toggle = document.querySelector(".theme-toggle");
    if (!toggle) return;

    const label = toggle.querySelector("span");
    const icon = toggle.querySelector("i");

    const updateToggle = () => {
        const isDark = root.dataset.theme === "dark";
        toggle.setAttribute("aria-pressed", String(isDark));
        toggle.setAttribute(
            "aria-label",
            isDark ? toggle.dataset.lightLabel : toggle.dataset.darkLabel
        );
        label.textContent = isDark ? toggle.dataset.lightLabel : toggle.dataset.darkLabel;
        icon.className = isDark ? "bi bi-sun" : "bi bi-moon-stars";
    };

    updateToggle();
    toggle.addEventListener("click", () => {
        root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
        try {
            localStorage.setItem("store-theme", root.dataset.theme);
        } catch (error) {
            // The theme still changes for this page when storage is disabled.
        }
        updateToggle();
    });
})();
