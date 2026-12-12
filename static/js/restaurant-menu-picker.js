(() => {
    function applyColor(element, color, foreground) {
        if (color) element.style.setProperty("--item-color", color);
        element.classList.add(foreground ? `pos-color-ink-${foreground}` : "pos-color-fallback");
    }

    window.createRestaurantMenuPicker = ({
        cards,
        search,
        categoryBar,
        familyCategoryBar,
        familySidebar,
        levelLabel,
        noResults,
        colorData,
        searchField = null,
    }) => {
        let activeMajorCategory = "";
        let activeFamilyCategory = "";

        cards.forEach(card => {
            applyColor(card, card.dataset.familyColor, card.dataset.familyForeground);
            card.classList.add(`family-color-${card.dataset.familyColorIndex}`);
        });

        function renderCategories() {
            const categories = new Map();
            cards.forEach(card => {
                const id = card.dataset.majorCategoryId;
                if (!categories.has(id)) {
                    categories.set(id, {
                        name: card.dataset.majorCategory,
                        color: card.dataset.majorColor,
                        foreground: card.dataset.majorForeground,
                        families: new Map(),
                    });
                }
                const families = categories.get(id).families;
                if (!families.has(card.dataset.categoryId)) {
                    families.set(card.dataset.categoryId, {
                        name: card.dataset.familyCategory,
                        color: card.dataset.familyColor,
                        colorIndex: card.dataset.familyColorIndex,
                        foreground: card.dataset.familyForeground,
                    });
                }
            });

            const searchActive = Boolean(search.value.trim());
            const addCategoryButton = (
                container,
                name,
                active,
                color,
                foreground,
                colorIndex = null,
                isFamily = false,
            ) => {
                const button = document.createElement("button");
                button.type = "button";
                button.className = isFamily
                    ? `tb-button pos-color-chip pos-family-category family-color-${colorIndex}`
                    : "tb-button pos-color-chip pos-category";
                button.textContent = name;
                applyColor(button, color, foreground);
                button.classList.toggle("active", active);
                button.setAttribute("aria-pressed", String(active));
                container.append(button);
                return button;
            };

            categoryBar.replaceChildren();
            familyCategoryBar.replaceChildren();
            const allItemsButton = addCategoryButton(
                categoryBar,
                "All items",
                !activeMajorCategory,
                colorData.all_items_color,
                colorData.all_items_foreground,
            );
            allItemsButton.addEventListener("click", () => {
                search.value = "";
                activeMajorCategory = "";
                activeFamilyCategory = "";
                renderCategories();
                filterMenu();
            });

            categories.forEach((category, id) => {
                const button = addCategoryButton(
                    categoryBar,
                    category.name,
                    activeMajorCategory === id,
                    category.color,
                    category.foreground,
                );
                button.addEventListener("click", () => {
                    search.value = "";
                    activeMajorCategory = id;
                    activeFamilyCategory = category.families.keys().next().value || "";
                    renderCategories();
                    filterMenu();
                });
            });

            const majorCategory = categories.get(activeMajorCategory);
            familySidebar.hidden = !majorCategory;
            if (!majorCategory) {
                levelLabel.textContent = searchActive ? "Search results" : "All items — Products";
                return;
            }

            majorCategory.families.forEach((family, id) => {
                const button = addCategoryButton(
                    familyCategoryBar,
                    family.name,
                    activeFamilyCategory === id,
                    family.color,
                    family.foreground,
                    family.colorIndex,
                    true,
                );
                button.addEventListener("click", () => {
                    search.value = "";
                    activeFamilyCategory = id;
                    renderCategories();
                    filterMenu();
                });
            });
            levelLabel.textContent = searchActive
                ? "Search results"
                : activeFamilyCategory
                    ? `${majorCategory.name} / ${majorCategory.families.get(activeFamilyCategory).name} — Products`
                    : `${majorCategory.name} — Select a family category`;
        }

        function filterMenu() {
            const query = search.value.trim().toLocaleLowerCase();
            const field = searchField?.value || "all";
            let visible = 0;
            cards.forEach(card => {
                const values = {
                    name: card.dataset.name,
                    barcode: card.dataset.barcode,
                    code: card.dataset.code,
                    category: card.dataset.familyCategory,
                };
                const matchesSearch = !query || (
                    field === "all"
                        ? Object.values(values).some(value => value.toLocaleLowerCase().includes(query))
                        : (values[field] || "").toLocaleLowerCase().includes(query)
                );
                const matchesCategory = query
                    || !activeMajorCategory
                    || (
                        card.dataset.majorCategoryId === activeMajorCategory
                        && card.dataset.categoryId === activeFamilyCategory
                    );
                card.classList.toggle(
                    "family-product-active",
                    Boolean(
                        activeFamilyCategory
                        && card.dataset.majorCategoryId === activeMajorCategory
                        && card.dataset.categoryId === activeFamilyCategory,
                    ),
                );
                card.hidden = !(matchesCategory && matchesSearch);
                if (!card.hidden) visible += 1;
            });
            noResults.textContent = query
                ? "No items match your search"
                : "No items in this category";
            noResults.hidden =
                visible > 0 || !cards.length || (!query && !activeMajorCategory);
        }

        search.addEventListener("input", () => {
            renderCategories();
            filterMenu();
        });
        searchField?.addEventListener("change", filterMenu);
        renderCategories();
        filterMenu();
        return { renderCategories, filterMenu };
    };
})();
