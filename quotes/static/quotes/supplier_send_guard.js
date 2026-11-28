(function () {
  const form = document.getElementById('supplier-message-form');
  if (!form) return;
  form.addEventListener('submit', function (event) {
    if (form.dataset.submitting === 'yes') { event.preventDefault(); return; }
    if (event.defaultPrevented || !form.checkValidity()) return;
    const button = event.submitter;
    if (!button || !['send', 'mark_manual'].includes(button.value)) return;
    form.dataset.submitting = 'yes';
    // Disabled submit buttons are omitted from POST, so retain the chosen action.
    const action = document.createElement('input');
    action.type = 'hidden'; action.name = 'action'; action.value = button.value;
    form.appendChild(action);
    form.querySelectorAll('button[type="submit"]').forEach(item => { item.disabled = true; });
    form.setAttribute('aria-busy', 'true');
  });
}());
