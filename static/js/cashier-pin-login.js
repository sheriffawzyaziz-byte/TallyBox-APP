(() => {
    const form = document.querySelector("[data-pin-form]");
    const input = form?.querySelector('input[name="pin"]');
    const keypad = form?.querySelector("[data-pin-keypad]");

    if (!form || !input || !keypad) {
        return;
    }

    const maxLength = Number(input.maxLength);
    let submitting = false;

    const submitWhenComplete = () => {
        if (input.value.length !== maxLength || submitting) {
            return;
        }

        submitting = true;
        keypad.querySelectorAll("button").forEach(button => {
            button.disabled = true;
        });
        form.requestSubmit();
    };

    input.addEventListener("input", () => {
        const digits = input.value.replace(/\D/g, "").slice(0, maxLength);
        if (input.value !== digits) {
            input.value = digits;
        }
        submitWhenComplete();
    });

    keypad.addEventListener("click", event => {
        const button = event.target.closest("button");
        if (!button || button.disabled) {
            return;
        }

        if (button.hasAttribute("data-pin-delete")) {
            input.value = input.value.slice(0, -1);
        } else {
            const digit = button.dataset.pinDigit;
            if (!digit || input.value.length >= maxLength) {
                return;
            }
            input.value += digit;
        }

        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.focus();
    });
})();
