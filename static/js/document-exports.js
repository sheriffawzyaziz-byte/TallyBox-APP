(() => {
    const printLanguageRequested =
        new URLSearchParams(window.location.search).get("print") === "1" &&
        document.querySelector("[data-print-language]");
    if (printLanguageRequested) {
        window.addEventListener("load", () => window.print(), { once: true });
    }

    const exportRoot = document.querySelector(".page");
    if (!exportRoot) return;

    const filename = () => {
        const heading = exportRoot.querySelector("h1, h2, h3, h4");
        const label = heading?.textContent.trim() || document.title;
        const safeLabel = label
            .replace(/[<>:"/\\|?*\x00-\x1f]/g, "-")
            .replace(/\s+/g, " ")
            .trim();
        return safeLabel || "report";
    };

    const exportToExcel = () => {
        const content = exportRoot.cloneNode(true);
        content.querySelectorAll(
            ".no-print, .no-export, script, button, input, select, textarea, form"
        ).forEach(element => element.remove());
        content.querySelectorAll("a").forEach(link => {
            link.replaceWith(document.createTextNode(link.textContent.trim()));
        });

        const title = filename();
        const workbook = `<!doctype html>
            <html><head><meta charset="utf-8">
            <style>
                body { font-family: Arial, sans-serif; direction: ${document.documentElement.dir}; }
                table { width: 100%; border-collapse: collapse; margin: 12px 0; }
                th, td { border: 1px solid #777; padding: 6px; text-align: start; }
                th { background: #e8edf4; font-weight: bold; }
                img { max-width: 120px; max-height: 70px; }
            </style></head><body>
            <h2>${title.replace(/&/g, "&amp;").replace(/</g, "&lt;")}</h2>
            ${content.innerHTML}
            </body></html>`;
        const blob = new Blob(["\ufeff", workbook], {
            type: "application/vnd.ms-excel;charset=utf-8",
        });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = `${title}.xls`;
        document.body.appendChild(link);
        link.click();
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    };

    document.querySelectorAll("[data-print-document]").forEach(button => {
        button.addEventListener("click", () => {
            if (!button.hasAttribute("data-print-language")) {
                window.print();
                return;
            }

            const printUrl = new URL(window.location.href);
            printUrl.searchParams.set("print", "1");
            const printWindow = window.open(printUrl.href, "_blank");
            if (printWindow) {
                printWindow.opener = null;
            } else {
                window.location.assign(printUrl.href);
            }
        });
    });
    document.querySelectorAll("[data-export-excel]").forEach(button => {
        button.addEventListener("click", exportToExcel);
    });
})();
