(function () {
    const form = document.getElementById('rental');
    const post = document.getElementById('tripPost');
    const grid = form?.querySelector('#categories');
    const settings = window.RentalFormCategories;
    if (!grid || !post || !settings?.options?.length) return;

    const choicesByTitle = new Map(settings.options.map(option => [option.title, option]));
    const choicesByCode = new Map(settings.options.map(option => [option.code, option]));
    const saved = new Set([...grid.querySelectorAll('input:checked')].map(input => input.value));
    if (typeof TRIP_CONFIG !== 'undefined') {
        for (const value of TRIP_CONFIG.restore?.car_group || []) saved.add(value);
    }
    const selected = new Set();
    const previous = new Set();
    for (const value of saved) {
        const code = /\[car-category:([a-z0-9-]+)\]$/i.exec(value)?.[1];
        if (code === 'website-v1') continue;
        const option = choicesByCode.get(code) || choicesByTitle.get(value);
        if (option) selected.add(option.title);
        else previous.add(value);
    }

    function card(title, detail, checked) {
        const label = document.createElement('label');
        label.className = 'choice choice-card';
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.name = 'category';
        input.value = title;
        input.checked = checked;
        label.append(input, document.createTextNode(title));
        if (detail) {
            const note = document.createElement('small');
            note.textContent = detail;
            label.append(note);
        }
        return label;
    }

    grid.replaceChildren();
    for (const option of settings.options) {
        const choice = card(option.title, option.detail, selected.has(option.title));
        if (option.code === 'hybrid-only') grid.insertAdjacentElement('afterend', choice);
        else grid.append(choice);
    }
    for (const value of previous) grid.append(card(value, settings.previous, true));

    // The existing Trip form uses a native hidden POST form. Keep its summary
    // readable and add the stable choices only to the transmitted values.
    post.addEventListener('formdata', event => {
        const field = 'car_group[]';
        const values = event.formData.getAll(field);
        event.formData.delete(field);
        for (const value of values) {
            const option = choicesByTitle.get(value);
            event.formData.append(field, option ? `${value} [car-category:${option.code}]` : value);
        }
        event.formData.append(field, '[car-category:website-v1]');
    });
})();
