(function () {
    function setup() {
        const form = document.getElementById('prcRequestForm') || document.getElementById('rental');
        if (!form) return;
        const language = form.elements.prc_client_language?.value || form.closest('[lang]')?.lang || '';
        const english = language.toLowerCase().split('-')[0] === 'en';
        const labels = english
            ? {passengers: 'Passengers including the driver', luggage: 'Suitcases', seats: 'Child seats / boosters', less: 'Decrease', more: 'Increase'}
            : {passengers: 'נוסעים כולל הנהג', luggage: 'מזוודות', seats: 'כיסאות בטיחות ובוסטרים', less: 'הפחתת כמות', more: 'הגדלת כמות'};

        const seats = form.id === 'rental' ? addTripSeatCount(form, labels.seats) : form.elements.child_seat_count;
        for (const [field, label] of [
            [form.elements.passengers, labels.passengers],
            [form.elements.luggage || form.elements.bags, labels.luggage],
            [seats, labels.seats],
        ]) {
            if (field?.type !== 'number' || field.closest('.rental-quantity')) continue;
            field.id ||= 'rental-quantity-' + field.name;
            field.inputMode = 'numeric';
            const control = document.createElement('span');
            control.className = 'rental-quantity';
            control.dir = 'ltr';
            const less = document.createElement('button');
            const more = document.createElement('button');
            for (const [button, sign, action, change] of [
                [less, '−', labels.less, () => field.stepDown()],
                [more, '+', labels.more, () => field.stepUp()],
            ]) {
                button.type = 'button';
                button.textContent = sign;
                button.setAttribute('aria-controls', field.id);
                button.setAttribute('aria-label', action + ' · ' + label);
                button.addEventListener('click', event => {
                    event.preventDefault();
                    change();
                    field.dispatchEvent(new Event('input', {bubbles: true}));
                    field.dispatchEvent(new Event('change', {bubbles: true}));
                });
            }
            const update = () => {
                less.disabled = field.disabled || (field.min !== '' && field.valueAsNumber <= Number(field.min));
                more.disabled = field.disabled || (field.max !== '' && field.valueAsNumber >= Number(field.max));
            };
            field.before(control);
            control.append(less, field, more);
            field.addEventListener('input', update);
            form.addEventListener('change', update);
            form.addEventListener('reset', () => requestAnimationFrame(update));
            update();
        }
    }

    function addTripSeatCount(form, title) {
        const requested = form.elements.childSeats;
        const post = document.getElementById('tripPost');
        if (!requested || !post) return null;
        if (form.elements.childSeatCount) return form.elements.childSeatCount;

        const label = document.createElement('label');
        label.className = 'full rental-seat-count';
        label.textContent = title;
        const count = document.createElement('input');
        count.type = 'number';
        count.name = 'childSeatCount';
        count.min = '1';
        count.required = true;
        const saved = typeof TRIP_CONFIG !== 'undefined' ? TRIP_CONFIG.restore?.child_seat_count : '';
        count.value = /^[1-9]\d*$/.test(saved || '') ? saved : '1';
        count.defaultValue = count.value;
        label.append(count);
        requested.closest('label').after(label);

        const details = document.createElement('p');
        details.className = 'rental-quantity-summary';
        document.getElementById('summary')?.after(details);
        const sync = () => {
            label.hidden = count.disabled = details.hidden = !requested.checked;
            details.textContent = title + ': ' + count.value;
        };
        requested.addEventListener('change', sync);
        count.addEventListener('input', sync);
        form.addEventListener('reset', () => requestAnimationFrame(sync));
        post.addEventListener('formdata', event => {
            event.formData.set('child_seat_count', requested.checked ? count.value : '');
        });
        sync();
        return count;
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', setup, {once: true});
    else setup();
})();
