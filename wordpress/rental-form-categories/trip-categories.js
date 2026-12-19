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
        if (code === 'website-v1' || code === 'hybrid-only' || ['Hybrid only', 'היברידי בלבד'].includes(value)) continue;
        const option = choicesByCode.get(code) || choicesByTitle.get(value);
        if (option) selected.add(option.title);
        else previous.add(value);
    }

    function card(title, detail, checked, photoUrl, detailLabel) {
        const label = document.createElement('label');
        label.className = 'choice choice-card rental-category-card';
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.name = 'category';
        input.value = title;
        input.checked = checked;
        const name = document.createElement('strong');
        name.textContent = title;
        label.append(input, name);
        if (photoUrl) {
            const photo = document.createElement('img');
            photo.src = photoUrl;
            photo.alt = '';
            photo.width = 480;
            photo.height = 300;
            photo.loading = 'lazy';
            label.append(photo);
        }
        if (detail && !detailLabel) {
            const note = document.createElement('small');
            note.textContent = detail;
            label.append(note);
        }
        if (detailLabel) {
            const wrapper = document.createElement('div');
            wrapper.className = 'rental-card-with-help';
            const help = document.createElement('details');
            help.className = 'rental-card-help';
            const control = document.createElement('summary');
            control.textContent = '?';
            control.setAttribute('aria-label', detailLabel);
            const description = document.createElement('p');
            description.textContent = detail;
            help.append(control, description);
            wrapper.append(label, help);
            return wrapper;
        }
        return label;
    }

    grid.replaceChildren();
    grid.classList.add('rental-category-grid');
    const help = document.createElement('details');
    help.className = 'rental-category-help';
    const caption = document.createElement('p');
    caption.className = 'rental-category-caption';
    caption.textContent = settings.caption;
    const summary = document.createElement('summary');
    const instructions = document.createElement('p');
    summary.textContent = settings.help;
    instructions.textContent = settings.instructions;
    help.append(summary, instructions);
    grid.before(caption, help);
    for (const option of settings.options.filter(option => !option.code.startsWith('hybrid-'))) {
        grid.append(card(option.title, option.detail, selected.has(option.title), option.photo, option.detail_label));
    }
    const hybrids = settings.options.filter(option => option.code.startsWith('hybrid-'));
    if (hybrids.length) {
        const heading = document.createElement('h4');
        heading.className = 'rental-category-heading';
        heading.textContent = settings.hybrids;
        grid.append(heading);
    }
    for (const option of hybrids) {
        grid.append(card(option.title, option.detail, selected.has(option.title), option.photo));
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
