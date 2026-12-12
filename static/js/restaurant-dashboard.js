(() => {
    const wrapper = document.getElementById("dashboard-calendar-wrap");
    const toggle = document.getElementById("dashboard-date-toggle");
    const panel = document.getElementById("dashboard-calendar");
    const yearButton = document.getElementById("calendar-year");
    const monthButton = document.getElementById("calendar-month");
    const backButton = document.getElementById("calendar-back");
    const content = document.getElementById("calendar-content");
    const status = document.getElementById("calendar-status");
    if (!wrapper || !toggle || !panel || !yearButton || !monthButton || !backButton || !content || !status) {
        return;
    }

    const currentYear = Number(wrapper.dataset.currentYear);
    const locale = wrapper.dataset.locale || document.documentElement.lang || "en";
    const numberFormat = new Intl.NumberFormat(locale);
    const months = Array.from({ length: 12 }, (_, month) =>
        new Intl.DateTimeFormat(locale, { month: "long" }).format(new Date(2024, month, 1))
    );
    const weekdays = Array.from({ length: 7 }, (_, day) =>
        new Intl.DateTimeFormat(locale, { weekday: "short" }).format(new Date(2024, 0, 7 + day))
    );
    let selectedYear = Number(wrapper.dataset.selectedFrom.slice(0, 4)) || currentYear;
    let selectedMonth = Number(wrapper.dataset.selectedFrom.slice(5, 7)) - 1;
    let view = "days";
    let rangeStart = "";
    let pendingClick;

    const pad = value => String(value).padStart(2, "0");
    const isoDate = (year, month, day) => `${year}-${pad(month + 1)}-${pad(day)}`;
    const displayDate = value => new Intl.DateTimeFormat(locale, {
        month: "long",
        day: "numeric",
        year: "numeric",
    }).format(new Date(`${value}T12:00:00`));
    const dashboardUrl = (from, to) => {
        const params = new URLSearchParams(window.location.search);
        params.set("from", from);
        params.set("to", to);
        return `${window.location.pathname}?${params.toString()}`;
    };
    const openCalendar = open => {
        panel.hidden = !open;
        toggle.setAttribute("aria-expanded", String(open));
    };

    function renderCalendar() {
        yearButton.textContent = numberFormat.format(selectedYear);
        monthButton.textContent = months[selectedMonth];
        monthButton.hidden = view !== "days";
        backButton.hidden = view === "years";
        content.replaceChildren();

        if (view === "years") {
            const grid = document.createElement("div");
            grid.className = "restaurant-dashboard__calendar-choices";
            content.append(grid);
            for (let year = currentYear; year >= currentYear - 11; year -= 1) {
                const button = document.createElement("button");
                button.type = "button";
                button.className = "restaurant-dashboard__calendar-choice";
                button.textContent = numberFormat.format(year);
                button.addEventListener("click", () => {
                    selectedYear = year;
                    view = "months";
                    renderCalendar();
                });
                grid.append(button);
            }
            return;
        }

        if (view === "months") {
            const grid = document.createElement("div");
            grid.className = "restaurant-dashboard__calendar-choices";
            content.append(grid);
            months.forEach((month, index) => {
                const button = document.createElement("button");
                button.type = "button";
                button.className = "restaurant-dashboard__calendar-choice";
                button.textContent = month;
                button.addEventListener("click", () => {
                    selectedMonth = index;
                    view = "days";
                    renderCalendar();
                });
                grid.append(button);
            });
            return;
        }

        const grid = document.createElement("div");
        grid.className = "restaurant-dashboard__calendar-grid";
        content.append(grid);
        weekdays.forEach(day => {
            const heading = document.createElement("span");
            heading.className = "restaurant-dashboard__calendar-day is-weekday";
            heading.textContent = day;
            grid.append(heading);
        });
        const firstWeekday = new Date(selectedYear, selectedMonth, 1).getDay();
        const daysInMonth = new Date(selectedYear, selectedMonth + 1, 0).getDate();
        for (let blank = 0; blank < firstWeekday; blank += 1) {
            grid.append(document.createElement("span"));
        }
        for (let day = 1; day <= daysInMonth; day += 1) {
            const value = isoDate(selectedYear, selectedMonth, day);
            const button = document.createElement("button");
            button.type = "button";
            button.className = "restaurant-dashboard__calendar-day";
            button.textContent = numberFormat.format(day);
            button.setAttribute("aria-label", displayDate(value));
            if (value === wrapper.dataset.selectedFrom || value === wrapper.dataset.selectedTo) {
                button.classList.add("is-range-edge");
            } else if (
                value > wrapper.dataset.selectedFrom
                && value < wrapper.dataset.selectedTo
            ) {
                button.classList.add("is-in-range");
            }
            if (value === rangeStart) button.classList.add("is-range-edge");
            button.addEventListener("click", () => {
                window.clearTimeout(pendingClick);
                pendingClick = window.setTimeout(() => {
                    if (!rangeStart) {
                        rangeStart = value;
                        status.textContent = status.dataset.startDateMessage.replace(
                            "__date__",
                            displayDate(value),
                        );
                        renderCalendar();
                        return;
                    }
                    const from = value < rangeStart ? value : rangeStart;
                    const to = value < rangeStart ? rangeStart : value;
                    window.location.assign(dashboardUrl(from, to));
                }, 280);
            });
            button.addEventListener("dblclick", () => {
                window.clearTimeout(pendingClick);
                window.location.assign(dashboardUrl(value, value));
            });
            grid.append(button);
        }
    }

    toggle.addEventListener("click", () => {
        openCalendar(panel.hidden);
        if (!panel.hidden) renderCalendar();
    });
    yearButton.addEventListener("click", () => {
        view = "years";
        renderCalendar();
    });
    monthButton.addEventListener("click", () => {
        view = "months";
        renderCalendar();
    });
    backButton.addEventListener("click", () => {
        view = view === "days" ? "months" : "years";
        renderCalendar();
    });
    document.addEventListener("click", event => {
        if (!wrapper.contains(event.target)) openCalendar(false);
    });
    document.addEventListener("keydown", event => {
        if (event.key === "Escape") openCalendar(false);
    });
})();

(() => {
    document.querySelectorAll("[data-bar-height]").forEach(bar => {
        const height = Number(bar.dataset.barHeight);
        bar.style.height = `${Math.max(0, Math.min(100, height))}%`;
    });

    document.querySelectorAll("[data-payment-share]").forEach(segment => {
        const share = Number(segment.dataset.paymentShare);
        segment.style.flexBasis = `${Math.max(0, Math.min(100, share))}%`;
    });
})();
