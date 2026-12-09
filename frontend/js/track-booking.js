(function () {
  const requestForm = document.getElementById('tracking-request-form');
  if (!requestForm) return;
  const verifyForm = document.getElementById('tracking-verify-form');
  const formPanel = document.getElementById('tracking-form-panel');
  const resultPanel = document.getElementById('tracking-result');
  const message = document.getElementById('tracking-message');
  const emailInput = requestForm.elements.email;
  let challengeToken = '';

  function showMessage(value, error = false) {
    message.textContent = value;
    message.classList.toggle('error', error);
  }

  function formatDate(value) {
    if (!value) return '—';
    return new Intl.DateTimeFormat('en-IN', {
      dateStyle: 'medium', timeStyle: 'short', timeZone: window.businessTimezone || 'Asia/Kolkata',
    }).format(new Date(value));
  }

  function addDetail(list, label, value, note = '') {
    const item = document.createElement('div');
    const term = document.createElement('dt'); term.textContent = label;
    const description = document.createElement('dd'); description.textContent = value || '—';
    if (note) {
      const sub = document.createElement('small'); sub.className = 'tracking-note'; sub.textContent = note;
      description.append(sub);
    }
    item.append(term, description); list.append(item);
  }

  function renderBooking(booking) {
    resultPanel.replaceChildren();
    const heading = document.createElement('div'); heading.className = 'tracking-booking-head';
    const rawCarImage = booking.car_image ? String(booking.car_image) : '';
    if (rawCarImage.startsWith('/uploads/') || /^https:\/\/[^\s]+$/i.test(rawCarImage)) {
      const image = document.createElement('img'); image.className = 'tracking-car-image'; image.src = rawCarImage; image.alt = booking.car_name || 'Selected car';
      heading.append(image);
    } else {
      const placeholder = document.createElement('div'); placeholder.className = 'tracking-car-placeholder'; placeholder.textContent = '◉';
      heading.append(placeholder);
    }
    const title = document.createElement('div');
    const reference = document.createElement('span'); reference.className = 'tracking-reference'; reference.textContent = booking.booking_reference;
    const carName = document.createElement('h2'); carName.textContent = booking.car_name;
    const status = document.createElement('span'); status.className = `tracking-status ${booking.status}`; status.textContent = String(booking.status).replaceAll('_', ' ');
    title.append(reference, carName, status); heading.append(title); resultPanel.append(heading);

    const details = document.createElement('dl'); details.className = 'tracking-details';
    addDetail(details, 'Pickup date and time', formatDate(booking.pickup_datetime));
    addDetail(details, 'Return date and time', formatDate(booking.return_datetime));
    addDetail(details, 'Booking status', String(booking.status).replaceAll('_', ' '));
    if (booking.handover_completed) {
      addDetail(details, 'Vehicle handover', booking.handover_status_message || 'Vehicle handed over successfully.');
      if (booking.handover_completed_at) {
        addDetail(details, 'Handed over at', formatDate(booking.handover_completed_at));
      }
    } else if (booking.status === 'confirmed') {
      addDetail(details, 'Vehicle handover', 'Pending pickup OTP verification');
    }
    addDetail(details, 'Payment status · manually updated', String(booking.payment_status || 'not_recorded').replaceAll('_', ' '));
    const rentalDisplay = booking.rental_amount !== null && booking.rental_amount !== undefined ? API.money(booking.rental_amount) : API.money(booking.total_amount);
    const adjustmentParts = [];
    if (Number(booking.extra_charges || 0) > 0) adjustmentParts.push(`Includes extra charges ${API.money(booking.extra_charges)}`);
    if (Number(booking.discount || 0) > 0) adjustmentParts.push(`Includes discount ${API.money(booking.discount)}`);
    addDetail(details, 'Rental amount', rentalDisplay, adjustmentParts.join(' · '));
    const depositDisplay = booking.security_deposit !== null && booking.security_deposit !== undefined ? API.money(booking.security_deposit) : '—';
    addDetail(details, 'Security deposit', depositDisplay, 'Refundable after returning the car to the owner.');
    addDetail(details, 'Total payable amount', API.money(booking.total_amount));
    addDetail(details, 'Last updated', formatDate(booking.updated_at));
    resultPanel.append(details);

    const timelineTitle = document.createElement('h3'); timelineTitle.textContent = 'Booking updates';
    const timeline = document.createElement('ol'); timeline.className = 'tracking-timeline';
    (booking.timeline || []).forEach(event => {
      const item = document.createElement('li'); if (event.is_current) item.classList.add('current');
      const dot = document.createElement('span'); dot.className = 'timeline-dot';
      const copy = document.createElement('div');
      const label = document.createElement('strong'); label.textContent = event.label;
      const time = document.createElement('time'); time.dateTime = event.at || ''; time.textContent = formatDate(event.at);
      copy.append(label, time); item.append(dot, copy); timeline.append(item);
    });
    resultPanel.append(timelineTitle, timeline);
    if (booking.customer_safe_remarks) {
      const remarksTitle = document.createElement('h3'); remarksTitle.textContent = 'Message from Catrent';
      const remarks = document.createElement('p'); remarks.className = 'tracking-remarks'; remarks.textContent = booking.customer_safe_remarks;
      resultPanel.append(remarksTitle, remarks);
    }
    const refresh = document.createElement('button'); refresh.type = 'button'; refresh.className = 'button button-small tracking-refresh'; refresh.textContent = 'Refresh booking status';
    refresh.addEventListener('click', loadBooking); resultPanel.append(refresh);
    formPanel.hidden = true;
    resultPanel.hidden = false;
  }

  async function loadBooking() {
    try { renderBooking(await API.request('/api/bookings/tracking')); }
    catch (error) {
      if (error.status === 401) {
        resultPanel.hidden = true;
        formPanel.hidden = false;
        return;
      }
      showMessage(error.message, true);
    }
  }

  requestForm.addEventListener('submit', async event => {
    event.preventDefault();
    if (!requestForm.reportValidity()) return;
    const button = requestForm.querySelector('[type="submit"]'); button.disabled = true;
    showMessage('Requesting a code…');
    try {
      const result = await API.request('/api/bookings/tracking/request-otp', {
        method: 'POST',
        body: JSON.stringify({
          booking_reference: requestForm.elements.booking_reference.value.trim(),
          email: emailInput.value.trim(),
        }),
      });
      challengeToken = result.challenge_token;
      requestForm.hidden = true;
      verifyForm.hidden = false;
      showMessage(result.message || 'If the booking details match, check your registered email inbox and spam folder.');
      verifyForm.elements.code.focus();
    } catch (error) { showMessage(error.message, true); }
    finally { button.disabled = false; }
  });

  verifyForm.addEventListener('submit', async event => {
    event.preventDefault();
    if (!verifyForm.reportValidity()) return;
    const button = verifyForm.querySelector('[type="submit"]'); button.disabled = true;
    showMessage('Checking the code…');
    try {
      await API.request('/api/bookings/tracking/verify-otp', {
        method: 'POST',
        body: JSON.stringify({ challenge_token: challengeToken, code: verifyForm.elements.code.value.trim() }),
      });
      verifyForm.reset();
      await loadBooking();
    } catch (error) { showMessage(error.message, true); }
    finally { button.disabled = false; }
  });

  const resend = document.createElement('button'); resend.type = 'button'; resend.className = 'plain-button'; resend.textContent = 'Change email address';
  resend.addEventListener('click', () => {
    challengeToken = '';
    verifyForm.reset(); verifyForm.hidden = true; requestForm.hidden = false;
    showMessage('Enter the booking reference and registered email address again.');
  });
  verifyForm.append(resend);
  if (window.siteSettingsReady) window.siteSettingsReady.finally(loadBooking);
  else loadBooking();
})();
