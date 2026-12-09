(function () {
  const form = document.getElementById('booking-form');
  if (!form) return;
  const params = new URLSearchParams(location.search);
  const carPublicId = params.get('car_public_id');
  const carBox = document.getElementById('booking-car');
  const quoteBox = document.getElementById('quote-box');
  const errorBox = document.getElementById('booking-error');
  const submitButton = form.querySelector('[type="submit"]');
  const pickup = form.elements.pickup_datetime;
  const returns = form.elements.return_datetime;
  const licenceInput = form.elements.driving_licence_number;
  let car;
  const normalizeDL = value => String(value || '').trim().replace(/\s+/g, ' ').toUpperCase();
  const validateDL = value => {
    const dl = normalizeDL(value);
    if (!dl) return { ok: false, message: 'Enter your driving licence number.' };
    if (dl.length < 8 || dl.length > 25) return { ok: false, message: 'Driving licence number must be between 8 and 25 characters.' };
    if (!/^[A-Z0-9][A-Z0-9 /-]*[A-Z0-9]$/.test(dl)) return { ok: false, message: 'Use only letters, digits, spaces, hyphens (-), or slashes (/).' };
    const alnumCount = (dl.match(/[A-Z0-9]/g) || []).length;
    const digitCount = (dl.match(/\d/g) || []).length;
    if (alnumCount < 6 || digitCount < 2) return { ok: false, message: 'Enter a valid driving licence number.' };
    return { ok: true, value: dl };
  };
  if (licenceInput) licenceInput.addEventListener('input', () => licenceInput.setCustomValidity(''));
  const renderQuoteState = ({ rentalLabel = 'Rental Amount', rentalValue = 'Enter your dates', depositValue = '—', totalValue = '—', footnote = 'Estimate only. Charges and availability are confirmed by the team.' }) => {
    quoteBox.innerHTML = `<div class="quote-split"><div class="quote-metric"><span>${API.escapeHTML(rentalLabel)}</span><strong>${API.escapeHTML(rentalValue)}</strong></div><div class="quote-metric quote-deposit"><span>Security Deposit</span><strong>${API.escapeHTML(depositValue)}</strong><small class="deposit-refund-note">Refundable after returning the car to the owner.</small></div></div><div class="quote-total-row"><span>Total Payable</span><strong>${API.escapeHTML(totalValue)}</strong></div><small>${API.escapeHTML(footnote)}</small>`;
  };
  const setDateMinimums = () => {
    const minimum = API.inputInTimezone(new Date(Date.now() + 60000).toISOString());
    pickup.min = minimum;
    returns.min = pickup.value || minimum;
  };
  setDateMinimums();
  if (window.siteSettingsReady) window.siteSettingsReady.then(setDateMinimums);
  pickup.addEventListener('change', () => { returns.min = pickup.value; if (returns.value <= pickup.value) returns.value = ''; refreshQuote(); });
  returns.addEventListener('change', refreshQuote);
  async function refreshQuote() {
    const depositPreview = car ? (car.security_deposit_configured ? API.money(car.security_deposit) : 'Not configured') : '—';
    if (!car || !pickup.value || !returns.value || returns.value <= pickup.value) {
      renderQuoteState({ depositValue: depositPreview });
      return;
    }
    renderQuoteState({ rentalValue: 'Calculating…', depositValue: depositPreview, totalValue: 'Calculating…' });
    try {
      const query = new URLSearchParams({ pickup_at: API.isoInTimezone(pickup.value), return_at: API.isoInTimezone(returns.value) });
      const quote = await API.request(`/api/cars/${encodeURIComponent(car.public_id)}/quote?${query}`);
      const depositText = quote.security_deposit_configured ? API.money(quote.security_deposit) : 'Not configured';
      const totalText = quote.total_payable_estimate !== null && quote.total_payable_estimate !== undefined
        ? API.money(quote.total_payable_estimate)
        : 'Unavailable';
      const note = quote.security_deposit_configured
        ? 'Total Payable includes the rental estimate and refundable security deposit. Final availability is confirmed by the team.'
        : 'Security deposit is not configured for this vehicle yet. Booking cannot be submitted until configured by the team.';
      renderQuoteState({
        rentalLabel: `Rental Amount · ${quote.estimated_billing_units}`,
        rentalValue: API.money(quote.rental_amount_estimate),
        depositValue: depositText,
        totalValue: totalText,
        footnote: note,
      });
    } catch (error) {
      renderQuoteState({
        rentalValue: error.message,
        depositValue: depositPreview,
        totalValue: '—',
        footnote: 'Check the dates and try again.',
      });
    }
  }
  if (!carPublicId) { carBox.innerHTML = '<p class="inline-error">Choose a vehicle before sending a booking request.</p><a class="button button-dark" href="/cars.html">Explore cars</a>'; form.hidden = true; return; }
  API.request(`/api/cars/${encodeURIComponent(carPublicId)}`).then(data => {
    car = data;
    const imagePath = car.primary_image;
    const depositLine = car.security_deposit_configured
      ? `<small class="car-deposit-summary">Security Deposit: <b>${API.escapeHTML(API.money(car.security_deposit))}</b> · Refundable after returning the car to the owner.</small>`
      : '<small class="car-deposit-summary car-deposit-missing">Security Deposit not configured yet · Booking temporarily unavailable.</small>';
    carBox.innerHTML = `<p class="eyebrow eyebrow-dark">YOUR VEHICLE</p>${imagePath ? `<img src="${API.escapeHTML(imagePath)}" alt="${API.escapeHTML(car.brand)} ${API.escapeHTML(car.model)}">` : '<div class="booking-car-placeholder"><span>◉</span></div>'}<div class="booking-car-name"><span>${API.escapeHTML(car.brand)}</span><h2>${API.escapeHTML(car.name)}</h2><strong>${API.escapeHTML(API.money(car.price_per_day))}<small> / day</small></strong>${depositLine}</div>`;
    if (!car.security_deposit_configured) {
      submitButton.disabled = true;
      errorBox.textContent = 'This vehicle cannot be booked yet because its security deposit is not configured.';
      errorBox.hidden = false;
    }
    if (params.has('pickup')) pickup.value = params.get('pickup');
    if (params.has('return')) returns.value = params.get('return');
    if (params.has('location')) form.elements.pickup_location.value = params.get('location');
    setDateMinimums();
    refreshQuote();
  }).catch(error => { carBox.innerHTML = `<p class="inline-error">${API.escapeHTML(error.message)}</p><a class="button button-dark" href="/cars.html">Explore cars</a>`; form.hidden = true; });

  form.addEventListener('submit', async event => {
    event.preventDefault(); errorBox.hidden = true;
    if (car && !car.security_deposit_configured) {
      errorBox.textContent = 'This vehicle cannot be booked yet because its security deposit is not configured.';
      errorBox.hidden = false;
      return;
    }
    if (licenceInput) {
      const checkedDL = validateDL(licenceInput.value);
      if (!checkedDL.ok) {
        licenceInput.setCustomValidity(checkedDL.message);
        licenceInput.reportValidity();
        return;
      }
      licenceInput.setCustomValidity('');
      licenceInput.value = checkedDL.value;
    }
    if (!form.reportValidity()) return;
    if (returns.value <= pickup.value) { returns.setCustomValidity('Return must be after pickup.'); returns.reportValidity(); return; }
    returns.setCustomValidity('');
    const payload = {
      car_public_id: carPublicId, customer_name: form.elements.customer_name.value.trim(), phone: form.elements.phone.value.trim(),
      email: form.elements.email.value.trim(), driving_licence_number: normalizeDL(licenceInput ? licenceInput.value : ''),
      pickup_location: form.elements.pickup_location.value.trim(),
      pickup_datetime: API.isoInTimezone(pickup.value), return_datetime: API.isoInTimezone(returns.value), message: form.elements.message.value.trim() || null,
    };
    submitButton.disabled = true; submitButton.innerHTML = '<span class="loader loader-light"></span> Sending request';
    try {
      const result = await API.request('/api/bookings', { method: 'POST', body: JSON.stringify(payload) });
      form.innerHTML = `<div class="booking-success"><span class="success-mark">✓</span><p class="eyebrow eyebrow-dark">REQUEST RECEIVED</p><h2>Your request is in.</h2><p>We have saved the booking request for <strong>${API.escapeHTML(result.car_name)}</strong>. It is pending until the team reviews and confirms it.</p><div class="reference-box"><span>BOOKING REFERENCE</span><strong>${API.escapeHTML(result.booking_reference)}</strong></div><div class="quote-box"><div class="quote-split"><div class="quote-metric"><span>Rental Amount</span><strong>${API.escapeHTML(API.money(result.rental_amount_estimate))}</strong></div><div class="quote-metric quote-deposit"><span>Security Deposit</span><strong>${API.escapeHTML(API.money(result.security_deposit_snapshot))}</strong><small class="deposit-refund-note">Refundable after returning the car to the owner.</small></div></div><div class="quote-total-row"><span>Total Payable</span><strong>${API.escapeHTML(API.money(result.final_total_snapshot))}</strong></div></div><p class="estimate-note">Rental Amount and Security Deposit are saved on your booking summary. Final booking confirmation comes from our team.</p><a class="button button-dark" href="/track-booking.html">Track my booking <span>→</span></a><a class="text-link" href="/cars.html">Back to the fleet</a></div>`;
    } catch (error) {
      errorBox.textContent = error.message; errorBox.hidden = false; submitButton.disabled = false; submitButton.innerHTML = 'Submit booking request <span>→</span>';
    }
  });
})();
