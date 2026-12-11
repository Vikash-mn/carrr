(function () {
  const $ = selector => document.querySelector(selector);
  const $$ = selector => [...document.querySelectorAll(selector)];
  const state = { me: null, cars: [], selectedCar: null, settings: null, customerBooking: null, handoverBooking: null, detailBooking: null, revealedDL: null, notificationPreferences: null };
  const transitions = { pending: ['hold', 'confirmed', 'rejected', 'cancelled'], hold: ['confirmed', 'rejected', 'cancelled'], confirmed: ['cancelled', 'completed'], rejected: [], cancelled: [], completed: [], expired: [] };
  const fieldSpec = [
    ['name', 'Vehicle display name', 'text', true], ['brand', 'Brand', 'text', true], ['model', 'Model', 'text', true], ['manufacturing_year', 'Manufacturing year', 'number'],
    ['price_per_day', 'Price per day (₹)', 'number', true], ['price_per_hour', 'Price per hour (₹)', 'number'], ['security_deposit', 'Security deposit (₹ · 0 = no deposit, blank = unconfigured)', 'number'], ['extra_kilometer_charge', 'Extra km charge (₹)', 'number'],
    ['vehicle_category', 'Category', 'text'], ['fuel_type', 'Fuel type', 'text'], ['transmission', 'Transmission', 'text'], ['seating_capacity', 'Seating capacity', 'number', true], ['engine_capacity', 'Engine capacity', 'text'], ['mileage', 'Mileage', 'text'],
    ['description', 'Description', 'textarea'], ['air_conditioning', 'Air conditioning', 'boolean'], ['power_steering', 'Power steering', 'boolean'], ['abs', 'ABS', 'boolean'], ['airbags', 'Airbags', 'number'], ['gps', 'GPS', 'boolean'], ['bluetooth', 'Bluetooth', 'boolean'], ['parking_sensors', 'Parking sensors', 'boolean'], ['reverse_camera', 'Reverse camera', 'boolean'], ['music_system', 'Music system', 'boolean'],
    ['additional_features', 'Additional features (one per line)', 'textarea'], ['is_active', 'Listed on website', 'boolean', true], ['is_available', 'Operationally available', 'boolean', true], ['maintenance_status', 'Maintenance status', 'select'], ['availability_notes', 'Availability notes', 'textarea'],
    ['registration_number', 'Registration number (admin only)', 'text'], ['insurance_expiry_date', 'Insurance expiry date', 'date'], ['registration_document_reference', 'Registration document reference', 'text'], ['internal_notes', 'Internal notes (admin only)', 'textarea'],
  ];
  function flash(message, isError = false) {
    const banner = $('#admin-message'); banner.textContent = message; banner.hidden = false; banner.classList.toggle('error', isError);
    window.clearTimeout(flash.timer); flash.timer = window.setTimeout(() => { banner.hidden = true; }, 5500);
  }
  const el = (tag, className, text) => { const node = document.createElement(tag); if (className) node.className = className; if (text !== undefined) node.textContent = text; return node; };
  const formatDate = value => value ? new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: window.businessTimezone || 'Asia/Kolkata' }).format(new Date(value)) : '—';

  function buildField(spec, data = {}) {
    const [key, label, type, required] = spec;
    const wrap = el('label', `admin-field ${['description', 'additional_features', 'availability_notes', 'internal_notes'].includes(key) ? 'span-all' : ''}`);
    wrap.append(document.createTextNode(label));
    let input;
    if (type === 'textarea') { input = el('textarea'); input.rows = ['description', 'internal_notes'].includes(key) ? 3 : 2; }
    else if (type === 'select') { input = el('select'); [['operational', 'Operational'], ['maintenance', 'Under maintenance'], ['out_of_service', 'Out of service']].forEach(([value, label]) => input.add(new Option(label, value))); input.value = data[key] || 'operational'; }
    else if (type === 'boolean') {
      input = el('select'); input.add(new Option('Not specified', '')); input.add(new Option('Yes', 'true')); input.add(new Option('No', 'false'));
      input.value = data[key] == null ? '' : String(Boolean(data[key]));
    } else {
      input = el('input'); input.type = type;
      if (type === 'number') { input.step = key.includes('price') || key.includes('charge') || key === 'security_deposit' ? '0.01' : '1'; if (input.step === '0.01') input.min = '0'; }
    }
    input.name = key; input.required = Boolean(required);
    if (type !== 'boolean' && type !== 'select') input.value = key === 'additional_features' ? (data[key] || []).join('\n') : (data[key] ?? '');
    wrap.append(input); return wrap;
  }
  function updateCarDepositWarning() {
    const warning = $('#car-deposit-warning');
    const depositInput = $('#car-fields [name="security_deposit"]');
    if (!warning || !depositInput) return;
    warning.hidden = depositInput.value.trim() !== '';
  }
  function showCarEditor(car = null) {
    state.selectedCar = car; $('#car-editor').hidden = false;
    $('#car-editor-title').textContent = car ? `Edit ${car.name}` : 'Add vehicle';
    $('#car-fields').replaceChildren(...fieldSpec.map(spec => buildField(spec, car || { is_active: true, is_available: true })));
    const depositInput = $('#car-fields [name="security_deposit"]');
    if (depositInput) depositInput.addEventListener('input', updateCarDepositWarning);
    updateCarDepositWarning();
    $('#image-manager').hidden = !car;
    if (car) renderImages(car.images || []); else $('#car-images').replaceChildren();
    $('#car-editor').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  function carPayload() {
    const data = {};
    fieldSpec.forEach(([key, , type]) => {
      const node = $(`#car-fields [name="${key}"]`); if (!node) return;
      let value = node.value;
      if (type === 'number') value = value === '' ? null : Number(value);
      if (type === 'boolean') value = value === '' ? null : value === 'true';
      if (key === 'additional_features') value = value.split('\n').map(item => item.trim()).filter(Boolean);
      if (key === 'registration_number' && value === '') value = null;
      if (key !== 'additional_features' && typeof value === 'string') value = value.trim();
      data[key] = value;
    });
    return data;
  }
  async function loadCars() {
    try {
      state.cars = await API.request('/api/admin/cars'); renderCars();
      $('#vehicle-count').textContent = `${state.cars.length} vehicle${state.cars.length === 1 ? '' : 's'} in the fleet.`;
      if (state.selectedCar) { state.selectedCar = state.cars.find(item => item.id === state.selectedCar.id) || null; if (state.selectedCar) renderImages(state.selectedCar.images || []); }
    } catch (error) { flash(error.message, true); }
  }
  function renderCars() {
    const host = $('#vehicle-list'); host.replaceChildren();
    if (!state.cars.length) { host.append(el('div', 'admin-empty', 'No vehicles yet. Add the first car to make the fleet available to customers.')); return; }
    state.cars.forEach(car => {
      const card = el('article', `vehicle-admin-card${car.is_active ? '' : ' vehicle-inactive'}`);
      const image = car.primary_image || (car.images[0] && car.images[0].image_path);
      if (image) { const img = el('img'); img.src = image; img.alt = ''; card.append(img); }
      else card.append(el('div', 'vehicle-thumb-placeholder', '◉'));
      const details = el('div'); details.append(el('h3', '', car.name), el('p', '', `${car.brand} ${car.model} · ${car.vehicle_category || 'Uncategorized'}`), el('span', 'vehicle-price', `${API.money(car.price_per_day)} / day`), el('p', '', `${car.is_active ? 'Active' : 'Inactive'} · ${car.is_available ? 'Operational' : 'Unavailable'} · ${car.security_deposit_configured ? `Deposit ${API.money(car.security_deposit)}` : 'Deposit not configured'}`));
      if (!car.security_deposit_configured) details.append(el('span', 'admin-warning-badge', 'Warning: Security deposit not configured (bookings blocked)'));
      const actions = el('div', 'vehicle-card-actions'); const edit = el('button', '', 'Edit'); edit.type = 'button'; edit.addEventListener('click', () => showCarEditor(car));
      const remove = el('button', 'danger-link', car.is_active ? 'Delete / deactivate' : 'Delete'); remove.type = 'button'; remove.addEventListener('click', () => confirmAction(car.is_active ? `Remove ${car.name} from the public fleet? Existing booking history will be kept.` : `Permanently delete ${car.name}?`, () => removeCar(car)));
      actions.append(edit, remove); card.append(details, actions); host.append(card);
    });
  }
  async function removeCar(car) {
    try { await API.request(`/api/admin/cars/${car.id}`, { method: 'DELETE' }); flash(`${car.name} updated.`); if (state.selectedCar && state.selectedCar.id === car.id) { state.selectedCar = null; $('#car-editor').hidden = true; } await loadCars(); await loadDashboard(); }
    catch (error) { flash(error.message, true); }
  }
  function renderImages(images) {
    const host = $('#car-images'); host.replaceChildren();
    if (!images.length) { host.append(el('div', 'admin-empty', 'No vehicle images uploaded yet.')); return; }
    [...images].sort((a, b) => a.display_order - b.display_order).forEach((image, index, all) => {
      const card = el('div', 'managed-image'); const img = el('img'); img.src = image.image_path; img.alt = `Vehicle photo ${index + 1}`; card.append(img);
      card.append(el('small', image.is_primary ? 'primary-label' : '', image.is_primary ? 'Primary photo' : `Photo ${index + 1}`));
      const primary = el('button', '', image.is_primary ? 'Primary' : 'Make primary'); primary.type = 'button'; primary.disabled = image.is_primary; primary.addEventListener('click', () => patchImage(image.id, { is_primary: true })); card.append(primary);
      const ordering = el('div', 'image-order');
      if (index > 0) { const up = el('button', '', '← Move left'); up.type = 'button'; up.addEventListener('click', () => reorderImages(all, index, index - 1)); ordering.append(up); }
      if (index < all.length - 1) { const down = el('button', '', 'Move right →'); down.type = 'button'; down.addEventListener('click', () => reorderImages(all, index, index + 1)); ordering.append(down); }
      card.append(ordering);
      const remove = el('button', '', 'Delete image'); remove.type = 'button'; remove.addEventListener('click', () => confirmAction('Delete this uploaded vehicle image?', () => deleteImage(image))); card.append(remove); host.append(card);
    });
  }
  async function patchImage(id, changes) {
    const query = new URLSearchParams(Object.entries(changes).map(([key, value]) => [key, String(value)]));
    try { await API.request(`/api/admin/images/${id}?${query}`, { method: 'PATCH' }); await loadCars(); }
    catch (error) { flash(error.message, true); }
  }
  async function reorderImages(images, from, to) {
    const reordered = [...images]; const [moved] = reordered.splice(from, 1); reordered.splice(to, 0, moved);
    try { for (let index = 0; index < reordered.length; index += 1) await API.request(`/api/admin/images/${reordered[index].id}?display_order=${index}`, { method: 'PATCH' }); await loadCars(); }
    catch (error) { flash(error.message, true); }
  }
  async function deleteImage(image) {
    try { await API.request(`/api/admin/images/${image.id}`, { method: 'DELETE' }); flash('Vehicle image deleted.'); await loadCars(); }
    catch (error) { flash(error.message, true); }
  }

  function bookingTable(bookings, host, compact = false) {
    host.replaceChildren();
    if (!bookings.length) { host.append(el('div', 'admin-empty', 'No booking requests to show.')); return; }
    const table = el('table', 'admin-table'); const head = el('thead'); const header = el('tr');
    (compact ? ['REQUEST', 'CUSTOMER', 'DATES', 'STATUS'] : ['REFERENCE / VEHICLE', 'CUSTOMER', 'PICKUP / RETURN', 'PRICING / DL', 'STATUS', 'ACTION']).forEach(text => header.append(el('th', '', text)));
    head.append(header); const body = el('tbody');
    bookings.forEach(booking => {
      const row = el('tr'); const reference = el('td'); reference.append(el('span', 'table-main', booking.booking_reference), el('span', 'table-sub', booking.car_name));
      if (!compact) {
        const revoked = Boolean(booking.public_access_revoked_at);
        const expired = new Date(booking.public_access_expires_at).getTime() <= Date.now();
        reference.append(el('span', 'table-sub', revoked ? 'Booking tracking access revoked' : expired ? 'Booking tracking access expired' : `Tracking access expires ${formatDate(booking.public_access_expires_at)}`));
      }
      const customer = el('td'); const phone = el('a', 'table-sub', booking.phone); phone.href = `tel:${booking.phone.replace(/[^+\d]/g, '')}`; customer.append(el('span', 'table-main', booking.customer_name), phone);
      const dates = el('td'); dates.append(el('span', 'table-main', formatDate(booking.pickup_datetime)), el('span', 'table-sub', `Return ${formatDate(booking.return_datetime)}`));
      const statusCell = el('td'); statusCell.append(el('span', `status-badge ${booking.status}`, booking.status));
      if (booking.handover_completed) {
        statusCell.append(el('span', 'status-badge handed-over', 'Handed over'));
        if (!compact && booking.handover_completed_at) statusCell.append(el('span', 'table-sub', `At ${formatDate(booking.handover_completed_at)}`));
      }
      row.append(reference, customer, dates);
      if (!compact) {
        const pricingCell = el('td');
        pricingCell.append(
          el('span', 'table-main', `Rental ${API.money(booking.rental_amount_estimate)}`),
          el('span', 'table-sub', `Deposit ${API.money(booking.security_deposit_snapshot)} (Refundable on return)`),
          el('span', 'table-sub', `Total ${API.money(booking.final_total_snapshot)}`),
          el('span', 'table-sub', booking.has_driving_licence ? `DL: ${booking.driving_licence_masked}` : 'DL: Not provided (Legacy)'),
        );
        row.append(pricingCell);
      }
      row.append(statusCell);
      if (!compact) {
        const actionCell = el('td'); const actions = el('div', 'row-actions'); const choices = transitions[booking.status] || [];
        const detailButton = el('button', 'plain-button', 'Details / DL'); detailButton.type = 'button'; detailButton.addEventListener('click', () => openBookingDetail(booking)); actions.append(detailButton);
        const customerView = el('button', 'plain-button', 'Customer view'); customerView.type = 'button'; customerView.addEventListener('click', () => editCustomerView(booking)); actions.append(customerView);
        if (booking.status === 'confirmed' && !booking.handover_completed) {
          const handoverButton = el('button', 'plain-button', 'Handover OTP'); handoverButton.type = 'button'; handoverButton.addEventListener('click', () => openHandoverDialog(booking)); actions.append(handoverButton);
        }
        if (choices.length) {
          const select = el('select'); select.add(new Option('Update status…', '')); choices.forEach(target => select.add(new Option(target[0].toUpperCase() + target.slice(1), target)));
          select.addEventListener('change', () => { const target = select.value; if (target) { const work = () => updateStatus(booking, target); if (target === 'rejected' || target === 'cancelled') confirmAction(`Change ${booking.booking_reference} to ${target}?`, work); else work(); select.value = ''; } }); actions.append(select);
        } else actions.append(el('span', 'table-sub', 'No further changes'));
        if (!booking.public_access_revoked_at && new Date(booking.public_access_expires_at).getTime() > Date.now()) {
          const revoke = el('button', 'danger-link', 'Revoke status link'); revoke.type = 'button';
          revoke.addEventListener('click', () => confirmAction(`Revoke public status access for ${booking.booking_reference}?`, () => revokeBookingAccess(booking)));
          actions.append(revoke);
        }
        actionCell.append(actions); row.append(actionCell);
      }
      body.append(row);
    });
    table.append(head, body); host.append(table);
  }
  async function updateStatus(booking, target) {
    try { await API.request(`/api/admin/bookings/${booking.id}`, { method: 'PATCH', body: JSON.stringify({ status: target }) }); flash(`Booking ${booking.booking_reference} updated to ${target}.`); await loadBookings(); await loadDashboard(); }
    catch (error) { flash(error.message, true); await loadBookings(); }
  }
  function editCustomerView(booking) {
    state.customerBooking = booking;
    const form = $('#booking-customer-form');
    form.elements.payment_status.value = booking.payment_status || 'not_recorded';
    form.elements.customer_safe_remarks.value = booking.customer_safe_remarks || '';
    $('#booking-customer-title').textContent = `Customer update · ${booking.booking_reference}`;
    $('#booking-customer-dialog').hidden = false;
    form.elements.payment_status.focus();
  }
  async function saveCustomerView(event) {
    event.preventDefault();
    if (!state.customerBooking) return;
    const form = event.currentTarget;
    const button = form.querySelector('[type="submit"]'); button.disabled = true;
    try {
      await API.request(`/api/admin/bookings/${state.customerBooking.id}/customer-visible`, {
        method: 'PATCH',
        body: JSON.stringify({
          payment_status: form.elements.payment_status.value,
          customer_safe_remarks: form.elements.customer_safe_remarks.value,
        }),
      });
      $('#booking-customer-dialog').hidden = true;
      flash(`Customer view updated for ${state.customerBooking.booking_reference}.`);
      state.customerBooking = null;
      await loadBookings();
    } catch (error) { flash(error.message, true); }
    finally { button.disabled = false; }
  }
  async function revokeBookingAccess(booking) {
    try {
      await API.request(`/api/admin/bookings/${booking.id}/public-status-access`, { method: 'DELETE' });
      flash(`Public status access revoked for ${booking.booking_reference}.`);
      await loadBookings();
      await loadDashboard();
    } catch (error) { flash(error.message, true); }
  }
  function setHandoverFeedback(message, isError = false) {
    const node = $('#handover-dialog-feedback');
    node.textContent = message;
    node.hidden = !message;
    node.classList.toggle('error', isError);
  }
  function openHandoverDialog(booking) {
    state.handoverBooking = booking;
    $('#handover-dialog-title').textContent = `Vehicle handover · ${booking.booking_reference}`;
    $('#handover-dialog-summary').textContent = `${booking.car_name} · Customer: ${booking.customer_name} · Payment: ${String(booking.payment_status || 'not_recorded').replaceAll('_', ' ')}`;
    $('#handover-verify-form').reset();
    setHandoverFeedback(booking.payment_status !== 'paid' ? 'Payment must be marked Paid in Customer view before handover OTP can be issued.' : '', booking.payment_status !== 'paid');
    $('#handover-dialog').hidden = false;
    $('#handover-verify-form').elements.code.focus();
  }
  function setDetailDlFeedback(message, isError = false) {
    const node = $('#detail-dl-feedback');
    node.textContent = message;
    node.hidden = !message;
    node.classList.toggle('error', isError);
  }
  function closeBookingDetail() {
    $('#booking-detail-dialog').hidden = true;
    state.detailBooking = null;
    state.revealedDL = null;
    $('#detail-dl-value').textContent = '—';
    setDetailDlFeedback('');
  }
  function openBookingDetail(booking) {
    state.detailBooking = booking;
    state.revealedDL = null;
    $('#booking-detail-title').textContent = `Booking details · ${booking.booking_reference}`;
    $('#booking-detail-meta').textContent = `${booking.car_name} · ${booking.customer_name} · ${formatDate(booking.pickup_datetime)} → ${formatDate(booking.return_datetime)} · Payment: ${String(booking.payment_status || 'not_recorded').replaceAll('_', ' ')}`;
    $('#detail-rental-amount').textContent = API.money(booking.rental_amount_estimate);
    const parts = [];
    if (booking.hourly_rate_snapshot) parts.push(`Hourly ₹${booking.hourly_rate_snapshot}`);
    else parts.push(`Daily ₹${booking.daily_rate_snapshot}`);
    if (Number(booking.extra_charges_snapshot || 0) > 0) parts.push(`Extra ${API.money(booking.extra_charges_snapshot)}`);
    if (Number(booking.discount_snapshot || 0) > 0) parts.push(`Discount −${API.money(booking.discount_snapshot)}`);
    $('#detail-rental-breakdown').textContent = parts.join(' · ');
    $('#detail-security-deposit').textContent = API.money(booking.security_deposit_snapshot);
    $('#detail-total-payable').textContent = API.money(booking.final_total_snapshot);
    const revealBtn = $('#detail-dl-reveal');
    if (booking.has_driving_licence && booking.driving_licence_masked) {
      $('#detail-dl-value').textContent = booking.driving_licence_masked;
      $('#detail-dl-note').textContent = 'Masked by default. Revealing records an audit event.';
      revealBtn.hidden = false;
      revealBtn.textContent = 'Reveal DL';
    } else {
      $('#detail-dl-value').textContent = 'Not provided';
      $('#detail-dl-note').textContent = 'Legacy booking recorded before driving licence collection.';
      revealBtn.hidden = true;
    }
    setDetailDlFeedback('');
    $('#booking-detail-dialog').hidden = false;
  }
  async function toggleRevealDL() {
    if (!state.detailBooking || !state.detailBooking.has_driving_licence) return;
    if (state.revealedDL) {
      state.revealedDL = null;
      $('#detail-dl-value').textContent = state.detailBooking.driving_licence_masked;
      $('#detail-dl-reveal').textContent = 'Reveal DL';
      setDetailDlFeedback('');
      return;
    }
    const button = $('#detail-dl-reveal'); button.disabled = true;
    try {
      const result = await API.request(`/api/admin/bookings/${state.detailBooking.id}/driving-licence/reveal`, { method: 'POST' });
      state.revealedDL = result.driving_licence_number;
      $('#detail-dl-value').textContent = result.driving_licence_number;
      button.textContent = 'Hide DL';
      setDetailDlFeedback('Full driving licence number shown. This reveal was recorded in the audit log.', false);
    } catch (error) {
      setDetailDlFeedback(error.message, true);
    } finally {
      button.disabled = false;
    }
  }
  async function sendHandoverOtp() {
    if (!state.handoverBooking) return;
    const button = $('#handover-send-otp'); button.disabled = true;
    try {
      const result = await API.request(`/api/admin/bookings/${state.handoverBooking.id}/handover/send-otp`, { method: 'POST' });
      const remaining = result.resends_remaining !== undefined ? ` Resends remaining: ${result.resends_remaining}.` : '';
      setHandoverFeedback(`${result.message}${remaining}`, false);
    } catch (error) {
      setHandoverFeedback(error.message, true);
    } finally {
      button.disabled = false;
    }
  }
  async function verifyHandoverOtp(event) {
    event.preventDefault();
    if (!state.handoverBooking) return;
    const form = event.currentTarget;
    if (!form.reportValidity()) return;
    const button = form.querySelector('[type="submit"]'); button.disabled = true;
    try {
      const result = await API.request(`/api/admin/bookings/${state.handoverBooking.id}/handover/verify`, {
        method: 'POST',
        body: JSON.stringify({ code: form.elements.code.value.trim() }),
      });
      $('#handover-dialog').hidden = true;
      state.handoverBooking = null;
      flash(result.message || 'Vehicle handed over successfully.');
      await loadBookings();
      await loadDashboard();
    } catch (error) {
      setHandoverFeedback(error.message, true);
    } finally {
      button.disabled = false;
    }
  }
  async function loadBookings() {
    const query = new URLSearchParams(); if ($('#booking-status').value) query.set('status', $('#booking-status').value); if ($('#booking-search').value.trim()) query.set('q', $('#booking-search').value.trim());
    try { bookingTable(await API.request(`/api/admin/bookings?${query}`), $('#booking-list')); await loadNotifications(); }
    catch (error) { flash(error.message, true); }
  }
  async function loadNotifications() {
    const host = $('#notification-list');
    if (!host) return;
    try {
      const rows = await API.request('/api/admin/notifications'); host.replaceChildren();
      if (!rows.length) { host.append(el('div', 'admin-empty', 'No booking notifications have been queued.')); return; }
      rows.forEach(row => {
        const item = el('article', `notification-row notification-${row.status}`);
        const details = el('div');
        details.append(el('strong', '', `${row.channel.toUpperCase()} · ${row.event_type.replaceAll('_', ' ')} · ${row.status}`));
        details.append(el('span', 'table-sub', `${row.booking_reference} · ${row.recipient_phone || row.recipient_email || 'No recipient'} · ${formatDate(row.created_at)}`));
        if (row.next_attempt_at) details.append(el('span', 'table-sub', `Next retry ${formatDate(row.next_attempt_at)} · attempt ${row.attempts}`));
        if (row.last_error) details.append(el('p', 'notification-error', row.last_error));
        item.append(details);
        if (row.status === 'failed') { const retry = el('button', 'plain-button', 'Retry'); retry.type = 'button'; retry.addEventListener('click', () => retryNotification(row)); item.append(retry); }
        host.append(item);
      });
    } catch (error) { flash(error.message, true); }
  }
  async function retryNotification(row) {
    try { await API.request(`/api/admin/notifications/${row.id}/retry`, { method: 'POST' }); flash('Notification queued for retry.'); await loadNotifications(); }
    catch (error) { flash(error.message, true); }
  }
  async function loadNotificationPreferences() {
    try {
      const preferences = await API.request('/api/admin/notification-preferences');
      state.notificationPreferences = preferences;
      $('#sms-notifications-enabled').checked = preferences.sms_notifications_enabled;
      $('#email-notifications-enabled').checked = preferences.email_notifications_enabled;
      $('#sms-notifications-availability').textContent = preferences.sms_available ? 'Provider and templates configured' : 'Enable SMS in deployment settings and configure MSG91 templates';
      $('#email-notifications-availability').textContent = preferences.email_available ? 'Resend settings configured' : 'Enable email in deployment settings and configure Resend';
    } catch (error) { flash(error.message, true); }
  }
  async function saveNotificationPreferences() {
    const button = $('#save-notification-preferences'); button.disabled = true;
    try {
      const preferences = await API.request('/api/admin/notification-preferences', {
        method: 'PUT',
        body: JSON.stringify({
          sms_notifications_enabled: $('#sms-notifications-enabled').checked,
          email_notifications_enabled: $('#email-notifications-enabled').checked,
        }),
      });
      state.notificationPreferences = preferences;
      flash('Notification settings saved.');
      await loadNotificationPreferences();
    } catch (error) { flash(error.message, true); }
    finally { button.disabled = false; }
  }

  const dateInBusinessZone = value => {
    const parts = Object.fromEntries(new Intl.DateTimeFormat('en-CA', { timeZone: window.businessTimezone || 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(new Date(value)).map(part => [part.type, part.value]));
    return `${parts.year}-${parts.month}-${parts.day}`;
  };
  const shiftDay = (day, amount) => { const date = new Date(`${day}T00:00:00Z`); date.setUTCDate(date.getUTCDate() + amount); return date.toISOString().slice(0, 10); };
  function initializeCalendarRange() {
    const parts = Object.fromEntries(new Intl.DateTimeFormat('en-CA', { timeZone: window.businessTimezone || 'Asia/Kolkata', year: 'numeric', month: '2-digit' }).formatToParts(new Date()).map(part => [part.type, part.value]));
    const year = Number(parts.year); const month = Number(parts.month);
    const start = `${year}-${String(month).padStart(2, '0')}-01`;
    const last = new Date(Date.UTC(year, month, 0)).toISOString().slice(0, 10);
    $('#calendar-from').value = start; $('#calendar-to').value = last;
  }
  function populateSelect(select, rows, blankLabel) {
    const selected = select.value;
    select.replaceChildren(new Option(blankLabel, ''));
    rows.forEach(row => select.add(new Option(row.name, String(row.id))));
    if ([...select.options].some(option => option.value === selected)) select.value = selected;
  }
  function renderCalendar(data, fromDay, toDay) {
    const host = $('#calendar-grid'); host.replaceChildren();
    ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].forEach(day => host.append(el('div', 'calendar-weekday', day)));
    const first = new Date(`${fromDay}T00:00:00Z`); const leading = (first.getUTCDay() + 6) % 7;
    for (let index = 0; index < leading; index += 1) host.append(el('div', 'calendar-empty'));
    const timeLabel = value => new Intl.DateTimeFormat('en-IN', { dateStyle: 'short', timeStyle: 'short', timeZone: window.businessTimezone || 'Asia/Kolkata' }).format(new Date(value));
    const blockRows = $('#availability-block-list'); blockRows.replaceChildren();
    if (!data.blocks.length) blockRows.append(el('div', 'admin-empty', 'No maintenance or manual blocks in this date range.'));
    data.blocks.forEach(block => {
      const row = el('article', 'availability-block-row');
      row.append(el('div', '', `${block.kind === 'maintenance' ? 'Maintenance' : 'Manual block'} · ${block.car_name}`));
      row.append(el('span', 'table-sub', `${timeLabel(block.starts_at)} – ${timeLabel(block.ends_at)}${block.service_notes ? ` · ${block.service_notes}` : ''}`));
      const remove = el('button', 'danger-link', 'Remove block'); remove.type = 'button'; remove.addEventListener('click', () => confirmAction('Remove this vehicle availability block?', async () => { try { await API.request(`/api/admin/availability-blocks/${block.id}`, { method: 'DELETE' }); await loadCalendar(); } catch (error) { flash(error.message, true); } })); row.append(remove); blockRows.append(row);
    });
    const bookings = data.bookings; const blocks = data.blocks;
    for (let day = fromDay; day <= toDay; day = shiftDay(day, 1)) {
      const cell = el('section', 'calendar-day'); cell.append(el('strong', 'calendar-day-number', String(Number(day.slice(-2)))));
      const dayEnd = shiftDay(day, 1);
      const events = [];
      bookings.filter(item => dateInBusinessZone(item.pickup_datetime) < dayEnd && dateInBusinessZone(item.return_datetime) > day).forEach(item => events.push({ type: 'booking', item, start: item.pickup_datetime }));
      blocks.filter(item => dateInBusinessZone(item.starts_at) < dayEnd && dateInBusinessZone(item.ends_at) > day).forEach(item => events.push({ type: 'block', item, start: item.starts_at }));
      events.sort((a, b) => new Date(a.start) - new Date(b.start));
      events.forEach(event => {
        const item = event.item;
        if (event.type === 'booking') {
          const card = el('div', `calendar-event booking-event ${item.status}${item.overdue ? ' overdue' : ''}`);
          card.append(el('b', '', `${item.booking_reference} · ${item.car_name}`));
          card.append(el('span', '', `${timeLabel(item.pickup_datetime)} – ${timeLabel(item.return_datetime)}`));
          card.append(el('small', '', `${item.status}${item.overdue ? ' · overdue return' : ''}`)); cell.append(card);
        } else {
          const card = el('div', `calendar-event block-event ${item.kind}`);
          card.append(el('b', '', `${item.kind === 'maintenance' ? 'Maintenance' : 'Blocked'} · ${item.car_name}`));
          card.append(el('span', '', `${timeLabel(item.starts_at)} – ${timeLabel(item.ends_at)}`));
          if (item.service_notes) card.append(el('small', '', item.service_notes)); cell.append(card);
        }
      });
      host.append(cell);
    }
  }
  async function loadCalendar() {
    const from = $('#calendar-from').value; const to = $('#calendar-to').value;
    if (!from || !to || to < from) { flash('Choose a valid calendar date range.', true); return; }
    const query = new URLSearchParams({ start_at: API.isoInTimezone(`${from}T00:00`), end_at: API.isoInTimezone(`${shiftDay(to, 1)}T00:00`) });
    if ($('#calendar-vehicle').value) query.set('car_id', $('#calendar-vehicle').value);
    if ($('#calendar-status').value) query.set('status', $('#calendar-status').value);
    try {
      const data = await API.request(`/api/admin/calendar?${query}`);
      populateSelect($('#calendar-vehicle'), data.cars, 'All vehicles');
      populateSelect($('#block-form').elements.car_id, data.cars, 'Choose vehicle');
      renderCalendar(data, from, to);
    } catch (error) { flash(error.message, true); }
  }
  let calendarInitialized = false;
  async function initializeCalendar() {
    if (calendarInitialized) { await loadCalendar(); return; }
    try { const settings = await API.request('/api/site-settings'); window.businessTimezone = settings.business_timezone || 'Asia/Kolkata'; }
    catch (_) { window.businessTimezone = 'Asia/Kolkata'; }
    calendarInitialized = true;
    initializeCalendarRange();
    $('#calendar-load').addEventListener('click', loadCalendar);
    $('#calendar-from').addEventListener('change', loadCalendar); $('#calendar-to').addEventListener('change', loadCalendar);
    $('#calendar-vehicle').addEventListener('change', loadCalendar); $('#calendar-status').addEventListener('change', loadCalendar);
    $('#block-form').addEventListener('submit', async event => {
      event.preventDefault(); const form = event.currentTarget;
      if (!form.reportValidity()) return;
      const carId = form.elements.car_id.value;
      const payload = { kind: form.elements.kind.value, starts_at: API.isoInTimezone(form.elements.starts_at.value), ends_at: API.isoInTimezone(form.elements.ends_at.value), service_notes: form.elements.service_notes.value.trim() || null };
      try { await API.request(`/api/admin/cars/${carId}/availability-blocks`, { method: 'POST', body: JSON.stringify(payload) }); form.reset(); flash('Availability block saved.'); await loadCalendar(); }
      catch (error) { flash(error.message, true); }
    });
    const shiftMonth = amount => {
      const from = new Date(`${$('#calendar-from').value.slice(0, 7)}-01T00:00:00Z`);
      from.setUTCMonth(from.getUTCMonth() + amount);
      const year = from.getUTCFullYear(); const month = from.getUTCMonth() + 1;
      $('#calendar-from').value = `${year}-${String(month).padStart(2, '0')}-01`;
      $('#calendar-to').value = new Date(Date.UTC(year, month, 0)).toISOString().slice(0, 10);
      loadCalendar();
    };
    $('#calendar-prev').addEventListener('click', () => shiftMonth(-1));
    $('#calendar-next').addEventListener('click', () => shiftMonth(1));
    await loadCalendar();
  }
  async function loadDashboard() {
    try {
      const data = await API.request('/api/admin/dashboard');
      $('#stat-cars').textContent = data.total_cars; $('#stat-active').textContent = data.active_cars; $('#stat-bookings').textContent = data.total_bookings; $('#stat-pending').textContent = data.pending_bookings; $('#stat-confirmed').textContent = data.confirmed_bookings; $('#pending-count').textContent = data.pending_bookings;
      bookingTable(data.recent_bookings, $('#recent-bookings'), true);
    } catch (error) { flash(error.message, true); }
  }
  function confirmAction(message, action) {
    const modal = $('#confirm-dialog'); $('#confirm-copy').textContent = message; modal.hidden = false;
    const accept = $('#confirm-accept'); const cancel = $('#confirm-cancel');
    const close = () => { modal.hidden = true; accept.removeEventListener('click', onAccept); cancel.removeEventListener('click', close); };
    const onAccept = () => { close(); action(); };
    accept.addEventListener('click', onAccept); cancel.addEventListener('click', close);
    modal.addEventListener('click', event => { if (event.target === modal) close(); }, { once: true }); accept.focus();
  }
  function navigate(panel) {
    if ((panel === 'admins' || panel === 'audit') && state.me?.role !== 'master') panel = 'overview';
    $$('.admin-panel').forEach(node => node.classList.toggle('active', node.id === `panel-${panel}`));
    $$('.side-link').forEach(node => node.classList.toggle('active', node.dataset.panel === panel));
    const titles = { overview: 'Overview', vehicles: 'Vehicles', bookings: 'Bookings', calendar: 'Calendar', notifications: 'Notifications', settings: 'Site settings', admins: 'Admin accounts', audit: 'Audit logs' }; $('#panel-title').textContent = titles[panel] || 'Overview';
    if (panel === 'vehicles') loadCars(); if (panel === 'bookings') loadBookings(); if (panel === 'calendar') initializeCalendar(); if (panel === 'notifications') { loadNotifications(); loadNotificationPreferences(); } if (panel === 'settings') loadSettings(); if (panel === 'admins') loadAdminAccounts(); if (panel === 'audit') loadAuditLogs();
  }
  function renderAdminAccounts(rows) {
    const host = $('#admin-account-list'); host.replaceChildren();
    if (!rows.length) { host.append(el('div', 'admin-empty', 'No admin accounts found.')); return; }
    const table = el('table', 'admin-table'); const head = el('thead'); const header = el('tr');
    ['USERNAME', 'ROLE', 'STATUS', 'CREATED', 'ACTION'].forEach(text => header.append(el('th', '', text)));
    head.append(header); const body = el('tbody');
    rows.forEach(account => {
      const row = el('tr');
      row.append(el('td', '', account.username), el('td', '', account.role), el('td', '', account.is_active ? 'Active' : 'Disabled'), el('td', '', formatDate(account.created_at)));
      const actionCell = el('td'); const actions = el('div', 'row-actions');
      const roleSelect = el('select');
      roleSelect.add(new Option('Admin', 'admin')); roleSelect.add(new Option('Master', 'master')); roleSelect.value = account.role;
      roleSelect.addEventListener('change', () => {
        const nextRole = roleSelect.value;
        confirmAction(`Change role for ${account.username} to ${nextRole}?`, () => updateAdminAccount(account.id, { role: nextRole }));
      });
      const toggle = el('button', account.is_active ? 'danger-link' : 'plain-button', account.is_active ? 'Deactivate' : 'Activate');
      toggle.type = 'button';
      toggle.addEventListener('click', () => confirmAction(`${account.is_active ? 'Deactivate' : 'Activate'} ${account.username}?`, () => updateAdminAccount(account.id, { is_active: !account.is_active })));
      actions.append(roleSelect, toggle); actionCell.append(actions); row.append(actionCell); body.append(row);
    });
    table.append(head, body); host.append(table);
  }
  async function loadAdminAccounts() {
    try { renderAdminAccounts(await API.request('/api/admin/admins')); }
    catch (error) { flash(error.message, true); }
  }
  async function updateAdminAccount(adminId, payload) {
    try { await API.request(`/api/admin/admins/${adminId}`, { method: 'PATCH', body: JSON.stringify(payload) }); flash('Admin account updated.'); await loadAdminAccounts(); }
    catch (error) { flash(error.message, true); await loadAdminAccounts(); }
  }
  function renderAuditLogs(rows) {
    const host = $('#audit-log-list'); host.replaceChildren();
    if (!rows.length) { host.append(el('div', 'admin-empty', 'No audit events match the current filter.')); return; }
    const table = el('table', 'admin-table'); const head = el('thead'); const header = el('tr');
    ['TIME', 'ACTOR', 'ACTION', 'OUTCOME', 'TARGET', 'IP / DETAILS'].forEach(text => header.append(el('th', '', text)));
    head.append(header); const body = el('tbody');
    rows.forEach(entry => {
      const row = el('tr');
      const metaSummary = [entry.ip_address || '', entry.correlation_id ? `req:${entry.correlation_id}` : '', Object.keys(entry.metadata || {}).length ? JSON.stringify(entry.metadata) : ''].filter(Boolean).join(' · ');
      const target = entry.target_type ? `${entry.target_type}${entry.target_id ? `#${entry.target_id}` : ''}` : '—';
      row.append(
        el('td', '', formatDate(entry.created_at)),
        el('td', '', entry.actor_username || (entry.admin_id ? `admin#${entry.admin_id}` : '—')),
        el('td', '', entry.action),
        el('td', '', entry.outcome),
        el('td', '', target),
        el('td', '', metaSummary || '—')
      );
      body.append(row);
    });
    table.append(head, body); host.append(table);
  }
  async function loadAuditLogs() {
    const query = new URLSearchParams();
    if ($('#audit-action-filter').value.trim()) query.set('action', $('#audit-action-filter').value.trim());
    if ($('#audit-outcome-filter').value) query.set('outcome', $('#audit-outcome-filter').value);
    try { renderAuditLogs(await API.request(`/api/admin/audit-logs?${query}`)); }
    catch (error) { flash(error.message, true); }
  }
  const settingSpec = [
    ['brand_name', 'Business / brand name', 'text'], ['phone', 'Business phone', 'tel'], ['whatsapp_phone', 'WhatsApp number (international digits)', 'tel'], ['email', 'Business email', 'email'],
    ['address', 'Business address', 'textarea'], ['maps_url', 'Google Maps link', 'url'], ['about_text', 'About the business', 'textarea'], ['verified_advantages', 'Verified advantages (one per line)', 'textarea'], ['faq_items', 'Approved FAQ JSON (question/answer list)', 'textarea'],
  ];
  async function loadSettings() { try { state.settings = await API.request('/api/admin/settings'); renderSettings(state.settings); } catch (error) { flash(error.message, true); } }
  function renderSettings(settings) {
    const host = $('#settings-fields'); host.replaceChildren();
    settingSpec.forEach(([key, label, type]) => {
      const wrap = el('label', `admin-field ${['address', 'about_text', 'verified_advantages', 'faq_items'].includes(key) ? 'span-all' : ''}`); wrap.append(document.createTextNode(label));
      const input = type === 'textarea' ? el('textarea') : el('input'); input.name = key; input.value = key === 'verified_advantages' ? (settings[key] || []).join('\n') : key === 'faq_items' ? JSON.stringify(settings[key] || [], null, 2) : (settings[key] || '');
      if (type !== 'textarea') input.type = type;
      if (key === 'faq_items') { input.rows = 9; input.placeholder = '[{"question":"…","answer":"…"}]'; }
      if (key === 'about_text' || key === 'address' || key === 'verified_advantages') input.rows = 3;
      wrap.append(input); host.append(wrap);
    });
  }

  API.request('/api/admin/me').then(admin => {
    state.me = admin;
    const isMaster = admin.role === 'master';
    $('#nav-admins').hidden = !isMaster;
    $('#nav-audit').hidden = !isMaster;
    $('#panel-admins').hidden = !isMaster;
    $('#panel-audit').hidden = !isMaster;
    $('#admin-username').textContent = `${admin.username} (${admin.role})`; $('#today-label').textContent = new Intl.DateTimeFormat('en-IN', { dateStyle: 'full' }).format(new Date()).toUpperCase();
    loadDashboard(); const initial = new URLSearchParams(location.search).get('panel'); if (initial) navigate(initial);
  }).catch(() => location.replace(document.body.dataset.adminPath));
  $$('.side-link').forEach(button => button.addEventListener('click', () => navigate(button.dataset.panel)));
  $$('[data-go-panel]').forEach(button => button.addEventListener('click', () => navigate(button.dataset.goPanel)));
  $('#add-car-button').addEventListener('click', () => showCarEditor());
  $('#close-car-editor').addEventListener('click', () => { $('#car-editor').hidden = true; state.selectedCar = null; });
  $('#cancel-car-edit').addEventListener('click', () => { $('#car-editor').hidden = true; state.selectedCar = null; });
  $('#car-form').addEventListener('submit', async event => {
    event.preventDefault(); const form = event.currentTarget; if (!form.reportValidity()) return;
    const payload = carPayload(); const existing = state.selectedCar; const button = form.querySelector('[type="submit"]'); button.disabled = true;
    try {
      const saved = await API.request(existing ? `/api/admin/cars/${existing.id}` : '/api/admin/cars', { method: existing ? 'PUT' : 'POST', body: JSON.stringify(payload) });
      state.selectedCar = saved; flash(existing ? 'Vehicle updated.' : 'Vehicle added.'); await loadCars(); showCarEditor(state.cars.find(car => car.id === saved.id) || saved); await loadDashboard();
    } catch (error) { flash(error.message, true); } finally { button.disabled = false; }
  });
  $('#image-upload-form').addEventListener('submit', async event => {
    event.preventDefault(); if (!state.selectedCar) return; const input = event.currentTarget.elements.files; if (!input.files.length) return;
    const formData = new FormData(); [...input.files].forEach(file => formData.append('files', file));
    try { await API.request(`/api/admin/cars/${state.selectedCar.id}/images`, { method: 'POST', body: formData }); input.value = ''; flash('Vehicle images uploaded.'); await loadCars(); }
    catch (error) { flash(error.message, true); }
  });
  $('#booking-status').addEventListener('change', loadBookings);
  $('#refresh-notifications').addEventListener('click', () => { loadNotifications(); loadNotificationPreferences(); });
  $('#save-notification-preferences').addEventListener('click', saveNotificationPreferences);
  $('#booking-customer-form').addEventListener('submit', saveCustomerView);
  $('#booking-customer-cancel').addEventListener('click', () => { $('#booking-customer-dialog').hidden = true; state.customerBooking = null; });
  $('#booking-customer-dialog').addEventListener('click', event => { if (event.target === event.currentTarget) { event.currentTarget.hidden = true; state.customerBooking = null; } });
  $('#handover-send-otp').addEventListener('click', sendHandoverOtp);
  $('#handover-verify-form').addEventListener('submit', verifyHandoverOtp);
  $('#handover-cancel').addEventListener('click', () => { $('#handover-dialog').hidden = true; state.handoverBooking = null; });
  $('#handover-dialog').addEventListener('click', event => { if (event.target === event.currentTarget) { event.currentTarget.hidden = true; state.handoverBooking = null; } });
  $('#detail-dl-reveal').addEventListener('click', toggleRevealDL);
  $('#booking-detail-close').addEventListener('click', closeBookingDetail);
  $('#booking-detail-dialog').addEventListener('click', event => { if (event.target === event.currentTarget) closeBookingDetail(); });
  $('#change-password-form').addEventListener('submit', async event => {
    event.preventDefault(); const form = event.currentTarget; if (!form.reportValidity()) return;
    const button = form.querySelector('[type="submit"]'); button.disabled = true;
    try {
      await API.request('/api/admin/change-password', { method: 'POST', body: JSON.stringify({ current_password: form.elements.current_password.value, new_password: form.elements.new_password.value }) });
      form.reset(); flash('Password updated. Earlier admin sessions have been signed out.');
    } catch (error) { flash(error.message, true); } finally { button.disabled = false; }
  });
  $('#create-admin-form').addEventListener('submit', async event => {
    event.preventDefault(); const form = event.currentTarget; if (!form.reportValidity()) return;
    const button = form.querySelector('[type="submit"]'); button.disabled = true;
    try {
      await API.request('/api/admin/admins', { method: 'POST', body: JSON.stringify({ username: form.elements.username.value.trim(), password: form.elements.password.value, role: form.elements.role.value }) });
      form.reset(); flash('Admin account created.'); await loadAdminAccounts();
    } catch (error) { flash(error.message, true); } finally { button.disabled = false; }
  });
  $('#refresh-audit-logs').addEventListener('click', loadAuditLogs);
  let auditTimer; $('#audit-action-filter').addEventListener('input', () => { clearTimeout(auditTimer); auditTimer = setTimeout(loadAuditLogs, 250); });
  $('#audit-outcome-filter').addEventListener('change', loadAuditLogs);
  let searchTimer; $('#booking-search').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadBookings, 250); });
  $('#settings-form').addEventListener('submit', async event => {
    event.preventDefault(); const form = event.currentTarget; const data = {}; settingSpec.forEach(([key]) => { data[key] = form.elements[key].value.trim(); });
    data.verified_advantages = data.verified_advantages.split('\n').map(item => item.trim()).filter(Boolean);
    try { data.faq_items = JSON.parse(data.faq_items || '[]'); if (!Array.isArray(data.faq_items)) throw new Error('FAQ content must be a JSON list.'); }
    catch (error) { flash(`FAQ content is not valid JSON: ${error.message}`, true); return; }
    try { state.settings = await API.request('/api/admin/settings', { method: 'PUT', body: JSON.stringify(data) }); renderSettings(state.settings); flash('Business details saved.'); }
    catch (error) { flash(error.message, true); }
  });
  $('#logout-button').addEventListener('click', async () => { try { await API.request('/api/admin/logout', { method: 'POST' }); } finally { location.replace(document.body.dataset.adminPath); } });
})();
